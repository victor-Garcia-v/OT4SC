"""Install the toolkit skills without silently replacing different existing content."""
import argparse
import os
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def file_map(directory):
    files = {}
    for entry in directory.rglob("*"):
        if entry.is_symlink():
            raise ValueError(f"Symlink not supported in skill: {entry}")
        if entry.is_file() and "__pycache__" not in entry.parts and entry.suffix != ".pyc":
            files[entry.relative_to(directory).as_posix()] = entry.read_bytes()
    return files


def install(destination, force=False):
    skills = sorted(path for path in (ROOT / "skills").iterdir() if path.is_dir())
    plans = []
    for source in skills:
        target = destination / source.name
        if target.is_symlink():
            raise ValueError(f"Refusing symlink target: {target}")
        if target.exists():
            if not target.is_dir():
                raise FileExistsError(f"Non-directory target exists, not overwritten: {target}")
            if file_map(source) == file_map(target):
                plans.append((source, target, "unchanged"))
            elif force:
                plans.append((source, target, "upgrade"))
            else:
                raise FileExistsError(f"Different existing skill, not overwritten (use --force to upgrade): {target}")
        else:
            plans.append((source, target, "install"))
    destination.mkdir(parents=True, exist_ok=True)
    # Preflight all collisions before any skill is installed or upgraded.
    for source, target, action in plans:
        if action in ("install", "upgrade"):
            with tempfile.TemporaryDirectory(prefix=".sci-install-", dir=destination) as staging:
                staged_skill = Path(staging) / source.name
                shutil.copytree(source, staged_skill, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                if action == "upgrade":
                    backup = Path(staging) / f"{source.name}.backup"
                    target.rename(backup)
                    try:
                        staged_skill.rename(target)
                    except Exception:
                        backup.rename(target)
                        raise
                else:
                    staged_skill.rename(target)
        print(f"{action}: {target}")
    return len(plans)


def main():
    default_root = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else Path.home() / ".codex"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=default_root / "skills")
    parser.add_argument("--force", action="store_true", help="Upgrade existing skills whose contents differ")
    args = parser.parse_args()
    try:
        print(f"PASS: {install(args.destination.resolve(), force=args.force)} skills available")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Install failed: {exc}\n")


if __name__ == "__main__":
    main()
