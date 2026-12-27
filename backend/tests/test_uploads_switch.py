"""M3: no client file is accepted unless the deployment switches uploads on (NEXORO_UPLOADS=on)."""

import inspect
from uuid import uuid4

import pytest

from app.api import deps
from app.core.config import Settings
from app.files.wiring import uploads_from_environ
from app.main import create_app
from tests.rbac_support import TENANT_A, build_world, effective_routes
from tests.test_route_coverage import dependency_calls

BASE = f"/api/v1/client/tenants/{TENANT_A}"
WAYS_IN = (
    ("POST", f"{BASE}/conversations/{uuid4()}/files?filename=a.txt"),
    ("POST", f"{BASE}/knowledge/sources?filename=a.txt"),
    ("PUT", f"{BASE}/knowledge/sources/{uuid4()}?filename=a.txt"),
)


def test_uploads_are_off_unless_switched_on() -> None:
    assert create_app(Settings(_env_file=None, environment="test")).state.uploads_allowed is False
    assert uploads_from_environ({}) is False
    assert uploads_from_environ({"NEXORO_UPLOADS": "off"}) is False
    assert uploads_from_environ({"NEXORO_UPLOADS": "on"}) is True
    # storage alone (needed for the reports agents make) does not open the way in
    assert uploads_from_environ({"NEXORO_FILE_STORAGE_DIR": "files"}) is False
    with pytest.raises(ValueError, match="NEXORO_UPLOADS"):
        uploads_from_environ({"NEXORO_UPLOADS": "yes"})


@pytest.mark.parametrize(("method", "path"), WAYS_IN)
def test_every_way_in_is_refused_while_off(method: str, path: str) -> None:
    world = build_world()
    world.app.state.uploads_allowed = False
    headers = {"Authorization": f"Bearer {world.tokens['owner_a']}", "Content-Type": "text/plain"}
    refused = world.client.request(method, path, headers=headers, content=b"hello")
    assert (refused.status_code, refused.json()) == (403, {"detail": "uploads_off"})
    anonymous = world.client.request(method, path, content=b"hello")
    assert anonymous.status_code == 401  # who is asking comes first


def test_no_route_that_reads_a_file_body_lacks_the_switch() -> None:
    readers = {}
    for route in effective_routes(build_world().app):
        endpoint = route.dependant.call if route.dependant is not None else None
        if endpoint is not None and "_body(request" in inspect.getsource(endpoint):
            guards = list(dependency_calls(route.dependant))
            readers[endpoint.__name__] = deps.require_uploads in guards
    assert len(readers) == len(WAYS_IN)
    assert all(readers.values()), readers


def test_the_page_can_ask_whether_to_offer_files() -> None:
    world = build_world()
    cases = ((True, object(), True), (True, None, False), (False, object(), False))
    for switched, storage, wanted in cases:
        world.app.state.uploads_allowed = switched
        world.app.state.file_storage = storage
        reply = world.get(f"{BASE}/uploads", world.tokens["owner_a"])
        assert (reply.status_code, reply.json()) == (200, {"allowed": wanted})
