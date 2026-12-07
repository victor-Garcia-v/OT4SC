"""Performance modeling, hotspot attribution, honest Roofline computation, and bottleneck-to-idea diagnosis (Task 11)."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import re

from analysis_io import atomic_write_json, load_analysis
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"bn-{cleaned or 'item'}"


def compute_hotspots(data, run_id=None):
    """Rank measured region/stage timing metrics by share of total time."""
    metrics = [
        m for m in data.get("metrics", [])
        if m.get("quality") == "measured" and m.get("value") is not None
        and (run_id is None or m.get("run_id") == run_id)
    ]
    time_metrics = [
        m for m in metrics
        if m.get("unit") in ("s", "ms") and (
            m.get("region_id") is not None or m.get("name") in ("compute_time", "data_transfer_time", "comm_time", "io_time", "wall_time")
        )
    ]
    def _to_sec(m):
        return m["value"] / 1000.0 if m["unit"] == "ms" else m["value"]

    wall_candidates = [_to_sec(m) for m in time_metrics if m.get("name") == "wall_time" and m.get("region_id") is None]
    region_times = [m for m in time_metrics if not (m.get("name") == "wall_time" and m.get("region_id") is None)]
    total_s = wall_candidates[0] if wall_candidates else sum(_to_sec(m) for m in region_times)

    hotspots = []
    for m in sorted(region_times, key=_to_sec, reverse=True):
        sec = _to_sec(m)
        share = round((sec / total_s) * 100.0, 2) if total_s and total_s > 0 else None
        hotspots.append({
            "metric_id": m["id"],
            "run_id": m.get("run_id"),
            "region_id": m.get("region_id"),
            "name": m["name"],
            "seconds": round(sec, 6),
            "share_pct": share,
            "evidence_ids": list(m.get("evidence_ids") or []),
        })
    return {"total_s": round(total_s, 6) if total_s else None, "hotspots": hotspots}


def compute_roofline(data, run_id=None, precision=None, memory_level=None):
    """Compute honest Roofline model; refuses to fabricate a performance point when required measured inputs are missing."""
    hw = data.get("hardware") or {}
    existing = dict(hw.get("roofline") or {})

    theo_peak = existing.get("theoretical_peak_gflops")
    theo_bw = existing.get("theoretical_bandwidth_gbs")
    meas_peak = existing.get("measured_peak_gflops")
    meas_bw = existing.get("measured_bandwidth_gbs")

    # Look up measured hardware bounds from hardware.probing if not yet copied
    for item in hw.get("probing", []):
        if item.get("value") is None or not isinstance(item.get("value"), (int, float)):
            continue
        if item.get("probe_status") not in ("probed", "measured"):
            continue
        if item.get("category") == "compute_bench" and meas_peak is None:
            meas_peak = float(item["value"])
        elif item.get("category") == "bandwidth_bench" and meas_bw is None:
            meas_bw = float(item["value"])

    # Look up measured application FLOP, Bytes, and wall time from metrics
    meas_metrics = [
        m for m in data.get("metrics", [])
        if m.get("quality") == "measured" and m.get("value") is not None
        and (run_id is None or m.get("run_id") == run_id)
    ]
    flops = next((m["value"] for m in meas_metrics if m["name"].lower() in ("flops", "fp_ops", "total_flops")), None)
    app_gflops = next((m["value"] for m in meas_metrics if m["name"].lower() in ("app_gflops", "gflops", "achieved_gflops")), None)
    # Only accept hardware-counter DRAM/HBM traffic for Roofline (never theoretical or software-instrumented transfer counts)
    dram_bytes = next(
        (m["value"] for m in meas_metrics if m["name"].lower() in ("dram_bytes", "memory_bytes", "hbm_bytes", "dram_traffic_bytes")),
        None,
    )
    wall_s = next((m["value"] for m in meas_metrics if m["name"].lower() == "wall_time" and m["value"] > 0), None)
    ai = next((m["value"] for m in meas_metrics if m["name"].lower() in ("arithmetic_intensity", "ai")), None)

    if app_gflops is None and flops is not None and wall_s:
        app_gflops = round((flops / wall_s) / 1e9, 4)
    if ai is None and flops is not None and dram_bytes and dram_bytes > 0:
        ai = round(flops / dram_bytes, 4)

    ridge = None
    bound_cls = None
    status = "insufficient_data"
    notes_parts = []

    if meas_peak and meas_bw and meas_bw > 0:
        ridge = round(meas_peak / meas_bw, 4)
    else:
        notes_parts.append("缺少硬件实测峰值算力或实测内存带宽")

    if app_gflops is not None and ai is not None and ridge is not None:
        attainable = min(meas_peak, meas_bw * ai)
        bound_cls = "memory_bound" if ai < ridge else "compute_bound"
        util_pct = round((app_gflops / attainable) * 100.0, 2) if attainable > 0 else None
        status = "measured"
        notes_parts.append(
            f"Roofline 实测点已生成：I={ai} FLOP/Byte，P={app_gflops} GFLOP/s，拐点={ridge} FLOP/Byte，瓶颈={bound_cls}，达标率={util_pct}%。"
        )
    else:
        if app_gflops is None or ai is None:
            notes_parts.append("缺少程序实测浮点性能或实测数据流量（算术强度），不生成 Roofline 实测性能点")

    return {
        "theoretical_peak_gflops": theo_peak,
        "theoretical_bandwidth_gbs": theo_bw,
        "measured_peak_gflops": meas_peak,
        "measured_bandwidth_gbs": meas_bw,
        "app_gflops": app_gflops,
        "app_arithmetic_intensity": ai,
        "ridge_point_measured": ridge,
        "bound_classification": bound_cls,
        "precision": precision or existing.get("precision"),
        "memory_level": memory_level or existing.get("memory_level"),
        "status": status,
        "notes": "；".join(notes_parts),
    }


def analyze_performance_model(workspace, run_id=None, precision=None, memory_level=None, push_to_ideas=False):
    """Run hotspot ranking, honest Roofline modeling, and evidence-backed bottleneck diagnosis."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)
    now_iso = _now_iso()

    hotspots = compute_hotspots(data, run_id=run_id)
    roofline = compute_roofline(data, run_id=run_id, precision=precision, memory_level=memory_level)

    bottlenecks = []
    ideas = []
    meas_metrics = [
        m for m in data.get("metrics", [])
        if m.get("quality") == "measured" and m.get("value") is not None
        and (run_id is None or m.get("run_id") == run_id)
    ]

    # 1. Roofline-backed diagnosis
    if roofline["status"] == "measured" and roofline["bound_classification"]:
        cat = "memory" if roofline["bound_classification"] == "memory_bound" else "compute"
        ev_ids = sorted({ev for m in meas_metrics for ev in m.get("evidence_ids", [])})
        bn_id = _slug(f"bn-roofline-{run_id or 'global'}")
        idea_ids = []
        if push_to_ideas:
            iid = _slug(f"idea-from-{bn_id}")
            idea_ids.append(iid)
            ideas.append({
                "id": iid,
                "title": "提升访存局部性与缓存复用（Roofline 访存受限）" if cat == "memory" else "向量化/算力吞吐优化（Roofline 计算受限）",
                "description": roofline["notes"],
                "hypothesis": "通过缓存分块/数据布局重组减少 DRAM 流量，提升算术强度（待验证假设）。" if cat == "memory" else "通过 SIMD 向量化、循环展开或 FMA 提升有效算力利用率（待验证假设）。",
                "source_type": "perf_bottleneck",
                "author": "OT4SC-perf-model",
                "category": cat,
                "expected_effect": "待实测验证（假设）",
                "priority": "high",
                "source_origin": "actual_probe",
                "status": "to_verify",
                "user_decision": "pending",
                "evidence_ids": ev_ids,
                "created_at": now_iso,
                "updated_at": now_iso,
            })
        bottlenecks.append({
            "id": bn_id,
            "region_id": None,
            "category": cat,
            "severity": "high",
            "summary": roofline["notes"],
            "probe_status": "measured",
            "source_origin": "actual_probe",
            "evidence_ids": ev_ids,
            "idea_ids": idea_ids,
        })

    # 2. Cache hit rate / IPC / data transfer ratio diagnostics
    for m in meas_metrics:
        lname = m["name"].lower()
        if lname in ("cache_hit_rate", "llc_hit_rate", "l1d_hit_rate") and m["unit"] == "%" and m["value"] < 85.0:
            bn_id = _slug(f"bn-cache-{m['id']}")
            idea_ids = []
            if push_to_ideas:
                iid = _slug(f"idea-from-{bn_id}")
                idea_ids.append(iid)
                ideas.append({
                    "id": iid,
                    "title": f"优化 {m['name']} 缓存命中率（当前 {m['value']}%）",
                    "hypothesis": "采用循环分块（Loop Tiling）或 AoS→SoA 布局调整提高缓存行利用率（待验证假设）。",
                    "source_type": "perf_bottleneck",
                    "author": "OT4SC-perf-model",
                    "category": "memory",
                    "target_region_ids": [m["region_id"]] if m.get("region_id") else [],
                    "expected_effect": "降低缓存未命中并减少访存等待（待验证假设）",
                    "priority": "high",
                    "source_origin": "actual_probe",
                    "status": "to_verify",
                    "user_decision": "pending",
                    "evidence_ids": list(m.get("evidence_ids") or []),
                    "created_at": now_iso,
                    "updated_at": now_iso,
                })
            bottlenecks.append({
                "id": bn_id,
                "region_id": m.get("region_id"),
                "category": "memory",
                "severity": "high",
                "summary": f"实测 {m['name']} 仅为 {m['value']}%（低于 85% 阈值），提示存在缓存局部性瓶颈。",
                "probe_status": "measured",
                "source_origin": "actual_probe",
                "evidence_ids": list(m.get("evidence_ids") or []),
                "idea_ids": idea_ids,
            })
        elif lname in ("data_transfer_time", "comm_time") and hotspots["total_s"]:
            sec = m["value"] / 1000.0 if m["unit"] == "ms" else m["value"]
            pct = (sec / hotspots["total_s"]) * 100.0
            if pct >= 15.0:
                bn_id = _slug(f"bn-comm-{m['id']}")
                bottlenecks.append({
                    "id": bn_id,
                    "region_id": m.get("region_id"),
                    "category": "communication",
                    "severity": "high" if pct >= 30.0 else "medium",
                    "summary": f"实测 {m['name']} 占总耗时 {pct:.1f}%（{sec:.4f}s / {hotspots['total_s']:.4f}s），数据搬运/通信开销显著。",
                    "probe_status": "measured",
                    "source_origin": "actual_probe",
                    "evidence_ids": list(m.get("evidence_ids") or []),
                    "idea_ids": [],
                })

    patch = {
        "hardware": {
            "roofline": roofline,
            "roofline_status": roofline["status"],
        },
        "bottlenecks": bottlenecks,
        "optimization_ideas": ideas,
        "analysis_status": {
            "performance": {
                "status": "measured" if meas_metrics else "not_probed",
                "summary": f"识别 {len(hotspots['hotspots'])} 项实测热点，诊断 {len(bottlenecks)} 项瓶颈。",
                "updated_at": now_iso,
            },
            "roofline": {
                "status": roofline["status"],
                "summary": roofline["notes"],
                "updated_at": now_iso,
            },
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Performance model failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)

    perf_dir = Path(cfg["paths"]["performance_root"]).resolve() if cfg else (workspace / "performance")
    summary = {"analyzed_at": now_iso, "hotspots": hotspots, "roofline": roofline, "bottleneck_count": len(bottlenecks), "ideas_pushed": len(ideas)}
    atomic_write_json(perf_dir / "perf-model.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--run-id", help="Optional run ID to scope modeling")
    parser.add_argument("--precision", help="Floating-point precision (e.g. FP64, FP32)")
    parser.add_argument("--memory-level", help="Memory hierarchy level (e.g. DRAM, HBM, L3)")
    parser.add_argument("--push-to-ideas", action="store_true", help="Export diagnosed bottlenecks to optimization_ideas")
    args = parser.parse_args()
    try:
        res = analyze_performance_model(
            args.workspace, run_id=args.run_id, precision=args.precision,
            memory_level=args.memory_level, push_to_ideas=args.push_to_ideas,
        )
        print(f"PASS: roofline={res['roofline']['status']}, bottlenecks={res['bottleneck_count']}, ideas_pushed={res['ideas_pushed']}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Perf modeling failed: {exc}\n")


if __name__ == "__main__":
    main()
