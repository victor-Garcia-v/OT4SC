"""Render the offline 12-view OT4SC Unified Visualization Workbench with module-level incremental caching, global version/stage selectors, dual-line view, honest Roofline, idea pool, and version evolution tree (Task 17)."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile

from analysis_io import atomic_write_json, inspect_source, load_analysis, source_path
from project_config import load_project_config

IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}

REQUIRED_LIST_KEYS = (
    "evidence", "sources", "nodes", "edges", "data_objects", "claims",
    "runs", "metrics", "experiments", "gaps",
)
SUPPORTED_SCHEMA_VERSIONS = ("1.0", "2.0")


def _validate_render_input(data):
    if not isinstance(data, dict) or data.get("schema_version") not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError("Expected analysis schema version 1.0 or 2.0")
    if not isinstance(data.get("project"), dict) or not data["project"].get("name"):
        raise ValueError("Missing valid project metadata")
    for key in REQUIRED_LIST_KEYS:
        if not isinstance(data.get(key), list):
            raise ValueError(f"Expected list for top-level field: {key}")


def _embed_image_path(rel_path, asset_roots, max_bytes=5_000_000):
    if not rel_path:
        return None
    roots = [r for r in asset_roots if r is not None]
    if not roots:
        return {"state": "unavailable", "error": f"No asset root provided for {rel_path}"}
    last_err = None
    for root in roots:
        try:
            resolved = source_path(root, rel_path)
            mime = IMAGE_MIMES.get(resolved.suffix.lower())
            if not mime or not resolved.is_file() or resolved.stat().st_size > max_bytes:
                last_err = f"Unsupported or oversized image: {rel_path}"
                continue
            encoded = base64.b64encode(resolved.read_bytes()).decode("ascii")
            return {"state": "embedded", "data_uri": f"data:{mime};base64,{encoded}"}
        except (OSError, ValueError) as exc:
            last_err = str(exc)
    return {"state": "unavailable", "error": last_err or f"Image unavailable: {rel_path}"}


def _collect_version_snapshots(data):
    """Load read-only historical version snapshots so Global Version Selector can switch views faithfully."""
    snaps = {}
    for ver in data.get("versions", []):
        sdir = ver.get("snapshot_dir")
        if not sdir:
            continue
        snap_root = Path(sdir)
        ana_file = snap_root / "analysis" / "analysis.json"
        if not ana_file.is_file():
            continue
        try:
            snap_ana = load_analysis(ana_file)
            patch_file = snap_root / "changes.patch"
            patch_txt = patch_file.read_text(encoding="utf-8", errors="replace")[:40000] if patch_file.is_file() else ""
            perf_file = snap_root / "performance" / "metrics.json"
            perf_snap = load_analysis(perf_file) if perf_file.is_file() else {}
            ideas_file = snap_root / "ideas.snapshot.json"
            ideas_snap = load_analysis(ideas_file) if ideas_file.is_file() else {}
            snaps[ver["id"]] = {
                "analysis": snap_ana,
                "patch": patch_txt,
                "performance": perf_snap,
                "ideas": ideas_snap.get("ideas", []),
            }
        except (OSError, ValueError):
            continue
    return snaps


def _fingerprint(obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _rel_file_sha256(roots, rel_path):
    """Hash actual on-disk file bytes so incremental render cache immediately detects file edits (P0-2)."""
    if not rel_path:
        return None
    valid_roots = [r for r in roots if r is not None]
    if not valid_roots:
        return f"NO_ROOT:{rel_path}"
    last_state = f"MISSING:{rel_path}"
    for root in valid_roots:
        try:
            resolved = source_path(root, rel_path)
            if resolved.is_file():
                return hashlib.sha256(resolved.read_bytes()).hexdigest()
        except (OSError, ValueError) as exc:
            last_state = f"ERR:{exc}"
    return last_state


def _abs_file_sha256(path):
    """Hash actual on-disk bytes for an absolute snapshot artifact path."""
    p = Path(path)
    if not p.is_file():
        return "MISSING"
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError as exc:
        return f"ERR:{exc}"


def _build_render_modules(data, source_root=None, context_lines=4, asset_root=None, cache=None, force_modules=None):
    """Build or incrementally reuse cached render modules, always hashing actual on-disk file contents (P0-2)."""
    cache = cache if isinstance(cache, dict) else {}
    forced = set(force_modules or [])
    rebuilt = []
    reused = []
    new_cache = {"fingerprints": {}, "modules": {}}
    prev_fp = cache.get("fingerprints") or {}
    prev_mod = cache.get("modules") or {}

    def _get_or_build(mod_name, fp_input, builder):
        fp = _fingerprint(fp_input)
        new_cache["fingerprints"][mod_name] = fp
        if mod_name not in forced and prev_fp.get(mod_name) == fp and mod_name in prev_mod:
            reused.append(mod_name)
            val = prev_mod[mod_name]
        else:
            rebuilt.append(mod_name)
            val = builder()
        new_cache["modules"][mod_name] = val
        return val

    def _build_sources():
        snaps = {}
        if source_root:
            for source in data["sources"]:
                try:
                    inspected = inspect_source(source_root, source)
                    lines = inspected["lines"]
                    start = max(1, source["start_line"] - context_lines)
                    end = min(len(lines), source["end_line"] + context_lines)
                    snippet_lines = [] if inspected["state"] == "stale" else lines[start - 1:end]
                    snaps[source["id"]] = {
                        "state": inspected["state"],
                        "encoding": inspected["encoding"],
                        "actual_sha256": inspected["actual_sha256"],
                        "line_ending_mismatch": inspected["line_ending_mismatch"],
                        "snippet_start": start,
                        "snippet_lines": snippet_lines,
                    }
                except (OSError, ValueError, UnicodeError) as exc:
                    snaps[source["id"]] = {"state": "unavailable", "error": str(exc)}
        return snaps

    asset_roots = [asset_root, source_root]
    canvas = data.get("visual_canvas")
    hw = data.get("hardware") or {}
    bg_figs = (data.get("background") or {}).get("figures", [])

    # Hash actual on-disk bytes of every referenced source file so stale sources NEVER hit cache!
    source_disk_hashes = {}
    if source_root:
        for rel in sorted({s.get("path") for s in data["sources"] if s.get("path")}):
            source_disk_hashes[rel] = _rel_file_sha256([source_root], rel)

    version_disk_hashes = []
    for v in data.get("versions", []):
        sdir = v.get("snapshot_dir")
        snap_hashes = {}
        if sdir:
            sroot = Path(sdir)
            for rel_art in ("analysis/analysis.json", "changes.patch", "performance/metrics.json", "ideas.snapshot.json"):
                snap_hashes[rel_art] = _abs_file_sha256(sroot / rel_art)
        version_disk_hashes.append((v.get("id"), sdir, v.get("source_revision"), snap_hashes))

    snapshots = _get_or_build(
        "sources",
        {
            "sources": data["sources"],
            "source_root": str(source_root) if source_root else None,
            "disk_hashes": source_disk_hashes,
            "ctx": context_lines,
        },
        _build_sources,
    )
    canvas_asset = _get_or_build(
        "visual_canvas",
        {
            "canvas": canvas,
            "roots": [str(r) for r in asset_roots if r],
            "file_sha256": _rel_file_sha256(asset_roots, canvas.get("image_path")) if canvas else None,
        },
        lambda: _embed_image_path(canvas.get("image_path"), asset_roots) if canvas else None,
    )
    hw_diag_asset = _get_or_build(
        "hardware_diagram",
        {
            "diag": hw.get("architecture_diagram"),
            "roots": [str(r) for r in asset_roots if r],
            "file_sha256": _rel_file_sha256(asset_roots, hw.get("architecture_diagram")) if hw.get("architecture_diagram") else None,
        },
        lambda: _embed_image_path(hw.get("architecture_diagram"), asset_roots) if hw.get("architecture_diagram") else None,
    )
    bg_assets = _get_or_build(
        "background_figures",
        {
            "figs": [(f.get("id"), f.get("image_path"), _rel_file_sha256(asset_roots, f.get("image_path"))) for f in bg_figs],
            "roots": [str(r) for r in asset_roots if r],
        },
        lambda: {f["id"]: _embed_image_path(f["image_path"], asset_roots) for f in bg_figs if f.get("id") and f.get("image_path")},
    )
    version_snapshots = _get_or_build(
        "version_snapshots",
        version_disk_hashes,
        lambda: _collect_version_snapshots(data),
    )
    return {
        "snapshots": snapshots,
        "canvas_asset": canvas_asset,
        "hw_diag_asset": hw_diag_asset,
        "bg_assets": bg_assets,
        "version_snapshots": version_snapshots,
        "cache": new_cache,
        "rebuilt_modules": rebuilt,
        "cached_modules": reused,
    }


def render(data, source_root=None, context_lines=4, asset_root=None, project_config=None, api_base=None):
    _validate_render_input(data)
    mods = _build_render_modules(data, source_root=source_root, context_lines=context_lines, asset_root=asset_root)
    payload = json.dumps(
        {
            "analysis": data,
            "snapshots": mods["snapshots"],
            "canvas_asset": mods["canvas_asset"],
            "hw_diag_asset": mods["hw_diag_asset"],
            "bg_assets": mods["bg_assets"],
            "version_snapshots": mods["version_snapshots"],
            "project_config": project_config,
            "api_base": api_base,
        },
        ensure_ascii=True, allow_nan=False,
    )
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return TEMPLATE.replace("__PAYLOAD__", payload)


def render_incremental(
    analysis_path,
    output_path,
    source_root=None,
    asset_root=None,
    project_config=None,
    cache_path=None,
    changed_modules=None,
    overwrite=True,
    api_base=None,
):
    """Incrementally render workbench HTML reusing cached snapshots/assets for unchanged modules (Task 17.18)."""
    data = load_analysis(analysis_path)
    _validate_render_input(data)
    out = Path(output_path).resolve()
    cpath = Path(cache_path).resolve() if cache_path else (out.parent / ".render_cache.json")
    prev_cache = load_analysis(cpath) if cpath.is_file() else {}

    mods = _build_render_modules(
        data, source_root=source_root, asset_root=asset_root,
        cache=prev_cache, force_modules=changed_modules,
    )
    payload = json.dumps(
        {
            "analysis": data,
            "snapshots": mods["snapshots"],
            "canvas_asset": mods["canvas_asset"],
            "hw_diag_asset": mods["hw_diag_asset"],
            "bg_assets": mods["bg_assets"],
            "version_snapshots": mods["version_snapshots"],
            "project_config": project_config,
            "api_base": api_base,
        },
        ensure_ascii=True, allow_nan=False,
    )
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = TEMPLATE.replace("__PAYLOAD__", payload)
    written = write_html(out, html, overwrite=overwrite)
    atomic_write_json(cpath, mods["cache"])
    return {
        "output": str(written),
        "cache_path": str(cpath),
        "rebuilt_modules": mods["rebuilt_modules"],
        "cached_modules": mods["cached_modules"],
    }


TEMPLATE = r'''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SciSim-Opt 统一科学计算分析工作台</title>
<style>
:root{color-scheme:light;--paper:#f8f6f0;--surface:#fdfcf8;--ink:#1e2b30;--muted:#526269;--line:#d9dcd5;--blue:#205573;--blue-pale:#e9f0f2;--highlight:#2b7aa82c;font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:var(--ink);background:var(--paper)}
*{box-sizing:border-box}body{margin:0;display:flex;flex-direction:column;min-height:100vh}
header{background:#173b52;color:#fff;padding:14px 20px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px}
header h1{margin:0;font-size:19px;font-family:"Songti SC","Noto Serif CJK SC",Georgia,serif}header .sub{font-size:12px;color:#c7dce8;margin-top:3px}
.global-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:12px}
.global-bar select{background:#205573;color:#fff;border:1px solid #4c7c99;border-radius:5px;padding:5px 8px;font-size:12px}
.shell{display:grid;grid-template-columns:196px minmax(0,1fr) minmax(300px,34%);gap:14px;padding:14px;flex:1;align-items:start}
nav{background:var(--surface);border-radius:10px;padding:10px;border:1px solid var(--line);position:sticky;top:12px}
.nav-btn{display:flex;justify-content:space-between;align-items:center;width:100%;text-align:left;padding:8px 10px;margin:2px 0;border:none;border-radius:6px;background:transparent;color:var(--ink);font-size:13px;cursor:pointer}
.nav-btn:hover{background:var(--blue-pale)}.nav-btn.active{background:var(--blue);color:#fff;font-weight:600}
.panel{background:var(--surface);border-radius:10px;padding:18px;border:1px solid var(--line);min-width:0}
#detail{position:sticky;top:12px;max-height:calc(100vh - 28px);overflow:auto}
h2{margin:0 0 12px;font-size:19px;color:#173b52;font-family:"Songti SC","Noto Serif CJK SC",Georgia,serif}h3{margin:16px 0 8px;font-size:15px;color:#205573}p{line-height:1.68}
button,select,input,textarea{font:inherit;padding:7px 9px;border:1px solid #c9d1cb;border-radius:5px;background:#fff;color:var(--ink)}
button{cursor:pointer}button:hover{background:var(--blue-pale)}.btn-primary{background:var(--blue);color:#fff;border-color:var(--blue)}.btn-primary:hover{background:#173b52}
.item{display:block;width:100%;text-align:left;margin:6px 0;overflow-wrap:anywhere}.muted{color:var(--muted);font-size:13px}.warning{color:#92451b;font-size:13px}
.tag{display:inline-block;font-size:12px;margin:0 5px 5px 0;background:var(--blue-pale);color:#173b52;padding:3px 7px;border-radius:4px}
.tag-ok{background:#e3f5e8;color:#1d6336}.tag-warn{background:#fff1df;color:#8a4b0f}.tag-err{background:#fdecea;color:#9b2226}.tag-neutral{background:#eceee9;color:#4e5c62}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12.5px;background:#f4f2eb;padding:10px;line-height:1.6;border-radius:6px;border:1px solid #e4e2da}
code{display:block;font-family:Consolas,monospace}.line{display:block}.highlight{background:#ffedaa;color:#202020}
svg{display:block;width:100%;background:#fbfaf5;border-radius:6px;border:1px solid #e5e7e0}svg text{font:12px system-ui;pointer-events:none}svg g{cursor:pointer}
.node-physical{fill:#eef6ec;stroke:#4f8a5b}.node-algorithm{fill:#f3effa;stroke:#7859a8}.node-code{fill:#e9f0f2;stroke:#205573}.node-stage{fill:#fff4e5;stroke:#c47a27}.node-data{fill:#eaf7f6;stroke:#2f8c8a}
.tier-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:10px 0 14px}
.card{border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:#fff}.card h4{margin:0 0 4px;font-size:13px}.card .big{font-size:17px;font-weight:600;color:#173b52}
.bar-row{margin:8px 0}.bar-label{display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px;gap:8px}.bar-track{height:10px;background:#e6eae4;border-radius:5px;overflow:hidden}.bar-fill{height:100%;border-radius:5px}
.fill-compute{background:#205573}.fill-transfer{background:#d9822b}.fill-cache{background:#2f8c8a}.fill-hw{background:#6b5ca5}
.trace-card{border:1px solid var(--line);border-left:4px solid var(--blue);border-radius:6px;padding:10px 12px;margin:8px 0;background:#fff;cursor:pointer}.trace-card:hover{background:var(--blue-pale)}
.status-table{width:100%;border-collapse:collapse;margin:8px 0 14px;font-size:13px}.status-table th,.status-table td{border-bottom:1px solid #e4e6df;padding:7px 6px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
.table-wrap{overflow-x:auto;width:100%}.nowrap{white-space:nowrap}.btn-sm{padding:3px 8px;font-size:12px;white-space:nowrap}
.bg-layer{border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin:10px 0;background:#fff}.bg-layer summary{font-weight:600;color:#173b52;font-size:14px;cursor:pointer}
.why-box{background:var(--blue-pale);border-left:4px solid var(--blue);padding:10px 12px;border-radius:4px;margin:8px 0;font-size:13px}
.eq-card{background:#faf8f2;border:1px solid var(--line);border-radius:6px;padding:8px 10px;margin:6px 0}.eq-expr{font-family:Georgia,"Times New Roman",Consolas,serif;font-size:14px;color:#173b52;margin:4px 0}
.fig-card{border:1px solid var(--line);border-radius:8px;padding:10px;margin:10px 0;background:#fff}.fig-card img{display:block;max-width:100%;height:auto;border-radius:6px;border:1px solid var(--line);margin:6px 0}
.dual-grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:10px}
.canvas-wrap{position:relative;display:block;width:100%;border:1px solid var(--line);border-radius:8px;overflow:hidden;background:var(--surface);margin:8px 0 10px}.canvas-wrap img{display:block;width:100%;height:auto}
.hotspot{position:absolute;border:2px solid rgba(32,85,115,0.85);background:rgba(43,122,168,0.16);border-radius:4px;cursor:pointer;padding:0}.hotspot span{position:absolute;top:2px;left:4px;font-size:11px;background:rgba(23,59,82,0.86);color:#fff;padding:1px 5px;border-radius:3px}
.hotspot-poly{position:absolute;inset:0;border:none;padding:0;background:transparent;cursor:pointer}.hotspot-poly:hover,.hotspot-poly:focus-visible{background:var(--highlight)}
.hotspot-marker{position:absolute;display:grid;place-items:center;transform:translate(-50%,-50%);width:30px;height:30px;border:2px solid var(--blue);border-radius:50%;background:var(--surface);color:var(--blue);font-weight:700;font-size:13px;padding:0;cursor:pointer;box-shadow:0 1px 4px rgba(0,0,0,0.12)}
.hotspot-marker:hover,.hotspot-marker:focus-visible{background:var(--blue);color:#fff}
.hotspot-nav{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:6px;margin:6px 0 14px}
.hotspot-nav button{display:flex;align-items:center;gap:6px;text-align:left;padding:7px 9px;border:1px solid var(--line);background:#fff;border-radius:6px;font-size:13px;font-weight:600;color:var(--blue)}
.hotspot-nav button:hover{background:var(--blue-pale)}
.form-row{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:8px 0}.form-box{border:1px solid var(--line);border-radius:8px;padding:12px;background:#faf9f4;margin:10px 0}
.view-page{display:none}.view-page.active{display:block}
.stage-hi{outline:2px solid #d9822b;background:#fff8ec !important}
@media(max-width:1050px){.shell{grid-template-columns:1fr}nav,#detail{position:static;max-height:none}.dual-grid,.form-row{grid-template-columns:1fr}}
@media print{header .global-bar,nav,#detail{display:none}.shell{display:block;padding:0}.view-page{display:block !important;break-inside:avoid}}
</style>
<header>
  <div><h1 id="title">SciSim-Opt Workbench</h1><div class="sub" id="summary"></div></div>
  <div class="global-bar">
    <label>全局版本 <select id="global-version"><option value="__current__">当前工作区</option></select></label>
    <label>物理阶段 <select id="global-stage"><option value="__all__">全部阶段</option></select></label>
    <span id="server-badge" class="tag tag-neutral">离线只读模式</span>
  </div>
</header>
<div class="shell">
  <nav id="sidebar"></nav>
  <main class="panel" id="main-views">
    <div id="page-overview" class="view-page active"><h2>项目总览</h2><div id="overview-body"></div></div>
    <div id="page-background" class="view-page"><div id="bg-section"></div></div>
    <div id="page-hw-research" class="view-page"><h2>硬件平台资料研究（官方规格）</h2><div id="hw-research-body"></div></div>
    <div id="page-hw-probing" class="view-page"><h2>硬件平台实际探测与对照</h2><div id="hardware-status-section"></div><div id="hw-probing-body"></div></div>
    <div id="page-physical" class="view-page"><h2>物理过程与数值算法</h2><div id="physical-canvas"></div><div id="physical-body"></div></div>
    <div id="page-dual" class="view-page"><h2>物理与代码双线分析</h2><div id="visual-canvas"></div><div id="dual-body"></div><label style="display:block;margin-top:10px">节点筛选 <select id="filter"><option value="all">全部节点</option><option value="physical">科学背景</option><option value="algorithm">数值算法</option><option value="code">代码结构</option><option value="stage">执行阶段</option><option value="data">数据对象</option></select></label><div id="graph"></div><div id="list"></div><h3>关系列表</h3><div id="edges"></div></div>
    <div id="page-execution" class="view-page"><h2>实际程序执行流程与时间线</h2><div id="execution-body"></div></div>
    <div id="page-dataflow" class="view-page"><h2>完整数据流向与生命周期</h2><div id="dataflow-body"></div></div>
    <div id="page-performance" class="view-page"><h2>性能剖析、热点与 Roofline 建模</h2><div id="perf-dashboard"></div><div id="roofline-section"></div><div id="bottleneck-section"></div><h3>运行与测量清单</h3><div id="runs"></div></div>
    <div id="page-ideas" class="view-page"><h2>优化思路池（Optimization Idea Pool）</h2><div id="ideas-body"></div></div>
    <div id="page-experiments" class="view-page"><h2>程序优化实验与正确性验证</h2><div id="claims"></div></div>
    <div id="page-versions" class="view-page"><h2>版本管理、演化树与五维对比</h2><div id="versions-body"></div><div id="gaps"></div></div>
  </main>
  <aside class="panel" id="detail"><h2>证据与源码查看器</h2><p class="muted">点击任意节点、物理阶段、硬件条目、性能指标、思路、实验或历史版本，在此查看详细证据、来源分类与窗口源码高亮。</p></aside>
</div>
<script type="application/json" id="payload">__PAYLOAD__</script>
<script>
const BOOT=JSON.parse(document.getElementById('payload').textContent);
let a=BOOT.analysis;
const snapshots=BOOT.snapshots||{}, canvas_asset=BOOT.canvas_asset, hw_diag_asset=BOOT.hw_diag_asset, bg_assets=BOOT.bg_assets||{}, version_snapshots=BOOT.version_snapshots||{}, project_config=BOOT.project_config, api_base=BOOT.api_base;
const $=id=>document.getElementById(id);
const append=(parent,tag,text,cls)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;parent.append(el);return el};
const STATUS_LABELS={
 probed:'已探测',measured:'已测量',not_probed:'未探测',probe_failed:'探测失败',
 unverified:'未查证',source_confirmed:'源码已确认',insufficient_data:'数据不足，不生成',
 observed:'已观测',inferred:'推断',unconfirmed:'待确认',estimated:'理论/估算',
 to_research:'待研究',to_verify:'待验证',in_experiment:'实验中',validated:'已验证',failed:'失败',deferred:'暂缓',proposed:'待研究',planned:'计划中',testing:'实验中',rejected:'已拒绝'
};
const ORIGIN_LABELS={
 official_doc:'官方资料',user_input:'用户输入',source_analysis:'源码分析',
 actual_probe:'实际探测',theoretical_calculation:'理论计算',ai_hypothesis:'AI 假设'
};
function statusText(s){return STATUS_LABELS[s]||s||'未探测';}
function originText(o){return ORIGIN_LABELS[o]||o||'未标注';}
function statusTagClass(s){
 if(['probed','measured','source_confirmed','observed','validated','accepted','pass'].includes(s))return 'tag tag-ok';
 if(['probe_failed','failed','rejected','fail','regressed'].includes(s))return 'tag tag-err';
 if(['not_probed','unverified','insufficient_data','unconfirmed','deferred'].includes(s))return 'tag tag-neutral';
 return 'tag tag-warn';
}
function button(parent,label,action,cls='item'){const b=append(parent,'button',label,cls);b.onclick=action;return b;}
function truncate(text,limit){return text.length>limit?text.slice(0,limit-1)+'…':text;}
function measureTextPx(text,asciiPx=7.2){
 let w=0;
 for(const ch of String(text||''))w+=ch.charCodeAt(0)>255?asciiPx*1.92:asciiPx;
 return Math.ceil(w);
}
function wrapSvgLines(text,maxPx,asciiPx=7.0){
 const s=String(text||'');
 if(!s)return [''];
 const lines=[];let cur='',w=0;
 for(const ch of s){
  const cw=ch.charCodeAt(0)>255?asciiPx*1.92:asciiPx;
  if(cur&&w+cw>maxPx){lines.push(cur);cur=ch;w=cw;}
  else{cur+=ch;w+=cw;}
 }
 if(cur)lines.push(cur);
 return lines;
}
function svgEl(tag,attrs){const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [k,v]of Object.entries(attrs))el.setAttribute(k,v);return el;}

const NAV_ITEMS=[
 ['overview','项目总览'],['background','科学背景'],['hw-research','硬件资料'],['hw-probing','硬件实测'],
 ['physical','物理流程'],['dual','双线分析'],['execution','执行流程'],['dataflow','数据流向'],
 ['performance','性能分析'],['ideas','优化思路池'],['experiments','优化实验'],['versions','版本管理']
];
let currentPage='overview', selectedStage='__all__', currentVersionKey='__current__';
let entities=[], byId=new Map(), runsById=new Map(), sources=new Map(), evidence=new Map();

if(api_base){$('server-badge').textContent='本地受控服务已连接';$('server-badge').className='tag tag-ok';}

function rebuildIndexes(){
 entities=[...(a.nodes||[]),...(a.data_objects||[])];
 byId=new Map(entities.map(x=>[x.id,x]));
 runsById=new Map((a.runs||[]).map(x=>[x.id,x]));
 sources=new Map((a.sources||[]).map(x=>[x.id,x]));
 evidence=new Map((a.evidence||[]).map(x=>[x.id,x]));
}
function buildSidebar(){
 const nav=$('sidebar');nav.replaceChildren();
 NAV_ITEMS.forEach(([key,label])=>{
  const btn=append(nav,'button',label,`nav-btn${currentPage===key?' active':''}`);
  btn.onclick=()=>{
   currentPage=key;
   document.querySelectorAll('.view-page').forEach(p=>p.classList.remove('active'));
   $(`page-${key}`).classList.add('active');
   buildSidebar();
   if(key==='versions')renderVersions();
   if(key==='dual')refreshGraph();
  };
 });
}
function populateGlobalSelectors(){
 const vs=$('global-version');vs.replaceChildren();
 append(vs,'option','当前工作区').value='__current__';
 for(const v of BOOT.analysis.versions||[]){
  const hasSnap=Boolean(version_snapshots[v.id]);
  const opt=append(vs,'option',`${v.id} [${v.role}]${hasSnap?' (快照)':' (元数据)'}`);
  opt.value=v.id;
 }
 vs.value=currentVersionKey;
 vs.onchange=()=>{
  currentVersionKey=vs.value;
  a=(currentVersionKey==='__current__'||!version_snapshots[currentVersionKey])?BOOT.analysis:version_snapshots[currentVersionKey].analysis;
  renderAll();
 };
 const ss=$('global-stage');ss.replaceChildren();
 append(ss,'option','全部物理阶段').value='__all__';
 for(const n of (a.nodes||[]).filter(x=>x.kind==='physical'||x.kind==='algorithm')){
  const opt=append(ss,'option',`${n.id} · ${truncate(n.label,22)}`);opt.value=n.id;
 }
 ss.value=selectedStage;
 ss.onchange=()=>{selectedStage=ss.value;renderAll();};
}
function stageRelatedIds(){
 if(selectedStage==='__all__')return null;
 const rel=new Set([selectedStage]);
 for(const e of a.edges||[]){
  if(e.from===selectedStage)rel.add(e.to);
  if(e.to===selectedStage)rel.add(e.from);
 }
 // 2-hop: code -> data_objects
 for(const e of a.edges||[]){
  if(rel.has(e.from))rel.add(e.to);
 }
 return rel;
}
function showSource(ref,parent){
 const source=sources.get(ref);if(!source){append(parent,'p',`缺失源码引用：${ref}`,'warning');return;}
 const snap=currentVersionKey==='__current__'?snapshots[ref]:null;
 const state=snap?.state||(currentVersionKey==='__current__'?'not embedded':'historical snapshot');
 append(parent,'h3',`${source.path}:${source.start_line}–${source.end_line}`);
 append(parent,'p',`快照状态：${state}${snap?.encoding?` · 编码：${snap.encoding}`:''} · SHA-256：${source.sha256||'未记录'}`,'muted');
 if(state==='stale'){append(parent,'p',snap?.line_ending_mismatch?'源码哈希不一致（仅 CRLF/LF 差异），行号已标记过期。':'源码已变化，原行号映射过期。','warning');return;}
 if(!snap?.snippet_lines?.length){append(parent,'p',snap?.error||'未嵌入当前版本源码快照。','warning');return;}
 const pre=append(parent,'pre');
 const startLine=snap.snippet_start||1;
 snap.snippet_lines.forEach((content,idx)=>{
  const ln=startLine+idx;
  const line=append(pre,'code',`${String(ln).padStart(5)}  ${content}`,'line');
  if(ln>=source.start_line&&ln<=source.end_line)line.classList.add('highlight');
 });
}
function show(item){
 const d=$('detail');d.replaceChildren();append(d,'h2',item.title||item.label||item.name||item.text||item.change||item.id||'详情');
 const meta=[];
 if(item.kind)meta.push([`类型: ${item.kind}`,'tag']);
 if(item.status)meta.push([`状态: ${statusText(item.status)}`,statusTagClass(item.status)]);
 if(item.probe_status)meta.push([`探测状态: ${statusText(item.probe_status)}`,statusTagClass(item.probe_status)]);
 if(item.source_origin)meta.push([`来源分类: ${originText(item.source_origin)}`,'tag']);
 if(item.version_role||item.role)meta.push([`版本角色: ${item.version_role||item.role}`,'tag']);
 if(item.run_track)meta.push([`运行轨道: ${item.run_track==='clean_benchmark'?'纯净基准':'剖析采样'}`,'tag']);
 if(item.relation)meta.push([`关系: ${item.relation}`,'tag']);
 if(item.quality)meta.push([`质量: ${statusText(item.quality)}`,statusTagClass(item.quality)]);
 if(item.correctness)meta.push([`正确性: ${item.correctness}`,statusTagClass(item.correctness)]);
 if(item.outcome)meta.push([`实验结论: ${item.outcome}`,'tag']);
 if(item.user_decision)meta.push([`用户决策: ${item.user_decision}`,statusTagClass(item.user_decision)]);
 if(meta.length){const bar=append(d,'div');meta.forEach(([txt,cls])=>append(bar,'span',txt,cls));}
 if(item.description||item.meaning||item.hypothesis||item.caption||item.summary||item.notes)append(d,'p',item.description||item.meaning||item.hypothesis||item.caption||item.summary||item.notes);
 if(item.observe){const ob=append(d,'div',undefined,'why-box');append(ob,'strong','怎样在模拟结果里核对：');append(ob,'span',item.observe);}
 if(item.source_attribution)append(d,'p',`图片来源标注：${item.source_attribution}`,'muted');
 if(item.value!==undefined){
  const valStr=item.value===null?`null（${statusText(item.probe_status||item.quality||'not_probed')}）`:`${item.value} ${item.unit||''}`;
  append(d,'p',`数值：${valStr}（方法：${item.method||item.command||'-'}，范围：${item.scope||item.conditions||'-'}）`);
 }
 if(item.evidence_ids?.length){
  append(d,'h3','关联证据');
  for(const id of item.evidence_ids){
   const ev=evidence.get(id);
   const rmode=ev?.extensions?.retrieval_mode;
   const modeLine=rmode==='live_http'?`\n抓取方式：真实联网抓取 (HTTP ${ev.extensions.http_status??'-'} · ${ev.extensions.elapsed_ms??'-'} ms · 渠道: ${ev.extensions.channel_name||'自定义网址'})`:rmode==='local_snapshot'?`\n抓取方式：本地离线快照归档（非实时联网 · 渠道: ${ev.extensions.channel_name||'自定义'}）`:'';
   append(d,'pre',ev?`${ev.id} [${ev.kind}${ev.source_origin?` / ${originText(ev.source_origin)}`:''}] ${ev.locator}\n范围：${ev.scope}${modeLine}${ev.command?`\n命令：${ev.command}`:''}${ev.url?`\n链接：${ev.url}`:''}${ev.artifact_path?`\n归档路径：${ev.artifact_path}`:''}${ev.run_id?`\n运行：${ev.run_id}`:''}`:`缺失证据 ${id}`);
  }
 }
 for(const ref of item.source_refs||[]){if(sources.has(ref))showSource(ref,d);}
 for(const id of item.evidence_ids||[]){const ev=evidence.get(id);if(ev?.source_ref&&!(item.source_refs||[]).includes(ev.source_ref))showSource(ev.source_ref,d);}
 if(item.from){append(d,'h3','关联实体');for(const id of [item.from,item.to]){const node=byId.get(id);if(node)button(d,node.label,()=>show(node));}}
 const raw=append(d,'details');append(raw,'summary','查看完整原始 JSON');append(raw,'pre',JSON.stringify(item,null,2));
}
function renderOverview(){
 const host=$('overview-body');host.replaceChildren();
 const grid=append(host,'div',undefined,'tier-grid');
 [
  ['Schema 版本',`v${a.schema_version}`],['物理/代码节点',`${(a.nodes||[]).length} 个`],
  ['数据对象',`${(a.data_objects||[]).length} 个`],['运行记录',`${(a.runs||[]).length} 次`],
  ['优化思路池',`${(a.optimization_ideas||[]).length} 条`],['版本快照',`${(a.versions||[]).length} 个`],
 ].forEach(([k,v])=>{const c=append(grid,'div',undefined,'card');append(c,'h4',k);append(c,'div',v,'big');});
 if(a.project.competition_profile){
  append(host,'h3','赛题规则与约束');
  const cp=a.project.competition_profile;
  const bar=append(host,'div');
  if(cp.series)append(bar,'span',`竞赛: ${cp.series}`,'tag');
  if(cp.task_type)append(bar,'span',`类型: ${cp.task_type}`,'tag');
  if(cp.allow_source_modification!==undefined)append(bar,'span',`允许改源码: ${cp.allow_source_modification}`,'tag');
  if(cp.allow_mixed_precision!==undefined)append(bar,'span',`允许混合精度: ${cp.allow_mixed_precision}`,'tag');
  if(cp.power_limit_watts)append(bar,'span',`功耗上限: ${cp.power_limit_watts}W`,'tag tag-warn');
 }
 if(project_config?.paths){
  append(host,'h3','统一根路径配置（project.config.json）');
  const tbl=append(host,'table',undefined,'status-table');
  const hr=append(tbl,'tr');['配置项','解析后路径'].forEach(h=>append(hr,'th',h));
  ['project_root','source_root','analysis_root','versions_root','optimization_root','performance_root','build_root'].forEach(k=>{
   if(project_config.paths[k]){const tr=append(tbl,'tr');append(tr,'td',k);append(tr,'td',project_config.paths[k],'muted');}
  });
 }
 if(a.analysis_status){
  append(host,'h3','各分析模块进度与状态');
  const tbl=append(host,'table',undefined,'status-table');
  const hr=append(tbl,'tr');['模块','状态','说明'].forEach(h=>append(hr,'th',h));
  for(const [mod,st] of Object.entries(a.analysis_status)){
   const tr=append(tbl,'tr');
   append(tr,'td',mod);
   const td=append(tr,'td');append(td,'span',statusText(st.status),statusTagClass(st.status));
   append(tr,'td',st.summary||'-','muted');
  }
 }
}
function renderResearchChannels(host){
 const bg=a.background||{};
 const channels=(bg.search_channels&&bg.search_channels.length)?bg.search_channels:(project_config?.research_channels||[]);
 const det=append(host,'details',undefined,'bg-layer');det.open=true;
 const enabledCnt=channels.filter(c=>c.enabled!==false).length;
 append(det,'summary',`联网资料查找渠道设置（已启用 ${enabledCnt}/${channels.length} 个站点，支持人为添加网站名或网址）`);
 append(det,'p','说明：联网调研与硬件查证优先从下列可配置的网站渠道检索并保存原始快照；严格区分“真实联网抓取 (live_http)”与“本地离线快照 (local_snapshot)”。','muted');
 if(channels.length){
  const tw=append(det,'div',undefined,'table-wrap');
  const tbl=append(tw,'table',undefined,'status-table');
  const hr=append(tbl,'tr');['网站名称','网址 / 检索入口','类别','来源','状态','操作'].forEach(h=>append(hr,'th',h,'nowrap'));
  channels.forEach(ch=>{
   const tr=append(tbl,'tr');
   append(tr,'td',ch.name,'nowrap');
   append(tr,'td',ch.url||'(按网站名称定向检索)','muted');
   append(tr,'td',ch.category||'general','nowrap');
   append(tr,'td',ch.added_by==='user'?'用户设置':'默认渠道','muted nowrap');
   const stTd=append(tr,'td',undefined,'nowrap');
   append(stTd,'span',ch.enabled!==false?'已启用':'已停用',ch.enabled!==false?'tag tag-ok':'tag tag-neutral');
   const actTd=append(tr,'td',undefined,'nowrap');
   if(api_base){
    const tBtn=append(actTd,'button',ch.enabled!==false?'停用':'启用','btn-sm');
    tBtn.style.marginRight='4px';
    tBtn.onclick=async()=>{
     const r=await fetch(`${api_base}/api/research/channels/toggle`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:ch.id,enabled:ch.enabled===false})});
     if(r.ok)location.reload();
    };
    const rBtn=append(actTd,'button','删除','btn-sm');
    rBtn.onclick=async()=>{
     const r=await fetch(`${api_base}/api/research/channels/remove`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:ch.id})});
     if(r.ok)location.reload();
    };
   }else{
    append(actTd,'span','CLI 管理','muted');
   }
  });
 }
 const formBox=append(det,'div',undefined,'form-box');
 append(formBox,'strong','+ 添加查找网站（可输入网站名称或网址）');
 const row=append(formBox,'div',undefined,'form-row');
 const siteIn=append(row,'input');siteIn.placeholder='网站名称或网址，如 IEEE Xplore / LAMMPS / 知网 / https://www.openlb.net';
 const catSel=append(row,'select');
 [['paper','论文/预印本 (paper)'],['background','科学背景 (background)'],['hardware','硬件手册 (hardware)'],['code','开源代码 (code)'],['general','综合 (general)']].forEach(([v,l])=>{append(catSel,'option',l).value=v;});
 const addBtn=append(formBox,'button','添加查找渠道','btn-primary');
 const msg=append(formBox,'div','','muted');msg.style.marginTop='6px';
 addBtn.onclick=async()=>{
  const val=siteIn.value.trim();
  if(!val){msg.textContent='请输入网站名称或完整网址。';return;}
  if(api_base){
   const resp=await fetch(`${api_base}/api/research/channels/add`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({site:val,category:catSel.value})});
   const res=await resp.json();
   if(resp.ok){location.reload();}else{msg.textContent=res.error||'添加失败';}
  }else{
   msg.textContent=`离线只读模式：请在终端执行 python scripts/web_research.py add-channel --workspace <analysis目录> --site "${val}" --category ${catSel.value}`;
  }
 };
}
function renderBackgroundSection(){
 const host=$('bg-section');host.replaceChildren();
 append(host,'h2','科学背景与模型解读（由浅入深）');
 renderResearchChannels(host);
 const bg=a.background;
 if(!bg||(!bg.subject&&!bg.real_world_context&&!bg.physical_model&&!bg.mathematical_model&&!(bg.figures||[]).length&&!(bg.references||[]).length)){
  append(host,'p','尚未录入科学背景研究内容（状态：未探测）。请运行 sci-background-research 或 record_background.py。','muted');return;
 }
 const topBar=append(host,'div');
 if(bg.online_research_status)append(topBar,'span',`联网资料调研: ${statusText(bg.online_research_status)}`,statusTagClass(bg.online_research_status));
 if(bg.subject?.domain)append(topBar,'span',`领域: ${bg.subject.domain}`,'tag');
 if(bg.subject||bg.real_world_context){
  const det=append(host,'details',undefined,'bg-layer');det.open=true;
  append(det,'summary',`一、现实问题与研究对象：${bg.subject?.title||a.project.name}`);
  if(bg.subject?.summary)append(det,'p',bg.subject.summary);
  if(bg.real_world_context?.summary)append(det,'p',bg.real_world_context.summary);
  if(bg.real_world_context?.why_compute){const box=append(det,'div',undefined,'why-box');append(box,'strong','为什么程序需要进行这些计算：');append(box,'span',bg.real_world_context.why_compute);}
  if(bg.real_world_context?.applications?.length){const w=append(det,'div');bg.real_world_context.applications.forEach(x=>append(w,'span',`应用: ${x}`,'tag'));}
 }
 if(bg.physical_model){
  const pm=bg.physical_model,det=append(host,'details',undefined,'bg-layer');det.open=true;
  append(det,'summary','二、物理知识、物理量与相互作用');
  if(pm.summary)append(det,'p',pm.summary);
  if(pm.phenomena?.length){append(det,'h3','涉及物理现象');const ul=append(det,'ul');pm.phenomena.forEach(p=>append(ul,'li',p));}
  if(pm.quantities?.length){
   append(det,'h3','核心物理量');const tbl=append(det,'table',undefined,'status-table');
   const hr=append(tbl,'tr');['符号','名称','单位','含义'].forEach(h=>append(hr,'th',h));
   pm.quantities.forEach(q=>{const tr=append(tbl,'tr');append(tr,'td',q.symbol);append(tr,'td',q.name);append(tr,'td',q.unit||'-');append(tr,'td',q.meaning);});
  }
  if(pm.interactions?.length){append(det,'h3','相互作用');const ul=append(det,'ul');pm.interactions.forEach(p=>append(ul,'li',p));}
 }
 if(bg.mathematical_model){
  const mm=bg.mathematical_model,det=append(host,'details',undefined,'bg-layer');det.open=true;
  append(det,'summary','三、数学模型、控制方程与边界/初始条件');
  if(mm.summary)append(det,'p',mm.summary);
  (mm.governing_equations||[]).forEach(eq=>{const c=append(det,'div',undefined,'eq-card');append(c,'strong',eq.name);append(c,'div',eq.expression,'eq-expr');append(c,'div',eq.meaning,'muted');});
  [['模型假设',mm.assumptions],['边界条件',mm.boundary_conditions],['初始条件',mm.initial_conditions]].forEach(([l,arr])=>{if(arr?.length){append(det,'h3',l);const ul=append(det,'ul');arr.forEach(x=>append(ul,'li',x));}});
 }
 if(bg.figures?.length){
  const det=append(host,'details',undefined,'bg-layer');det.open=true;
  append(det,'summary',`四、科学背景配图与原理示意图（${bg.figures.length}）`);
  bg.figures.forEach(fig=>{
   const card=append(det,'div',undefined,'fig-card');card.style.cursor='pointer';card.onclick=()=>show(fig);
   append(card,'strong',fig.title);
   const asset=bg_assets?.[fig.id];
   if(asset?.state==='embedded'){const img=append(card,'img');img.src=asset.data_uri;img.alt=fig.title;}
   else append(card,'p',asset?.error||`图片 ${fig.image_path} 未嵌入。`,'warning');
   if(fig.caption)append(card,'p',fig.caption);
   append(card,'div',`来源标注：${fig.source_attribution}`,'muted');
  });
 }
 if(bg.references?.length){
  const det=append(host,'details',undefined,'bg-layer');det.open=true;
  append(det,'summary',`五、文献与证据资料（${bg.references.length}）`);
  bg.references.forEach(ref=>{
   const ext=ref.extensions||{};
   const card=append(det,'div',undefined,'trace-card');card.onclick=()=>show(ref);
   append(card,'strong',ref.title);
   const bar=append(card,'div');
   if(ext.retrieval_mode==='live_http')append(bar,'span',`真实联网抓取 (HTTP ${ext.http_status??'-'})`,'tag tag-ok');
   else if(ext.retrieval_mode==='local_snapshot')append(bar,'span','本地离线快照 (非实时联网)','tag tag-warn');
   append(bar,'span',originText(ref.source_origin),'tag');
   if(ext.channel_name)append(bar,'span',`渠道: ${ext.channel_name}`,'tag');
   if(ext.sha256)append(bar,'span',`SHA-256: ${String(ext.sha256).slice(0,12)}`,'tag tag-neutral');
   append(card,'div',ref.locator,'muted');
  });
 }
}
function renderHardwareResearch(){
 const host=$('hw-research-body');host.replaceChildren();
 const hw=a.hardware||{};
 const tp=hw.target_platform;
 if(tp?.name){append(host,'p',`目标平台：${tp.name} (${tp.model||'-'} / ${tp.vendor||'-'} / ${tp.architecture||'-'})`);}
 if(hw_diag_asset?.state==='embedded'){
  const c=append(host,'div',undefined,'fig-card');append(c,'strong','目标硬件架构与数据路径示意图');
  const img=append(c,'img');img.src=hw_diag_asset.data_uri;img.alt='硬件架构示意图';
 }
 const list=hw.research||[];
 if(!list.length){append(host,'p','尚未查证官方硬件架构与规格资料（状态：未查证）。','muted');return;}
 const tbl=append(host,'table',undefined,'status-table');
 const hr=append(tbl,'tr');['组件','指标/特性','数值','状态','来源','条件/版本'].forEach(h=>append(hr,'th',h));
 list.forEach(it=>{
  const tr=append(tbl,'tr');tr.style.cursor='pointer';tr.onclick=()=>show(it);
  append(tr,'td',`${it.component}${it.category?` (${it.category})`:''}`);append(tr,'td',it.name);
  append(tr,'td',it.value===null?'null':`${it.value} ${it.unit||''}`);
  const td=append(tr,'td');append(td,'span',statusText(it.probe_status),statusTagClass(it.probe_status));
  append(tr,'td',originText(it.source_origin),'muted');append(tr,'td',it.conditions||it.doc_version||'-','muted');
 });
}
function renderHardwareStatusSection(){
 const host=$('hardware-status-section');host.replaceChildren();
 const hw=a.hardware||{};
 const research=hw.research||[], probing=hw.probing||[];
 const findItem=(arr,re)=>arr.find(x=>re.test(x.name||''));
 const findMetric=re=>(a.metrics||[]).find(m=>m.quality==='measured'&&m.value!==null&&re.test(m.name||''));
 const cpuPeak=findItem(research,/(cpu.*peak|官方峰值|峰值算力)/i);
 const cpuProbed=findItem(probing,/(cpu.*(gflops|flops|算力)|实测算力)/i);
 const appFlops=findMetric(/(flops|gflops|tflops|浮点)/i);
 const memBw=findItem(probing,/(bandwidth|带宽|stream)/i)||findMetric(/(bandwidth|带宽)/i);
 const roofStatus=hw.roofline?.status||hw.roofline_status||a.analysis_status?.roofline?.status||'insufficient_data';
 const rows=[
  ['CPU 官方峰值算力',cpuPeak?.value!=null?`${cpuPeak.value} ${cpuPeak.unit||''}`:null,cpuPeak?.probe_status||'unverified',cpuPeak?.source_origin],
  ['CPU 实测算力',cpuProbed?.value!=null?`${cpuProbed.value} ${cpuProbed.unit||''}`:null,cpuProbed?.probe_status||'not_probed',cpuProbed?.source_origin],
  ['程序实际浮点性能',appFlops?`${appFlops.value} ${appFlops.unit||''}`:null,appFlops?'measured':'not_probed',appFlops?.source_origin],
  ['实际内存带宽',memBw&&memBw.value!=null?`${memBw.value} ${memBw.unit||''}`:null,memBw?.probe_status||(memBw?.quality==='measured'?'measured':'not_probed'),memBw?.source_origin],
  ['Roofline 实测性能点',roofStatus==='measured'||roofStatus==='probed'?'已生成':null,roofStatus,null],
 ];
 const tbl=append(host,'table',undefined,'status-table');
 const hdr=append(tbl,'tr');['关键硬件/性能指标','数值 / 状态','状态标注','信息来源'].forEach(h=>append(hdr,'th',h));
 rows.forEach(([label,val,st,orig])=>{
  const tr=append(tbl,'tr');append(tr,'td',label);append(tr,'td',val||statusText(st),val?'':'muted');
  const td=append(tr,'td');append(td,'span',statusText(st),statusTagClass(st));
  append(tr,'td',orig?originText(orig):'-','muted');
 });
 const pBody=$('hw-probing-body');pBody.replaceChildren();
 const env=hw.environment_identity;
 if(env){
  const cls=env.is_target_environment?'tag tag-ok':'tag tag-warn';
  append(pBody,'div',`当前主机: ${env.current_host} · 运行节点: ${env.runtime_node} · ${env.is_target_environment?'目标运行环境':'开发机环境（不可替代目标机实测）'}`,cls);
 }
 if(!probing.length){append(pBody,'p','尚无实际硬件探测记录（状态：未探测）。','muted');return;}
 probing.forEach(item=>{
  const v=item.value===null?`null (${statusText(item.probe_status)})`:`${item.value} ${item.unit||''}`;
  button(pBody,`[${item.component}] ${item.name}: ${v} · ${statusText(item.probe_status)}`,()=>show(item));
 });
}
function renderPhysical(){
 const host=$('physical-body');host.replaceChildren();
 const nm=a.numerical_model;
 const phases=(a.nodes||[]).filter(n=>n.kind==='physical'||n.kind==='algorithm');
 if(!nm&&!phases.length){append(host,'p','尚未分析物理过程与数值算法（状态：未探测）。','muted');return;}
 if(nm?.summary)append(host,'p',nm.summary);
 if(nm?.discretization_methods?.length){const w=append(host,'div');nm.discretization_methods.forEach(m=>append(w,'span',`离散方法: ${m}`,'tag'));}
 (nm?.governing_equations||[]).forEach(eq=>{const c=append(host,'div',undefined,'eq-card');append(c,'strong',eq.name||'方程');append(c,'div',eq.expression||'','eq-expr');if(eq.meaning)append(c,'div',eq.meaning,'muted');});
 if(nm?.iteration_hierarchy?.length){
  append(host,'h3','迭代层次结构');
  nm.iteration_hierarchy.forEach(lv=>append(host,'div',`${lv.level||'-'}：${lv.description||JSON.stringify(lv)}`,'trace-card'));
 }
 append(host,'h3','物理与算法阶段流程（点击查看详情与映射）');
 const rel=stageRelatedIds();
 phases.forEach(n=>{
  const b=button(host,`[${n.kind}] ${n.label} (${n.id}) · ${statusText(n.probe_status||n.status)}`,()=>show(n));
  if(rel&&rel.has(n.id))b.classList.add('stage-hi');
 });
}
function renderDualLine(){
 const host=$('dual-body');host.replaceChildren();
 const phys=(a.nodes||[]).filter(n=>n.kind==='physical'||n.kind==='algorithm');
 const codes=(a.nodes||[]).filter(n=>n.kind==='code');
 const rel=stageRelatedIds();
 const grid=append(host,'div',undefined,'dual-grid');
 const left=append(grid,'div');append(left,'h3','物理与数值算法线路');
 const right=append(grid,'div');append(right,'h3','程序代码结构线路');
 const implEdges=(a.edges||[]).filter(e=>e.relation==='implements');
 if(!phys.length)append(left,'p','暂无物理/算法节点','muted');
 if(!codes.length)append(right,'p','暂无代码节点','muted');
 phys.forEach(n=>{
  const mapped=implEdges.filter(e=>e.to===n.id||e.from===n.id).map(e=>e.from===n.id?e.to:e.from);
  const b=button(left,`${n.label} → 映射代码 ${mapped.length} 处`,()=>{show(n);});
  if(rel&&rel.has(n.id))b.classList.add('stage-hi');
 });
 codes.forEach(n=>{
  const mapped=implEdges.filter(e=>e.from===n.id||e.to===n.id).map(e=>e.from===n.id?e.to:e.from);
  const b=button(right,`${n.label} ← 关联物理 ${mapped.length} 项`,()=>{show(n);});
  if(rel&&rel.has(n.id))b.classList.add('stage-hi');
 });
}
function renderVisualCanvasInto(host){
 host.replaceChildren();
 const vc=a.visual_canvas;if(!vc)return;
 append(host,'h3','物理/流程交互式主体图画布（点击不规则区域、编号圆点或下方导航查看机理与源码）');
 if(vc.caption)append(host,'p',vc.caption,'muted');
 if(!canvas_asset||canvas_asset.state!=='embedded'){append(host,'p',canvas_asset?.error||`主体图 ${vc.image_path} 未嵌入。`,'warning');return;}
 const wrap=append(host,'div',undefined,'canvas-wrap');
 const img=append(wrap,'img');img.src=canvas_asset.data_uri;img.alt=vc.alt||vc.caption||vc.image_path;
 const hotspots=vc.hotspots||[];
 const openHotspot=hs=>{
  const target=byId.get(hs.target_id);
  if(target){
   const enriched=hs.observe?{...target,observe:hs.observe}:target;
   show(enriched);
  }
 };
 hotspots.forEach((hs,idx)=>{
  const isPoly=(hs.shape==='polygon')||(Array.isArray(hs.points)&&hs.points.length>=3);
  if(isPoly){
   const polyStr=hs.points.map(p=>`${(p[0]*100).toFixed(2)}% ${(p[1]*100).toFixed(2)}%`).join(', ');
   const polyBtn=append(wrap,'button',undefined,'hotspot-poly');
   polyBtn.style.clipPath=`polygon(${polyStr})`;
   polyBtn.title=hs.label;
   polyBtn.setAttribute('aria-label',`${idx+1} ${hs.label}`);
   polyBtn.onclick=()=>openHotspot(hs);
   const mx=hs.marker?hs.marker[0]:hs.points.reduce((s,p)=>s+p[0],0)/hs.points.length;
   const my=hs.marker?hs.marker[1]:hs.points.reduce((s,p)=>s+p[1],0)/hs.points.length;
   const mk=append(wrap,'button',String(idx+1),'hotspot-marker');
   mk.style.left=`${(mx*100).toFixed(2)}%`;mk.style.top=`${(my*100).toFixed(2)}%`;
   mk.title=hs.label;mk.setAttribute('aria-label',`${idx+1} ${hs.label}`);
   mk.onclick=()=>openHotspot(hs);
  }else{
   const btn=append(wrap,'button',undefined,'hotspot');
   btn.style.left=`${hs.x*100}%`;btn.style.top=`${hs.y*100}%`;btn.style.width=`${hs.w*100}%`;btn.style.height=`${hs.h*100}%`;
   btn.title=hs.label;append(btn,'span',hs.label);
   btn.onclick=()=>openHotspot(hs);
  }
 });
 if(hotspots.length){
  const nav=append(host,'div',undefined,'hotspot-nav');
  hotspots.forEach((hs,idx)=>{
   const b=append(nav,'button',`${String(idx+1).padStart(2,'0')} · ${hs.label}`);
   b.onclick=()=>openHotspot(hs);
  });
 }
}
function renderVisualCanvas(){
 renderVisualCanvasInto($('visual-canvas'));
 if($('physical-canvas'))renderVisualCanvasInto($('physical-canvas'));
}
function edgeStyle(edge){
 if(edge.relation==='observed_call')return {stroke:'#1e5a96',width:'2.2',dash:''};
 if(['reads','writes','updates','communicates'].includes(edge.relation))return {stroke:'#2f8c8a',width:'1.5',dash:'2 3'};
 return {stroke:'#69839a',width:'1.4',dash:edge.status==='observed'?'':'5 4'};
}
function draw(items){
 const host=$('graph');host.replaceChildren();if(!items.length){append(host,'p','当前视图没有节点。','muted');return;}
 if(items.length>60){append(host,'p','节点较多（>60），请使用下方可点击列表或筛选。','muted');return;}
 const svg=svgEl('svg',{});host.append(svg);
 const defs=svgEl('defs',{}),marker=svgEl('marker',{id:'arrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:5,markerHeight:5,orient:'auto-start-reverse'});
 marker.append(svgEl('path',{d:'M 0 0 L 10 5 L 0 10 z',fill:'#506b85'}));defs.append(marker);svg.append(defs);
 const positions=new Map();
 let curY=16, maxBoxRight=460;
 const nodeEls=[];
 for(const item of items){
  const kind=item.kind||'data';
  const fullLabel=`${kind} · ${item.label} · ${item.status}`;
  const lines=wrapSvgLines(fullLabel,460,6.8);
  const boxH=Math.max(36,16+lines.length*18);
  const estW=Math.max(240,Math.max(...lines.map(l=>measureTextPx(l,7.2)))+26);
  const g=svgEl('g',{});
  const rect=svgEl('rect',{x:24,y:curY,width:estW,height:boxH,rx:kind==='data'?14:6,class:`node-${kind}`});
  g.append(rect);
  const ttl=svgEl('title',{});ttl.textContent=fullLabel;g.append(ttl);
  const textEls=[];
  lines.forEach((ln,li)=>{
   const t=svgEl('text',{x:36,y:curY+22+li*18});t.textContent=ln;g.append(t);textEls.push(t);
  });
  g.onclick=()=>show(item);svg.append(g);
  // Adaptive border width using live browser getBBox when visible
  let liveW=estW;
  try{
   const maxBBox=Math.max(...textEls.map(el=>el.getBBox().width||0));
   if(maxBBox>0)liveW=Math.max(220,Math.ceil(maxBBox)+28);
  }catch(_){}
  rect.setAttribute('width',String(liveW));
  positions.set(item.id,{x:24,y:curY,w:liveW,h:boxH});
  maxBoxRight=Math.max(maxBoxRight,24+liveW);
  nodeEls.push(g);
  curY+=boxH+18;
 }
 let ei=0, maxCurveX=maxBoxRight+40;
 for(const edge of a.edges||[]){
  const p=positions.get(edge.from),q=positions.get(edge.to);if(!p||!q)continue;
  const st=edgeStyle(edge),ctrlX=maxBoxRight+36+(ei%6)*22;ei++;
  maxCurveX=Math.max(maxCurveX,ctrlX+16);
  const path=svgEl('path',{d:`M ${p.x+p.w} ${p.y+p.h/2} C ${ctrlX} ${p.y+p.h/2} ${ctrlX} ${q.y+q.h/2} ${q.x+q.w} ${q.y+q.h/2}`,fill:'none',stroke:st.stroke,'stroke-width':st.width,'stroke-dasharray':st.dash,'marker-end':'url(#arrow)'});
  path.style.cursor='pointer';path.onclick=()=>show(edge);svg.insertBefore(path,nodeEls[0]||null);
 }
 svg.setAttribute('viewBox',`0 0 ${Math.max(640,maxCurveX)} ${curY+12}`);
}
function refreshGraph(){
 const filter=$('filter').value;const items=entities.filter(x=>filter==='all'||(x.kind||'data')===filter);
 $('list').replaceChildren();draw(items);
 for(const item of items)button($('list'),`${item.label} [${item.kind||'data'} / ${item.status}]`,()=>show(item));
 $('edges').replaceChildren();const ids=new Set(items.map(x=>x.id));
 for(const edge of (a.edges||[]).filter(x=>filter==='all'||ids.has(x.from)||ids.has(x.to))){
  button($('edges'),`${byId.get(edge.from)?.label||edge.from} → ${byId.get(edge.to)?.label||edge.to} · ${edge.relation} [${edge.status}]`,()=>show(edge));
 }
}
function renderExecution(){
 const host=$('execution-body');host.replaceChildren();
 const tr=a.execution_trace;
 if(!tr){append(host,'p','尚未采集动态执行流程（状态：未探测）。请运行 analyze_code_and_dataflow.py trace-python 或 stage_instrument.py ingest。','muted');return;}
 const rsum=tr.extensions?.rank_summary;
 const rankInfo=rsum?` · Ranks: ${rsum.total_ranks} · 最大不均衡度: ${rsum.max_imbalance_ratio}x`:'';
 append(host,'div',`状态: ${statusText(tr.probe_status)} · 运行 ID: ${tr.run_id||'-'} · 入口: ${tr.entry_command||'-'}${rankInfo}`,statusTagClass(tr.probe_status));
 const mpiStats=tr.extensions?.mpi_rank_stats||[];
 if(mpiStats.length){
  append(host,'h3','MPI 多 Rank 阶段耗时与负载均衡统计');
  const tbl=append(host,'table',undefined,'status-table');
  const hr=append(tbl,'tr');['阶段','Rank 数','Min / Avg / Max (ms)','不均衡度 (Max/Avg)','最慢 Rank'].forEach(h=>append(hr,'th',h));
  mpiStats.forEach(st=>{
   const r=append(tbl,'tr');
   append(r,'td',`${st.label||st.stage_id} (${st.stage_id})`);
   append(r,'td',String(st.rank_count));
   append(r,'td',`${st.min_ms} / ${st.avg_ms} / ${st.max_ms}`);
   const imbTd=append(r,'td');
   append(imbTd,'span',`${st.imbalance_ratio}x`,st.imbalance_ratio>=1.35?'tag tag-err':st.imbalance_ratio>=1.15?'tag tag-warn':'tag tag-ok');
   append(r,'td',`Rank ${st.slowest_rank}`);
  });
 }
 if(tr.parallel_events?.length){
  const ranks=[...new Set(tr.parallel_events.map(e=>e.rank??0))].sort((x,y)=>x-y);
  if(ranks.length>1){
   append(host,'h3',`并行 Rank 时间线泳道（${ranks.length} 个 MPI Rank）`);
   const maxEnd=Math.max(...tr.parallel_events.map(e=>e.end_ms||e.duration_ms||0),0.001);
   ranks.forEach(rk=>{
    const rkEvs=tr.parallel_events.filter(e=>(e.rank??0)===rk);
    const totalDur=rkEvs.reduce((s,e)=>s+(e.duration_ms||0),0);
    const row=append(host,'div',undefined,'bar-row');
    const lbl=append(row,'div',undefined,'bar-label');
    append(lbl,'span',`Rank ${rk} (${rkEvs.length} 个阶段事件)`);
    append(lbl,'span',`累计 ${totalDur.toFixed(2)} ms`);
    const track=append(row,'div',undefined,'bar-track');track.style.position='relative';track.style.height='14px';
    rkEvs.forEach(e=>{
     const seg=append(track,'div',undefined,'bar-fill fill-compute');
     seg.style.position='absolute';
     seg.style.left=`${((e.start_ms||0)/maxEnd)*100}%`;
     seg.style.width=`${Math.max(2,((e.duration_ms||0)/maxEnd)*100)}%`;
     seg.title=`Rank ${rk} · ${e.stage_id}: ${e.start_ms||0}-${e.end_ms||e.duration_ms} ms (${e.duration_ms} ms)`;
    });
   });
  }
 }
 if(tr.iteration_counts?.length){
  append(host,'h3','实际函数调用 / 迭代次数');
  const tbl=append(host,'table',undefined,'status-table');
  const hr=append(tbl,'tr');['符号','实际调用次数'].forEach(h=>append(hr,'th',h));
  tr.iteration_counts.forEach(c=>{const r=append(tbl,'tr');append(r,'td',c.symbol);append(r,'td',String(c.count));});
 }
 if(tr.timeline_events?.length){
  append(host,'h3','执行时间线（前 25 个事件）');
  const evs=tr.timeline_events.slice(0,25);
  const maxT=Math.max(...evs.map(e=>e.end_ms||0),0.001);
  evs.forEach(e=>{
   const row=append(host,'div',undefined,'bar-row');
   const lbl=append(row,'div',undefined,'bar-label');
   append(lbl,'span',`${e.symbol} (${e.file||''})`);append(lbl,'span',`${e.start_ms}–${e.end_ms} ms (${e.duration_ms} ms)`);
   const track=append(row,'div',undefined,'bar-track');track.style.position='relative';
   const fill=append(track,'div',undefined,'bar-fill fill-compute');
   fill.style.marginLeft=`${(e.start_ms/maxT)*100}%`;fill.style.width=`${Math.max(2,(e.duration_ms/maxT)*100)}%`;
  });
 }
 if(tr.static_vs_dynamic_diff){
  append(host,'h3','静态可能路径 vs 实际动态路径对照');
  const d=tr.static_vs_dynamic_diff;
  append(host,'p',`已执行静态调用：${(d.executed_static_calls||[]).length} · 未执行静态调用：${(d.unexecuted_static_calls||[]).length} · 仅动态发现：${(d.dynamic_only_calls||[]).length}`,'muted');
 }
}
function renderDataflow(){
 const host=$('dataflow-body');host.replaceChildren();
 const objs=a.data_objects||[];
 if(!objs.length){append(host,'p','尚无数据对象与数据流记录（状态：未探测）。','muted');return;}
 append(host,'p','口径说明：严格区分“理论字节量”（公式估算）、“插桩访问量”（软件插桩/memcpy/MPI 消息量）与“硬件实测流量”（LIKWID/NCU/PMU 硬件 DRAM 计数器）。','muted');
 const rel=stageRelatedIds();
 const tw=append(host,'div',undefined,'table-wrap');
 const tbl=append(tw,'table',undefined,'status-table');
 const hr=append(tbl,'tr');['数据对象','类型 / 布局','形状','归属 / 生命周期','理论字节量','插桩访问量','硬件实测流量'].forEach(h=>append(hr,'th',h,'nowrap'));
 objs.forEach(o=>{
  const tr=append(tbl,'tr');tr.style.cursor='pointer';tr.onclick=()=>show(o);
  if(rel&&rel.has(o.id))tr.classList.add('stage-hi');
  append(tr,'td',o.label);append(tr,'td',`${o.dtype} / ${o.memory_layout||'unknown'}`);
  append(tr,'td',(o.shape||[]).join(' × '));append(tr,'td',`${o.ownership}${o.lifetime?` · ${o.lifetime}`:''}`);
  const theo=o.theoretical_bytes==null?'null (未计算)':`${o.theoretical_bytes} B`;
  const inst=o.instrumented_bytes==null?`null (${statusText(o.instrumented_bytes_status||'not_probed')})`:`${o.instrumented_bytes} B`;
  const hw=o.measured_traffic_bytes==null?`null (${statusText(o.measured_traffic_status||'not_probed')})`:`${o.measured_traffic_bytes} B`;
  append(tr,'td',theo,'muted');
  append(tr,'td',inst,o.instrumented_bytes==null?'muted':'');
  append(tr,'td',hw,o.measured_traffic_bytes==null?'muted':'');
 });
}
function inferTier(m){
 const ext=m.extensions||{};if(ext.perf_tier)return ext.perf_tier;
 const n=(m.name||'').toLowerCase();
 if(['compute','data_transfer','communication','io','wall_time'].includes(ext.perf_category)||/(wall_time|compute|transfer|memcpy|comm|io_time)/.test(n))return 'tier1';
 if(['cache','hw_event','sw_event','bandwidth'].includes(ext.perf_category)||/(cache|l1|llc|tlb|ipc|cycle|instr|branch|fault|switch|migrat|bandwidth)/.test(n))return 'tier2';
 return 'tier3';
}
function inferCategory(m){
 const ext=m.extensions||{};if(ext.perf_category)return ext.perf_category;
 const n=(m.name||'').toLowerCase();
 if(/(transfer|memcpy|h2d|d2h|comm|mpi|io)/.test(n))return 'data_transfer';
 if(/(compute|kernel|solve|wall_time)/.test(n))return 'compute';
 if(/(cache|l1|llc|tlb)/.test(n))return 'cache';
 if(/(fault|switch|migrat|task-clock)/.test(n))return 'sw_event';
 return 'hw_event';
}
function renderPerfDashboard(){
 const host=$('perf-dashboard');host.replaceChildren();
 const byTier={tier1:[],tier2:[],tier3:[]};
 (a.metrics||[]).forEach(m=>{const t=inferTier(m);(byTier[t]||byTier.tier3).push(m);});
 const grid=append(host,'div',undefined,'tier-grid');
 [['tier1','一档：计算与搬运'],['tier2','二档：软硬件与缓存'],['tier3','三档：全量探测']].forEach(([k,t])=>{
  const cnt=byTier[k].filter(m=>m.value!==null).length;
  const c=append(grid,'div',undefined,'card');append(c,'h4',t);
  append(c,'div',cnt?`${cnt} 项有效指标`:'未探测','big');
  append(c,'span',cnt?'已入库':'未探测',cnt?'tag tag-ok':'tag tag-neutral');
 });
 const rel=stageRelatedIds();
 if(byTier.tier1.length){
  append(host,'h3','一档视图：计算 vs 搬运/通信耗时');
  const maxV=Math.max(...byTier.tier1.filter(m=>m.value!==null).map(m=>Math.abs(m.value)),1e-9);
  byTier.tier1.forEach(m=>{
   if(m.value===null){button(host,`${m.run_id||'static'} · ${m.name}: null [${statusText(m.probe_status||m.quality)}]`,()=>show(m));return;}
   const row=append(host,'div',undefined,'bar-row');row.style.cursor='pointer';row.onclick=()=>show(m);
   if(rel&&m.region_id&&rel.has(m.region_id))row.classList.add('stage-hi');
   const lbl=append(row,'div',undefined,'bar-label');append(lbl,'span',`${m.run_id||'static'} · ${m.name}`);append(lbl,'span',`${m.value} ${m.unit} [${statusText(m.quality)}]`);
   const fill=append(append(row,'div',undefined,'bar-track'),'div',undefined,`bar-fill ${inferCategory(m)==='compute'?'fill-compute':'fill-transfer'}`);
   fill.style.width=`${Math.max(3,Math.min(100,(Math.abs(m.value)/maxV)*100))}%`;
  });
 }
 if(byTier.tier2.length){
  append(host,'h3','二档视图：缓存命中率与硬件事件');
  const cards=append(host,'div',undefined,'tier-grid');
  byTier.tier2.forEach(m=>{
   const c=append(cards,'div',undefined,'card');c.style.cursor='pointer';c.onclick=()=>show(m);
   append(c,'h4',m.name);append(c,'div',m.value===null?statusText(m.probe_status||m.quality):`${m.value} ${m.unit}`,'big');
   append(c,'span',`${m.run_id||'static'} · ${statusText(m.quality)}`,'muted');
  });
 }
 if(byTier.tier3.length){
  append(host,'h3','三档视图：全量探测');
  byTier.tier3.forEach(m=>button(host,`${m.run_id||'static'} · ${m.name}: ${m.value===null?'null':`${m.value} ${m.unit}`}`,()=>show(m)));
 }
 // Honest Roofline chart
 const rHost=$('roofline-section');rHost.replaceChildren();
 append(rHost,'h3','Roofline 性能模型');
 const rf=(a.hardware||{}).roofline;
 if(!rf||rf.status!=='measured'||rf.app_gflops==null||rf.app_arithmetic_intensity==null||rf.measured_peak_gflops==null||rf.measured_bandwidth_gbs==null){
  append(rHost,'div','Roofline 实测性能点：数据不足，不生成','tag tag-neutral');
  if(rf?.notes)append(rHost,'p',rf.notes,'muted');
 }else{
  append(rHost,'p',rf.notes,'muted');
  const svg=svgEl('svg',{viewBox:'0 0 560 220'});rHost.append(svg);
  const peak=rf.measured_peak_gflops, bw=rf.measured_bandwidth_gbs, ridge=peak/bw;
  const maxI=Math.max(ridge*4,rf.app_arithmetic_intensity*2,1), maxP=peak*1.2;
  const xOf=i=>55+Math.min(1,Math.max(0,Math.log10(Math.max(i,0.01)/0.01)/Math.log10(maxI/0.01)))*470;
  const yOf=p=>190-Math.min(1,Math.max(0,p/maxP))*160;
  svg.append(svgEl('line',{x1:55,y1:190,x2:530,y2:190,stroke:'#70879c'}));
  svg.append(svgEl('line',{x1:55,y1:20,x2:55,y2:190,stroke:'#70879c'}));
  const rx=xOf(ridge), py=yOf(peak), y0=yOf(bw*0.01);
  svg.append(svgEl('polyline',{points:`55,${y0} ${rx},${py} 530,${py}`,fill:'none',stroke:'#136c7e','stroke-width':'2.5'}));
  const ax=xOf(rf.app_arithmetic_intensity), ay=yOf(rf.app_gflops);
  svg.append(svgEl('circle',{cx:ax,cy:ay,r:6,fill:'#d9534f'}));
  const alignRight=ax>320;
  const pt=svgEl('text',{x:alignRight?ax-10:ax+10,y:Math.max(ay-8,28),'text-anchor':alignRight?'end':'start'});
  pt.textContent=`实测点 (I=${rf.app_arithmetic_intensity}, P=${rf.app_gflops} GF/s)`;svg.append(pt);
 }
 const bHost=$('bottleneck-section');bHost.replaceChildren();
 if((a.bottlenecks||[]).length){
  append(bHost,'h3','证据化性能瓶颈诊断');
  a.bottlenecks.forEach(bn=>button(bHost,`[${bn.category}/${bn.severity||'-'}] ${bn.summary}`,()=>show(bn)));
 }
 const rList=$('runs');rList.replaceChildren();
 for(const run of a.runs||[]){
  const pc=run.parallel_config, pTxt=pc?` · ${pc.nodes||1}N/${pc.mpi_ranks||1}R/${pc.omp_threads||1}T${pc.gpus?`/${pc.gpus}GPU`:''}`:'';
  const trk=run.run_track?` · ${run.run_track==='clean_benchmark'?'纯净基准':'剖析采样'}`:'';
  button(rList,`${run.id}${run.version_role?` [${run.version_role}]`:''}${trk} · ${run.status} · correctness=${run.correctness}${pTxt}`,()=>show(run));
 }
 for(const metric of a.metrics||[])button(rList,`[${inferTier(metric)}] ${metric.name}: ${metric.value===null?'null':`${metric.value} ${metric.unit}`} (${metric.run_id||'static'} / ${statusText(metric.probe_status||metric.quality)})`,()=>show(metric));
 if(!(a.runs||[]).length&&!(a.metrics||[]).length)append(rList,'p','尚无运行与测量记录（未探测）。','muted');
}
function renderIdeas(){
 const host=$('ideas-body');host.replaceChildren();
 const bar=append(host,'div',undefined,'form-row');
 const kwIn=append(bar,'input');kwIn.placeholder='搜索标题或假设...';
 const srcSel=append(bar,'select');
 [['','全部来源'],['user','用户添加'],['ai','AI 分析'],['local_doc','本地文档'],['literature','文献'],['hardware','硬件特性'],['perf_bottleneck','性能瓶颈']].forEach(([v,l])=>{const o=append(srcSel,'option',l);o.value=v;});
 const formBox=append(host,'details',undefined,'form-box');
 append(formBox,'summary','+ 手动添加优化思路');
 const fTitle=append(formBox,'input');fTitle.placeholder='思路标题（如 SIMD 向量化 / AoS→SoA）';fTitle.style.width='100%';fTitle.style.margin='6px 0';
 const fHyp=append(formBox,'textarea');fHyp.placeholder='优化假设与预期改善机制（系统自动标注为待验证假设）';fHyp.style.width='100%';fHyp.rows=2;
 const fCat=append(formBox,'select');['compute','memory','communication','parallel','algorithm','compiler','hardware_feature','other'].forEach(c=>append(fCat,'option',c).value=c);
 const fBtn=append(formBox,'button','保存思路','btn-primary');fBtn.style.marginLeft='8px';
 const fMsg=append(formBox,'div','','muted');
 fBtn.onclick=async()=>{
  if(!fTitle.value.trim()||!fHyp.value.trim()){fMsg.textContent='请填写标题与假设。';return;}
  if(api_base){
   const resp=await fetch(`${api_base}/api/ideas/add`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:fTitle.value.trim(),hypothesis:fHyp.value.trim(),category:fCat.value,source_type:'user'})});
   const res=await resp.json();
   if(resp.ok){location.reload();}else{fMsg.textContent=res.error||'写入失败';}
  }else{
   fMsg.textContent=`离线只读模式：请在终端执行 python scripts/idea_pool.py add --workspace <analysis目录> --title "${fTitle.value.trim()}" --hypothesis "${fHyp.value.trim()}" --category ${fCat.value}`;
  }
 };
 const listWrap=append(host,'div');
 function drawIdeas(){
  listWrap.replaceChildren();
  const kw=kwIn.value.trim().toLowerCase(), st=srcSel.value;
  const items=(a.optimization_ideas||[]).filter(i=>(!st||i.source_type===st)&&(!kw||`${i.title} ${i.hypothesis}`.toLowerCase().includes(kw)));
  if(!items.length){append(listWrap,'p','当前没有匹配的优化思路。','muted');return;}
  items.forEach(idea=>{
   const card=append(listWrap,'div',undefined,'trace-card');card.onclick=()=>show(idea);
   append(card,'strong',`${idea.id} · ${idea.title}`);
   const tags=append(card,'div');
   append(tags,'span',statusText(idea.status),statusTagClass(idea.status));
   append(tags,'span',`来源: ${idea.source_type||originText(idea.source_origin)}`,'tag');
   if(idea.category)append(tags,'span',`类别: ${idea.category}`,'tag');
   if(idea.priority)append(tags,'span',`优先级: ${idea.priority}`,'tag');
   const mr=idea.measured_results?.length?`实测实验 ${idea.measured_results.length} 次`:'实际性能收益: 未探测';
   append(card,'div',`${idea.hypothesis} | ${mr}`,'muted');
  });
 }
 kwIn.oninput=drawIdeas;srcSel.onchange=drawIdeas;drawIdeas();
}
function renderExperiments(){
 const host=$('claims');host.replaceChildren();
 function wallTimeOf(runIds){
  const vals=(a.metrics||[]).filter(m=>m.name==='wall_time'&&m.quality==='measured'&&m.value!==null&&runIds.includes(m.run_id)).map(m=>m.value).filter(v=>v>0);
  return vals.length?vals.reduce((s,v)=>s+v,0)/vals.length:null;
 }
 for(const exp of a.experiments||[]){
  const card=append(host,'div',undefined,'trace-card');card.onclick=()=>show(exp);
  const bt=wallTimeOf(exp.baseline_run_ids||[]), ct=wallTimeOf(exp.candidate_run_ids||[]);
  const sp=exp.speedup||((bt&&ct)?Number((bt/ct).toFixed(2)):null);
  const speedup=sp?` · 加速比 ${sp}x`:'';
  const dec=exp.user_decision?` · 决策=${exp.user_decision}`:'';
  append(card,'strong',`${exp.id} · ${exp.change} [${exp.outcome} / correctness=${exp.correctness}${speedup}${dec}]`);
  append(card,'div',`父版本: ${exp.parent_version_id||'-'} → 候选版本: ${exp.candidate_version_id||'-'} | 基线: ${exp.baseline_run_ids.join(', ')||'-'} → 候选: ${exp.candidate_run_ids.join(', ')||'-'}`,'muted');
  if(exp.perf_profile_refs?.length)append(card,'div',`Perf 依据: ${exp.perf_profile_refs.join(' ; ')}`,'muted');
  if(exp.optimization_files?.length)append(card,'div',`优化文件: ${exp.optimization_files.join(' ; ')}`,'muted');
 }
 for(const claim of a.claims||[])button(host,`${claim.text} [${claim.status}]`,()=>show(claim));
 if(!(a.experiments||[]).length&&!(a.claims||[]).length)append(host,'p','尚无优化实验与结论记录（未探测）。','muted');
}
function renderVersions(){
 const host=$('versions-body');host.replaceChildren();
 const vers=BOOT.analysis.versions||[];
 if(!vers.length){append(host,'p','尚无版本快照记录。','muted');}
 else{
  // SVG Evolution Tree (Task 15.01) — Adaptive auto-fit border width & height (zero truncation, zero overflow)
  append(host,'h3','版本演化树（点击节点查看详情，顶部切换全局版本）');
  const svg=svgEl('svg',{});host.append(svg);
  const depthOf=(v,seen=new Set())=>!v.parent_version_id||seen.has(v.id)?0:1+depthOf(vers.find(x=>x.id===v.parent_version_id)||{id:''},new Set([...seen,v.id]));
  const pos=new Map();
  let curY=16, maxRight=640;
  const cardGroups=[];
  vers.forEach(v=>{
   const d=depthOf(v);
   const x=20+Math.min(d,4)*44;
   const line1=`${v.id} [${v.role}] · ${v.user_decision||'pending'}`;
   const descLines=wrapSvgLines(v.description||'无附加说明',480,6.6);
   const cardH=Math.max(54,32+descLines.length*18);
   const estW=Math.max(240,measureTextPx(line1,7.5),...descLines.map(l=>measureTextPx(l,6.9)))+28;
   const fill=v.role==='native'?'#eef6ec':v.role==='optimized'?'#e3f5e8':v.user_decision==='rejected'?'#fdecea':'#e8f2fb';
   const g=svgEl('g',{});
   const rect=svgEl('rect',{x,y:curY,width:estW,height:cardH,rx:7,fill,stroke:'#2d6ca2','stroke-width':'1.5'});
   g.append(rect);
   const ttl=svgEl('title',{});ttl.textContent=`${line1}\n${v.description||''}`;g.append(ttl);
   const t1=svgEl('text',{x:x+14,y:curY+22,'font-weight':'600',fill:'#122b44'});
   t1.textContent=line1;g.append(t1);
   const tEls=[t1];
   descLines.forEach((ln,li)=>{
    const t2=svgEl('text',{x:x+14,y:curY+42+li*18,fill:'#486075','font-size':'11.5'});
    t2.textContent=ln;g.append(t2);tEls.push(t2);
   });
   g.onclick=()=>show(v);svg.append(g);
   // Measure actual rendered text via getBBox() when visible so border hugs content seamlessly
   let liveW=estW;
   try{
    const maxBBox=Math.max(...tEls.map(el=>el.getBBox().width||0));
    if(maxBBox>0)liveW=Math.max(220,Math.ceil(maxBBox)+30);
   }catch(_){}
   rect.setAttribute('width',String(liveW));
   pos.set(v.id,{x,y:curY,w:liveW,h:cardH});
   maxRight=Math.max(maxRight,x+liveW+24);
   cardGroups.push(g);
   curY+=cardH+18;
  });
  vers.forEach(v=>{
   if(v.parent_version_id&&pos.has(v.parent_version_id)){
    const p=pos.get(v.parent_version_id),q=pos.get(v.id);
    const path=svgEl('path',{d:`M ${p.x+20} ${p.y+p.h} L ${p.x+20} ${q.y+q.h/2} L ${q.x} ${q.y+q.h/2}`,fill:'none',stroke:'#4b6584','stroke-width':'2'});
    svg.insertBefore(path,cardGroups[0]||null);
   }
  });
  svg.setAttribute('viewBox',`0 0 ${maxRight} ${Math.max(120,curY+10)}`);
  // Any-two-version comparison UI (Task 15.05)
  if(vers.length>=2){
   append(host,'h3','任意两版本对比（五维对照）');
   const row=append(host,'div',undefined,'form-row');
   const sA=append(row,'select'), sB=append(row,'select');
   vers.forEach(v=>{append(sA,'option',v.id).value=v.id;append(sB,'option',v.id).value=v.id;});
   sB.selectedIndex=Math.min(1,vers.length-1);
   const cmpOut=append(host,'div');
   const cmpBtn=append(host,'button','执行五维对比','btn-primary');
   cmpBtn.onclick=()=>{
    cmpOut.replaceChildren();
    const va=sA.value, vb=sB.value;
    const sa=version_snapshots[va], sb=version_snapshots[vb];
    if(!sa||!sb){append(cmpOut,'p',`至少一个版本缺少已嵌入快照；请使用 python scripts/version_manager.py compare --ver-a ${va} --ver-b ${vb}`,'muted');return;}
    append(cmpOut,'p',`节点数：${va} (${sa.analysis.nodes.length}) vs ${vb} (${sb.analysis.nodes.length}) · 数据对象：${sa.analysis.data_objects.length} vs ${sb.analysis.data_objects.length}`);
    append(cmpOut,'pre',sb.patch||'（目标版本无相对父版本补丁差异）');
   };
  }
 }
 const gHost=$('gaps');gHost.replaceChildren();
 append(gHost,'h3','缺失项与待探测清单');
 for(const gap of a.gaps||[])button(gHost,`${gap.stage}: ${gap.description}${gap.probe_status?` [${statusText(gap.probe_status)}]`:''}`,()=>show(gap));
}
function renderAll(){
 rebuildIndexes();
 $('title').textContent=`SciSim-Opt · ${a.project.name}${currentVersionKey!=='__current__'?` [${currentVersionKey}]`:''}`;
 $('summary').textContent=`Schema v${a.schema_version} · 源码版本：${a.project.source_revision||'未确认'} · ${a.nodes.length} 节点 · ${a.data_objects.length} 数据对象 · ${a.runs.length} 运行 · ${a.metrics.length} 指标 · ${(a.optimization_ideas||[]).length} 思路 · ${a.gaps.length} 缺失`;
 renderOverview();renderBackgroundSection();renderHardwareResearch();renderHardwareStatusSection();
 renderPhysical();renderVisualCanvas();renderDualLine();refreshGraph();renderExecution();renderDataflow();
 renderPerfDashboard();renderIdeas();renderExperiments();renderVersions();
}
$('filter').onchange=refreshGraph;
buildSidebar();populateGlobalSelectors();renderAll();
</script></html>'''


def write_html(output, content, overwrite=False):
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite:
        with output.open("x", encoding="utf-8", newline="\n") as target:
            target.write(content)
        return output.resolve()
    fd, tmp_name = tempfile.mkstemp(prefix=".report-", suffix=".tmp", dir=output.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as target:
            target.write(content)
        os.replace(tmp_path, output)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return output.resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--asset-root", type=Path, help="Optional root directory for visual_canvas, hardware diagram, and background figures")
    parser.add_argument("--overwrite", action="store_true", help="Atomically replace an existing output HTML file")
    parser.add_argument("--incremental", action="store_true", help="Use module-level incremental render cache (.render_cache.json)")
    parser.add_argument("--changed-module", action="append", default=[], help="Force-rebuild a specific module (sources/visual_canvas/hardware_diagram/background_figures/version_snapshots)")
    args = parser.parse_args()
    try:
        cfg = load_project_config(args.analysis.parent)
        src_root = args.source_root or (Path(cfg["paths"]["source_root"]) if cfg and Path(cfg["paths"]["source_root"]).is_dir() else None)
        asset_root = args.asset_root or args.analysis.parent
        if args.incremental:
            res = render_incremental(
                args.analysis, args.output, source_root=src_root, asset_root=asset_root,
                project_config=cfg, changed_modules=args.changed_module, overwrite=args.overwrite or True,
            )
            print(f"{res['output']} (rebuilt={res['rebuilt_modules']}, cached={res['cached_modules']})")
        else:
            data = load_analysis(args.analysis)
            content = render(data, src_root, asset_root=asset_root, project_config=cfg)
            print(write_html(args.output, content, overwrite=args.overwrite))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Render failed: {exc}\n")


if __name__ == "__main__":
    main()
