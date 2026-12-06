"""Incrementally merge a patch JSON into analysis.json with atomic write and optional SHA-256 backfill."""
import argparse
import copy
import hashlib
from pathlib import Path

from analysis_io import atomic_write_json, load_analysis, source_path
from validate_analysis import COLLECTIONS, validate


def _backfill_source_hashes(sources, source_root):
    if not source_root:
        return
    for source in sources:
        if source.get("sha256") is None:
            resolved = source_path(source_root, source["path"])
            if not resolved.is_file():
                raise ValueError(f"Source is not a regular file: {source['path']}")
            source["sha256"] = hashlib.sha256(resolved.read_bytes()).hexdigest()


def merge_analysis(base, patch, source_root=None, update_existing=False):
    if not isinstance(base, dict) or not isinstance(patch, dict):
        raise ValueError("Both base analysis and patch must be JSON objects")
    merged = copy.deepcopy(base)
    if "schema_version" in patch and patch["schema_version"] != merged.get("schema_version"):
        raise ValueError(f"Incompatible schema_version: {patch['schema_version']}")

    if "project" in patch:
        if not isinstance(patch["project"], dict):
            raise ValueError("patch.project must be an object")
        project = merged["project"]
        for key, value in patch["project"].items():
            if key in ("commands", "environment", "extensions") and isinstance(value, dict):
                project.setdefault(key, {}).update(value)
            elif key == "correctness_criteria" and isinstance(value, list):
                existing = project.setdefault(key, [])
                for item in value:
                    if item not in existing:
                        existing.append(item)
            else:
                project[key] = value

    if "extensions" in patch:
        if not isinstance(patch["extensions"], dict):
            raise ValueError("patch.extensions must be an object")
        merged.setdefault("extensions", {}).update(patch["extensions"])

    global_ids = {merged["project"]["id"]}
    for key in COLLECTIONS:
        for item in merged[key]:
            global_ids.add(item["id"])

    for key in COLLECTIONS:
        incoming = patch.get(key, [])
        if not isinstance(incoming, list):
            raise ValueError(f"patch.{key} must be a list")
        existing_by_id = {item["id"]: idx for idx, item in enumerate(merged[key])}
        for item in incoming:
            if not isinstance(item, dict) or "id" not in item:
                raise ValueError(f"Each item in patch.{key} must be an object with 'id'")
            identity = item["id"]
            if identity in existing_by_id:
                idx = existing_by_id[identity]
                if merged[key][idx] == item:
                    continue
                if not update_existing:
                    raise ValueError(
                        f"Entity {identity} already exists in {key}; pass --update-existing to modify it"
                    )
                merged[key][idx] = copy.deepcopy(item)
            elif identity in global_ids:
                raise ValueError(f"Entity id {identity} already used in another collection")
            else:
                merged[key].append(copy.deepcopy(item))
                existing_by_id[identity] = len(merged[key]) - 1
                global_ids.add(identity)

    _backfill_source_hashes(merged["sources"], source_root)
    return merged


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", type=Path, help="Target analysis.json to update")
    parser.add_argument("--patch", type=Path, required=True, help="JSON file containing incremental additions")
    parser.add_argument("--source-root", type=Path, help="Optional source root to backfill null SHA-256 and validate")
    parser.add_argument("--update-existing", action="store_true", help="Allow replacing existing entities with the same ID")
    parser.add_argument("--skip-validate", action="store_true", help="Skip schema/reference validation before writing")
    args = parser.parse_args()
    try:
        base = load_analysis(args.analysis)
        patch = load_analysis(args.patch)
        merged = merge_analysis(base, patch, source_root=args.source_root, update_existing=args.update_existing)
        if not args.skip_validate:
            errors = validate(merged, args.source_root)
            if errors:
                parser.exit(1, "Merge aborted due to validation errors:\n" + "\n".join(errors) + "\n")
        atomic_write_json(args.analysis, merged)
        print(f"PASS: merged {args.patch} into {args.analysis.resolve()}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Merge failed: {exc}\n")


if __name__ == "__main__":
    main()
