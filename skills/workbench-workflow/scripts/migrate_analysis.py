"""Migrate legacy v1.0 analysis.json to v2.0 without fabricating any missing facts or metrics."""
import argparse
import copy
from datetime import datetime, timezone
from pathlib import Path

from analysis_io import atomic_write_json, load_analysis
from validate_analysis import validate


def _derive_analysis_status(data, now_iso):
    has_bg = bool(data.get("background") and (
        data["background"].get("subject") or data["background"].get("real_world_context")
    ))
    has_phys_nodes = any(n.get("kind") == "physical" for n in data.get("nodes", []))
    has_algo_nodes = any(n.get("kind") == "algorithm" for n in data.get("nodes", []))
    has_code_sources = bool(data.get("sources"))
    has_data_objects = bool(data.get("data_objects"))
    has_observed_runs = any(r.get("status") == "observed" for r in data.get("runs", []))
    has_measured_metrics = any(
        m.get("quality") == "measured" and m.get("value") is not None
        for m in data.get("metrics", [])
    )
    has_completed_exp = any(
        e.get("outcome") in ("improved", "no_gain", "regressed", "inconclusive")
        for e in data.get("experiments", [])
    )

    return {
        "intake": {
            "status": "source_confirmed" if data["project"].get("source_root_hint") else "unverified",
            "summary": "由 v1.0 迁移：保留既有项目接入元数据。",
            "updated_at": now_iso,
        },
        "background": {
            "status": "source_confirmed" if has_bg else ("unverified" if has_phys_nodes else "not_probed"),
            "summary": "由 v1.0 迁移：未补造缺失的联网调研与背景配图。",
            "updated_at": now_iso,
        },
        "hardware_research": {
            "status": "unverified",
            "summary": "未查证硬件官方规格资料。",
            "updated_at": now_iso,
        },
        "hardware_probing": {
            "status": "not_probed",
            "summary": "未执行实际硬件算力与带宽探测。",
            "updated_at": now_iso,
        },
        "numerical_method": {
            "status": "source_confirmed" if has_algo_nodes else "not_probed",
            "summary": "由 v1.0 既有算法节点状态推导。",
            "updated_at": now_iso,
        },
        "code_map": {
            "status": "source_confirmed" if has_code_sources else "not_probed",
            "summary": "由 v1.0 既有源码映射状态推导。",
            "updated_at": now_iso,
        },
        "execution_trace": {
            "status": "probed" if has_observed_runs else "not_probed",
            "summary": "由 v1.0 既有实际运行记录推导。",
            "updated_at": now_iso,
        },
        "dataflow": {
            "status": "source_confirmed" if has_data_objects else "not_probed",
            "summary": "由 v1.0 既有数据对象推导。",
            "updated_at": now_iso,
        },
        "performance": {
            "status": "measured" if has_measured_metrics else "not_probed",
            "summary": "由 v1.0 既有实测性能指标推导。",
            "updated_at": now_iso,
        },
        "roofline": {
            "status": "insufficient_data",
            "summary": "缺少实测硬件峰值算力/带宽或程序浮点性能，不生成 Roofline 实测性能点。",
            "updated_at": now_iso,
        },
        "optimization": {
            "status": "measured" if has_completed_exp else "not_probed",
            "summary": "由 v1.0 既有优化实验记录推导。",
            "updated_at": now_iso,
        },
    }


def migrate_v1_to_v2(data):
    """Upgrade a v1.0 analysis dict to v2.0 in-memory without fabricating missing values."""
    if not isinstance(data, dict):
        raise ValueError("analysis data must be a JSON object")
    version = data.get("schema_version")
    if version == "2.0":
        return copy.deepcopy(data)
    if version != "1.0":
        raise ValueError(f"Unsupported schema_version for migration: {version!r}")

    migrated = copy.deepcopy(data)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    migrated["schema_version"] = "2.0"

    if "hardware" not in migrated:
        migrated["hardware"] = {
            "research": [],
            "probing": [],
            "roofline_status": "insufficient_data",
        }

    if "versions" not in migrated:
        versions = []
        native = migrated["project"].get("native_baseline")
        if isinstance(native, dict) and native.get("workspace_path"):
            versions.append({
                "id": "ver-native",
                "role": "native",
                "path": native["workspace_path"],
                "source_revision": native.get("source_revision"),
                "immutable": True,
                "parent_version_id": None,
                "description": "由 v1.0 native_baseline 迁移的原始不可变基线记录。",
                "created_at": now_iso,
                "evidence_ids": [],
            })
        migrated["versions"] = versions

    if "optimization_ideas" not in migrated:
        migrated["optimization_ideas"] = []

    if "background" not in migrated:
        migrated["background"] = {
            "figures": [],
            "references": [],
            "online_research_status": "not_probed",
        }

    if "analysis_status" not in migrated:
        migrated["analysis_status"] = _derive_analysis_status(migrated, now_iso)

    return migrated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Path to existing v1.0 analysis.json")
    parser.add_argument("--output", type=Path, help="Output path (defaults to in-place atomic update)")
    parser.add_argument("--source-root", type=Path, help="Optional source root to validate hashes after migration")
    args = parser.parse_args()
    try:
        original = load_analysis(args.input)
        migrated = migrate_v1_to_v2(original)
        errors = validate(migrated, args.source_root)
        if errors:
            parser.exit(1, "Migration produced invalid v2.0 data:\n" + "\n".join(errors) + "\n")
        target = args.output or args.input
        atomic_write_json(target, migrated)
        print(f"PASS: migrated {args.input} -> {target.resolve()} (schema_version=2.0)")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Migration failed: {exc}\n")


if __name__ == "__main__":
    main()
