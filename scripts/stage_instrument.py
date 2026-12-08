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
    def stage(
        self,
        stage_id,
        label=None,
        rank=0,
        thread=0,
        device="cpu",
        gpu_stream=None,
        iterations=1,
        bytes_transferred=None,
        bytes_kind="instrumented",
    ):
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
                "bytes_kind": bytes_kind,
                "run_id": self.run_id,
                "version_id": self.version_id,
            }
            with self.output_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")


C_STAGE_PROBE_HEADER = r'''/* OT4SC Lightweight Stage & Parallel Event Probe Header (C99 / C++ / OpenMP / MPI)
 * Usage inside an annotated/instrumented version (NEVER modify native baseline):
 *   #include "ot4sc_stage_probe.h"
 *   OT4SC_PROBE_INIT("stage-events.jsonl");        // single-process or rank-specific path
 *   // Or for multi-rank MPI jobs (prevents concurrent file clobbering across ranks):
 *   OT4SC_PROBE_INIT_MPI("stage-events");          // writes stage-events.rank<R>.jsonl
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

static inline void ot4sc_probe_init_mpi(const char *prefix) {
    char buf[512];
    int rank = ot4sc_mpi_rank();
    snprintf(buf, sizeof(buf), "%s.rank%d.jsonl", prefix, rank);
    ot4sc_probe_init(buf);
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
                "{\"stage_id\":\"%s\",\"label\":\"%s\",\"start_ms\":%.4f,\"end_ms\":%.4f,\"duration_ms\":%.4f,\"rank\":%d,\"thread\":%d,\"device\":\"cpu\",\"iterations\":%lld,\"bytes_transferred\":%lld,\"bytes_kind\":\"instrumented\"}\n",
                stage_id, label, rel_start, rel_end, dur, rank, tid, iterations, bytes_transferred
            );
        } else {
            fprintf(
                ot4sc_probe_fp,
                "{\"stage_id\":\"%s\",\"label\":\"%s\",\"start_ms\":%.4f,\"end_ms\":%.4f,\"duration_ms\":%.4f,\"rank\":%d,\"thread\":%d,\"device\":\"cpu\",\"iterations\":%lld,\"bytes_transferred\":null,\"bytes_kind\":\"instrumented\"}\n",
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
#define OT4SC_PROBE_INIT_MPI(prefix) ot4sc_probe_init_mpi(prefix)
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


def _load_events_from_paths(trace_inputs):
    """Load and merge stage events from one file, a list of rank files, or a directory of *.jsonl/*.json traces."""
    raw_inputs = trace_inputs if isinstance(trace_inputs, (list, tuple)) else [trace_inputs]
    paths = []
    for item in raw_inputs:
        p = Path(item).resolve()
        if p.is_dir():
            paths.extend(sorted(f for f in p.glob("*.jsonl") if f.is_file()))
            paths.extend(sorted(f for f in p.glob("*.json") if f.is_file()))
        elif p.is_file():
            paths.append(p)
        else:
            raise FileNotFoundError(f"Stage trace file or directory not found: {p}")
    if not paths:
        raise FileNotFoundError(f"No stage trace files found in: {trace_inputs}")

    events = []
    for tpath in paths:
        raw_text = tpath.read_text(encoding="utf-8-sig").strip()
        if not raw_text:
            continue
        if raw_text.startswith("["):
            events.extend(json.loads(raw_text))
        elif raw_text.startswith("{") and "\n" not in raw_text:
            obj = json.loads(raw_text)
            events.extend(obj.get("events", [obj]) if isinstance(obj, dict) else [])
        else:
            events.extend(json.loads(line) for line in raw_text.splitlines() if line.strip())
    return events, paths


def ingest_stage_trace(
    workspace,
    run_id,
    trace_file,
    command=None,
    cwd=None,
    version_role="annotated",
    version_id=None,
    bind_data_object=None,
    traffic_kind="instrumented",
):
    """Ingest single- or multi-rank JSONL/JSON stage & parallel execution events into analysis.json (Tasks 09.04, 09.05, P0-3, P1-1).

    Strict P0-3 traffic separation:
      - traffic_kind='instrumented' binds runtime-probed payload/access bytes to data_object.instrumented_bytes (NEVER measured_traffic_bytes).
      - traffic_kind='theoretical' binds analytical byte formulas to data_object.theoretical_bytes (NEVER measured_traffic_bytes or instrumented_bytes).
      - Hardware DRAM/cache traffic (measured_traffic_bytes) is reserved exclusively for hardware counters (likwid/ncu/perf PMU).
    """
    if traffic_kind not in ("instrumented", "theoretical"):
        raise ValueError(f"traffic_kind must be 'instrumented' or 'theoretical', got: {traffic_kind}")

    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    events, source_paths = _load_events_from_paths(trace_file)
    if not events:
        raise ValueError(f"No stage events found in {trace_file}")

    cfg = load_project_config(workspace)
    runs_base = Path(cfg["paths"]["runs_root"]).resolve() if cfg else (workspace / "runs")
    run_dir = runs_base / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    archived = run_dir / "stage-events.jsonl"
    if len(source_paths) != 1 or archived != source_paths[0]:
        archived.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8", newline="\n")
    rel_trace = archived.relative_to(workspace).as_posix() if archived.is_relative_to(workspace) else f"runs/{run_id}/stage-events.jsonl"
    validate_relative_source_path(rel_trace)

    data = load_analysis(analysis_path)
    existing_node_ids = {n["id"] for n in data.get("nodes", [])}

    ev_id = _slug(f"ev-stage-{run_id}")
    by_stage = {}
    parallel_events = []
    timeline_events = []
    instrumented_total_bytes = 0.0
    theoretical_total_bytes = 0.0
    has_instrumented_bytes = False
    has_theoretical_bytes = False
    observed_ranks = set()

    for ev in events:
        sid = ev.get("stage_id") or ev.get("label") or "stage"
        dur_ms = float(ev.get("duration_ms", 0.0))
        start_ms = round(float(ev.get("start_ms", 0.0)), 4)
        end_ms = round(float(ev.get("end_ms", start_ms + dur_ms)), 4)
        iters = int(ev.get("iterations", 1))
        rank = int(ev.get("rank", 0))
        thread = int(ev.get("thread", 0))
        observed_ranks.add(rank)

        entry = by_stage.setdefault(
            sid,
            {
                "label": ev.get("label") or sid,
                "durations_ms": [],
                "by_rank_ms": {},
                "iterations": 0,
                "instrumented_bytes": 0.0,
                "theoretical_bytes": 0.0,
                "has_instrumented_bytes": False,
                "has_theoretical_bytes": False,
            },
        )
        entry["durations_ms"].append(dur_ms)
        entry["by_rank_ms"][rank] = entry["by_rank_ms"].get(rank, 0.0) + dur_ms
        entry["iterations"] += iters

        if ev.get("bytes_transferred") is not None:
            bval = float(ev["bytes_transferred"])
            ev_kind = ev.get("bytes_kind") or traffic_kind
            if traffic_kind == "theoretical" or ev_kind == "theoretical":
                entry["theoretical_bytes"] += bval
                entry["has_theoretical_bytes"] = True
                theoretical_total_bytes += bval
                has_theoretical_bytes = True
            else:
                entry["instrumented_bytes"] += bval
                entry["has_instrumented_bytes"] = True
                instrumented_total_bytes += bval
                has_instrumented_bytes = True

        timeline_events.append({
            "symbol": sid,
            "file": f"{ev.get('device', 'cpu')}:rank{rank}",
            "rank": rank,
            "thread": thread,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "duration_ms": round(dur_ms, 4),
        })
        parallel_events.append({
            "stage_id": sid,
            "label": ev.get("label") or sid,
            "rank": rank,
            "thread": thread,
            "device": ev.get("device", "cpu"),
            "gpu_stream": ev.get("gpu_stream"),
            "start_ms": start_ms,
            "end_ms": end_ms,
            "duration_ms": round(dur_ms, 4),
            "iterations": iters,
        })

    stage_nodes = []
    metrics = []
    bottlenecks = []
    iter_counts = []
    mpi_rank_stats = []

    for sid, info in by_stage.items():
        per_rank = {str(r): round(ms, 4) for r, ms in sorted(info["by_rank_ms"].items())}
        rank_vals = [ms for _, ms in sorted(info["by_rank_ms"].items())]
        rank_count = len(rank_vals)
        min_ms = round(min(rank_vals), 4)
        max_ms = round(max(rank_vals), 4)
        avg_ms = round(sum(rank_vals) / rank_count, 4)
        med_rank_ms = round(statistics.median(rank_vals), 4)
        stdev_ms = round(statistics.stdev(rank_vals), 4) if rank_count > 1 else 0.0
        imbalance_ratio = round(max_ms / avg_ms, 4) if avg_ms > 0 else 1.0
        slowest_rank = max(info["by_rank_ms"].items(), key=lambda kv: kv[1])[0]
        fastest_rank = min(info["by_rank_ms"].items(), key=lambda kv: kv[1])[0]

        mpi_rank_stats.append({
            "stage_id": sid,
            "label": info["label"],
            "rank_count": rank_count,
            "min_ms": min_ms,
            "max_ms": max_ms,
            "avg_ms": avg_ms,
            "median_ms": med_rank_ms,
            "stdev_ms": stdev_ms,
            "imbalance_ratio": imbalance_ratio,
            "slowest_rank": slowest_rank,
            "fastest_rank": fastest_rank,
            "per_rank_ms": per_rank,
        })

        # For multi-rank stages, wall time of the stage is governed by max_ms (slowest rank); for single-rank, sum(durations_ms) == max_ms.
        stage_wall_ms = max_ms
        stage_node_id = _slug(f"stage-{run_id}-{sid}")
        region_id = sid if sid in existing_node_ids else stage_node_id
        rank_note = f"，跨 {rank_count} 个 MPI Rank（min={min_ms}/avg={avg_ms}/max={max_ms} ms，不均衡度 {imbalance_ratio}x，最慢 Rank {slowest_rank}）" if rank_count > 1 else ""
        stage_nodes.append({
            "id": stage_node_id,
            "kind": "stage",
            "label": f"插桩阶段: {info['label']} ({stage_wall_ms} ms)",
            "description": f"运行 {run_id} 实测执行 {len(info['durations_ms'])} 条事件，累计迭代 {info['iterations']}，阶段最大耗时 {stage_wall_ms} ms{rank_note}。",
            "status": "observed",
            "probe_status": "measured",
            "source_origin": "actual_probe",
            "evidence_ids": [ev_id],
            "source_refs": [],
            "extensions": {
                "stage_id": sid,
                "iterations": info["iterations"],
                "total_ms": stage_wall_ms,
                "rank_count": rank_count,
                "imbalance_ratio": imbalance_ratio,
            },
        })
        metrics.append({
            "id": _slug(f"metric-{run_id}-stage-{sid}-time"),
            "run_id": run_id,
            "region_id": region_id,
            "name": f"stage_time_{sid}",
            "value": round(stage_wall_ms / 1000.0, 6),
            "unit": "s",
            "scope": f"instrumented stage {sid} ({len(info['durations_ms'])} events, {rank_count} ranks, {info['iterations']} iterations)",
            "method": "ot4sc_stage_probe",
            "quality": "measured",
            "probe_status": "measured",
            "source_origin": "actual_probe",
            "evidence_ids": [ev_id],
            "extensions": {"perf_tier": "tier1", "perf_category": "compute", "tool": "ot4sc_stage_probe", "rank_count": rank_count},
        })
        if rank_count >= 2:
            imb_metric_id = _slug(f"metric-{run_id}-stage-{sid}-imbalance")
            metrics.append({
                "id": imb_metric_id,
                "run_id": run_id,
                "region_id": region_id,
                "name": f"stage_imbalance_{sid}",
                "value": imbalance_ratio,
                "unit": "ratio",
                "scope": f"MPI rank imbalance (max/avg) across {rank_count} ranks in {sid} (slowest=rank{slowest_rank})",
                "method": "ot4sc_stage_probe",
                "quality": "measured",
                "probe_status": "measured",
                "source_origin": "actual_probe",
                "evidence_ids": [ev_id],
                "extensions": {"perf_tier": "tier1", "perf_category": "communication", "tool": "ot4sc_stage_probe", "rank_count": rank_count},
            })
            if imbalance_ratio >= 1.15:
                bottlenecks.append({
                    "id": _slug(f"bn-imbalance-{run_id}-{sid}"),
                    "region_id": region_id,
                    "category": "load_imbalance",
                    "severity": "high" if imbalance_ratio >= 1.35 else "medium",
                    "summary": f"阶段 {info['label']} ({sid}) 跨 {rank_count} 个 MPI Rank 存在显著负载不均衡：max={max_ms} ms vs avg={avg_ms} ms（不均衡度 {imbalance_ratio}x，最慢 Rank {slowest_rank}，最快 Rank {fastest_rank}）。",
                    "probe_status": "measured",
                    "source_origin": "actual_probe",
                    "evidence_ids": [ev_id],
                    "idea_ids": [],
                })
        if info["has_instrumented_bytes"]:
            metrics.append({
                "id": _slug(f"metric-{run_id}-stage-{sid}-inst-bytes"),
                "run_id": run_id,
                "region_id": region_id,
                "name": "instrumented_bytes",
                "value": info["instrumented_bytes"],
                "unit": "B",
                "scope": f"software-instrumented payload/access bytes in stage {sid} (NOT hardware DRAM counter)",
                "method": "ot4sc_stage_probe",
                "quality": "measured",
                "probe_status": "measured",
                "source_origin": "actual_probe",
                "evidence_ids": [ev_id],
                "extensions": {"perf_tier": "tier1", "perf_category": "data_transfer", "tool": "ot4sc_stage_probe", "traffic_kind": "instrumented"},
            })
        if info["has_theoretical_bytes"]:
            metrics.append({
                "id": _slug(f"metric-{run_id}-stage-{sid}-theo-bytes"),
                "run_id": run_id,
                "region_id": region_id,
                "name": "theoretical_traffic_bytes",
                "value": info["theoretical_bytes"],
                "unit": "B",
                "scope": f"theoretical analytical byte formula for stage {sid} (NOT measured hardware DRAM traffic)",
                "method": "analytical_formula",
                "quality": "estimated",
                "probe_status": "source_confirmed",
                "source_origin": "theoretical_calculation",
                "evidence_ids": [ev_id],
                "extensions": {"perf_tier": "tier1", "perf_category": "data_transfer", "tool": "analytical_formula", "traffic_kind": "theoretical"},
            })
        iter_counts.append({"symbol": sid, "count": info["iterations"]})

    total_ranks = len(observed_ranks)
    max_imbalance = max((s["imbalance_ratio"] for s in mpi_rank_stats), default=1.0)
    run_entry = {
        "id": run_id,
        "status": "observed",
        "source_revision": data["project"].get("source_revision"),
        "command": command or f"instrumented stage run ({', '.join(p.name for p in source_paths[:3])})",
        "working_directory": str(Path(cwd).resolve()) if cwd else str(workspace),
        "input_hash": None,
        "environment": {"instrumented": True},
        "correctness": "unknown",
        "started_at": _now_iso(),
        "version_role": version_role,
        "run_track": "profiling",
        "parallel_config": {"mpi_ranks": max(1, total_ranks)},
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
        "timeline_events": sorted(timeline_events, key=lambda e: (e["start_ms"], e["rank"]))[:500],
        "parallel_events": sorted(parallel_events, key=lambda e: (e["rank"], e["start_ms"]))[:500],
        "static_vs_dynamic_diff": (data.get("execution_trace") or {}).get("static_vs_dynamic_diff") or {},
        "evidence_ids": [ev_id],
        "extensions": {
            "mpi_rank_stats": mpi_rank_stats,
            "rank_summary": {
                "total_ranks": total_ranks,
                "ranks": sorted(observed_ranks),
                "source_file_count": len(source_paths),
                "max_imbalance_ratio": max_imbalance,
            },
        },
    }

    patch = {
        "runs": [run_entry],
        "evidence": [{
            "id": ev_id,
            "kind": "measurement",
            "source_origin": "actual_probe",
            "locator": rel_trace,
            "scope": f"阶段级插桩与并行事件采集（{len(events)} 条事件，{len(by_stage)} 个阶段，{total_ranks} 个 Rank）",
            "run_id": run_id,
            "artifact_path": rel_trace,
        }],
        "nodes": stage_nodes,
        "metrics": metrics,
        "bottlenecks": bottlenecks,
        "execution_trace": exec_trace_obj,
        "analysis_status": {
            "execution_trace": {
                "status": "measured",
                "summary": f"已导入 {len(events)} 条阶段级/并行事件（{len(by_stage)} 个阶段，{total_ranks} 个 MPI Rank，最大不均衡度 {max_imbalance}x）。",
                "updated_at": _now_iso(),
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)

    # P0-3 strict traffic separation: stage_instrument NEVER writes hardware measured_traffic_bytes!
    if bind_data_object and (has_instrumented_bytes or has_theoretical_bytes):
        dobj = next((d for d in merged.get("data_objects", []) if d["id"] == bind_data_object), None)
        if dobj is None:
            raise ValueError(f"data_object not found for traffic binding: {bind_data_object}")
        if has_instrumented_bytes:
            dobj["instrumented_bytes"] = instrumented_total_bytes
            dobj["instrumented_bytes_status"] = "measured"
        if has_theoretical_bytes:
            dobj["theoretical_bytes"] = theoretical_total_bytes
        if ev_id not in dobj.setdefault("evidence_ids", []):
            dobj["evidence_ids"].append(ev_id)

    errors = validate(merged)
    if errors:
        raise ValueError("Stage trace ingestion failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return {
        "stages": len(by_stage),
        "events": len(events),
        "rank_count": total_ranks,
        "max_imbalance_ratio": max_imbalance,
        "mpi_rank_stats": mpi_rank_stats,
        "instrumented_bytes": instrumented_total_bytes if has_instrumented_bytes else None,
        "theoretical_bytes": theoretical_total_bytes if has_theoretical_bytes else None,
        "total_bytes": (instrumented_total_bytes if has_instrumented_bytes else theoretical_total_bytes) if (has_instrumented_bytes or has_theoretical_bytes) else None,
        "evidence_id": ev_id,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_hdr = sub.add_parser("emit-c-header", help="Generate ot4sc_stage_probe.h for C/C++/OpenMP/MPI stage instrumentation")
    p_hdr.add_argument("--output", type=Path, required=True)

    p_ing = sub.add_parser("ingest", help="Ingest single- or multi-rank stage & parallel JSONL events into analysis.json")
    p_ing.add_argument("--workspace", type=Path, required=True)
    p_ing.add_argument("--run-id", required=True)
    p_ing.add_argument("--input", type=Path, action="append", required=True, help="JSONL/JSON trace file or directory (repeatable for multi-rank logs)")
    p_ing.add_argument("--command")
    p_ing.add_argument("--cwd", type=Path)
    p_ing.add_argument("--version-role", choices=("native", "annotated", "experimental", "optimized"), default="annotated")
    p_ing.add_argument("--version-id")
    p_ing.add_argument("--bind-data-object", help="Optional data_object ID to bind instrumented or theoretical bytes (never hardware DRAM traffic)")
    p_ing.add_argument("--traffic-kind", choices=("instrumented", "theoretical"), default="instrumented", help="Distinguish runtime-instrumented access/transfer bytes vs theoretical formula bytes")

    args = parser.parse_args()
    try:
        if args.cmd == "emit-c-header":
            out = emit_c_stage_probe_header(args.output)
            print(f"PASS: wrote C stage probe header -> {out}")
        elif args.cmd == "ingest":
            trace_arg = args.input[0] if len(args.input) == 1 else args.input
            res = ingest_stage_trace(
                args.workspace, args.run_id, trace_arg,
                command=args.command, cwd=args.cwd,
                version_role=args.version_role, version_id=args.version_id,
                bind_data_object=args.bind_data_object,
                traffic_kind=args.traffic_kind,
            )
            print(
                f"PASS: ingested {res['events']} events across {res['stages']} stages "
                f"(ranks={res['rank_count']}, max_imbalance={res['max_imbalance_ratio']}x, "
                f"instrumented_bytes={res['instrumented_bytes']}, theoretical_bytes={res['theoretical_bytes']})"
            )
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Stage instrumentation failed: {exc}\n")


if __name__ == "__main__":
    main()
