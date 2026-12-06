"""Create a fresh, honest analysis workspace preserving an immutable native baseline and problem rules doc."""
import argparse
import hashlib
from pathlib import Path
import re

from analysis_io import atomic_write_json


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


def initialize(output, name, source_root=None, source_revision=None, project_id=None):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    for directory in ("versions/native", "versions/opt", "perf", "runs", "experiments", "reports"):
        (output / directory).mkdir(parents=True)

    native_manifest = {
        "version_role": "native",
        "immutable": True,
        "source_revision": source_revision,
        "source_root_hint": str(Path(source_root).resolve()) if source_root else None,
        "notes": "原始未修改基线目录。禁止在此目录内直接修改源码或覆盖基线结果；所有优化请在 versions/opt/<exp-id>/ 中进行。",
    }
    atomic_write_json(output / "versions/native/MANIFEST.json", native_manifest)
    (output / "PROBLEM_RULES.md").write_text(
        RULES_TEMPLATE.format(name=name), encoding="utf-8", newline="\n"
    )

    analysis = {
        "schema_version": "1.0",
        "project": {
            "id": project_id or _make_project_id(name), "name": name,
            "source_revision": source_revision,
            "source_root_hint": str(Path(source_root).resolve()) if source_root else None,
            "commands": {}, "environment": {}, "correctness_criteria": [],
            "problem_rules_doc": "PROBLEM_RULES.md",
            "native_baseline": {
                "source_revision": source_revision,
                "workspace_path": "versions/native",
                "immutable": True,
                "manifest_path": "versions/native/MANIFEST.json",
            },
        },
        **{key: [] for key in (
            "evidence", "sources", "nodes", "edges", "data_objects", "claims",
            "runs", "metrics", "experiments",
        )},
        "gaps": [
            {
                "id": "gap-intake", "stage": "intake",
                "description": "尚未核对源码版本、构建运行条件和数值正确性标准。",
                "impact": "当前仅完成工作区初始化，未发生程序运行或性能测量。",
                "next_action": "使用 sci-project-intake 接入具体项目，并在 versions/native/ 固定原始基线信息。",
            },
            {
                "id": "gap-problem-rules", "stage": "intake",
                "description": "尚未提供赛题原文，PROBLEM_RULES.md 仍为初始占位模板。",
                "impact": "无法自动约束允许修改范围、正确性红线与评分口径。",
                "next_action": "提供赛题后运行 generate_problem_rules.py 自动生成 PROBLEM_RULES.md 并回写证据。",
            },
        ],
    }
    return atomic_write_json(output / "analysis.json", analysis)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, help="Single-problem project root for embedded deployment (defaults --output to <project-root>/analysis)")
    parser.add_argument("--output", type=Path, help="Analysis workspace directory (optional when --project-root is set)")
    parser.add_argument("--name", help="Project name (defaults to --project-root folder name when provided)")
    parser.add_argument("--source-root", type=Path, help="Optional source root (defaults to --project-root when provided)")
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
    source_root = args.source_root or args.project_root
    if source_root and not source_root.is_dir():
        parser.error("source-root must be an existing directory")
    try:
        print(initialize(output, name, source_root, args.source_revision, args.project_id))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Initialization failed: {exc}\n")


if __name__ == "__main__":
    main()
