"""Version and signed installer manifest validation."""
import json
import re

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import product

LIMIT = 150 * 1024 * 1024
TAG_PREFIX = "yaytsegate-v"


def version(value):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}", value):
        raise ValueError("Invalid release version.")
    return tuple(map(int, value.split(".")))


def verify_manifest(data, signature, tag):
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(product.UPDATE_PUBLIC_KEY))
    public.verify(signature, data)
    payload = json.loads(data)
    if (not tag.startswith(TAG_PREFIX) or payload["version"] != tag.removeprefix(TAG_PREFIX) or payload["file"] != product.INSTALLER or
            type(payload["size"]) is not int or not 0 < payload["size"] <= LIMIT or
            not re.fullmatch(r"[a-f0-9]{64}", payload["sha256"])):
        raise ValueError("Invalid update metadata.")
    return payload
