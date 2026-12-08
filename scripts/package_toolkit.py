"""Create a clean, reproducible release ZIP of scientific-computing-toolkit without cache files."""
import argparse
from pathlib import Path
import zipfile

from sync_resources import ROOT, resource_pairs

EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".git", ".venv", "venv", "work", "dist"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".tmp"}
EXCLUDED_FILES = {".DS_Store", "Thumbs.db"}


def iter_release_files(root=ROOT):
    for entry in sorted(root.rglob("*")):
        if not entry.is_file() or entry.is_symlink():
            continue
        rel = entry.relative_to(root)
        if any(part in EXCLUDED_DIRS for part in rel.parts):
            continue
        if entry.suffix in EXCLUDED_SUFFIXES or entry.name in EXCLUDED_FILES:
            continue
        yield entry, Path(root.name) / rel


def build_zip(output_path):
    stale = [str(target.relative_to(ROOT)) for source, target in resource_pairs()
             if not target.is_file() or source.read_bytes() != target.read_bytes()]
    if stale:
        raise RuntimeError("Run sync_resources.py before packaging. Out-of-sync:\n" + "\n".join(stale))
    output_path = Path(output_path).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file_path, arcname in iter_release_files(ROOT):
            archive.write(file_path, arcname.as_posix())
            count += 1
    return output_path, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "OT4SC-scientific-computing-toolkit-v1.0.zip")
    args = parser.parse_args()
    try:
        zip_path, count = build_zip(args.output)
        print(f"PASS: packaged {count} files -> {zip_path}")
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"Package failed: {exc}\n")


if __name__ == "__main__":
    main()
