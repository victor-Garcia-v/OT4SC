"""Validate schema (v1.0 & v2.0), entity references, unprobed null rules, source origins, secrets and source hashes."""
import argparse
from datetime import datetime
import math
from pathlib import Path
import re

from analysis_io import inspect_source, load_analysis, validate_relative_source_path

COLLECTIONS = (
    "evidence", "sources", "nodes", "edges", "data_objects", "claims",
    "runs", "metrics", "experiments", "gaps",
)
V2_ID_COLLECTIONS = ("versions", "optimization_ideas", "bottlenecks")
NODE_ONLY_RELATIONS = {"implements", "possible_call", "observed_call", "precedes"}
DATA_ACCESS_RELATIONS = {"reads", "writes", "updates"}
UNPROBED_QUALITIES = {"not_probed", "probe_failed", "unverified"}
UNPROBED_STATUSES = {"not_probed", "probe_failed", "unverified", "insufficient_data"}
NON_ACTUAL_ORIGINS = {"theoretical_calculation", "ai_hypothesis"}
PROBED_STATUSES = {"probed", "measured"}

STATUS_LABELS = {
    "probed": "已探测",
    "measured": "已测量",
    "not_probed": "未探测",
    "probe_failed": "探测失败",
    "unverified": "未查证",
    "source_confirmed": "源码已确认",
    "insufficient_data": "数据不足，不生成",
}

SOURCE_ORIGIN_LABELS = {
    "official_doc": "官方资料",
    "user_input": "用户输入",
    "source_analysis": "源码分析",
    "actual_probe": "实际探测",
    "theoretical_calculation": "理论计算",
    "ai_hypothesis": "AI 假设",
}

SECRET_KEY_RE = re.compile(
    r"(?:^|_)(?:api[_-]?key|secret|token|password|passwd|private[_-]?key|credential|auth(?:orization)?)(?:$|_)",
    re.IGNORECASE,
)
SECRET_VALUE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._-]{16,})"
)
REDACTED_MARKERS = {"", "<redacted>", "[redacted]", "***", "redacted", "masked"}


def schema_path():
    base = Path(__file__).resolve().parent.parent
    for candidate in (base / "schemas/analysis.schema.json", base / "references/analysis.schema.json"):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Bundled analysis.schema.json not found")


def _is_valid_rfc3339(value):
    if not isinstance(value, str) or ("T" not in value and "t" not in value):
        return False
    normalized = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _check_secrets(location, mapping, errors):
    if not isinstance(mapping, dict):
        return
    for key, value in mapping.items():
        text = str(value) if value is not None else ""
        if SECRET_KEY_RE.search(str(key)) and text.strip().lower() not in REDACTED_MARKERS:
            errors.append(f"{location}.{key}: potential secret value must be redacted")
        elif SECRET_VALUE_RE.search(text):
            errors.append(f"{location}.{key}: value matches credential pattern")


def validate(data, source_root=None):
    try:
        import jsonschema
    except ImportError as exc:
        raise RuntimeError("Install validator dependency: python -m pip install 'jsonschema>=4.18,<5'") from exc
    validator = jsonschema.Draft202012Validator(
        load_analysis(schema_path()), format_checker=jsonschema.FormatChecker()
    )
    errors = [f"{'/'.join(map(str, error.absolute_path)) or '$'}: {error.message}"
              for error in validator.iter_errors(data)]
    if errors:
        return errors

    groups = {key: {item["id"]: item for item in data[key]} for key in COLLECTIONS}
    for key in V2_ID_COLLECTIONS:
        groups[key] = {item["id"]: item for item in data.get(key, [])}

    all_ids = {data["project"]["id"]}
    for key in COLLECTIONS + V2_ID_COLLECTIONS:
        for item in data.get(key, []):
            identity = item["id"]
            if identity in all_ids:
                errors.append(f"Duplicate entity id: {identity}")
            all_ids.add(identity)

    hardware = data.get("hardware") or {}
    for hw_bucket in ("research", "probing"):
        for item in hardware.get(hw_bucket, []):
            identity = item["id"]
            if identity in all_ids:
                errors.append(f"Duplicate entity id: {identity}")
            all_ids.add(identity)

    background = data.get("background") or {}
    for bg_bucket in ("figures", "references"):
        for item in background.get(bg_bucket, []):
            identity = item["id"]
            if identity in all_ids:
                errors.append(f"Duplicate entity id: {identity}")
            all_ids.add(identity)

    _check_secrets("project.environment", data["project"].get("environment"), errors)
    _check_secrets("project.commands", data["project"].get("commands"), errors)

    def _check_rel_path(location, value):
        if value is None:
            return
        try:
            validate_relative_source_path(value)
        except ValueError as exc:
            errors.append(f"{location}: {exc}")

    _check_rel_path("project.problem_rules_doc", data["project"].get("problem_rules_doc"))
    native_baseline = data["project"].get("native_baseline")
    if native_baseline is not None:
        if not native_baseline.get("immutable"):
            errors.append("project.native_baseline.immutable: native baseline must remain immutable (true)")
        _check_rel_path("project.native_baseline.workspace_path", native_baseline.get("workspace_path"))
        _check_rel_path("project.native_baseline.manifest_path", native_baseline.get("manifest_path"))

    def refs(item, field, allowed, label=None):
        values = item.get(field, [])
        if not isinstance(values, list):
            values = [values]
        owner = label or item.get("id", "<item>")
        for value in values:
            if value is not None and value not in allowed:
                errors.append(f"{owner}.{field}: unknown reference {value}")

    for key in COLLECTIONS:
        for item in data[key]:
            refs(item, "evidence_ids", groups["evidence"])
            refs(item, "source_refs", groups["sources"])
            if "status" in item and key in ("nodes", "edges", "claims", "data_objects"):
                if item["status"] == "observed" and not item["evidence_ids"]:
                    errors.append(f"{item['id']}: observed assertion requires evidence")

    for node in data["nodes"]:
        if node["kind"] == "stage" and node["status"] == "observed":
            ev_list = [groups["evidence"].get(identity, {}) for identity in node["evidence_ids"]]
            if not any(ev.get("kind") in ("runtime", "measurement") for ev in ev_list):
                errors.append(f"{node['id']}: observed stage node requires runtime or measurement evidence")

    for evidence in data["evidence"]:
        if "source_ref" in evidence:
            refs(evidence, "source_ref", groups["sources"])
        if "run_id" in evidence:
            refs(evidence, "run_id", groups["runs"])
        if evidence["kind"] == "source" and "source_ref" not in evidence:
            errors.append(f"{evidence['id']}: source evidence requires source_ref")
        if evidence["kind"] in ("runtime", "measurement"):
            run = groups["runs"].get(evidence.get("run_id"))
            if not run or run["status"] == "planned":
                errors.append(f"{evidence['id']}: runtime evidence requires an executed run")
        if "artifact_path" in evidence:
            _check_rel_path(f"{evidence['id']}.artifact_path", evidence["artifact_path"])

    for run in data["runs"]:
        if "started_at" in run and not _is_valid_rfc3339(run["started_at"]):
            errors.append(f"{run['id']}.started_at: must be a valid RFC 3339 date-time with timezone")
        if "version_id" in run:
            refs(run, "version_id", groups["versions"])
        _check_secrets(f"{run['id']}.environment", run.get("environment"), errors)
        if SECRET_VALUE_RE.search(run["command"]):
            errors.append(f"{run['id']}.command: command matches credential pattern")
        for idx, perf_file in enumerate(run.get("perf_artifacts", [])):
            _check_rel_path(f"{run['id']}.perf_artifacts[{idx}]", perf_file)
        if run.get("version_role") == "native" and native_baseline:
            native_rev = native_baseline.get("source_revision")
            if native_rev and run.get("source_revision") and run["source_revision"] != native_rev:
                errors.append(
                    f"{run['id']}: native run source_revision ({run['source_revision']}) "
                    f"does not match project.native_baseline.source_revision ({native_rev})"
                )

    endpoints = groups["nodes"] | groups["data_objects"]
    for edge in data["edges"]:
        refs(edge, "from", endpoints)
        refs(edge, "to", endpoints)
        if "run_id" in edge:
            refs(edge, "run_id", groups["runs"])
        if edge["relation"] in NODE_ONLY_RELATIONS:
            if edge["from"] in groups["data_objects"] or edge["to"] in groups["data_objects"]:
                errors.append(f"{edge['id']}: relation {edge['relation']} requires node endpoints")
        if edge["relation"] in DATA_ACCESS_RELATIONS:
            if edge["from"] not in groups["nodes"] or edge["to"] not in groups["data_objects"]:
                errors.append(f"{edge['id']}: relation {edge['relation']} must connect node -> data_object")
        if edge["relation"] == "observed_call":
            runtime = [groups["evidence"].get(identity, {}) for identity in edge["evidence_ids"]]
            if edge["status"] != "observed" or not edge.get("run_id") or not any(
                ev.get("kind") in ("runtime", "measurement") and ev.get("run_id") == edge.get("run_id")
                for ev in runtime
            ):
                errors.append(f"{edge['id']}: observed_call requires observed status and matching runtime evidence/run")

    for source in data["sources"]:
        if source["end_line"] < source["start_line"]:
            errors.append(f"{source['id']}: end_line precedes start_line")
        try:
            validate_relative_source_path(source["path"])
            if source_root:
                inspected = inspect_source(source_root, source)
                if inspected["state"] == "stale":
                    hint = " (CRLF/LF line-ending difference only)" if inspected.get("line_ending_mismatch") else ""
                    errors.append(f"{source['id']}: source hash mismatch (stale mapping){hint}")
        except (OSError, ValueError, UnicodeError) as exc:
            errors.append(f"{source['id']}: {exc}")

    for metric in data["metrics"]:
        if metric["run_id"] is not None:
            refs(metric, "run_id", groups["runs"])
        refs(metric, "region_id", groups["nodes"])
        quality = metric["quality"]
        val = metric["value"]
        origin = metric.get("source_origin")
        p_status = metric.get("probe_status")

        if quality in UNPROBED_QUALITIES or p_status in UNPROBED_STATUSES:
            if val is not None:
                errors.append(
                    f"{metric['id']}: unprobed/unverified/failed metric must have null value, not {val!r}"
                )
        else:
            if val is None:
                errors.append(f"{metric['id']}: {quality} metric must have a finite numeric value")
            elif not math.isfinite(val):
                errors.append(f"{metric['id']}: metric must be finite")

        if quality == "measured":
            if origin in NON_ACTUAL_ORIGINS:
                errors.append(
                    f"{metric['id']}: measured metric cannot have source_origin={origin}"
                )
            run = groups["runs"].get(metric["run_id"])
            evidence = [groups["evidence"].get(identity, {}) for identity in metric["evidence_ids"]]
            if not run or run["status"] == "planned" or not any(
                ev.get("kind") == "measurement" and ev.get("run_id") == metric["run_id"] for ev in evidence
            ):
                errors.append(f"{metric['id']}: measured metric requires matching measurement evidence and executed run")

        if p_status in PROBED_STATUSES and origin in NON_ACTUAL_ORIGINS:
            errors.append(
                f"{metric['id']}: probe_status={p_status} cannot use source_origin={origin}"
            )

    for experiment in data["experiments"]:
        refs(experiment, "baseline_run_ids", groups["runs"])
        refs(experiment, "candidate_run_ids", groups["runs"])
        if experiment.get("parent_version_id") is not None:
            refs(experiment, "parent_version_id", groups["versions"])
        if experiment.get("candidate_version_id") is not None:
            refs(experiment, "candidate_version_id", groups["versions"])
        if "idea_id" in experiment:
            refs(experiment, "idea_id", groups["optimization_ideas"])
        for idx, ref_path in enumerate(experiment.get("perf_profile_refs", [])):
            _check_rel_path(f"{experiment['id']}.perf_profile_refs[{idx}]", ref_path)
        for idx, opt_file in enumerate(experiment.get("optimization_files", [])):
            _check_rel_path(f"{experiment['id']}.optimization_files[{idx}]", opt_file)
        base_set = set(experiment["baseline_run_ids"])
        cand_set = set(experiment["candidate_run_ids"])
        if base_set & cand_set:
            errors.append(f"{experiment['id']}: baseline and candidate runs must be distinct")
        if experiment["outcome"] in ("improved", "no_gain", "regressed"):
            if not base_set or not cand_set:
                errors.append(f"{experiment['id']}: completed comparison requires both sets of runs")
            run_ids = experiment["baseline_run_ids"] + experiment["candidate_run_ids"]
            if any(groups["runs"].get(identity, {}).get("status") != "observed" for identity in run_ids):
                errors.append(f"{experiment['id']}: completed comparison requires observed runs")
        if experiment["outcome"] == "improved":
            run_ids = experiment["baseline_run_ids"] + experiment["candidate_run_ids"]
            measured_by_run = {}
            for metric in data["metrics"]:
                if metric["quality"] == "measured" and metric["run_id"] is not None and metric["value"] is not None:
                    key = (metric["name"], metric["unit"], metric["region_id"])
                    measured_by_run.setdefault(metric["run_id"], set()).add(key)
            base_keys = set.intersection(*(measured_by_run.get(r, set()) for r in base_set)) if base_set else set()
            cand_keys = set.intersection(*(measured_by_run.get(r, set()) for r in cand_set)) if cand_set else set()
            exp_ev = [groups["evidence"].get(identity, {}) for identity in experiment["evidence_ids"]]
            has_meas_ev = any(
                ev.get("kind") == "measurement" and ev.get("run_id") in (base_set | cand_set)
                for ev in exp_ev
            )
            if (experiment["correctness"] != "pass"
                    or not has_meas_ev
                    or any(groups["runs"].get(identity, {}).get("correctness") != "pass" for identity in run_ids)
                    or not (base_keys & cand_keys)):
                errors.append(
                    f"{experiment['id']}: improved requires correctness pass, matching measurement evidence, "
                    "and comparable measured metrics across baseline and candidate runs"
                )
            shared_keys = base_keys & cand_keys
            if any(k[0] == "wall_time" for k in shared_keys):
                for rid in run_ids:
                    if groups["runs"].get(rid, {}).get("run_track") == "profiling":
                        errors.append(
                            f"{experiment['id']}: run {rid} is on profiling track; "
                            "cannot claim wall_time improved without clean_benchmark runs"
                        )
            power_limit = (data["project"].get("competition_profile") or {}).get("power_limit_watts")
            if power_limit is not None:
                for cid in experiment["candidate_run_ids"]:
                    peak_w = (groups["runs"].get(cid, {}).get("power_measurement") or {}).get("peak_w")
                    if peak_w is not None and peak_w > power_limit:
                        errors.append(
                            f"{experiment['id']}: candidate run {cid} peak_w ({peak_w}W) exceeds "
                            f"optional power_limit_watts ({power_limit}W); cannot claim improved"
                        )
        if experiment.get("user_decision") == "accepted" and experiment["correctness"] != "pass":
            errors.append(f"{experiment['id']}: user_decision=accepted requires correctness=pass")

    # v2.0 hardware validation
    if hardware.get("architecture_diagram"):
        _check_rel_path("hardware.architecture_diagram", hardware["architecture_diagram"])
    for hw_bucket in ("research", "probing"):
        for item in hardware.get(hw_bucket, []):
            refs(item, "evidence_ids", groups["evidence"])
            if isinstance(item["value"], (int, float)) and not isinstance(item["value"], bool):
                if not math.isfinite(item["value"]):
                    errors.append(f"{item['id']}: hardware value must be finite")
            if item["probe_status"] in UNPROBED_STATUSES and item["value"] is not None:
                errors.append(
                    f"{item['id']}: hardware item with probe_status={item['probe_status']} must have null value"
                )
            if hw_bucket == "probing" and item["source_origin"] in NON_ACTUAL_ORIGINS:
                errors.append(
                    f"{item['id']}: hardware.probing cannot contain source_origin={item['source_origin']}"
                )
            if item["probe_status"] in PROBED_STATUSES and item["source_origin"] in NON_ACTUAL_ORIGINS:
                errors.append(
                    f"{item['id']}: probe_status={item['probe_status']} cannot use source_origin={item['source_origin']}"
                )
            if item["probe_status"] in PROBED_STATUSES and not item["evidence_ids"]:
                errors.append(f"{item['id']}: probed/measured hardware item requires evidence")
            if item.get("raw_log"):
                _check_rel_path(f"{item['id']}.raw_log", item["raw_log"])

    # v2.0 data_object 3-way traffic separation (theoretical vs instrumented vs hardware measured)
    for dobj in data["data_objects"]:
        t_status = dobj.get("measured_traffic_status")
        t_val = dobj.get("measured_traffic_bytes")
        if t_status in UNPROBED_STATUSES and t_val is not None:
            errors.append(f"{dobj['id']}: unprobed measured_traffic_bytes must be null")
        i_status = dobj.get("instrumented_bytes_status")
        i_val = dobj.get("instrumented_bytes")
        if i_status in UNPROBED_STATUSES and i_val is not None:
            errors.append(f"{dobj['id']}: unprobed instrumented_bytes must be null")

    # v2.0 numerical_model validation
    num_model = data.get("numerical_model")
    if isinstance(num_model, dict):
        refs(num_model, "phase_ids", groups["nodes"], label="numerical_model")
        refs(num_model, "evidence_ids", groups["evidence"], label="numerical_model")

    # v2.0 execution_trace validation
    exec_trace = data.get("execution_trace")
    if isinstance(exec_trace, dict):
        if exec_trace.get("run_id") is not None:
            refs(exec_trace, "run_id", groups["runs"], label="execution_trace")
        refs(exec_trace, "evidence_ids", groups["evidence"], label="execution_trace")

    # v2.0 bottlenecks validation
    for bn in data.get("bottlenecks", []):
        refs(bn, "evidence_ids", groups["evidence"])
        if bn.get("region_id") is not None:
            refs(bn, "region_id", groups["nodes"])
        refs(bn, "idea_ids", groups["optimization_ideas"])

    # v2.0 versions validation
    for ver in data.get("versions", []):
        refs(ver, "evidence_ids", groups["evidence"])
        if ver.get("parent_version_id") is not None:
            refs(ver, "parent_version_id", groups["versions"])
        if ver["role"] == "native" and not ver["immutable"]:
            errors.append(f"{ver['id']}: native version record must have immutable=true")
        if "created_at" in ver and not _is_valid_rfc3339(ver["created_at"]):
            errors.append(f"{ver['id']}.created_at: must be a valid RFC 3339 date-time with timezone")

    # v2.0 optimization_ideas validation
    for idea in data.get("optimization_ideas", []):
        refs(idea, "evidence_ids", groups["evidence"])
        refs(idea, "target_region_ids", groups["nodes"])
        refs(idea, "target_source_refs", groups["sources"])
        refs(idea, "target_data_objects", groups["data_objects"])
        refs(idea, "applicable_versions", groups["versions"])
        refs(idea, "experiment_ids", groups["experiments"])

    # v2.0 analysis_status validation
    for mod_name, mod_info in (data.get("analysis_status") or {}).items():
        ts = mod_info.get("updated_at")
        if ts is not None and not _is_valid_rfc3339(ts):
            errors.append(f"analysis_status.{mod_name}.updated_at: must be a valid RFC 3339 date-time")

    # v2.0 background validation
    for sec_name in ("subject", "real_world_context", "physical_model", "mathematical_model"):
        sec = background.get(sec_name)
        if isinstance(sec, dict):
            refs(sec, "evidence_ids", groups["evidence"], label=f"background.{sec_name}")
    for fig in background.get("figures", []):
        refs(fig, "evidence_ids", groups["evidence"])
        _check_rel_path(f"{fig['id']}.image_path", fig["image_path"])
    for ref_item in background.get("references", []):
        refs(ref_item, "evidence_ids", groups["evidence"])

    canvas = data.get("visual_canvas")
    if canvas is not None:
        _check_rel_path("visual_canvas.image_path", canvas.get("image_path"))
        seen_hotspots = set()
        for hs in canvas.get("hotspots", []):
            hid = hs["id"]
            if hid in seen_hotspots:
                errors.append(f"visual_canvas.hotspots: duplicate hotspot id {hid}")
            seen_hotspots.add(hid)
            if hs["target_id"] not in endpoints:
                errors.append(f"visual_canvas.hotspots.{hid}.target_id: unknown reference {hs['target_id']}")
            shape = hs.get("shape") or ("polygon" if "points" in hs else "rect")
            if shape == "polygon":
                pts = hs.get("points")
                if not isinstance(pts, list) or len(pts) < 3:
                    errors.append(f"visual_canvas.hotspots.{hid}: polygon hotspot requires at least 3 [x, y] points")
                else:
                    for pi, pt in enumerate(pts):
                        if not isinstance(pt, list) or len(pt) != 2 or not (0.0 <= pt[0] <= 1.0 and 0.0 <= pt[1] <= 1.0):
                            errors.append(f"visual_canvas.hotspots.{hid}.points[{pi}]: normalized coordinates must be within [0, 1]")
                marker = hs.get("marker")
                if marker is not None:
                    if not isinstance(marker, list) or len(marker) != 2 or not (0.0 <= marker[0] <= 1.0 and 0.0 <= marker[1] <= 1.0):
                        errors.append(f"visual_canvas.hotspots.{hid}.marker: normalized coordinates must be within [0, 1]")
            else:
                if not all(k in hs for k in ("x", "y", "w", "h")):
                    errors.append(f"visual_canvas.hotspots.{hid}: rect hotspot requires x, y, w, h")
                elif hs["x"] + hs["w"] > 1.001 or hs["y"] + hs["h"] > 1.001:
                    errors.append(f"visual_canvas.hotspots.{hid}: normalized coordinates exceed [0, 1] bounds")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("--source-root", type=Path)
    args = parser.parse_args()
    try:
        errors = validate(load_analysis(args.analysis), args.source_root)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Validation failed: {exc}\n")
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    print("PASS: structure and reference checks; scientific/runtime truth still needs review.")


if __name__ == "__main__":
    main()
