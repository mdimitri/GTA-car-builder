"""Immutable files named by their SHA-256."""
import hashlib
import os
import re
import uuid
from pathlib import Path


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, sha, ext):
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or not re.fullmatch(r"[a-z0-9]{1,5}", ext):
            raise ValueError("bad store key")
        return self.root / sha[:2] / f"{sha}.{ext}"

    def put_bytes(self, data, ext):
        sha = sha256_bytes(data)
        target = self.path(sha, ext)
        if not target.exists() or target.stat().st_size != len(data):
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(uuid.uuid4().hex + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        return sha

    def put_file(self, source, ext):
        return self.put_bytes(Path(source).read_bytes(), ext)
