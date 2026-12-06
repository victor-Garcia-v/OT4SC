"""Validate schema, entity references, evidence constraints, secrets and optional source hashes."""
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
NODE_ONLY_RELATIONS = {"implements", "possible_call", "observed_call", "precedes"}
DATA_ACCESS_RELATIONS = {"reads", "writes", "updates"}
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
    all_ids = {data["project"]["id"]}
    for key in COLLECTIONS:
        for item in data[key]:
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

    def refs(item, field, allowed):
        values = item.get(field, [])
        if not isinstance(values, list):
            values = [values]
        for value in values:
            if value is not None and value not in allowed:
                errors.append(f"{item['id']}.{field}: unknown reference {value}")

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

    for run in data["runs"]:
        if "started_at" in run and not _is_valid_rfc3339(run["started_at"]):
            errors.append(f"{run['id']}.started_at: must be a valid RFC 3339 date-time with timezone")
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
        if not math.isfinite(metric["value"]):
            errors.append(f"{metric['id']}: metric must be finite")
        if metric["quality"] == "measured":
            run = groups["runs"].get(metric["run_id"])
            evidence = [groups["evidence"].get(identity, {}) for identity in metric["evidence_ids"]]
            if not run or run["status"] == "planned" or not any(
                ev.get("kind") == "measurement" and ev.get("run_id") == metric["run_id"] for ev in evidence
            ):
                errors.append(f"{metric['id']}: measured metric requires matching measurement evidence and executed run")

    for experiment in data["experiments"]:
        refs(experiment, "baseline_run_ids", groups["runs"])
        refs(experiment, "candidate_run_ids", groups["runs"])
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
                if metric["quality"] == "measured" and metric["run_id"] is not None:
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
            # Clean Benchmark vs Profiling Track enforcement: profiling runs cannot be used to claim wall_time improved.
            shared_keys = base_keys & cand_keys
            if any(k[0] == "wall_time" for k in shared_keys):
                for rid in run_ids:
                    if groups["runs"].get(rid, {}).get("run_track") == "profiling":
                        errors.append(
                            f"{experiment['id']}: run {rid} is on profiling track; "
                            "cannot claim wall_time improved without clean_benchmark runs"
                        )
            # Optional power-cap check: only enforced when project.competition_profile.power_limit_watts is explicitly set.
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
            if hs["x"] + hs["w"] > 1.001 or hs["y"] + hs["h"] > 1.001:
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
