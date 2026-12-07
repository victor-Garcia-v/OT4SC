"""Generate PROBLEM_RULES.md automatically from a supplied problem statement and register it in analysis.json."""
import argparse
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import tempfile

from analysis_io import atomic_write_json, decode_source_bytes, load_analysis
from merge_analysis import merge_analysis
from validate_analysis import validate

SECTION_PATTERNS = {
    "modifications": re.compile(r"(允许修改|禁止修改|修改范围|不可修改|规则限制|constraints?|allowed|forbidden)", re.I),
    "environment": re.compile(r"(编译|环境|硬件|节点|核心|编译器|依赖|输入|算例|MPI|OpenMP|GPU|CUDA|ROCm|dataset|build|environment)", re.I),
    "correctness": re.compile(r"(正确性|精度|误差|残差|守恒|校验|验证|混合精度|FP64|FP32|BF16|FP16|accuracy|correctness|tolerance|residual|mixed.?precision)", re.I),
    "scoring": re.compile(r"(评分|指标|性能|计时|加速比|得分|HPL|HPCG|LINPACK|MLPerf|score|scoring|metric|benchmark|wall.?time)", re.I),
    "special_mode": re.compile(r"(神秘应用|Mystery|复现|Reproducibility|论文|Artifact|No-Help)", re.I),
    "submission": re.compile(r"(提交|交付|产物|报告|归档|submission|deliverable)", re.I),
}


def _extract_clauses(text):
    extracted = {key: [] for key in SECTION_PATTERNS}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        for key, pattern in SECTION_PATTERNS.items():
            if pattern.search(line) and line not in extracted[key]:
                extracted[key].append(line)
    return extracted


def _format_bullets(items, fallback):
    if not items:
        return f"- {fallback}"
    return "\n".join(f"- {item.lstrip('-*• ').strip()}" for item in items)


def _atomic_write_text(path, content):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".rules-", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def generate_problem_rules(
    workspace,
    input_file,
    title=None,
    version=None,
    series=None,
    task_type=None,
    power_limit_watts=None,
    allow_source_modification=None,
    allow_mixed_precision=None,
    allowed_optimization_scope=None,
    runtime_limits=None,
):
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    input_path = Path(input_file).resolve()
    if not input_path.is_file():
        raise FileNotFoundError(f"Problem statement file not found: {input_path}")

    raw = input_path.read_bytes()
    problem_sha256 = hashlib.sha256(raw).hexdigest()
    text, encoding = decode_source_bytes(raw)
    clauses = _extract_clauses(text)

    data = load_analysis(analysis_path)
    doc_title = title or data["project"].get("name") or input_path.stem
    doc_version = version or f"sha256:{problem_sha256[:12]}"
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    max_ticks = max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=2)
    fence = "`" * max(3, max_ticks + 1)

    comp_summary = []
    if series:
        comp_summary.append(f"竞赛体系：`{series}`")
    if task_type:
        comp_summary.append(f"赛题类型：`{task_type}`")
    if power_limit_watts is not None:
        comp_summary.append(f"可选功耗上限：`{power_limit_watts} W`")
    comp_banner = (" · ".join(comp_summary)) if comp_summary else "通用科学计算赛题"

    markdown = f"""# 赛题规则文档：{doc_title}

> 自动生成时间：{generated_at}
> 赛题类型：{comp_banner}
> 赛题源文件：`{input_path.name}`（编码：`{encoding}`，SHA-256：`{problem_sha256}`）
> 版本标识：`{doc_version}`

## 1. 版本管理与基线红线
- 原始未修改基线永久只读保留于 `versions/native/`（详见 `versions/native/MANIFEST.json`），禁止原地覆盖或直接修改。
- 所有优化尝试必须归档在 `versions/opt/<exp-id>/`，并与 `perf/<run-id>/` 性能剖析产物建立显式关联。

## 2. 允许与禁止修改范围（自动提取，需人工复核）
{_format_bullets(clauses["modifications"], "原文未匹配到显式修改范围条款，请结合原始赛题核对并补充。")}

## 3. 构建、并行与运行环境约束（自动提取）
{_format_bullets(clauses["environment"], "原文未匹配到显式环境/算例条款，请结合原始赛题核对并补充。")}

## 4. 数值正确性与精度红线（自动提取）
{_format_bullets(clauses["correctness"], "原文未匹配到显式正确性/精度条款；未明确前不得擅自降精度或把退出码 0 视为正确。")}

## 5. 性能评估与评分口径（自动提取）
{_format_bullets(clauses["scoring"], "原文未匹配到显式评分/性能口径条款，请补充确认。")}

## 6. 特殊赛制要求（神秘应用 / 论文复现）
{_format_bullets(clauses["special_mode"], "原文未匹配到神秘应用或论文复现专项要求。")}

## 7. 提交与交付要求（自动提取）
{_format_bullets(clauses["submission"], "原文未匹配到显式提交要求，请补充确认。")}

## 8. 原始赛题存档摘录
{fence}text
{text.rstrip()}
{fence}
"""
    rules_path = _atomic_write_text(workspace / "PROBLEM_RULES.md", markdown)

    project_patch = {"problem_rules_doc": "PROBLEM_RULES.md"}
    comp_profile = dict(data["project"].get("competition_profile") or {})
    if series:
        comp_profile["series"] = series
    if task_type:
        comp_profile["task_type"] = task_type
    if power_limit_watts is not None:
        comp_profile["power_limit_watts"] = power_limit_watts
    if allow_source_modification is not None:
        comp_profile["allow_source_modification"] = allow_source_modification
    if allow_mixed_precision is not None:
        comp_profile["allow_mixed_precision"] = allow_mixed_precision
    if allowed_optimization_scope:
        comp_profile["allowed_optimization_scope"] = list(allowed_optimization_scope)
    if runtime_limits:
        comp_profile["runtime_limits"] = dict(runtime_limits)
    if comp_profile:
        project_patch["competition_profile"] = comp_profile

    patch = {
        "project": project_patch,
        "evidence": [{
            "id": "ev-problem-rules",
            "kind": "document",
            "source_origin": "official_doc",
            "locator": "PROBLEM_RULES.md",
            "scope": f"由赛题文件 {input_path.name} 自动生成的赛题规则、精度红线与修改约束",
            "version": doc_version,
        }],
    }
    merged = merge_analysis(data, patch, update_existing=True)
    merged["gaps"] = [gap for gap in merged["gaps"] if gap.get("id") != "gap-problem-rules"]
    errors = validate(merged)
    if errors:
        raise ValueError("Updated analysis.json failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return rules_path, problem_sha256


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Analysis workspace containing analysis.json")
    parser.add_argument("--input", type=Path, required=True, help="Raw problem statement file (.md or .txt)")
    parser.add_argument("--title", help="Optional override title for the problem rules document")
    parser.add_argument("--version", help="Optional version label for the problem statement")
    parser.add_argument("--series", choices=("ASC", "SCC", "ISC", "custom"), help="Competition series")
    parser.add_argument("--task-type", choices=("scientific_app", "benchmark", "mystery_app", "reproducibility"))
    parser.add_argument("--power-limit", type=float, help="Optional power cap in watts (disabled by default)")
    parser.add_argument("--allow-source-mod", choices=("true", "false"), help="Whether source code modification is allowed")
    parser.add_argument("--allow-mixed-precision", choices=("true", "false"), help="Whether mixed precision is allowed")
    parser.add_argument("--allowed-opt-scope", action="append", default=[], help="Allowed optimization scope item (repeatable)")
    parser.add_argument("--max-runtime-s", type=float, help="Optional maximum allowed runtime limit in seconds")
    args = parser.parse_args()
    allow_src = None if args.allow_source_mod is None else (args.allow_source_mod == "true")
    allow_mp = None if args.allow_mixed_precision is None else (args.allow_mixed_precision == "true")
    runtime_limits = {"max_runtime_s": args.max_runtime_s} if args.max_runtime_s is not None else None
    try:
        rules_path, digest = generate_problem_rules(
            args.workspace, args.input,
            title=args.title, version=args.version,
            series=args.series, task_type=args.task_type,
            power_limit_watts=args.power_limit,
            allow_source_modification=allow_src,
            allow_mixed_precision=allow_mp,
            allowed_optimization_scope=args.allowed_opt_scope or None,
            runtime_limits=runtime_limits,
        )
        print(f"PASS: generated {rules_path} (source sha256={digest[:12]})")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Generate problem rules failed: {exc}\n")


if __name__ == "__main__":
    main()
