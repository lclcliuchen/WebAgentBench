"""Write and verify bounded canonical JSON Lines tables atomically."""

from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .model import json_text


def _emit_jsonl(rows, write, max_bytes, label):
    digest = sha256()
    count = size = 0
    for row in rows:
        line = json_text(row).encode("ascii") + b"\n"
        size += len(line)
        if size > max_bytes:
            raise ValueError(f"{label} exceeds its byte budget")
        write(line)
        digest.update(line)
        count += 1
    return {"rows": count, "sha256": digest.hexdigest()}


def _write_jsonl(path, prefix, emit):
    path = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, prefix=prefix, delete=False) as stream:
            temporary = Path(stream.name)
            receipt = emit(stream.write)
        temporary.replace(path)
        return receipt
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _verify_jsonl(path, label, emit):
    with Path(path).open("rb") as stream:

        def match(expected):
            if stream.read(len(expected)) != expected:
                raise ValueError(f"{label} differs from recomputed evidence")

        receipt = emit(match)
        if stream.read(1):
            raise ValueError(f"{label} has unexpected trailing data")
    return receipt
