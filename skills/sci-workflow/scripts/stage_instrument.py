"""Stage-level instrumentation SDK (Python + C/C++/OpenMP/MPI header generator) and parallel execution trace importer (Tasks 09.04, 09.05, 10.11)."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import statistics
import time

from analysis_io import atomic_write_json, load_analysis, validate_relative_source_path
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"st-{cleaned or 'item'}"


class StageTimer:
    """Lightweight Python stage & parallel event recorder writing JSONL compatible with ingest_stage_trace."""

    def __init__(self, output_jsonl, run_id="run-stage", version_id=None):
        self.output_path = Path(output_jsonl).resolve()
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.version_id = version_id
        self._origin = time.perf_counter()

    @contextmanager
    def stage(self, stage_id, label=None, rank=0, thread=0, device="cpu", gpu_stream=None, iterations=1, bytes_transferred=None):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            t1 = time.perf_counter()
            event = {
                "stage_id": stage_id,
                "label": label or stage_id,
                "start_ms": round((t0 - self._origin) * 1000.0, 4),
                "end_ms": round((t1 - self._origin) * 1000.0, 4),
                "duration_ms": round((t1 - t0) * 1000.0, 4),
                "rank": rank,
                "thread": thread,
                "device": device,
                "gpu_stream": gpu_stream,
                "iterations": iterations,
                "bytes_transferred": bytes_transferred,
                "run_id": self.run_id,
                "version_id": self.version_id,
            }
            with self.output_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")


C_STAGE_PROBE_HEADER = r'''/* OT4SC Lightweight Stage & Parallel Event Probe Header (C99 / C++ / OpenMP / MPI)
 * Usage inside an annotated/instrumented version (NEVER modify native baseline):
 *   #include "ot4sc_stage_probe.h"
 *   OT4SC_PROBE_INIT("stage-events.jsonl");
 *   double t0 = ot4sc_now_ms();
 *   ... stage code ...
 *   OT4SC_PROBE_RECORD("phys-stencil", "2D Stencil Update", t0, ot4sc_now_ms(), iters, bytes);
 *   OT4SC_PROBE_CLOSE();
 */
#ifndef OT4SC_STAGE_PROBE_H
#define OT4SC_STAGE_PROBE_H

#include <stdio.h>
#include <stdlib.h>

#ifdef _WIN32
#include <windows.h>
static inline double ot4sc_now_ms(void) {
    static LARGE_INTEGER freq = {0};
    LARGE_INTEGER counter;
    if (freq.QuadPart == 0) QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&counter);
    return (double)counter.QuadPart * 1000.0 / (double)freq.QuadPart;
}
#else
#include <time.h>
static inline double ot4sc_now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1e6;
}
#endif

#ifdef _OPENMP
#include <omp.h>
static inline int ot4sc_thread_id(void) { return omp_get_thread_num(); }
#else
static inline int ot4sc_thread_id(void) { return 0; }
#endif

#ifdef OT4SC_USE_MPI
#include <mpi.h>
static inline int ot4sc_mpi_rank(void) { int r = 0; MPI_Comm_rank(MPI_COMM_WORLD, &r); return r; }
#else
static inline int ot4sc_mpi_rank(void) { return 0; }
#endif

static FILE *ot4sc_probe_fp = NULL;
static double ot4sc_probe_t0 = 0.0;

static inline void ot4sc_probe_init(const char *path) {
    ot4sc_probe_fp = fopen(path, "w");
    ot4sc_probe_t0 = ot4sc_now_ms();
}

static inline void ot4sc_probe_record(
    const char *stage_id, const char *label,
    double start_ms, double end_ms,
    long long iterations, long long bytes_transferred
) {
    if (!ot4sc_probe_fp) return;
    double rel_start = start_ms - ot4sc_probe_t0;
    double rel_end = end_ms - ot4sc_probe_t0;
    double dur = end_ms - start_ms;
    int rank = ot4sc_mpi_rank();
    int tid = ot4sc_thread_id();
#ifdef _OPENMP
#pragma omp critical(ot4sc_probe_write)
#endif
    {
        if (bytes_transferred >= 0) {
            fprintf(
                ot4sc_probe_fp,
                "{\"stage_id\":\"%s\",\"label\":\"%s\",\"start_ms\":%.4f,\"end_ms\":%.4f,\"duration_ms\":%.4f,\"rank\":%d,\"thread\":%d,\"device\":\"cpu\",\"iterations\":%lld,\"bytes_transferred\":%lld}\n",
                stage_id, label, rel_start, rel_end, dur, rank, tid, iterations, bytes_transferred
            );
        } else {
            fprintf(
                ot4sc_probe_fp,
                "{\"stage_id\":\"%s\",\"label\":\"%s\",\"start_ms\":%.4f,\"end_ms\":%.4f,\"duration_ms\":%.4f,\"rank\":%d,\"thread\":%d,\"device\":\"cpu\",\"iterations\":%lld,\"bytes_transferred\":null}\n",
                stage_id, label, rel_start, rel_end, dur, rank, tid, iterations
            );
        }
        fflush(ot4sc_probe_fp);
    }
}

static inline void ot4sc_probe_close(void) {
    if (ot4sc_probe_fp) {
        fclose(ot4sc_probe_fp);
        ot4sc_probe_fp = NULL;
    }
}

#define OT4SC_PROBE_INIT(path) ot4sc_probe_init(path)
#define OT4SC_PROBE_RECORD(sid, lbl, t0, t1, iters, bytes) ot4sc_probe_record(sid, lbl, t0, t1, iters, bytes)
#define OT4SC_PROBE_CLOSE() ot4sc_probe_close()

#endif
'''


def emit_c_stage_probe_header(output_path):
    """Write the standalone C/C++/OpenMP/MPI stage probe header for annotated builds (Task 09.04)."""
    target = Path(output_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(C_STAGE_PROBE_HEADER, encoding="utf-8", newline="\n")
    return target


def ingest_stage_trace(
    workspace,
    run_id,
    trace_file,
    command=None,
    cwd=None,
    version_role="annotated",
    version_id=None,
    bind_data_object=None,
):
    """Ingest JSONL or JSON stage-level & parallel execution events into analysis.json (Tasks 09.04, 09.05, 10.11)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    tpath = Path(trace_file).resolve()
    if not tpath.is_file():
        raise FileNotFoundError(f"Stage trace file not found: {tpath}")

    raw_text = tpath.read_text(encoding="utf-8-sig").strip()
    if raw_text.startswith("["):
        events = json.loads(raw_text)
    elif raw_text.startswith("{") and "\n" not in raw_text:
        obj = json.loads(raw_text)
        events = obj.get("events", [obj]) if isinstance(obj, dict) else []
    else:
        events = [json.loads(line) for line in raw_text.splitlines() if line.strip()]
    if not events:
        raise ValueError(f"No stage events found in {tpath}")

    cfg = load_project_config(workspace)
    runs_base = Path(cfg["paths"]["runs_root"]).resolve() if cfg else (workspace / "runs")
    run_dir = runs_base / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    archived = run_dir / "stage-events.jsonl"
    if archived != tpath:
        archived.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8", newline="\n")
    rel_trace = archived.relative_to(workspace).as_posix() if archived.is_relative_to(workspace) else f"runs/{run_id}/stage-events.jsonl"
    validate_relative_source_path(rel_trace)

    data = load_analysis(analysis_path)
    existing_node_ids = {n["id"] for n in data.get("nodes", [])}

    ev_id = _slug(f"ev-stage-{run_id}")
    by_stage = {}
    parallel_events = []
    timeline_events = []
    total_bytes = 0
    has_bytes = False

    for ev in events:
        sid = ev.get("stage_id") or ev.get("label") or "stage"
        dur_ms = float(ev.get("duration_ms", 0.0))
        iters = int(ev.get("iterations", 1))
        entry = by_stage.setdefault(sid, {"label": ev.get("label") or sid, "durations_ms": [], "iterations": 0, "bytes": 0, "has_bytes": False})
        entry["durations_ms"].append(dur_ms)
        entry["iterations"] += iters
        if ev.get("bytes_transferred") is not None:
            bval = float(ev["bytes_transferred"])
            entry["bytes"] += bval
            entry["has_bytes"] = True
            total_bytes += bval
            has_bytes = True

        timeline_events.append({
            "symbol": sid,
            "file": ev.get("device", "cpu"),
            "start_ms": round(float(ev.get("start_ms", 0.0)), 4),
            "end_ms": round(float(ev.get("end_ms", dur_ms)), 4),
            "duration_ms": round(dur_ms, 4),
        })
        parallel_events.append({
            "stage_id": sid,
            "rank": ev.get("rank", 0),
            "thread": ev.get("thread", 0),
            "device": ev.get("device", "cpu"),
            "gpu_stream": ev.get("gpu_stream"),
            "duration_ms": round(dur_ms, 4),
            "iterations": iters,
        })

    stage_nodes = []
    metrics = []
    iter_counts = []
    for sid, info in by_stage.items():
        total_ms = round(sum(info["durations_ms"]), 4)
        med_ms = round(statistics.median(info["durations_ms"]), 4)
        stage_node_id = _slug(f"stage-{run_id}-{sid}")
        region_id = sid if sid in existing_node_ids else stage_node_id
        stage_nodes.append({
            "id": stage_node_id,
            "kind": "stage",
            "label": f"插桩阶段: {info['label']} ({total_ms} ms)",
            "description": f"运行 {run_id} 实测执行 {len(info['durations_ms'])} 次，累计迭代 {info['iterations']}，总耗时 {total_ms} ms，单次中位 {med_ms} ms。",
            "status": "observed",
            "probe_status": "measured",
            "source_origin": "actual_probe",
            "evidence_ids": [ev_id],
            "source_refs": [],
            "extensions": {"stage_id": sid, "iterations": info["iterations"], "total_ms": total_ms},
        })
        metrics.append({
            "id": _slug(f"metric-{run_id}-stage-{sid}-time"),
            "run_id": run_id,
            "region_id": region_id,
            "name": f"stage_time_{sid}",
            "value": round(total_ms / 1000.0, 6),
            "unit": "s",
            "scope": f"instrumented stage {sid} ({len(info['durations_ms'])} events, {info['iterations']} iterations)",
            "method": "ot4sc_stage_probe",
            "quality": "measured",
            "probe_status": "measured",
            "source_origin": "actual_probe",
            "evidence_ids": [ev_id],
            "extensions": {"perf_tier": "tier1", "perf_category": "compute", "tool": "ot4sc_stage_probe"},
        })
        if info["has_bytes"]:
            metrics.append({
                "id": _slug(f"metric-{run_id}-stage-{sid}-bytes"),
                "run_id": run_id,
                "region_id": region_id,
                "name": "dram_bytes",
                "value": info["bytes"],
                "unit": "B",
                "scope": f"measured bytes in stage {sid}",
                "method": "ot4sc_stage_probe",
                "quality": "measured",
                "probe_status": "measured",
                "source_origin": "actual_probe",
                "evidence_ids": [ev_id],
                "extensions": {"perf_tier": "tier2", "perf_category": "bandwidth", "tool": "ot4sc_stage_probe"},
            })
        iter_counts.append({"symbol": sid, "count": info["iterations"]})

    run_entry = {
        "id": run_id,
        "status": "observed",
        "source_revision": data["project"].get("source_revision"),
        "command": command or f"instrumented stage run ({tpath.name})",
        "working_directory": str(Path(cwd).resolve()) if cwd else str(workspace),
        "input_hash": None,
        "environment": {"instrumented": True},
        "correctness": "unknown",
        "started_at": _now_iso(),
        "version_role": version_role,
        "run_track": "profiling",
        "artifacts": [rel_trace],
    }
    if version_id:
        run_entry["version_id"] = version_id

    exec_trace_obj = {
        "run_id": run_id,
        "entry_command": run_entry["command"],
        "probe_status": "measured",
        "dynamic_calls": [],
        "iteration_counts": iter_counts,
        "timeline_events": timeline_events[:500],
        "parallel_events": parallel_events[:500],
        "static_vs_dynamic_diff": (data.get("execution_trace") or {}).get("static_vs_dynamic_diff") or {},
        "evidence_ids": [ev_id],
    }

    patch = {
        "runs": [run_entry],
        "evidence": [{
            "id": ev_id,
            "kind": "measurement",
            "source_origin": "actual_probe",
            "locator": rel_trace,
            "scope": f"阶段级插桩与并行事件采集（{len(events)} 条事件，{len(by_stage)} 个阶段）",
            "run_id": run_id,
            "artifact_path": rel_trace,
        }],
        "nodes": stage_nodes,
        "metrics": metrics,
        "execution_trace": exec_trace_obj,
        "analysis_status": {
            "execution_trace": {
                "status": "measured",
                "summary": f"已导入 {len(events)} 条阶段级/并行事件（{len(by_stage)} 个阶段）。",
                "updated_at": _now_iso(),
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)

    # Optionally bind measured traffic bytes directly to target data_object (Task 10.11)
    if bind_data_object and has_bytes:
        dobj = next((d for d in merged.get("data_objects", []) if d["id"] == bind_data_object), None)
        if dobj is None:
            raise ValueError(f"data_object not found for traffic binding: {bind_data_object}")
        dobj["measured_traffic_bytes"] = total_bytes
        dobj["measured_traffic_status"] = "measured"
        if ev_id not in dobj.setdefault("evidence_ids", []):
            dobj["evidence_ids"].append(ev_id)

    errors = validate(merged)
    if errors:
        raise ValueError("Stage trace ingestion failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return {"stages": len(by_stage), "events": len(events), "total_bytes": total_bytes if has_bytes else None, "evidence_id": ev_id}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_hdr = sub.add_parser("emit-c-header", help="Generate ot4sc_stage_probe.h for C/C++/OpenMP/MPI stage instrumentation")
    p_hdr.add_argument("--output", type=Path, required=True)

    p_ing = sub.add_parser("ingest", help="Ingest stage & parallel JSONL events into analysis.json")
    p_ing.add_argument("--workspace", type=Path, required=True)
    p_ing.add_argument("--run-id", required=True)
    p_ing.add_argument("--input", type=Path, required=True)
    p_ing.add_argument("--command")
    p_ing.add_argument("--cwd", type=Path)
    p_ing.add_argument("--version-role", choices=("native", "annotated", "experimental", "optimized"), default="annotated")
    p_ing.add_argument("--version-id")
    p_ing.add_argument("--bind-data-object", help="Optional data_object ID to bind measured bytes_transferred")

    args = parser.parse_args()
    try:
        if args.cmd == "emit-c-header":
            out = emit_c_stage_probe_header(args.output)
            print(f"PASS: wrote C stage probe header -> {out}")
        elif args.cmd == "ingest":
            res = ingest_stage_trace(
                args.workspace, args.run_id, args.input,
                command=args.command, cwd=args.cwd,
                version_role=args.version_role, version_id=args.version_id,
                bind_data_object=args.bind_data_object,
            )
            print(f"PASS: ingested {res['events']} events across {res['stages']} stages (bytes={res['total_bytes']})")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Stage instrumentation failed: {exc}\n")


if __name__ == "__main__":
    main()
