"""Shared, side-effect-free capture identity for registration and proposals."""
from hashlib import sha256


def capture_digest(named_bytes):
    """Match PR1's digest contract (ordered PNG names and content digests)."""
    digest = sha256()
    for name, data in named_bytes:
        digest.update(name.encode() + b"\\0" + sha256(data).digest())
    return digest.hexdigest()
