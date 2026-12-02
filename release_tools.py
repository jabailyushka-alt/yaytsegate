"""Sign the manual Windows installer release."""
import argparse
import hashlib
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_private_key

import product
import updates


def sign(installer, key_file):
    if installer.name != product.INSTALLER:
        raise ValueError("Unexpected installer filename.")
    key = load_pem_private_key(key_file.read_bytes(), password=None)
    if key.public_key().public_bytes_raw().hex() != product.UPDATE_PUBLIC_KEY:
        raise ValueError("The signing key does not match the public key in product.py.")
    with installer.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    manifest = {"version": product.VERSION, "file": installer.name, "size": installer.stat().st_size,
                "sha256": digest}
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = key.sign(payload)
    updates.verify_manifest(payload, signature, updates.TAG_PREFIX + product.VERSION)
    installer.with_name("release.json").write_bytes(payload)
    installer.with_name("release.sig").write_bytes(signature)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sign",))
    parser.add_argument("installer", type=Path)
    parser.add_argument("--key", type=Path, default=Path(os.environ["LOCALAPPDATA"]) /
                        "ShtefanovGate/release-ed25519.pem")
    args = parser.parse_args()
    try:
        sign(args.installer, args.key)
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from None


if __name__ == "__main__":
    main()
