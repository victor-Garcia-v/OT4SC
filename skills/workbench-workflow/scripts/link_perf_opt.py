"""Link perf profiling artifacts with optimization files in analysis.json and generate a traceability card."""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile

from analysis_io import atomic_write_json, load_analysis, validate_relative_source_path
from project_config import load_project_config
from validate_analysis import validate


def _dedup_append(existing, additions):
    result = list(existing)
    for item in additions:
        if item not in result:
            result.append(item)
    return result


def _file_digest_label(workspace, rel_path):
    candidate = (workspace / rel_path).resolve()
    if candidate.is_relative_to(workspace) and candidate.is_file():
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()[:12]
        return f"`{rel_path}` (sha256:{digest})"
    return f"`{rel_path}` (外部或待落盘)"


def _atomic_write_text(path, content):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".link-", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def link_perf_and_optimization(workspace, experiment_id, perf_refs, opt_files, run_id=None, hypothesis=None):
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    if not perf_refs and not opt_files:
        raise ValueError("Provide at least one --perf or --opt-file path to link")

    for path_str in list(perf_refs) + list(opt_files):
        validate_relative_source_path(path_str)

    data = load_analysis(analysis_path)
    experiment = next((item for item in data["experiments"] if item["id"] == experiment_id), None)
    if experiment is None:
        raise ValueError(f"Experiment not found in analysis.json: {experiment_id}")

    if perf_refs:
        experiment["perf_profile_refs"] = _dedup_append(experiment.get("perf_profile_refs", []), perf_refs)
    if opt_files:
        experiment["optimization_files"] = _dedup_append(experiment.get("optimization_files", []), opt_files)
    if hypothesis:
        existing_notes = experiment.get("notes", "").strip()
        note_line = f"Perf→优化依据：{hypothesis}"
        experiment["notes"] = f"{existing_notes}\n{note_line}".strip() if existing_notes else note_line

    if run_id:
        run = next((item for item in data["runs"] if item["id"] == run_id), None)
        if run is None:
            raise ValueError(f"Run not found in analysis.json: {run_id}")
        if perf_refs:
            run["perf_artifacts"] = _dedup_append(run.get("perf_artifacts", []), perf_refs)

    errors = validate(data)
    if errors:
        raise ValueError("Updated analysis.json failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, data)

    native_info = data["project"].get("native_baseline") or {}
    native_line = (
        f"`{native_info.get('workspace_path', 'versions/native')}` "
        f"(revision: `{native_info.get('source_revision') or '未确认'}`)"
    )
    perf_lines = "\n".join(f"- {_file_digest_label(workspace, p)}" for p in experiment.get("perf_profile_refs", [])) or "- 暂无"
    opt_lines = "\n".join(f"- {_file_digest_label(workspace, p)}" for p in experiment.get("optimization_files", [])) or "- 暂无"

    card = f"""# Perf 与优化文件溯源关联：{experiment['id']}

- **优化变更**：{experiment['change']}
- **原始基线（native）**：{native_line}
- **赛题规则文档**：`{data['project'].get('problem_rules_doc') or '未配置'}`
- **基线运行**：{', '.join(experiment['baseline_run_ids']) or '暂无'}
- **候选运行**：{', '.join(experiment['candidate_run_ids']) or '暂无'}
- **正确性 / 结论**：`{experiment['correctness']}` / `{experiment['outcome']}`

## 1. 关联的 Perf 剖析文件（触发假设与对比验证）
{perf_lines}

## 2. 关联的优化文件 / 补丁（`versions/opt/` 或修改源码）
{opt_lines}

## 3. Perf → 优化因果说明
{experiment.get('notes') or '待补充具体热点分析与优化假设。'}
"""
    cfg = load_project_config(workspace)
    exp_base = Path(cfg["paths"]["experiments_root"]).resolve() if cfg else (workspace / "experiments")
    card_path = _atomic_write_text(exp_base / experiment["id"] / "PERF_OPT_LINK.md", card)
    return card_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Analysis workspace containing analysis.json")
    parser.add_argument("--experiment", required=True, help="Experiment ID in analysis.json")
    parser.add_argument("--perf", action="append", default=[], help="Relative path to a perf artifact (repeatable)")
    parser.add_argument("--opt-file", action="append", default=[], help="Relative path to an optimization file/patch (repeatable)")
    parser.add_argument("--run-id", help="Optional run ID to also attach --perf paths to runs[].perf_artifacts")
    parser.add_argument("--hypothesis", help="Optional summary of how perf findings motivated the optimization")
    args = parser.parse_args()
    try:
        card = link_perf_and_optimization(
            args.workspace, args.experiment, args.perf, args.opt_file,
            run_id=args.run_id, hypothesis=args.hypothesis,
        )
        print(f"PASS: linked perf/opt files and wrote {card}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Link failed: {exc}\n")


if __name__ == "__main__":
    main()
