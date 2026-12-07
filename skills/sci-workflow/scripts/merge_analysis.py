"""Incrementally merge a patch JSON into analysis.json (v1.0 & v2.0) with atomic write and SHA-256 backfill."""
import argparse
import copy
import hashlib
from pathlib import Path

from analysis_io import atomic_write_json, load_analysis, source_path
from validate_analysis import COLLECTIONS, V2_ID_COLLECTIONS, validate


def _backfill_source_hashes(sources, source_root):
    if not source_root:
        return
    for source in sources:
        if source.get("sha256") is None:
            resolved = source_path(source_root, source["path"])
            if not resolved.is_file():
                raise ValueError(f"Source is not a regular file: {source['path']}")
            source["sha256"] = hashlib.sha256(resolved.read_bytes()).hexdigest()


def _merge_id_list(target_list, incoming, collection_label, global_ids, update_existing):
    if not isinstance(incoming, list):
        raise ValueError(f"patch.{collection_label} must be a list")
    existing_by_id = {item["id"]: idx for idx, item in enumerate(target_list)}
    for item in incoming:
        if not isinstance(item, dict) or "id" not in item:
            raise ValueError(f"Each item in patch.{collection_label} must be an object with 'id'")
        identity = item["id"]
        if identity in existing_by_id:
            idx = existing_by_id[identity]
            if target_list[idx] == item:
                continue
            if not update_existing:
                raise ValueError(
                    f"Entity {identity} already exists in {collection_label}; pass --update-existing to modify it"
                )
            target_list[idx] = copy.deepcopy(item)
        elif identity in global_ids:
            raise ValueError(f"Entity id {identity} already used in another collection")
        else:
            target_list.append(copy.deepcopy(item))
            existing_by_id[identity] = len(target_list) - 1
            global_ids.add(identity)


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
            if key in ("commands", "environment", "extensions", "competition_profile") and isinstance(value, dict):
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

    if "visual_canvas" in patch:
        merged["visual_canvas"] = copy.deepcopy(patch["visual_canvas"])

    if "analysis_status" in patch:
        if not isinstance(patch["analysis_status"], dict):
            raise ValueError("patch.analysis_status must be an object")
        merged.setdefault("analysis_status", {}).update(copy.deepcopy(patch["analysis_status"]))

    global_ids = {merged["project"]["id"]}
    for key in COLLECTIONS + V2_ID_COLLECTIONS:
        for item in merged.get(key, []):
            global_ids.add(item["id"])
    for hw_bucket in ("research", "probing"):
        for item in (merged.get("hardware") or {}).get(hw_bucket, []):
            global_ids.add(item["id"])
    for bg_bucket in ("figures", "references"):
        for item in (merged.get("background") or {}).get(bg_bucket, []):
            global_ids.add(item["id"])

    for key in COLLECTIONS:
        if key in patch:
            _merge_id_list(merged[key], patch[key], key, global_ids, update_existing)

    for key in V2_ID_COLLECTIONS:
        if key in patch:
            target = merged.setdefault(key, [])
            _merge_id_list(target, patch[key], key, global_ids, update_existing)

    if "hardware" in patch:
        if not isinstance(patch["hardware"], dict):
            raise ValueError("patch.hardware must be an object")
        hw = merged.setdefault("hardware", {"research": [], "probing": [], "roofline_status": "insufficient_data"})
        for hw_bucket in ("research", "probing"):
            if hw_bucket in patch["hardware"]:
                _merge_id_list(hw.setdefault(hw_bucket, []), patch["hardware"][hw_bucket], f"hardware.{hw_bucket}", global_ids, update_existing)
        for hw_key in ("target_platform", "environment_identity", "architecture_diagram", "roofline", "roofline_status"):
            if hw_key in patch["hardware"]:
                hw[hw_key] = copy.deepcopy(patch["hardware"][hw_key])
        if "extensions" in patch["hardware"] and isinstance(patch["hardware"]["extensions"], dict):
            hw.setdefault("extensions", {}).update(patch["hardware"]["extensions"])

    if "numerical_model" in patch:
        if not isinstance(patch["numerical_model"], dict):
            raise ValueError("patch.numerical_model must be an object")
        merged["numerical_model"] = copy.deepcopy(patch["numerical_model"])

    if "execution_trace" in patch:
        if not isinstance(patch["execution_trace"], dict):
            raise ValueError("patch.execution_trace must be an object")
        merged["execution_trace"] = copy.deepcopy(patch["execution_trace"])

    if "background" in patch:
        if not isinstance(patch["background"], dict):
            raise ValueError("patch.background must be an object")
        bg = merged.setdefault("background", {})
        for sec_key in ("subject", "real_world_context", "physical_model", "mathematical_model"):
            if sec_key in patch["background"]:
                bg[sec_key] = copy.deepcopy(patch["background"][sec_key])
        for bg_bucket in ("figures", "references"):
            if bg_bucket in patch["background"]:
                _merge_id_list(bg.setdefault(bg_bucket, []), patch["background"][bg_bucket], f"background.{bg_bucket}", global_ids, update_existing)
        if "search_channels" in patch["background"]:
            bg["search_channels"] = copy.deepcopy(patch["background"]["search_channels"])
        if "online_research_status" in patch["background"]:
            bg["online_research_status"] = patch["background"]["online_research_status"]
        if "extensions" in patch["background"] and isinstance(patch["background"]["extensions"], dict):
            bg.setdefault("extensions", {}).update(patch["background"]["extensions"])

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
