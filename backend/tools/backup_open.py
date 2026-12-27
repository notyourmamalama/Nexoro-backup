# ruff: noqa: T201 - a command-line tool
"""The owner's side of the automatic backups (S8-T10): make the key pair, open a stored copy.

    python -m tools.backup_open new-key
    python -m tools.backup_open open --file <downloaded copy> --out <folder outside the repository>

``new-key`` shows the private key ONCE. Keep it in the password manager; for production also on
paper. Without it no copy can ever be opened. It never goes on a server or into chat.
``open`` asks for it at a hidden prompt and writes the files that
``python -m tools.restore_hosted restore --out <folder>`` loads. Delete the folder afterwards: it
holds password hashes, email addresses and signing keys.
"""

import argparse
import base64
import io
import sys
import tarfile
from getpass import getpass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from app.backup.copying import FILES, DrillError
from app.backup.job import PUBLIC_KEY, PURPOSE, SUITE, key_bytes
from app.core.env_files import BACKEND_DIR


def new_key() -> tuple[str, str]:
    private = X25519PrivateKey.generate()
    pair = private.private_bytes_raw(), private.public_key().public_bytes_raw()
    secret, public = (base64.urlsafe_b64encode(part).decode() for part in pair)
    return secret, public


def open_copy(data: bytes, private_key: str, out: Path) -> None:
    if out.resolve().is_relative_to(BACKEND_DIR.parent.resolve()):
        raise DrillError("choose a folder outside the repository: the copy holds secrets")
    key = X25519PrivateKey.from_private_bytes(key_bytes(private_key))
    try:
        packed = SUITE.decrypt(data, key, info=PURPOSE)
    except (InvalidTag, ValueError):
        raise DrillError("this key does not open this file, or the file is damaged") from None
    out.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
        if tuple(tar.getnames()) != FILES:
            raise DrillError("the file does not hold a Nexoro copy")
        tar.extractall(out, filter="data")


def main() -> int:
    parser = argparse.ArgumentParser(description="S8-T10 backup keys and copies")
    parser.add_argument("step", choices=("new-key", "open"))
    parser.add_argument("--file", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.step == "new-key":
        secret, public = new_key()
        print(f"PRIVATE key (password manager only, shown once): {secret}")
        print(f"Public key ({PUBLIC_KEY}, for the job): {public}")
        return 0
    if not (args.file and args.out):
        parser.error("--file and --out are required")
    try:
        open_copy(args.file.read_bytes(), getpass("Private backup key (hidden): "), args.out)
    except DrillError as refused:
        print(f"STOPPED: {refused}")
        return 2
    print(f"opened into {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
