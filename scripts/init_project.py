"""Create a fresh, honest v2.0 analysis workspace with unified project.config.json, immutable native baseline, and problem rules doc."""
import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re

from analysis_io import atomic_write_json
from project_config import (
    ANALYSIS_SUBDIRS,
    CONFIG_FILENAME,
    VERSION_SUBDIRS,
    build_project_config,
    ensure_workspace_directories,
    save_project_config,
)


def _make_project_id(name):
    ascii_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", name.strip()).strip("-.")
    if ascii_slug and ascii_slug[0].isalpha():
        return f"project-{ascii_slug[:40]}"
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
    return f"project-{digest}"


RULES_TEMPLATE = """# 赛题规则文档（待生成）

> 状态：尚未提供赛题原文。提供赛题文本或附件后，请运行 `python scripts/generate_problem_rules.py --workspace <工作区> --input <赛题文件>`（或由 `sci-project-intake` 自动生成并更新本文档）。

## 1. 赛题基本信息
- 赛题名称：{name}
- 来源与版本：待补充
- 原文 SHA-256：待补充

## 2. 允许与禁止修改范围
- 允许修改：待补充
- 禁止修改：待补充（`versions/native/` 原始基线永久只读保留）

## 3. 构建、运行与硬件环境约束
- 目标硬件 / 编译器 / 依赖：待补充
- 输入算例与固定参数：待补充

## 4. 数值正确性与评分标准
- 正确性判据（残差 / 误差 / 守恒 / 校验和）：待补充
- 性能评估指标与计时口径：待补充

## 5. 提交与归档要求
- 交付物清单：待补充
"""


def _initial_analysis_status(now_iso):
    return {
        "intake": {"status": "unverified", "summary": "工作区已初始化，待核对源码版本、构建命令与赛题规则。", "updated_at": now_iso},
        "background": {"status": "not_probed", "summary": "尚未开展科学背景联网资料研究与图文梳理。", "updated_at": now_iso},
        "hardware_research": {"status": "unverified", "summary": "未查证目标硬件官方规格与理论峰值。", "updated_at": now_iso},
        "hardware_probing": {"status": "not_probed", "summary": "未执行实际硬件算力与带宽探测。", "updated_at": now_iso},
        "numerical_method": {"status": "not_probed", "summary": "尚未分析控制方程与数值迭代过程。", "updated_at": now_iso},
        "code_map": {"status": "not_probed", "summary": "尚未建立算法与源码位置映射。", "updated_at": now_iso},
        "execution_trace": {"status": "not_probed", "summary": "尚未执行程序运行与阶段计时。", "updated_at": now_iso},
        "dataflow": {"status": "not_probed", "summary": "尚未梳理关键场变量数据流。", "updated_at": now_iso},
        "performance": {"status": "not_probed", "summary": "尚未采集性能剖析数据。", "updated_at": now_iso},
        "roofline": {"status": "insufficient_data", "summary": "缺少硬件实测上界与程序浮点/带宽实测数据，不生成 Roofline 实测性能点。", "updated_at": now_iso},
        "optimization": {"status": "not_probed", "summary": "尚未开展受控优化实验。", "updated_at": now_iso},
    }


def initialize(
    output,
    name,
    source_root=None,
    source_revision=None,
    project_id=None,
    project_root=None,
    versions_root=None,
    optimization_root=None,
    performance_root=None,
    build_root=None,
    references_root=None,
    exist_ok=False,
):
    output = Path(output).resolve()
    if exist_ok:
        if (output / "analysis.json").exists():
            raise FileExistsError(f"analysis.json already exists in workspace: {output}")
        output.mkdir(parents=True, exist_ok=True)
    else:
        output.mkdir(parents=True, exist_ok=False)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if project_root is not None:
        proj_root = Path(project_root).resolve()
        effective_source = Path(source_root).resolve() if source_root else (
            (proj_root / "src").resolve() if (proj_root / "src").is_dir() else proj_root
        )
        cfg = build_project_config(
            proj_root,
            project_name=name,
            source_root=effective_source,
            analysis_root=output,
            versions_root=versions_root,
            optimization_root=optimization_root,
            performance_root=performance_root,
            build_root=build_root,
            references_root=references_root,
        )
        config_path = save_project_config(cfg, proj_root / CONFIG_FILENAME)
        ensure_workspace_directories(cfg)
        native_dir = Path(cfg["paths"]["version_dirs"]["native"])
        native_rel = "versions/native"
        manifest_rel = "versions/native/MANIFEST.json"
        source_root_hint = cfg["paths"]["source_root"]
        config_path_str = str(config_path)
    else:
        # Standalone workspace mode (backward-compatible with legacy tests/callers)
        for directory in ANALYSIS_SUBDIRS:
            (output / directory).mkdir(parents=True, exist_ok=True)
        for role in VERSION_SUBDIRS:
            (output / "versions" / role).mkdir(parents=True, exist_ok=True)
        (output / "versions" / "opt").mkdir(parents=True, exist_ok=True)
        (output / "perf").mkdir(parents=True, exist_ok=True)
        native_dir = output / "versions" / "native"
        native_rel = "versions/native"
        manifest_rel = "versions/native/MANIFEST.json"
        source_root_hint = str(Path(source_root).resolve()) if source_root else None
        config_path_str = None
        if versions_root or optimization_root or performance_root or build_root:
            cfg = build_project_config(
                output,
                project_name=name,
                source_root=source_root or (output / "src"),
                analysis_root=output,
                versions_root=versions_root or (output / "versions"),
                optimization_root=optimization_root or (output / "versions" / "optimized"),
                performance_root=performance_root or (output / "perf"),
                build_root=build_root or (output / "build"),
                references_root=references_root or (output / "references"),
            )
            config_path_str = str(save_project_config(cfg, output / CONFIG_FILENAME))
            ensure_workspace_directories(cfg)
            native_dir = Path(cfg["paths"]["version_dirs"]["native"])

    native_manifest = {
        "version_role": "native",
        "immutable": True,
        "source_revision": source_revision,
        "source_root_hint": source_root_hint,
        "created_at": now_iso,
        "notes": "原始未修改基线目录。禁止在此目录内直接修改源码或覆盖基线结果；所有优化请在受控优化根目录中进行。",
    }
    atomic_write_json(native_dir / "MANIFEST.json", native_manifest)
    (output / "PROBLEM_RULES.md").write_text(
        RULES_TEMPLATE.format(name=name), encoding="utf-8", newline="\n"
    )

    analysis = {
        "schema_version": "2.0",
        "project": {
            "id": project_id or _make_project_id(name),
            "name": name,
            "source_revision": source_revision,
            "source_root_hint": source_root_hint,
            "config_path": config_path_str,
            "commands": {},
            "environment": {},
            "correctness_criteria": [],
            "problem_rules_doc": "PROBLEM_RULES.md",
            "native_baseline": {
                "source_revision": source_revision,
                "workspace_path": native_rel,
                "immutable": True,
                "manifest_path": manifest_rel,
            },
        },
        **{key: [] for key in (
            "evidence", "sources", "nodes", "edges", "data_objects", "claims",
            "runs", "metrics", "experiments",
        )},
        "hardware": {
            "research": [],
            "probing": [],
            "roofline_status": "insufficient_data",
        },
        "versions": [
            {
                "id": "ver-native",
                "role": "native",
                "path": native_rel,
                "source_revision": source_revision,
                "immutable": True,
                "parent_version_id": None,
                "description": "原始未修改科学计算程序基线（只读保护）。",
                "created_at": now_iso,
                "evidence_ids": [],
            }
        ],
        "optimization_ideas": [],
        "analysis_status": _initial_analysis_status(now_iso),
        "background": {
            "figures": [],
            "references": [],
            "online_research_status": "not_probed",
        },
        "gaps": [
            {
                "id": "gap-intake",
                "stage": "intake",
                "probe_status": "unverified",
                "description": "尚未核对源码版本、构建运行条件和数值正确性标准。",
                "impact": "当前仅完成工作区初始化，未发生程序运行或性能测量。",
                "next_action": "使用 sci-project-intake 接入具体项目，并在 versions/native/ 固定原始基线信息。",
            },
            {
                "id": "gap-problem-rules",
                "stage": "intake",
                "probe_status": "unverified",
                "description": "尚未提供赛题原文，PROBLEM_RULES.md 仍为初始占位模板。",
                "impact": "无法自动约束允许修改范围、正确性红线与评分口径。",
                "next_action": "提供赛题后运行 generate_problem_rules.py 自动生成 PROBLEM_RULES.md 并回写证据。",
            },
        ],
    }
    return atomic_write_json(output / "analysis.json", analysis)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, help="Single-problem project root for embedded deployment (writes project.config.json and defaults --output to <project-root>/analysis)")
    parser.add_argument("--output", type=Path, help="Analysis workspace directory (optional when --project-root is set)")
    parser.add_argument("--name", help="Project name (defaults to --project-root folder name when provided)")
    parser.add_argument("--source-root", type=Path, help="Original source directory (defaults to <project-root>/src if present, else --project-root)")
    parser.add_argument("--versions-root", type=Path, help="Optional custom version management root directory")
    parser.add_argument("--optimization-root", type=Path, help="Optional custom optimization files root directory")
    parser.add_argument("--performance-root", type=Path, help="Optional custom performance artifacts root directory")
    parser.add_argument("--build-root", type=Path, help="Optional custom build directory")
    parser.add_argument("--references-root", type=Path, help="Optional custom references directory")
    parser.add_argument("--source-revision", help="Optional initial source revision (e.g. git commit) for native baseline")
    parser.add_argument("--project-id", help="Optional explicit project ID (defaults to a slug derived from --name)")
    args = parser.parse_args()
    if args.project_root and not args.project_root.is_dir():
        parser.error("project-root must be an existing directory")
    output = args.output or (args.project_root / "analysis" if args.project_root else None)
    if not output:
        parser.error("either --project-root or --output must be provided")
    name = args.name or (args.project_root.resolve().name if args.project_root else "")
    if not name.strip():
        parser.error("name must not be blank")
    if args.source_root and not args.source_root.is_dir():
        parser.error("source-root must be an existing directory")
    try:
        print(initialize(
            output,
            name,
            source_root=args.source_root,
            source_revision=args.source_revision,
            project_id=args.project_id,
            project_root=args.project_root,
            versions_root=args.versions_root,
            optimization_root=args.optimization_root,
            performance_root=args.performance_root,
            build_root=args.build_root,
            references_root=args.references_root,
        ))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Initialization failed: {exc}\n")


if __name__ == "__main__":
    main()
