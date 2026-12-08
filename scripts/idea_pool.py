"""Optimization Idea Pool manager (Task 12 & Appendix B): CRUD, local doc extraction, deduplication, feedback, and AI query interface."""
import argparse
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
import re

from analysis_io import atomic_write_json, decode_source_bytes, load_analysis
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate

PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
OPT_DOC_PATTERNS = [
    ("compute", re.compile(r"(SIMD|AVX|NEON|SVE|向量化|vectoriz|FMA|unroll|循环展开|Tensor\s*Core|矩阵单元)", re.I)),
    ("memory", re.compile(r"(AoS|SoA|cache|tiling|blocking|缓存分块|数据布局|prefetch|NUMA|内存带宽|对齐|align)", re.I)),
    ("communication", re.compile(r"(MPI|halo|Allreduce|non-?blocking|异步通信|通信重叠|overlap|RDMA|NCCL|H2D|D2H|DMA)", re.I)),
    ("parallel", re.compile(r"(OpenMP|CUDA|GPU|线程|绑核|affinity|load\s*balanc|负载均衡|多核|异步计算|stream)", re.I)),
    ("compiler", re.compile(r"(-O3|-Ofast|-march=native|LTO|PGO|编译选项|数学库|MKL|OpenBLAS|BLIS|FFTW)", re.I)),
    ("algorithm", re.compile(r"(precondition|预处理|多网格|multigrid|稀疏|sparse|混[合]?精度|mixed\s*precision|算法)", re.I)),
]


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"idea-{cleaned or 'item'}"


def _sync_ideas_store(workspace, data):
    cfg = load_project_config(workspace)
    ideas_dir = Path(cfg["paths"]["ideas_root"]).resolve() if cfg else (Path(workspace).resolve() / "ideas")
    ideas_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(ideas_dir / "ideas.json", {
        "updated_at": _now_iso(),
        "count": len(data.get("optimization_ideas", [])),
        "ideas": data.get("optimization_ideas", []),
    })


def _next_idea_id(existing_ideas):
    existing_ids = {item["id"] for item in existing_ideas}
    idx = len(existing_ideas) + 1
    while f"IDEA-{idx:03d}" in existing_ids:
        idx += 1
    return f"IDEA-{idx:03d}"


def add_idea(
    workspace,
    title,
    hypothesis,
    idea_id=None,
    description="",
    source_type="user",
    source_origin=None,
    author="user",
    source_refs=None,
    category="other",
    motivation="",
    target_region_ids=None,
    target_source_refs=None,
    target_data_objects=None,
    hardware_features=None,
    applicable_versions=None,
    preconditions="",
    expected_effect="待实测验证（假设）",
    implementation_plan="",
    risks="",
    priority="medium",
    status="to_research",
    evidence_ids=None,
    notes="",
):
    """Create and persist a structured optimization idea (never auto-modifies source code)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    now_iso = _now_iso()
    origin_map = {
        "user": "user_input",
        "ai": "ai_hypothesis",
        "literature": "official_doc",
        "official_doc": "official_doc",
        "local_doc": "official_doc",
        "hardware": "official_doc",
        "perf_bottleneck": "actual_probe",
        "experiment": "actual_probe",
    }
    resolved_origin = source_origin or origin_map.get(source_type, "ai_hypothesis")
    new_id = idea_id or _next_idea_id(data.get("optimization_ideas", []))
    effect_str = expected_effect if ("假设" in expected_effect or "hypothesis" in expected_effect.lower() or "待" in expected_effect) else f"{expected_effect}（待验证假设）"

    idea = {
        "id": new_id,
        "title": title,
        "description": description or hypothesis,
        "hypothesis": hypothesis,
        "source_type": source_type,
        "author": author,
        "source_refs": list(source_refs or []),
        "category": category,
        "motivation": motivation,
        "target_region_ids": list(target_region_ids or []),
        "target_source_refs": list(target_source_refs or []),
        "target_data_objects": list(target_data_objects or []),
        "hardware_features": list(hardware_features or []),
        "applicable_versions": list(applicable_versions or []),
        "preconditions": preconditions,
        "expected_effect": effect_str,
        "implementation_plan": implementation_plan,
        "risks": risks,
        "priority": priority,
        "source_origin": resolved_origin,
        "status": status,
        "user_decision": "pending",
        "experiment_ids": [],
        "measured_results": [],
        "evidence_ids": list(evidence_ids or []),
        "created_at": now_iso,
        "updated_at": now_iso,
        "notes": notes,
    }
    merged = merge_analysis(data, {"optimization_ideas": [idea]}, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Adding idea failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    _sync_ideas_store(workspace, merged)
    return idea


def extract_ideas_from_document(workspace, doc_path, author="OT4SC-doc-extractor", max_ideas=10):
    """Extract candidate optimization ideas from local Markdown/TXT/README (or PDF if pypdf is available) with line citations (Task 12.05)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    doc = Path(doc_path).resolve()
    if not doc.is_file():
        raise FileNotFoundError(f"Document not found: {doc}")

    data = load_analysis(analysis_path)
    text = ""
    if doc.suffix.lower() == ".pdf":
        try:
            import pypdf  # type: ignore
            reader = pypdf.PdfReader(str(doc))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except ImportError:
            gap = {
                "id": _slug(f"gap-pdf-{doc.stem}"),
                "stage": "idea_pool",
                "probe_status": "probe_failed",
                "description": f"无法解析本地 PDF 文档 {doc.name}（未安装 pypdf）。",
                "impact": "未能从该 PDF 自动提取优化思路。",
                "next_action": "安装 pypdf 或将 PDF 转换为 Markdown/TXT 后重新运行 idea_pool.py extract-doc。",
            }
            merged = merge_analysis(data, {"gaps": [gap]}, update_existing=True)
            atomic_write_json(analysis_path, merged)
            return []
    else:
        text, _ = decode_source_bytes(doc.read_bytes())

    ev_id = _slug(f"ev-doc-{doc.stem}")
    ev_entry = {
        "id": ev_id,
        "kind": "document",
        "source_origin": "official_doc",
        "locator": doc.name,
        "scope": f"本地文档优化思路提取源：{doc.name}",
    }
    now_iso = _now_iso()
    extracted = []
    seen_lines = set()
    current_heading = doc.stem

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            current_heading = line.lstrip("# ").strip()
            continue
        for cat, pat in OPT_DOC_PATTERNS:
            m = pat.search(line)
            if m and line not in seen_lines:
                seen_lines.add(line)
                clean_title = re.sub(r"^[-*•\d.]+\s*", "", line)[:64]
                extracted.append({
                    "id": _next_idea_id(data.get("optimization_ideas", []) + extracted),
                    "title": f"[{cat}] {clean_title}",
                    "description": line,
                    "hypothesis": f"依据文档 {doc.name}（章节：{current_heading}，第 {line_no} 行）提出的候选优化方向（待验证假设）。",
                    "source_type": "local_doc",
                    "author": author,
                    "source_refs": [f"{doc.name} §{current_heading} L{line_no}"],
                    "category": cat,
                    "expected_effect": "待在目标程序上实测验证（假设）",
                    "priority": "medium",
                    "source_origin": "official_doc",
                    "status": "to_research",
                    "user_decision": "pending",
                    "experiment_ids": [],
                    "measured_results": [],
                    "evidence_ids": [ev_id],
                    "created_at": now_iso,
                    "updated_at": now_iso,
                })
                break
        if len(extracted) >= max_ideas:
            break

    if extracted:
        merged = merge_analysis(data, {"evidence": [ev_entry], "optimization_ideas": extracted}, update_existing=True)
        errors = validate(merged)
        if errors:
            raise ValueError("Extracted ideas failed validation:\n" + "\n".join(errors))
        atomic_write_json(analysis_path, merged)
        _sync_ideas_store(workspace, merged)
    return extracted


def _similarity(a, b):
    ta = f"{a.get('title', '')} {a.get('hypothesis', '')}".lower()
    tb = f"{b.get('title', '')} {b.get('hypothesis', '')}".lower()
    seq = SequenceMatcher(None, ta, tb).ratio()
    toks_a = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", ta))
    toks_b = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", tb))
    jac = (len(toks_a & toks_b) / len(toks_a | toks_b)) if (toks_a or toks_b) else 0.0
    return round(max(seq, jac), 3)


def find_similar_ideas(workspace, threshold=0.55):
    """Detect duplicate or highly similar ideas in the pool (Task 12.16)."""
    data = load_analysis(Path(workspace).resolve() / "analysis.json")
    ideas = data.get("optimization_ideas", [])
    pairs = []
    for i in range(len(ideas)):
        for j in range(i + 1, len(ideas)):
            score = _similarity(ideas[i], ideas[j])
            if score >= threshold:
                pairs.append({
                    "idea_a": ideas[i]["id"],
                    "title_a": ideas[i]["title"],
                    "idea_b": ideas[j]["id"],
                    "title_b": ideas[j]["title"],
                    "similarity": score,
                })
    return sorted(pairs, key=lambda x: x["similarity"], reverse=True)


def merge_similar_ideas(workspace, keep_id, merge_id):
    """Merge merge_id into keep_id while preserving all original sources, evidence, and experiment links (Task 12.16)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    data = load_analysis(analysis_path)
    ideas = data.get("optimization_ideas", [])
    keep = next((i for i in ideas if i["id"] == keep_id), None)
    dup = next((i for i in ideas if i["id"] == merge_id), None)
    if not keep or not dup:
        raise ValueError(f"Idea not found: keep={keep_id}, merge={merge_id}")
    if keep_id == merge_id:
        raise ValueError("Cannot merge an idea with itself")

    for list_field in ("source_refs", "target_region_ids", "target_source_refs", "target_data_objects", "hardware_features", "applicable_versions", "experiment_ids", "evidence_ids"):
        merged_list = list(keep.get(list_field, []))
        for val in dup.get(list_field, []):
            if val not in merged_list:
                merged_list.append(val)
        keep[list_field] = merged_list
    keep.setdefault("measured_results", []).extend(dup.get("measured_results", []))
    merge_note = f"合并自 {dup['id']} ({dup['title']}，来源={dup.get('source_type', '-')})"
    keep["notes"] = f"{keep.get('notes', '')}\n{merge_note}".strip()
    keep["updated_at"] = _now_iso()

    # Re-point any experiment/bottleneck referencing merge_id to keep_id
    for exp in data.get("experiments", []):
        if exp.get("idea_id") == merge_id:
            exp["idea_id"] = keep_id
    for bn in data.get("bottlenecks", []):
        if merge_id in bn.get("idea_ids", []):
            bn["idea_ids"] = [keep_id if x == merge_id else x for x in bn["idea_ids"]]

    data["optimization_ideas"] = [i for i in ideas if i["id"] != merge_id]
    errors = validate(data)
    if errors:
        raise ValueError("Merging ideas failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, data)
    _sync_ideas_store(workspace, data)
    return keep


def update_idea(workspace, idea_id, status=None, priority=None, user_decision=None, notes=None):
    """Update idea status, priority, user decision, or notes (Tasks 12.13, 12.17, 12.24)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    data = load_analysis(analysis_path)
    idea = next((i for i in data.get("optimization_ideas", []) if i["id"] == idea_id), None)
    if not idea:
        raise ValueError(f"Idea not found: {idea_id}")
    if status:
        idea["status"] = status
    if priority:
        idea["priority"] = priority
    if user_decision:
        idea["user_decision"] = user_decision
        if user_decision == "reopened" and idea.get("status") in ("deferred", "failed", "rejected"):
            idea["status"] = "to_verify"
        elif user_decision == "deferred":
            idea["status"] = "deferred"
    if notes:
        idea["notes"] = f"{idea.get('notes', '')}\n{notes}".strip()
    idea["updated_at"] = _now_iso()

    errors = validate(data)
    if errors:
        raise ValueError("Updating idea failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, data)
    _sync_ideas_store(workspace, data)
    return idea


def record_experiment_feedback(workspace, idea_id, experiment_id, speedup=None, correctness="unknown", outcome="inconclusive", failure_reason=""):
    """Feed measured experiment outcome back into the optimization idea pool (Task 12.20)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    data = load_analysis(analysis_path)
    idea = next((i for i in data.get("optimization_ideas", []) if i["id"] == idea_id), None)
    if not idea:
        raise ValueError(f"Idea not found: {idea_id}")
    if experiment_id not in idea.setdefault("experiment_ids", []):
        idea["experiment_ids"].append(experiment_id)
    idea.setdefault("measured_results", []).append({
        "experiment_id": experiment_id,
        "speedup": speedup,
        "correctness": correctness,
        "outcome": outcome,
        "failure_reason": failure_reason,
        "recorded_at": _now_iso(),
    })
    if outcome == "improved" and correctness == "pass":
        idea["status"] = "validated"
    elif outcome in ("regressed", "no_gain") or correctness == "fail":
        idea["status"] = "failed"
    idea["updated_at"] = _now_iso()

    errors = validate(data)
    if errors:
        raise ValueError("Experiment feedback failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, data)
    _sync_ideas_store(workspace, data)
    return idea


def query_ideas(workspace, source_type=None, category=None, status=None, version_id=None, keyword=None, sort_by="priority"):
    """Structured AI & UI query interface for Optimization Idea Pool (Tasks 12.22, 12.23)."""
    data = load_analysis(Path(workspace).resolve() / "analysis.json")
    ideas = list(data.get("optimization_ideas", []))
    if source_type:
        ideas = [i for i in ideas if i.get("source_type") == source_type]
    if category:
        ideas = [i for i in ideas if i.get("category") == category]
    if status:
        ideas = [i for i in ideas if i.get("status") == status]
    if version_id:
        ideas = [i for i in ideas if not i.get("applicable_versions") or version_id in i.get("applicable_versions", [])]
    if keyword:
        kw = keyword.lower()
        ideas = [i for i in ideas if kw in f"{i.get('title', '')} {i.get('description', '')} {i.get('hypothesis', '')}".lower()]
    if sort_by == "priority":
        ideas.sort(key=lambda x: (PRIORITY_RANK.get(x.get("priority", "medium"), 1), x["id"]))
    elif sort_by == "updated_at":
        ideas.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return ideas


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add", help="Add an optimization idea")
    p_add.add_argument("--workspace", type=Path, required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--hypothesis", required=True)
    p_add.add_argument("--id")
    p_add.add_argument("--description", default="")
    p_add.add_argument("--source-type", default="user", choices=("user", "ai", "literature", "official_doc", "local_doc", "hardware", "perf_bottleneck", "experiment"))
    p_add.add_argument("--author", default="user")
    p_add.add_argument("--category", default="other", choices=("compute", "memory", "communication", "parallel", "algorithm", "compiler", "hardware_feature", "io", "other"))
    p_add.add_argument("--priority", default="medium", choices=("high", "medium", "low"))
    p_add.add_argument("--status", default="to_research")
    p_add.add_argument("--target-region", action="append", default=[])
    p_add.add_argument("--version", action="append", default=[])
    p_add.add_argument("--expected-effect", default="待实测验证（假设）")
    p_add.add_argument("--risks", default="")

    p_ext = sub.add_parser("extract-doc", help="Extract candidate ideas from local Markdown/TXT/PDF")
    p_ext.add_argument("--workspace", type=Path, required=True)
    p_ext.add_argument("--doc", type=Path, required=True)
    p_ext.add_argument("--max-ideas", type=int, default=10)

    p_dup = sub.add_parser("dedup", help="Detect similar/duplicate ideas")
    p_dup.add_argument("--workspace", type=Path, required=True)
    p_dup.add_argument("--threshold", type=float, default=0.55)

    p_mrg = sub.add_parser("merge", help="Merge two similar ideas preserving sources")
    p_mrg.add_argument("--workspace", type=Path, required=True)
    p_mrg.add_argument("--keep", required=True)
    p_mrg.add_argument("--merge", required=True)

    p_upd = sub.add_parser("update", help="Update status, priority, or user decision")
    p_upd.add_argument("--workspace", type=Path, required=True)
    p_upd.add_argument("--id", required=True)
    p_upd.add_argument("--status")
    p_upd.add_argument("--priority", choices=("high", "medium", "low"))
    p_upd.add_argument("--decision", choices=("pending", "accepted", "rejected", "deferred", "reopened"))
    p_upd.add_argument("--notes")

    p_qry = sub.add_parser("query", help="Filter and list ideas (AI/user read interface)")
    p_qry.add_argument("--workspace", type=Path, required=True)
    p_qry.add_argument("--source-type")
    p_qry.add_argument("--category")
    p_qry.add_argument("--status")
    p_qry.add_argument("--version")
    p_qry.add_argument("--keyword")

    args = parser.parse_args()
    try:
        if args.cmd == "add":
            res = add_idea(
                args.workspace, args.title, args.hypothesis,
                idea_id=args.id, description=args.description, source_type=args.source_type,
                author=args.author, category=args.category, priority=args.priority,
                status=args.status, target_region_ids=args.target_region,
                applicable_versions=args.version, expected_effect=args.expected_effect, risks=args.risks,
            )
            print(f"PASS: added idea {res['id']} ({res['title']})")
        elif args.cmd == "extract-doc":
            res = extract_ideas_from_document(args.workspace, args.doc, max_ideas=args.max_ideas)
            print(f"PASS: extracted {len(res)} candidate ideas from {args.doc.name}")
        elif args.cmd == "dedup":
            pairs = find_similar_ideas(args.workspace, threshold=args.threshold)
            print(f"FOUND {len(pairs)} similar pairs: {pairs}")
        elif args.cmd == "merge":
            kept = merge_similar_ideas(args.workspace, args.keep, args.merge)
            print(f"PASS: merged {args.merge} into {kept['id']}")
        elif args.cmd == "update":
            upd = update_idea(args.workspace, args.id, status=args.status, priority=args.priority, user_decision=args.decision, notes=args.notes)
            print(f"PASS: updated {upd['id']} status={upd['status']} decision={upd.get('user_decision')}")
        elif args.cmd == "query":
            items = query_ideas(args.workspace, source_type=args.source_type, category=args.category, status=args.status, version_id=args.version, keyword=args.keyword)
            for it in items:
                print(f"{it['id']} [{it.get('priority')}/{it['status']}/{it.get('source_type')}] {it['title']}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Idea pool operation failed: {exc}\n")


if __name__ == "__main__":
    main()
