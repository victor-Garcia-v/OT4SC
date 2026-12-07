"""Parse Tier 1/2/3 perf profiling outputs (perf stat or structured JSON) into analysis.json."""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import shutil

from analysis_io import atomic_write_json, decode_source_bytes, load_analysis
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate

VALID_TIERS = ("tier1", "tier2", "tier3")

EVENT_META = {
    "task-clock": ("ms", "sw_event"),
    "context-switches": ("count", "sw_event"),
    "cpu-migrations": ("count", "sw_event"),
    "page-faults": ("count", "sw_event"),
    "cycles": ("count", "hw_event"),
    "instructions": ("count", "hw_event"),
    "branches": ("count", "hw_event"),
    "branch-misses": ("count", "hw_event"),
    "cache-references": ("count", "cache"),
    "cache-misses": ("count", "cache"),
    "L1-dcache-loads": ("count", "cache"),
    "L1-dcache-load-misses": ("count", "cache"),
    "LLC-loads": ("count", "cache"),
    "LLC-load-misses": ("count", "cache"),
    "dTLB-loads": ("count", "cache"),
    "dTLB-load-misses": ("count", "cache"),
}

ELAPSED_RE = re.compile(
    r"^\s*([0-9][0-9,\.]*)(?:\s+\+-\s+[0-9,\.]+)?\s+seconds\s+time\s+elapsed", re.I
)
STAT_LINE_RE = re.compile(
    r"^\s*([0-9][0-9,\.]*)\s+(?:msec\s+)?([A-Za-z][A-Za-z0-9_.:/-]*)(?:\s+(?:#.*|\(\s*\+-.*))?$"
)
CSV_LINE_RE = re.compile(r"^\s*(?:[0-9]+(?:\.[0-9]+)?|<[^>]+>),[^,]*,[A-Za-z][A-Za-z0-9_.:/-]*")


def _normalize_event_name(raw_event):
    name = raw_event.split(":", 1)[0].strip()
    # Normalize hybrid CPU / ARM PMU syntax like cpu_core/cycles/ -> cycles
    if "/" in name:
        inner = name.strip("/").split("/", 1)[1].strip("/")
        if inner:
            return inner
    return name


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"m-{cleaned or 'item'}"


def _parse_number(raw):
    value = float(raw.replace(",", "").strip())
    if not math.isfinite(value):
        raise ValueError(f"Non-finite metric value: {raw}")
    return value


UNPROBED_LINE_RE = re.compile(
    r"^\s*<(not supported|not counted)>\s+([A-Za-z][A-Za-z0-9_.:/-]*)", re.I
)
UNPROBED_QUALITIES = {"not_probed", "probe_failed", "unverified"}


def parse_perf_stat(text, include_unprobed=False):
    """Parse Linux perf stat text or CSV (-x ,) output; optionally record unsupported events as null."""
    raw_events = {}
    unprobed_events = {}
    elapsed = None

    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    looks_csv = any(CSV_LINE_RE.match(line) for line in lines)

    if looks_csv:
        for row in csv.reader(lines):
            if len(row) < 3:
                continue
            val_str, unit_str, event = row[0].strip(), row[1].strip(), row[2].strip()
            event_name = _normalize_event_name(event)
            unit, category = EVENT_META.get(event_name, (unit_str or "count", "hw_event"))
            if not val_str or val_str.startswith("<"):
                if include_unprobed and val_str.startswith("<"):
                    unprobed_events[event_name] = (unit, category, val_str)
                continue
            try:
                value = _parse_number(val_str)
            except ValueError:
                continue
            raw_events[event_name] = (value, unit, category)
    else:
        for line in lines:
            if "<not supported>" in line or "<not counted>" in line:
                if include_unprobed:
                    m_unp = UNPROBED_LINE_RE.match(line)
                    if m_unp:
                        reason, raw_ev = m_unp.group(1), m_unp.group(2)
                        ev_name = _normalize_event_name(raw_ev)
                        unit, category = EVENT_META.get(ev_name, ("count", "hw_event"))
                        unprobed_events[ev_name] = (unit, category, f"<{reason}>")
                continue
            m_elapsed = ELAPSED_RE.match(line)
            if m_elapsed:
                elapsed = _parse_number(m_elapsed.group(1))
                continue
            m_stat = STAT_LINE_RE.match(line)
            if m_stat:
                value = _parse_number(m_stat.group(1))
                event_name = _normalize_event_name(m_stat.group(2))
                if event_name in ("seconds", "user", "sys"):
                    continue
                unit, category = EVENT_META.get(event_name, ("count", "hw_event"))
                raw_events[event_name] = (value, unit, category)

    records = []
    if elapsed is not None:
        records.append({"name": "wall_time", "value": elapsed, "unit": "s", "category": "wall_time"})
    for name, (value, unit, category) in raw_events.items():
        records.append({"name": name, "value": value, "unit": unit, "category": category})
    for name, (unit, category, reason) in unprobed_events.items():
        if name not in raw_events:
            records.append({
                "name": name, "value": None, "unit": unit, "category": category,
                "quality": "probe_failed", "probe_status": "probe_failed",
                "scope_note": f"perf stat returned {reason}",
            })

    # Derived microarchitecture & cache hit-rate metrics (only when denominators > 0).
    def _val(key):
        return raw_events[key][0] if key in raw_events else None

    cycles, instr = _val("cycles"), _val("instructions")
    if cycles and cycles > 0 and instr is not None:
        records.append({"name": "IPC", "value": round(instr / cycles, 4), "unit": "insn/cycle", "category": "hw_event"})

    for total_key, miss_key, hit_name in (
        ("cache-references", "cache-misses", "cache_hit_rate"),
        ("L1-dcache-loads", "L1-dcache-load-misses", "L1d_hit_rate"),
        ("LLC-loads", "LLC-load-misses", "LLC_hit_rate"),
        ("dTLB-loads", "dTLB-load-misses", "dTLB_hit_rate"),
    ):
        total, misses = _val(total_key), _val(miss_key)
        if total and total > 0 and misses is not None:
            hit_pct = max(0.0, min(100.0, (1.0 - misses / total) * 100.0))
            records.append({"name": hit_name, "value": round(hit_pct, 2), "unit": "%", "category": "cache"})

    branches, b_misses = _val("branches"), _val("branch-misses")
    if branches and branches > 0 and b_misses is not None:
        miss_pct = max(0.0, min(100.0, (b_misses / branches) * 100.0))
        records.append({"name": "branch_miss_rate", "value": round(miss_pct, 2), "unit": "%", "category": "hw_event"})

    return records


def _archive_perf_file(workspace, run_id, input_path):
    workspace = Path(workspace).resolve()
    input_path = Path(input_path).resolve()
    if input_path.is_relative_to(workspace):
        return input_path.relative_to(workspace).as_posix()
    cfg = load_project_config(workspace)
    perf_base = Path(cfg["paths"]["performance_root"]).resolve() if cfg else (workspace / "perf")
    target_dir = perf_base / run_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / input_path.name
    shutil.copyfile(input_path, target)
    if target.is_relative_to(workspace):
        return target.relative_to(workspace).as_posix()
    return f"performance/{run_id}/{input_path.name}"


def ingest_perf(workspace, run_id, input_file, tier="tier2", fmt="auto",
                region_id=None, scope=None, tool=None, quality="measured",
                record_unprobed=False):
    if tier not in VALID_TIERS:
        raise ValueError(f"tier must be one of {VALID_TIERS}")
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    input_path = Path(input_file).resolve()
    if not input_path.is_file():
        raise FileNotFoundError(f"Perf output file not found: {input_path}")

    data = load_analysis(analysis_path)
    run = next((item for item in data["runs"] if item["id"] == run_id), None)
    if run is None:
        raise ValueError(f"Run not found in analysis.json: {run_id}")

    rel_artifact = _archive_perf_file(workspace, run_id, input_path)
    raw_bytes = input_path.read_bytes()
    text, _ = decode_source_bytes(raw_bytes)

    detected_fmt = fmt
    if detected_fmt == "auto":
        detected_fmt = "json" if input_path.suffix.lower() == ".json" else "perf-stat"

    if detected_fmt == "json":
        def _reject_const(v):
            raise ValueError(f"Non-finite JSON number: {v}")
        payload = json.loads(text, parse_constant=_reject_const)
        records = payload.get("metrics", [])
        if not isinstance(records, list) or not records:
            raise ValueError("JSON perf input must contain a non-empty 'metrics' array")
        tool_name = tool or payload.get("tool") or "profiler"
        default_scope = scope or payload.get("scope") or f"{run_id} ({tier})"
    elif detected_fmt == "perf-stat":
        records = parse_perf_stat(text, include_unprobed=record_unprobed)
        if not records:
            raise ValueError(f"No valid perf stat counters found in {input_path.name}")
        tool_name = tool or "perf stat"
        default_scope = scope or f"{run_id} perf stat ({tier})"
    else:
        raise ValueError(f"Unsupported format: {detected_fmt}")

    ev_id = _slug(f"ev-perf-{run_id}-{tier}-{input_path.stem}")
    evidence_entry = {
        "id": ev_id,
        "kind": "measurement",
        "source_origin": "actual_probe",
        "locator": rel_artifact,
        "scope": default_scope,
        "run_id": run_id,
        "artifact_path": rel_artifact,
        "extensions": {"perf_tier": tier, "tool": tool_name},
    }

    new_metrics = []
    for rec in records:
        name = rec["name"]
        rec_quality = rec.get("quality", quality)
        raw_val = rec.get("value")
        if raw_val is None:
            if rec_quality not in UNPROBED_QUALITIES:
                rec_quality = "not_probed"
            value = None
            p_status = rec.get("probe_status") or rec_quality
        else:
            value = float(raw_val)
            if not math.isfinite(value):
                raise ValueError(f"Non-finite metric value for {name}")
            p_status = rec.get("probe_status") or ("measured" if rec_quality == "measured" else "unverified")
        rec_region = rec.get("region_id", region_id)
        region_part = f"-{rec_region}" if rec_region else ""
        metric_id = _slug(f"metric-{run_id}-{tier}{region_part}-{name}")
        category = rec.get("category") or ("compute" if tier == "tier1" else "hw_event" if tier == "tier2" else "full_probe")
        rec_scope = rec.get("scope", default_scope)
        if rec.get("scope_note"):
            rec_scope = f"{rec_scope} ({rec['scope_note']})"
        new_metrics.append({
            "id": metric_id,
            "run_id": run_id,
            "region_id": rec_region,
            "name": name,
            "value": value,
            "unit": rec.get("unit", "count"),
            "scope": rec_scope,
            "method": rec.get("method", tool_name),
            "quality": rec_quality,
            "probe_status": p_status,
            "source_origin": rec.get("source_origin", "actual_probe" if rec_quality != "estimated" else "theoretical_calculation"),
            "evidence_ids": [ev_id],
            "extensions": {
                "perf_tier": rec.get("tier", tier),
                "perf_category": category,
                "tool": tool_name,
                "artifact": rel_artifact,
            },
        })

    merged = merge_analysis(
        data,
        {"evidence": [evidence_entry], "metrics": new_metrics},
        update_existing=True,
    )
    target_run = next(item for item in merged["runs"] if item["id"] == run_id)
    perf_list = list(target_run.get("perf_artifacts", []))
    if rel_artifact not in perf_list:
        perf_list.append(rel_artifact)
    target_run["perf_artifacts"] = perf_list

    errors = validate(merged)
    if errors:
        raise ValueError("Ingested perf data failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return len(new_metrics), rel_artifact, ev_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Analysis workspace containing analysis.json")
    parser.add_argument("--run-id", required=True, help="Executed run ID in analysis.json")
    parser.add_argument("--input", type=Path, required=True, help="Perf output file (perf stat text/CSV or JSON)")
    parser.add_argument("--tier", choices=VALID_TIERS, default="tier2", help="Profiling tier: tier1/tier2/tier3")
    parser.add_argument("--format", choices=("auto", "perf-stat", "json"), default="auto")
    parser.add_argument("--region-id", help="Optional node ID this measurement applies to")
    parser.add_argument("--scope", help="Optional measurement scope description")
    parser.add_argument("--tool", help="Optional profiler tool name")
    parser.add_argument("--record-unprobed", action="store_true", help="Record <not supported>/<not counted> perf stat counters with null value and probe_failed status")
    args = parser.parse_args()
    try:
        count, artifact, ev_id = ingest_perf(
            args.workspace, args.run_id, args.input,
            tier=args.tier, fmt=args.format, region_id=args.region_id,
            scope=args.scope, tool=args.tool, record_unprobed=args.record_unprobed,
        )
        print(f"PASS: ingested {count} {args.tier} metrics from {artifact} (evidence={ev_id})")
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        parser.exit(1, f"Perf ingest failed: {exc}\n")


if __name__ == "__main__":
    main()
