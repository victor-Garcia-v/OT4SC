"""Execute any scientific computing problem command, capture logs/timings/correctness, and record into analysis.json."""
import argparse
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import platform
import shlex
import statistics
import subprocess
import time

from analysis_io import atomic_write_json, load_analysis
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate


def _rel_artifact(path, workspace, run_id):
    path, workspace = Path(path).resolve(), Path(workspace).resolve()
    if path.is_relative_to(workspace):
        return path.relative_to(workspace).as_posix()
    return f"runs/{run_id}/{path.name}"


def _hash_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _split_command(command):
    tokens = shlex.split(command, posix=(os.name != "nt"))
    if os.name == "nt":
        cleaned = []
        for tok in tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                cleaned.append(tok[1:-1])
            else:
                cleaned.append(tok)
        return cleaned
    return tokens


def _safe_env_snapshot():
    snapshot = {
        "os": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
    }
    for key in ("OMP_NUM_THREADS", "OMP_PROC_BIND", "OMP_PLACES", "CUDA_VISIBLE_DEVICES"):
        if key in os.environ:
            snapshot[key] = os.environ[key]
    return snapshot


def run_and_record(
    workspace,
    run_id,
    command,
    cwd,
    version_role="experimental",
    run_track="clean_benchmark",
    repeats=1,
    timeout=None,
    input_file=None,
    source_revision=None,
    check_command=None,
    use_shell=False,
):
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")
    cwd_path = Path(cwd).resolve()
    if not cwd_path.is_dir():
        raise FileNotFoundError(f"Working directory does not exist: {cwd_path}")

    data = load_analysis(analysis_path)
    native_rev = (data["project"].get("native_baseline") or {}).get("source_revision")
    resolved_rev = source_revision or (native_rev if version_role == "native" else data["project"].get("source_revision"))
    input_hash = _hash_file(input_file) if input_file else None

    cfg = load_project_config(workspace)
    runs_base = Path(cfg["paths"]["runs_root"]).resolve() if cfg else (workspace / "runs")
    run_dir = runs_base / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if isinstance(command, list):
        argv = command
        cmd_display = subprocess.list2cmdline(command)
    else:
        cmd_display = command
        argv = command if use_shell else _split_command(command)

    timings = []
    exit_codes = []
    artifacts = []
    status = "observed"

    for idx in range(1, repeats + 1):
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd_path,
                shell=use_shell,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            elapsed = time.perf_counter() - t0
            code = proc.returncode
            log_body = f"# command: {cmd_display}\n# exit_code: {code}\n# elapsed_s: {elapsed:.6f}\n\n[stdout]\n{proc.stdout}\n[stderr]\n{proc.stderr}\n"
        except subprocess.TimeoutExpired as exc:
            elapsed = time.perf_counter() - t0
            code = -1
            log_body = f"# command: {cmd_display}\n# TIMEOUT after {timeout}s\n\n[stdout]\n{exc.stdout or ''}\n[stderr]\n{exc.stderr or ''}\n"
        log_path = run_dir / f"rep-{idx}.log"
        log_path.write_text(log_body, encoding="utf-8", newline="\n")
        artifacts.append(_rel_artifact(log_path, workspace, run_id))
        exit_codes.append(code)
        if code == 0:
            timings.append(elapsed)
        else:
            status = "failed"
            break

    correctness = "unknown"
    if status == "observed" and check_command:
        if isinstance(check_command, list):
            check_argv = check_command
            check_display = subprocess.list2cmdline(check_command)
        else:
            check_display = check_command
            check_argv = check_command if use_shell else _split_command(check_command)
        check_proc = subprocess.run(
            check_argv,
            cwd=cwd_path,
            shell=use_shell,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        check_log = run_dir / "check.log"
        check_log.write_text(
            f"# check_command: {check_display}\n# exit_code: {check_proc.returncode}\n\n[stdout]\n{check_proc.stdout}\n[stderr]\n{check_proc.stderr}\n",
            encoding="utf-8",
            newline="\n",
        )
        artifacts.append(_rel_artifact(check_log, workspace, run_id))
        correctness = "pass" if check_proc.returncode == 0 else "fail"
    elif status == "failed":
        correctness = "fail"

    summary_path = run_dir / "summary.json"
    summary_data = {
        "run_id": run_id,
        "status": status,
        "version_role": version_role,
        "run_track": run_track,
        "command": cmd_display,
        "working_directory": str(cwd_path),
        "started_at": started_at,
        "repeats_requested": repeats,
        "exit_codes": exit_codes,
        "timings_s": [round(t, 6) for t in timings],
        "median_s": round(statistics.median(timings), 6) if timings else None,
        "stdev_s": round(statistics.stdev(timings), 6) if len(timings) > 1 else 0.0 if timings else None,
        "correctness": correctness,
    }
    atomic_write_json(summary_path, summary_data)
    rel_summary = _rel_artifact(summary_path, workspace, run_id)
    artifacts.append(rel_summary)

    ev_id = f"ev-run-{run_id}"
    patch = {
        "runs": [{
            "id": run_id,
            "status": status,
            "source_revision": resolved_rev,
            "command": cmd_display,
            "working_directory": str(cwd_path),
            "input_hash": input_hash,
            "environment": _safe_env_snapshot(),
            "correctness": correctness,
            "started_at": started_at,
            "version_role": version_role,
            "run_track": run_track,
            "artifacts": artifacts,
        }],
        "evidence": [{
            "id": ev_id,
            "kind": "measurement" if timings else "runtime",
            "locator": rel_summary,
            "scope": f"{run_id} 实际运行记录（repeats={repeats}, version_role={version_role}）",
            "run_id": run_id,
        }],
    }
    if timings:
        median_s = round(statistics.median(timings), 6)
        patch["metrics"] = [{
            "id": f"metric-{run_id}-tier1-wall_time",
            "run_id": run_id,
            "region_id": None,
            "name": "wall_time",
            "value": median_s,
            "unit": "s",
            "scope": f"whole run median of {len(timings)} repeat(s) ({version_role})",
            "method": "time.perf_counter",
            "quality": "measured",
            "evidence_ids": [ev_id],
            "extensions": {
                "perf_tier": "tier1",
                "perf_category": "wall_time",
                "tool": "run_and_record",
                "samples_s": [round(t, 6) for t in timings],
                "stdev_s": summary_data["stdev_s"],
            },
        }]

    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Recorded run failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return summary_data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Analysis workspace containing analysis.json")
    parser.add_argument("--run-id", required=True, help="Unique run ID")
    parser.add_argument("--command", required=True, help="Command line to execute")
    parser.add_argument("--cwd", type=Path, default=Path.cwd(), help="Working directory for the command")
    parser.add_argument("--version-role", choices=("native", "annotated", "optimized", "experimental"), default="experimental")
    parser.add_argument("--run-track", choices=("clean_benchmark", "profiling"), default="clean_benchmark", help="Separate clean benchmark from profiling runs")
    parser.add_argument("--repeats", type=int, default=1, help="Number of timed repetitions (default: 1)")
    parser.add_argument("--timeout", type=float, help="Optional timeout per repetition in seconds")
    parser.add_argument("--input-file", type=Path, help="Optional input file to record SHA-256 as input_hash")
    parser.add_argument("--source-revision", help="Optional source revision override")
    parser.add_argument("--check-cmd", help="Optional correctness verifier command (exit 0 => pass)")
    parser.add_argument("--shell", action="store_true", help="Run via system shell when shell features are required")
    args = parser.parse_args()
    try:
        summary = run_and_record(
            args.workspace, args.run_id, args.command, args.cwd,
            version_role=args.version_role, run_track=args.run_track,
            repeats=args.repeats, timeout=args.timeout, input_file=args.input_file,
            source_revision=args.source_revision, check_command=args.check_cmd,
            use_shell=args.shell,
        )
        print(
            f"PASS: run {summary['run_id']} status={summary['status']} "
            f"correctness={summary['correctness']} median_s={summary['median_s']}"
        )
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Run failed: {exc}\n")


if __name__ == "__main__":
    main()
