"""Controlled optimization experiment runner, competition rule gate, user acceptance, and reproducibility (Tasks 13 & 16)."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess

from analysis_io import atomic_write_json, load_analysis
from idea_pool import record_experiment_feedback, update_idea
from merge_analysis import merge_analysis
from project_config import assert_safe_write_target, load_project_config
from run_and_record import run_and_record
from validate_analysis import validate
from version_manager import create_snapshot, fork_version, restore_version


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_competition_constraints(data, modifies_source=True, uses_mixed_precision=False):
    """Enforce PROBLEM_RULES / competition_profile modification and precision guardrails (Task 13.04)."""
    cp = (data.get("project") or {}).get("competition_profile") or {}
    if modifies_source and cp.get("allow_source_modification") is False:
        raise ValueError("Competition rule violation: allow_source_modification is false in competition_profile")
    if uses_mixed_precision and cp.get("allow_mixed_precision") is False:
        raise ValueError("Competition rule violation: allow_mixed_precision is false in competition_profile")


def start_optimization(
    workspace,
    experiment_id,
    parent_version_id,
    change,
    idea_id=None,
    modifies_source=True,
    uses_mixed_precision=False,
    notes="",
):
    """Create an isolated optimization directory under configured optimization_root and register planned experiment (Tasks 13.01-13.05)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    data = load_analysis(analysis_path)
    check_competition_constraints(data, modifies_source=modifies_source, uses_mixed_precision=uses_mixed_precision)

    cfg = load_project_config(workspace)
    opt_root = Path(cfg["paths"]["optimization_root"]).resolve() if cfg else (workspace / "versions" / "experimental")
    opt_dir = (opt_root / experiment_id).resolve()
    if cfg:
        assert_safe_write_target(cfg, opt_dir, allowed_root_key="optimization_root")

    restored = restore_version(workspace, parent_version_id, opt_dir, reason=f"启动优化实验 {experiment_id} ({change})")

    exp_entry = {
        "id": experiment_id,
        "change": change,
        "baseline_run_ids": [],
        "candidate_run_ids": [],
        "parent_version_id": parent_version_id,
        "candidate_version_id": None,
        "build_command": None,
        "build_status": "not_run",
        "build_log": None,
        "run_config": {},
        "speedup": None,
        "comparability_check": {"comparable": False, "issues": ["尚未运行候选实验"]},
        "repro_command": None,
        "report_path": None,
        "correctness": "unknown",
        "outcome": "planned",
        "user_decision": "pending",
        "evidence_ids": [],
        "notes": notes,
    }
    if idea_id:
        exp_entry["idea_id"] = idea_id

    merged = merge_analysis(data, {"experiments": [exp_entry]}, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Starting optimization failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    if idea_id:
        update_idea(workspace, idea_id, status="in_experiment")
    return {"experiment": exp_entry, "work_dir": restored["restored_dir"]}


def run_optimization_experiment(
    workspace,
    experiment_id,
    baseline_run_id,
    candidate_run_id,
    candidate_dir,
    run_command,
    build_command=None,
    check_command=None,
    repeats=3,
    input_file=None,
    candidate_version_id=None,
    use_shell=False,
):
    """Build, verify correctness, benchmark candidate vs baseline, create snapshot, feed back to idea pool, and write report (Tasks 13.06-13.13 & 16)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)
    exp_root = Path(cfg["paths"]["experiments_root"]).resolve() if cfg else (workspace / "experiments")
    exp_dir = exp_root / experiment_id
    exp_dir.mkdir(parents=True, exist_ok=True)

    exp = next((e for e in data.get("experiments", []) if e["id"] == experiment_id), None)
    if not exp:
        raise ValueError(f"Experiment not found: {experiment_id}")
    base_run = next((r for r in data.get("runs", []) if r["id"] == baseline_run_id), None)
    if not base_run or base_run.get("status") != "observed":
        raise ValueError(f"Observed baseline run not found: {baseline_run_id}")

    cand_path = Path(candidate_dir).resolve()
    if not cand_path.is_dir():
        raise FileNotFoundError(f"Candidate directory not found: {cand_path}")

    # 13.07 Build verification
    build_status = "not_run"
    build_log_rel = None
    if build_command:
        b_proc = subprocess.run(
            build_command, cwd=cand_path, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300
        )
        b_log = exp_dir / "build.log"
        b_log.write_text(f"# build_command: {build_command}\n# exit_code: {b_proc.returncode}\n\n[stdout]\n{b_proc.stdout}\n[stderr]\n{b_proc.stderr}\n", encoding="utf-8", newline="\n")
        build_log_rel = b_log.relative_to(workspace).as_posix() if b_log.is_relative_to(workspace) else f"experiments/{experiment_id}/build.log"
        build_status = "pass" if b_proc.returncode == 0 else "fail"
        if build_status == "fail":
            exp["build_command"] = build_command
            exp["build_status"] = "fail"
            exp["build_log"] = build_log_rel
            exp["correctness"] = "fail"
            exp["outcome"] = "inconclusive"
            exp["notes"] = f"{exp.get('notes', '')}\n构建失败，详见 {build_log_rel}".strip()
            atomic_write_json(analysis_path, data)
            if exp.get("idea_id"):
                record_experiment_feedback(workspace, exp["idea_id"], experiment_id, speedup=None, correctness="fail", outcome="inconclusive", failure_reason="构建失败")
            return exp

    # 13.08 & 13.09 Clean benchmark + correctness verification
    cand_ver_id = candidate_version_id or f"ver-{experiment_id}"
    run_summary = run_and_record(
        workspace, candidate_run_id, run_command, cand_path,
        version_role="experimental", run_track="clean_benchmark",
        repeats=repeats, input_file=input_file, check_command=check_command, use_shell=use_shell,
    )

    # Reload updated analysis.json after run_and_record
    data = load_analysis(analysis_path)
    cand_run = next(r for r in data["runs"] if r["id"] == candidate_run_id)
    cand_run["version_id"] = cand_ver_id

    # Create immutable experimental snapshot (keeps failed/regressed history!)
    snap = create_snapshot(
        workspace, cand_ver_id, "experimental", cand_path,
        parent_version_id=exp.get("parent_version_id"),
        description=f"实验 {experiment_id} 候选版本：{exp['change']}",
    )
    data = load_analysis(analysis_path)
    exp = next(e for e in data["experiments"] if e["id"] == experiment_id)
    cand_run = next(r for r in data["runs"] if r["id"] == candidate_run_id)
    cand_run["version_id"] = cand_ver_id

    # Comparability check & real speedup calculation (13.10)
    def _wall(rid):
        m = next((x for x in data["metrics"] if x.get("run_id") == rid and x.get("name") == "wall_time" and x.get("quality") == "measured" and x.get("value")), None)
        return m["value"] if m else None

    base_wt = _wall(baseline_run_id)
    cand_wt = _wall(candidate_run_id)
    comp_issues = []
    if base_run.get("run_track") == "profiling" or cand_run.get("run_track") == "profiling":
        comp_issues.append("包含 profiling 轨运行，禁止计算 wall_time 加速比")
    if base_run.get("input_hash") != cand_run.get("input_hash"):
        comp_issues.append("基线与候选输入哈希不一致")
    comparable = len(comp_issues) == 0 and base_wt is not None and cand_wt is not None and cand_wt > 0

    speedup = round(base_wt / cand_wt, 4) if comparable else None
    corr = run_summary["correctness"]
    if corr != "pass" or not comparable:
        outcome = "inconclusive"
    elif speedup > 1.02:
        outcome = "improved"
    elif speedup < 0.98:
        outcome = "regressed"
    else:
        outcome = "no_gain"

    ev_ids = list(exp.get("evidence_ids", []))
    for ev in data["evidence"]:
        if ev.get("kind") == "measurement" and ev.get("run_id") in (baseline_run_id, candidate_run_id):
            if ev["id"] not in ev_ids:
                ev_ids.append(ev["id"])

    repro_cmd = run_command if isinstance(run_command, str) else subprocess.list2cmdline(run_command)
    report_file = exp_dir / "EXPERIMENT_REPORT.md"
    rel_report = report_file.relative_to(workspace).as_posix() if report_file.is_relative_to(workspace) else f"experiments/{experiment_id}/EXPERIMENT_REPORT.md"

    exp.update({
        "baseline_run_ids": [baseline_run_id],
        "candidate_run_ids": [candidate_run_id],
        "candidate_version_id": cand_ver_id,
        "build_command": build_command,
        "build_status": build_status,
        "build_log": build_log_rel,
        "run_config": {"command": repro_cmd, "repeats": repeats, "check_command": check_command},
        "speedup": speedup,
        "comparability_check": {"comparable": comparable, "issues": comp_issues},
        "repro_command": repro_cmd,
        "report_path": rel_report,
        "correctness": corr,
        "outcome": outcome,
        "evidence_ids": ev_ids,
        "optimization_files": [snap["patch_path"]] if snap.get("patch_path") else [],
    })

    data.setdefault("analysis_status", {})["optimization"] = {
        "status": "measured" if comparable else "unverified",
        "summary": f"实验 {experiment_id}: outcome={outcome}, correctness={corr}, speedup={speedup}。",
        "updated_at": _now_iso(),
    }

    errors = validate(data)
    if errors:
        raise ValueError("Experiment record failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, data)

    # Feedback to idea pool (12.20)
    if exp.get("idea_id"):
        fail_reason = "" if outcome == "improved" else f"outcome={outcome}, correctness={corr}, issues={'; '.join(comp_issues)}"
        record_experiment_feedback(workspace, exp["idea_id"], experiment_id, speedup=speedup, correctness=corr, outcome=outcome, failure_reason=fail_reason)

    # Standalone Experiment Report (16.10)
    report_md = f"""# 优化实验报告：{experiment_id}

- **优化内容**：{exp['change']}
- **关联思路 ID**：`{exp.get('idea_id') or '无'}`
- **父版本 → 候选版本**：`{exp.get('parent_version_id') or '-'}` → `{cand_ver_id}`
- **构建状态**：`{build_status}`（命令：`{build_command or '无'}`）
- **正确性验证**：`{corr}`（验证命令：`{check_command or '未指定'}`）
- **可比性检查**：`{'通过' if comparable else '不通过: ' + '; '.join(comp_issues)}`
- **纯净基准中位耗时**：基线 `{base_wt} s` vs 候选 `{cand_wt} s`（波动 stdev=`{run_summary.get('stdev_s')} s`）
- **真实加速比**：`{f'{speedup}x' if speedup else '未计算（不可比或缺少数据）'}`
- **客观结论 / 用户决策**：`{outcome}` / `{exp.get('user_decision', 'pending')}`

## 复现入口
```text
版本快照：{snap['snapshot_dir']}
执行命令：{repro_cmd}
重复次数：{repeats}
```
"""
    report_file.write_text(report_md, encoding="utf-8", newline="\n")
    return exp


def decide_experiment(workspace, experiment_id, decision, notes=""):
    """Explicit user acceptance gate separating experimental outcome from formal adoption (Task 13.14 & 16.08)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    data = load_analysis(analysis_path)
    exp = next((e for e in data.get("experiments", []) if e["id"] == experiment_id), None)
    if not exp:
        raise ValueError(f"Experiment not found: {experiment_id}")
    if decision == "accepted" and exp.get("correctness") != "pass":
        raise ValueError("Cannot accept an experiment whose correctness is not 'pass'")

    exp["user_decision"] = decision
    if notes:
        exp["notes"] = f"{exp.get('notes', '')}\n用户决策({decision}): {notes}".strip()

    promoted = None
    if decision == "accepted" and exp.get("candidate_version_id"):
        cand_ver = next((v for v in data.get("versions", []) if v["id"] == exp["candidate_version_id"]), None)
        if cand_ver:
            cand_ver["user_decision"] = "accepted"
            opt_ver_id = f"ver-opt-{experiment_id}"
            if not any(v["id"] == opt_ver_id for v in data["versions"]) and cand_ver.get("snapshot_dir"):
                atomic_write_json(analysis_path, data)
                promoted = create_snapshot(
                    workspace, opt_ver_id, "optimized", None,
                    parent_version_id=cand_ver["id"],
                    description=f"用户正式接受的优化版本（来自实验 {experiment_id}）",
                    user_decision="accepted",
                    from_version_id=cand_ver["id"],
                )
                data = load_analysis(analysis_path)
                exp = next(e for e in data["experiments"] if e["id"] == experiment_id)

    errors = validate(data)
    if errors:
        raise ValueError("Decision update failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, data)
    if exp.get("idea_id"):
        update_idea(workspace, exp["idea_id"], user_decision=decision)
    return {"experiment": exp, "promoted_version": promoted}


def reproduce_experiment(workspace, experiment_id, repro_run_id, target_dir):
    """Re-execute a recorded experiment from its historical snapshot and saved command (Task 16.09)."""
    workspace = Path(workspace).resolve()
    data = load_analysis(workspace / "analysis.json")
    exp = next((e for e in data.get("experiments", []) if e["id"] == experiment_id), None)
    if not exp:
        raise ValueError(f"Experiment not found: {experiment_id}")
    ver_id = exp.get("candidate_version_id") or exp.get("parent_version_id")
    if not ver_id or not exp.get("repro_command"):
        raise ValueError(f"Experiment {experiment_id} lacks candidate_version_id or repro_command for reproduction")

    restored = restore_version(workspace, ver_id, target_dir, reason=f"复现实验 {experiment_id}")
    rcfg = exp.get("run_config") or {}
    summary = run_and_record(
        workspace, repro_run_id, exp["repro_command"], restored["restored_dir"],
        version_role="experimental", run_track="clean_benchmark",
        repeats=int(rcfg.get("repeats", 1)), check_command=rcfg.get("check_command"),
    )
    return {"restored_dir": restored["restored_dir"], "repro_run": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("start", help="Start a controlled optimization experiment in optimization_root")
    p_st.add_argument("--workspace", type=Path, required=True)
    p_st.add_argument("--exp-id", required=True)
    p_st.add_argument("--parent", required=True)
    p_st.add_argument("--change", required=True)
    p_st.add_argument("--idea-id")
    p_st.add_argument("--mixed-precision", action="store_true")

    p_run = sub.add_parser("run", help="Build, verify, benchmark, snapshot, and report an optimization experiment")
    p_run.add_argument("--workspace", type=Path, required=True)
    p_run.add_argument("--exp-id", required=True)
    p_run.add_argument("--baseline-run", required=True)
    p_run.add_argument("--candidate-run", required=True)
    p_run.add_argument("--candidate-dir", type=Path, required=True)
    p_run.add_argument("--command", required=True)
    p_run.add_argument("--build-cmd")
    p_run.add_argument("--check-cmd")
    p_run.add_argument("--repeats", type=int, default=3)
    p_run.add_argument("--shell", action="store_true")

    p_dec = sub.add_parser("decide", help="Record explicit user acceptance/rejection decision")
    p_dec.add_argument("--workspace", type=Path, required=True)
    p_dec.add_argument("--exp-id", required=True)
    p_dec.add_argument("--decision", choices=("accepted", "rejected"), required=True)
    p_dec.add_argument("--notes", default="")

    p_rep = sub.add_parser("reproduce", help="Reproduce a recorded experiment from its snapshot")
    p_rep.add_argument("--workspace", type=Path, required=True)
    p_rep.add_argument("--exp-id", required=True)
    p_rep.add_argument("--run-id", required=True)
    p_rep.add_argument("--target-dir", type=Path, required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "start":
            res = start_optimization(
                args.workspace, args.exp_id, args.parent, args.change,
                idea_id=args.idea_id, uses_mixed_precision=args.mixed_precision,
            )
            print(f"PASS: started {args.exp_id} at {res['work_dir']}")
        elif args.cmd == "run":
            res = run_optimization_experiment(
                args.workspace, args.exp_id, args.baseline_run, args.candidate_run,
                args.candidate_dir, args.command, build_command=args.build_cmd,
                check_command=args.check_cmd, repeats=args.repeats, use_shell=args.shell,
            )
            print(f"PASS: {args.exp_id} outcome={res['outcome']} correctness={res['correctness']} speedup={res['speedup']}")
        elif args.cmd == "decide":
            res = decide_experiment(args.workspace, args.exp_id, args.decision, notes=args.notes)
            print(f"PASS: {args.exp_id} user_decision={res['experiment']['user_decision']}")
        elif args.cmd == "reproduce":
            res = reproduce_experiment(args.workspace, args.exp_id, args.run_id, args.target_dir)
            print(f"PASS: reproduced {args.exp_id} -> status={res['repro_run']['status']} correctness={res['repro_run']['correctness']}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Experiment operation failed: {exc}\n")


if __name__ == "__main__":
    main()
