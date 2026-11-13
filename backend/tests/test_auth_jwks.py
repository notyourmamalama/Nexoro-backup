"""The bounded JWKS fetcher, the strict key-set parser and the rotation-safe key cache."""

import http.client
import ssl

import pytest

from app.core.security.infrastructure import InfrastructureReason, InfrastructureUnavailableError
from app.core.security.jwks import (
    JWKS_PATH,
    HttpsJwksSource,
    SigningKeyStore,
    _default_connection,
    is_valid_kid,
    parse_key_set,
)
from tests.auth_support import LEAK_MARKER
from tests.jwt_support import (
    Clock,
    FakeConnection,
    FakeResponse,
    ScriptedSource,
    ec_key,
    jwk_ec,
    jwk_rsa,
    jwks,
    rsa_key,
    unreachable,
)

URL = f"https://synthetic-ref.example.test/auth/v1{JWKS_PATH}"
BOTH = ("ES256", "RS256")
Reason = InfrastructureReason


def reason_of(error: pytest.ExceptionInfo[InfrastructureUnavailableError]) -> InfrastructureReason:
    return error.value.reason


# ------------------------------------------------------------------------------ the fetcher


def source_with(connection: FakeConnection, max_bytes: int = 64 * 1024) -> HttpsJwksSource:
    return HttpsJwksSource(
        URL, max_bytes=max_bytes, connection_factory=lambda host, port, timeout: connection
    )


def test_a_good_response_is_returned_and_the_request_is_fixed_and_minimal() -> None:
    seen: list[tuple[str, int, float]] = []
    connection = FakeConnection(FakeResponse(body=b'{"keys": []}'))

    def factory(host: str, port: int, timeout: float) -> FakeConnection:
        seen.append((host, port, timeout))
        return connection

    body = HttpsJwksSource(URL, timeout_seconds=2.5, connection_factory=factory).fetch()
    assert body == b'{"keys": []}'
    assert seen == [("synthetic-ref.example.test", 443, 2.5)]
    [(method, path, headers)] = connection.requests
    assert (method, path) == ("GET", "/auth/v1/.well-known/jwks.json")
    assert set(headers) == {"Accept", "Connection"}  # no cookie, no authorization, nothing else
    assert connection.closed


def test_content_type_parameters_are_accepted() -> None:
    response = FakeResponse(headers={"Content-Type": "Application/JSON; charset=utf-8"})
    assert source_with(FakeConnection(response)).fetch() == b"{}"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_never_followed(status: int) -> None:
    connection = FakeConnection(FakeResponse(status, headers={"Location": "https://evil.test/"}))
    with pytest.raises(InfrastructureUnavailableError) as error:
        source_with(connection).fetch()
    assert reason_of(error) is Reason.JWKS_BAD_RESPONSE
    assert len(connection.requests) == 1  # exactly one request: nothing was chased


@pytest.mark.parametrize("status", [204, 400, 401, 403, 404, 429, 500, 502, 503])
def test_any_non_200_status_is_a_bad_response(status: int) -> None:
    with pytest.raises(InfrastructureUnavailableError) as error:
        source_with(FakeConnection(FakeResponse(status))).fetch()
    assert reason_of(error) is Reason.JWKS_BAD_RESPONSE


@pytest.mark.parametrize(
    "content_type", ["text/html", "application/jwk-set+json", "", "text/plain"]
)
def test_only_application_json_is_accepted(content_type: str) -> None:
    response = FakeResponse(headers={"Content-Type": content_type})
    with pytest.raises(InfrastructureUnavailableError) as error:
        source_with(FakeConnection(response)).fetch()
    assert reason_of(error) is Reason.JWKS_BAD_RESPONSE


def test_a_declared_oversize_body_is_refused_without_reading_it() -> None:
    response = FakeResponse(body=b"x", headers={"Content-Length": "100"})
    with pytest.raises(InfrastructureUnavailableError) as error:
        source_with(FakeConnection(response), max_bytes=50).fetch()
    assert reason_of(error) is Reason.JWKS_BAD_RESPONSE
    assert response.reads == 0


def test_a_garbage_content_length_is_refused() -> None:
    response = FakeResponse(headers={"Content-Length": "lots"})
    with pytest.raises(InfrastructureUnavailableError) as error:
        source_with(FakeConnection(response)).fetch()
    assert reason_of(error) is Reason.JWKS_BAD_RESPONSE


def test_an_undeclared_oversize_body_is_cut_off() -> None:
    response = FakeResponse(body=[b"a" * 40, b"b" * 40, b"c" * 40])
    with pytest.raises(InfrastructureUnavailableError) as error:
        source_with(FakeConnection(response), max_bytes=100).fetch()
    assert reason_of(error) is Reason.JWKS_BAD_RESPONSE
    assert response.reads == 3  # it stopped as soon as the limit was crossed


def test_a_body_exactly_at_the_limit_is_accepted() -> None:
    assert source_with(FakeConnection(FakeResponse(body=b"a" * 100)), max_bytes=100).fetch()


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(f"timed out {LEAK_MARKER}"),
        ConnectionRefusedError(LEAK_MARKER),
        ConnectionResetError(LEAK_MARKER),
        ssl.SSLCertVerificationError(LEAK_MARKER),
        ssl.SSLError(LEAK_MARKER),
        OSError(LEAK_MARKER),
        http.client.BadStatusLine(LEAK_MARKER),
        http.client.IncompleteRead(b"", 5),
    ],
)
@pytest.mark.parametrize("where", ["request", "response", "read"])
def test_network_failures_are_one_fixed_error_that_leaks_nothing(
    error: BaseException, where: str
) -> None:
    if where == "request":
        connection = FakeConnection(request_error=error)
    elif where == "response":
        connection = FakeConnection(response_error=error)
    else:
        connection = FakeConnection(FakeResponse(error_on_read=error))
    with pytest.raises(InfrastructureUnavailableError) as raised:
        source_with(connection).fetch()
    assert reason_of(raised) is Reason.JWKS_UNREACHABLE
    assert LEAK_MARKER not in str(raised.value) + repr(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__  # ``from None``: no chained traceback text
    assert connection.closed


def test_a_slow_trickle_hits_the_overall_deadline() -> None:
    clock = Clock(0.0)

    class Slow(FakeResponse):
        def read(self, amt: int = 0) -> bytes:
            clock.advance(2.0)  # each chunk takes 2 s; the socket timeout never fires
            return b"a"

    source = HttpsJwksSource(
        URL,
        deadline_seconds=5.0,
        connection_factory=lambda h, p, t: FakeConnection(Slow()),
        monotonic=clock,
    )
    with pytest.raises(InfrastructureUnavailableError) as error:
        source.fetch()
    assert reason_of(error) is Reason.JWKS_UNREACHABLE


@pytest.mark.parametrize(
    "url",
    [
        "http://synthetic-ref.example.test/auth/v1/.well-known/jwks.json",
        "ftp://synthetic-ref.example.test/auth/v1/.well-known/jwks.json",
        "https://user:pass@synthetic-ref.example.test/auth/v1/.well-known/jwks.json",
        "https://synthetic-ref.example.test/auth/v1/.well-known/jwks.json?x=1",
        "https://synthetic-ref.example.test/auth/v1/.well-known/jwks.json#frag",
        "https://synthetic-ref.example.test/auth/v1/other.json",
        "https://synthetic-ref.example.test",
        "https:///auth/v1/.well-known/jwks.json",
        "https://synthetic-ref.example.test:notaport/auth/v1/.well-known/jwks.json",
        "https://synthetic ref.example.test/auth/v1/.well-known/jwks.json",
    ],
)
def test_only_a_fixed_https_jwks_url_is_accepted(url: str) -> None:
    with pytest.raises(ValueError, match="JWKS URL"):
        HttpsJwksSource(url)


def test_an_explicit_port_is_kept_and_limits_must_be_positive() -> None:
    seen: list[int] = []

    def factory(host: str, port: int, timeout: float) -> FakeConnection:
        seen.append(port)
        return FakeConnection(FakeResponse())

    HttpsJwksSource(
        f"https://synthetic-ref.example.test:8443{JWKS_PATH}", connection_factory=factory
    ).fetch()
    assert seen == [8443]
    with pytest.raises(ValueError, match="positive"):
        HttpsJwksSource(URL, max_bytes=0)


def test_the_default_connection_verifies_certificates_and_has_a_timeout() -> None:
    connection = _default_connection("synthetic-ref.example.test", 443, 3.0)
    assert isinstance(connection, http.client.HTTPSConnection)
    assert connection.timeout == 3.0
    context = connection._context
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


# ------------------------------------------------------------------------------ the parser


def good_ec(kid: str = "ec-1", name: str = "a") -> dict[str, object]:
    return jwk_ec(ec_key(name), kid)


def good_rsa(kid: str = "rsa-1", name: str = "a") -> dict[str, object]:
    return jwk_rsa(rsa_key(name), kid)


def test_a_good_mixed_key_set_is_parsed_by_kid() -> None:
    keys = parse_key_set(jwks(good_ec(), good_rsa()), BOTH)
    assert set(keys) == {"ec-1", "rsa-1"}
    assert keys["ec-1"].algorithm == "ES256" and keys["rsa-1"].algorithm == "RS256"
    assert "BEGIN" not in repr(keys["ec-1"]) and "public_key" not in repr(keys["ec-1"])


def test_keys_of_other_types_and_disallowed_algorithms_are_ignored_not_parsed() -> None:
    oct_key = {"kty": "oct", "kid": "hmac", "k": "c2VjcmV0"}
    okp = {"kty": "OKP", "crv": "Ed25519", "kid": "ed", "x": "AAAA"}
    broken_rsa = {"kty": "RSA", "kid": "broken", "n": "!!", "e": "?"}
    keys = parse_key_set(jwks(oct_key, okp, broken_rsa, good_ec()), ("ES256",))
    assert set(keys) == {"ec-1"}  # a malformed RSA key is never looked at when RS256 is off


def test_a_set_with_no_usable_key_is_refused() -> None:
    for document, allowed in [
        (jwks(), BOTH),
        (jwks({"kty": "oct", "kid": "x", "k": "AAAA"}), BOTH),  # a legacy HS256-only project
        (jwks(good_ec()), ("RS256",)),
    ]:
        with pytest.raises(InfrastructureUnavailableError) as error:
            parse_key_set(document, allowed)
        assert reason_of(error) is Reason.JWKS_NO_USABLE_KEYS


@pytest.mark.parametrize(
    "document",
    [
        b"",
        b"not json",
        b"\xff\xfe\x00",
        b"[]",
        b'"keys"',
        b"null",
        b"{}",
        b'{"keys": {}}',
        b'{"keys": [1]}',
        b'{"keys": [{"kid": "x"}]}',
        b'{"keys": [{"kty": 5}]}',
        b'{"keys": [], "keys": []}',  # duplicate JSON member
        b'{"keys": [], "x": NaN}',
        b'{"keys": [], "x": Infinity}',
        b"[" * 100_000,
        b'{"keys": ' + b"[" * 100_000,
    ],
)
def test_malformed_documents_are_refused(document: bytes) -> None:
    with pytest.raises(InfrastructureUnavailableError) as error:
        parse_key_set(document, BOTH)
    assert reason_of(error) is Reason.JWKS_INVALID


def test_too_many_keys_are_refused() -> None:
    entries = [{"kty": "oct", "kid": f"k{i}"} for i in range(21)]
    with pytest.raises(InfrastructureUnavailableError):
        parse_key_set(jwks(*entries), BOTH)


@pytest.mark.parametrize(
    "bad",
    [
        jwk_ec(ec_key(), "x", d="AAAA"),  # a private key in a public set
        jwk_ec(ec_key(), "x", crv="P-384"),
        jwk_ec(ec_key(), "x", x="AAAA"),  # wrong length
        jwk_ec(ec_key(), "x", y="!!!!"),  # not base64url
        jwk_ec(ec_key(), "x", x="A" * 43, y="A" * 43),  # a point that is not on the curve
        jwk_ec(ec_key(), "x", use="enc"),
        jwk_ec(ec_key(), "x", alg="RS256"),
        jwk_ec(ec_key(), "x", key_ops=["sign"]),
        jwk_ec(ec_key(), "x", key_ops="verify"),
        {k: v for k, v in jwk_ec(ec_key(), "x").items() if k != "kid"},
        {**jwk_ec(ec_key(), "x"), "kid": 5},
        jwk_ec(ec_key(), "has space"),
        jwk_ec(ec_key(), "k" * 129),
        jwk_rsa(rsa_key(), "x", d="AAAA"),
        jwk_rsa(rsa_key(), "x", p="AAAA"),
        jwk_rsa(rsa_key(), "x", alg="ES256"),
        jwk_rsa(rsa_key("small", 1024), "x"),  # modulus too small
        jwk_rsa(rsa_key(), "x", e="BA"),  # e = 4: even
        jwk_rsa(rsa_key(), "x", e="AQ"),  # e = 1
        jwk_rsa(rsa_key(), "x", n=""),
    ],
)
def test_a_malformed_supported_key_invalidates_the_whole_set(bad: dict[str, object]) -> None:
    with pytest.raises(InfrastructureUnavailableError) as error:
        parse_key_set(jwks(good_ec("fine", "b"), bad), BOTH)
    assert reason_of(error) is Reason.JWKS_INVALID


def test_a_duplicate_kid_invalidates_the_set() -> None:
    with pytest.raises(InfrastructureUnavailableError) as error:
        parse_key_set(jwks(good_ec("same"), good_rsa("same")), BOTH)
    assert reason_of(error) is Reason.JWKS_INVALID


def test_kid_syntax() -> None:
    assert all(is_valid_kid(k) for k in ("a", "abc-123", "8f0e.3a:b_c~", "k" * 128))
    assert not any(is_valid_kid(k) for k in ("", " ", "a b", "k" * 129, "a\n", 5, None, ["a"]))


# ------------------------------------------------------------------------------ the cache


def store(source: ScriptedSource, clock: Clock, **kwargs: float) -> SigningKeyStore:
    return SigningKeyStore(source, BOTH, monotonic=clock, **kwargs)


def test_keys_are_fetched_once_and_cached_within_the_ttl() -> None:
    source, clock = ScriptedSource(jwks(good_ec())), Clock()
    keys = store(source, clock)
    assert keys.get("ec-1") is not None
    clock.advance(500)
    assert keys.get("ec-1") is not None
    assert source.fetches == 1


def test_the_cache_expires_after_the_ttl_and_is_refetched() -> None:
    source, clock = ScriptedSource(jwks(good_ec())), Clock()
    keys = store(source, clock, ttl_seconds=600)
    keys.get("ec-1")
    clock.advance(601)
    assert keys.get("ec-1") is not None
    assert source.fetches == 2


def test_an_unknown_kid_refreshes_once_per_cooldown_not_once_per_request() -> None:
    source, clock = ScriptedSource(jwks(good_ec())), Clock()
    keys = store(source, clock, refresh_cooldown_seconds=60)
    keys.get("ec-1")  # first load
    for i in range(50):  # a flood of random kids right after: no extra fetch
        assert keys.get(f"random-{i}") is None
    assert source.fetches == 1
    clock.advance(61)
    for i in range(50):  # after the cooldown: exactly one refresh for the whole flood
        assert keys.get(f"other-{i}") is None
    assert source.fetches == 2


def test_rotation_a_new_key_is_picked_up_and_a_removed_key_stops_working() -> None:
    old, new = jwk_ec(ec_key("old"), "old"), jwk_ec(ec_key("new"), "new")
    source, clock = ScriptedSource(jwks(old), jwks(old, new), jwks(new)), Clock()
    keys = store(source, clock, ttl_seconds=600, refresh_cooldown_seconds=60)
    assert keys.get("old") is not None
    assert keys.get("new") is None  # not published yet, and we just loaded
    clock.advance(61)
    assert keys.get("new") is not None  # published since: found by the unknown-kid refresh
    assert keys.get("old") is not None  # both are accepted during the rotation
    clock.advance(601)  # TTL passes; Supabase has now removed the old key
    assert keys.get("new") is not None
    assert keys.get("old") is None  # revoked: the whole set was replaced


def test_a_failed_first_load_is_a_503_and_is_not_retried_until_the_cooldown() -> None:
    source, clock = ScriptedSource(unreachable(), jwks(good_ec())), Clock()
    keys = store(source, clock, refresh_cooldown_seconds=60)
    for _ in range(5):
        with pytest.raises(InfrastructureUnavailableError) as error:
            keys.get("ec-1")
        assert reason_of(error) is Reason.JWKS_UNREACHABLE
        clock.advance(1)
    assert source.fetches == 1  # the outage is not hammered
    clock.advance(60)
    assert keys.get("ec-1") is not None  # recovered
    assert source.fetches == 2


def test_an_invalid_key_set_is_a_503_and_never_replaces_good_keys() -> None:
    source, clock = ScriptedSource(jwks(good_ec()), b"not json"), Clock()
    keys = store(source, clock, ttl_seconds=600, refresh_cooldown_seconds=60)
    assert keys.get("ec-1") is not None
    clock.advance(61)
    with pytest.raises(InfrastructureUnavailableError):  # unknown kid; the refresh fails
        keys.get("unknown")
    assert keys.get("ec-1") is not None  # the good cache still serves within its TTL
    with pytest.raises(InfrastructureUnavailableError):  # in cooldown after the failure: still 503
        keys.get("unknown")


def test_an_expired_cache_is_not_served_by_default_when_the_refresh_fails() -> None:
    source, clock = ScriptedSource(jwks(good_ec()), unreachable()), Clock()
    keys = store(source, clock, ttl_seconds=600)
    keys.get("ec-1")
    clock.advance(601)
    with pytest.raises(InfrastructureUnavailableError):
        keys.get("ec-1")


def test_a_bounded_stale_window_can_be_enabled_explicitly() -> None:
    source, clock = ScriptedSource(jwks(good_ec()), unreachable()), Clock()
    keys = store(source, clock, ttl_seconds=600, max_stale_seconds=300)
    keys.get("ec-1")
    clock.advance(601)
    assert keys.get("ec-1") is not None  # inside the stale window
    assert keys.get("unknown") is None  # an unknown kid is still just unknown
    clock.advance(400)  # 1001 s: past ttl + stale
    with pytest.raises(InfrastructureUnavailableError):
        keys.get("ec-1")


def test_the_store_validates_its_settings() -> None:
    source, clock = ScriptedSource(jwks(good_ec())), Clock()
    with pytest.raises(ValueError, match="algorithm"):
        SigningKeyStore(source, (), monotonic=clock)
    with pytest.raises(ValueError, match="ttl"):
        store(source, clock, ttl_seconds=10, refresh_cooldown_seconds=60)
    with pytest.raises(ValueError, match="stale"):
        store(source, clock, max_stale_seconds=-1)
