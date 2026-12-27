"""Immutable row files. Incomplete writes never become addressable artifacts."""

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from .db import encode


class CorruptArtifact(RuntimeError):
    pass


class Objects:
    def __init__(self, root: Path):
        self.path = Path(root) / "objects"
        self.path.mkdir(exist_ok=True, parents=True, mode=0o700)

    def file(self, ref):
        return self.path / (ref["digest"] + "." + ref["format"])

    def install(self, file: Path, digest: str, count: int, fmt: str):
        ref = {"digest": digest, "count": count, "format": fmt, "bytes": file.stat().st_size}
        final = self.file(ref)
        if final.exists():
            self.verify(ref)
        else:
            os.replace(file, final)
            directory = os.open(self.path, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return ref

    def put(self, rows: Iterable[dict]):
        digest = hashlib.sha256()
        count = 0
        with tempfile.NamedTemporaryFile(dir=self.path, delete=False, suffix=".partial") as f:
            path = Path(f.name)
            try:
                for row in rows:
                    data = (encode(row) + "\n").encode()
                    f.write(data)
                    digest.update(data)
                    count += 1
                f.flush()
                os.fsync(f.fileno())
                return self.install(path, digest.hexdigest(), count, "jsonl")
            finally:
                path.unlink(missing_ok=True)

    def verify(self, ref):
        with self.file(ref).open("rb") as f:
            digest = hashlib.file_digest(f, "sha256")
            if digest.hexdigest() != ref["digest"] or os.fstat(f.fileno()).st_size != ref["bytes"]:
                raise CorruptArtifact("artifact checksum mismatch")

    def rows(self, ref):
        count = 0
        digest = hashlib.sha256()
        with self.file(ref).open("rb") as f:
            for line in f:
                digest.update(line)
                count += 1
                yield json.loads(line)
        if count != ref["count"] or digest.hexdigest() != ref["digest"]:
            raise CorruptArtifact("row artifact mismatch")
