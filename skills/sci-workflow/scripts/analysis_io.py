"""Shared JSON and source-snapshot handling (standard library only)."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile

FALLBACK_ENCODINGS = ("utf-8-sig", "gb18030", "latin-1")


def load_analysis(path):
    def reject_constant(value):
        raise ValueError(f"Non-finite JSON number: {value}")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON property: {key}")
            result[key] = value
        return result

    return json.loads(
        Path(path).read_text(encoding="utf-8-sig"),
        parse_constant=reject_constant, object_pairs_hook=unique_object,
    )


def atomic_write_json(path, data):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".analysis-", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def validate_relative_source_path(relative):
    path = PurePosixPath(relative)
    if (not relative or "\x00" in relative or "\\" in relative or ":" in relative
            or path.is_absolute() or ".." in path.parts or relative == "."
            or path.as_posix() != relative):
        raise ValueError(f"Source path must be normalized and relative: {relative}")
    return path


def source_path(root, relative):
    validate_relative_source_path(relative)
    root = Path(root).resolve()
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError(f"Source path escapes root: {relative}")
    return resolved


def decode_source_bytes(raw):
    for encoding in FALLBACK_ENCODINGS:
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise UnicodeError("Unable to decode source file with supported encodings")


def inspect_source(root, source, max_bytes=2_000_000):
    path = source_path(root, source["path"])
    if not path.is_file():
        raise ValueError(f"Source is not a regular file: {source['path']}")
    if path.stat().st_size > max_bytes:
        raise ValueError(f"Source exceeds {max_bytes} bytes: {source['path']}")
    raw = path.read_bytes()
    actual_hash = hashlib.sha256(raw).hexdigest()
    normalized_hash = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
    text, encoding = decode_source_bytes(raw)
    lines = text.splitlines()
    start, end = source["start_line"], source["end_line"]
    if start < 1 or end < start or end > len(lines):
        raise ValueError(f"Invalid source line range: {source['id']}")
    expected = source.get("sha256")
    line_ending_only = bool(expected and expected != actual_hash and expected == normalized_hash)
    state = "verified" if expected == actual_hash else "stale" if expected else "unverified"
    return {
        "text": text,
        "lines": lines,
        "encoding": encoding,
        "state": state,
        "actual_sha256": actual_hash,
        "line_ending_mismatch": line_ending_only,
    }
