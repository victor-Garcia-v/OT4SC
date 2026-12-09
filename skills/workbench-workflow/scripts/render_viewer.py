"""Render the standalone, editorial-grade 12-view SciSim-Opt Unified Visualization Workbench with click-to-drill-in progressive disclosure, slide-over detail drawer, PNG/image visuals (zero inline SVG), polygon hotspots, and content-hash incremental caching."""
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


def _optimized_raster_bytes(resolved, mime, max_width=1680, min_bytes=700_000):
    """Downscale/re-encode large PNG/JPEG illustrations so the single-file workbench stays fast to open.

    Keeps aspect ratio (polygon hotspot coordinates are relative, so they remain exact). Falls back to raw bytes
    when Pillow is unavailable or the image is already small. SVG is never touched.
    """
    raw = resolved.read_bytes()
    if mime not in ("image/png", "image/jpeg") or len(raw) < min_bytes:
        return raw, mime
    try:
        from io import BytesIO
        from PIL import Image
    except ImportError:
        return raw, mime
    try:
        with Image.open(BytesIO(raw)) as im:
            im.load()
            has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            if im.width > max_width:
                h = round(im.height * max_width / im.width)
                im = im.resize((max_width, h), Image.LANCZOS)
            out = BytesIO()
            if has_alpha:
                im.save(out, format="PNG", optimize=True)
                new_mime = "image/png"
            else:
                im.convert("RGB").save(out, format="JPEG", quality=86, optimize=True, progressive=True)
                new_mime = "image/jpeg"
            data = out.getvalue()
            return (data, new_mime) if len(data) < len(raw) else (raw, mime)
    except (OSError, ValueError):
        return raw, mime


def _embed_image_path(rel_path, asset_roots, max_bytes=8_000_000):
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
            data, out_mime = _optimized_raster_bytes(resolved, mime)
            encoded = base64.b64encode(data).decode("ascii")
            return {"state": "embedded", "data_uri": f"data:{out_mime};base64,{encoded}", "path": rel_path}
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


RENDER_CACHE_VERSION = "v3-optimized-raster"


def _fingerprint(obj):
    raw = json.dumps({"__v": RENDER_CACHE_VERSION, "obj": obj}, sort_keys=True, ensure_ascii=True, default=str).encode("utf-8")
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
    p = Path(path)
    if not p.is_file():
        return "MISSING"
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError as exc:
        return f"ERR:{exc}"


def _discover_module_images(data, asset_roots):
    """Collect optional PNG/raster visuals for Execution, Dataflow, and per-stage physical detail illustrations."""
    ext = data.get("extensions") or {}
    specs = {}
    if ext.get("execution_diagram"):
        specs["execution"] = ext["execution_diagram"]
    if ext.get("dataflow_diagram"):
        specs["dataflow"] = ext["dataflow_diagram"]
    if isinstance(ext.get("stage_images"), dict):
        for k, v in ext["stage_images"].items():
            if isinstance(v, str) and v:
                specs[f"stage:{k}"] = v
    # Auto-discover standard SciSim-Opt raster image paths when present in asset_root
    auto_candidates = {
        "execution": [
            "03_code_analysis/execution_overview.png",
            "03_code_analysis/execution_overview.jpg",
            "03_code_analysis/execution_overview.jpeg",
            "03_code_analysis/execution_overview.webp",
        ],
        "dataflow": [
            "04_data_parallelism/dataflow_overview.png",
            "04_data_parallelism/dataflow_overview.jpg",
            "04_data_parallelism/dataflow_overview.jpeg",
            "04_data_parallelism/dataflow_overview.webp",
        ],
    }
    for key, rels in auto_candidates.items():
        if key not in specs:
            found = False
            for rel in rels:
                for r in asset_roots:
                    if r is not None:
                        try:
                            if source_path(r, rel).is_file():
                                specs[key] = rel
                                found = True
                                break
                        except (OSError, ValueError):
                            pass
                if found:
                    break
    return specs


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
    mod_img_specs = _discover_module_images(data, asset_roots)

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
            "extra": [(k, rel, _rel_file_sha256(asset_roots, rel)) for k, rel in sorted(mod_img_specs.items())],
            "roots": [str(r) for r in asset_roots if r],
        },
        lambda: {
            **{f["id"]: _embed_image_path(f["image_path"], asset_roots) for f in bg_figs if f.get("id") and f.get("image_path")},
            **{f"__mod_{k}": _embed_image_path(rel, asset_roots) for k, rel in mod_img_specs.items()},
        },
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
    """Incrementally render standalone workbench HTML reusing cached snapshots/assets for unchanged modules (Task 17.18 & P0-2)."""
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
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SciSim-Opt 统一科学计算分析工作台</title>
<style>
:root{
  color-scheme:light;
  --paper:#f3f1ec;
  --surface:#ffffff;
  --surface-soft:#faf9f6;
  --ink:#16242c;
  --muted:#5d6b73;
  --line:#e4e3dd;
  --line-strong:#d0d4cd;
  --brand:#1b5a7a;
  --brand-dark:#0f3448;
  --brand-pale:#e8f1f6;
  --accent:#d9822b;
  --amber:#c97824;
  --amber-pale:#fdf3e7;
  --green:#1f6a3e;
  --green-pale:#e6f4ec;
  --red:#9b262a;
  --red-pale:#fbecec;
  --highlight:rgba(27,90,122,0.20);
  --shadow-sm:0 1px 2px rgba(15,52,72,0.05),0 2px 8px rgba(15,52,72,0.04);
  --shadow-md:0 10px 30px rgba(15,52,72,0.10);
  --shadow-drawer:-10px 0 40px rgba(15,52,72,0.18);
  --radius:16px;
  --sans:"Inter","PingFang SC","Microsoft YaHei UI","Microsoft YaHei","Noto Sans SC",system-ui,sans-serif;
  --serif:"Songti SC","Noto Serif CJK SC","Source Han Serif SC",Georgia,serif;
  --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Consolas,monospace;
}
*,*::before,*::after{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;flex-direction:column;background:radial-gradient(1200px 600px at 85% -10%,#e3edf2 0%,rgba(227,237,242,0) 60%),var(--paper);color:var(--ink);font:14.5px/1.7 var(--sans);-webkit-font-smoothing:antialiased}
::selection{background:#cfe3ee}

/* Top Bar — light glass header with brand mark */
header{position:sticky;top:0;z-index:30;background:rgba(255,255,255,0.82);backdrop-filter:saturate(1.4) blur(12px);-webkit-backdrop-filter:saturate(1.4) blur(12px);color:var(--ink);padding:12px 28px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;border-bottom:1px solid var(--line)}
.brand-wrap{display:flex;align-items:center;gap:12px;min-width:0}
.brand-mark{width:38px;height:38px;border-radius:11px;display:grid;place-items:center;background:linear-gradient(140deg,#0f3448 0%,#1b5a7a 55%,#2f86a8 100%);color:#fff;font:700 16px/1 var(--serif);box-shadow:0 4px 12px rgba(27,90,122,0.28);flex:none}
header h1{margin:0;font-size:17px;font-family:var(--serif);font-weight:700;letter-spacing:.01em;color:var(--brand-dark);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
header .sub{font-size:12px;color:var(--muted);margin-top:1px}
.global-bar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;font-size:12px}
.global-bar label{display:inline-flex;align-items:center;gap:6px;color:var(--muted)}
.global-bar select{background:var(--surface-soft);color:var(--ink);border:1px solid var(--line-strong);border-radius:9px;padding:6px 10px;font-size:12px;cursor:pointer}

/* Spacious 2-column Layout: Clean Left Rail + Wide Editorial Stage (Detail slides over on click!) */
.shell{display:grid;grid-template-columns:216px minmax(0,1fr);gap:26px;padding:26px 28px 48px;max-width:1440px;width:100%;margin:0 auto;flex:1;align-items:start}
nav#sidebar{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:12px 10px 14px;position:sticky;top:84px;box-shadow:var(--shadow-sm)}
.nav-group{font-size:10.5px;font-weight:700;letter-spacing:.12em;color:#8a979e;padding:12px 12px 5px;text-transform:uppercase}
.nav-btn{display:flex;align-items:center;gap:10px;width:100%;text-align:left;padding:8px 10px;margin:2px 0;border:none;border-radius:10px;background:transparent;color:var(--ink);font-size:13.5px;cursor:pointer;transition:background .15s,color .15s}
.nav-btn .nav-num{display:grid;place-items:center;width:24px;height:24px;border-radius:7px;background:#f0f1ed;font:600 10.5px/1 var(--mono);color:var(--muted);flex:none}
.nav-btn:hover{background:var(--brand-pale);color:var(--brand-dark)}
.nav-btn.active{background:var(--brand-pale);color:var(--brand-dark);font-weight:650}
.nav-btn.active .nav-num{background:var(--brand);color:#fff}

main#main-views{min-width:0}
.view-page{display:none;animation:fadeIn .22s ease}
.view-page.active{display:block}
@keyframes fadeIn{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}

/* Editorial Typography & Cards */
.page-head{margin:2px 0 20px;padding:0 2px}
.page-kicker{display:inline-flex;align-items:center;gap:8px;font-size:11px;font-weight:700;letter-spacing:.14em;color:var(--brand);text-transform:uppercase;margin-bottom:6px}
.page-kicker::before{content:"";width:18px;height:2px;border-radius:2px;background:var(--accent)}
h2{margin:0 0 6px;font-size:27px;line-height:1.25;color:var(--brand-dark);font-family:var(--serif);letter-spacing:.01em}
h3{margin:18px 0 10px;font-size:16px;color:var(--brand-dark)}
p{margin:0 0 10px;line-height:1.75}
.muted{color:var(--muted);font-size:13px}
.warning{color:var(--amber);font-size:13px}
.surface-card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:22px 24px;box-shadow:var(--shadow-sm);margin-bottom:16px}

/* Segmented Sub-Tabs (Progressive Disclosure — Click to Switch!) */
.sub-tabs,.stage-tabs{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0 18px}
.tab-pill{display:inline-flex;align-items:center;gap:7px;padding:8px 15px;border-radius:999px;border:1px solid var(--line-strong);background:var(--surface);color:var(--ink);font-size:13px;font-weight:500;cursor:pointer;transition:all .15s}
.tab-pill .pill-idx{font:600 10.5px/1 var(--mono);color:var(--brand);opacity:.85}
.tab-pill:hover{border-color:var(--brand);background:var(--brand-pale);color:var(--brand-dark)}
.tab-pill.active{background:var(--brand-dark);border-color:var(--brand-dark);color:#fff;font-weight:600;box-shadow:0 4px 12px rgba(15,52,72,0.22)}
.tab-pill.active .pill-idx{color:#ffd9b0}

/* Segmented view switcher (Physical module: 机理总览 / 3D 分析过程 / 物理迭代过程) */
.seg-switch{display:inline-flex;gap:4px;padding:5px;background:#e9ebe6;border-radius:14px;margin:0 0 18px;flex-wrap:wrap}
.seg-switch button{display:inline-flex;align-items:center;gap:8px;border:none;background:transparent;padding:9px 16px;border-radius:10px;font-size:13.5px;font-weight:600;color:var(--muted);cursor:pointer;transition:all .15s}
.seg-switch button .seg-ico{display:grid;place-items:center;width:22px;height:22px;border-radius:7px;background:rgba(255,255,255,0.7);font:700 10.5px/1 var(--mono);color:var(--brand)}
.seg-switch button:hover{color:var(--brand-dark)}
.seg-switch button.active{background:#fff;color:var(--brand-dark);box-shadow:0 2px 8px rgba(15,52,72,0.12)}
.seg-switch button.active .seg-ico{background:var(--brand);color:#fff}

/* Clean Clickable Cards Grid */
.card-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:14px;margin:12px 0 16px}
.kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(142px,1fr));gap:12px;margin:14px 0 18px}
.kpi-card{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 16px;box-shadow:var(--shadow-sm)}
.kpi-card .kpi-lbl{font-size:12px;color:var(--muted);margin-bottom:4px}
.kpi-card .kpi-val{font-size:22px;font-weight:700;color:var(--brand-dark);font-family:var(--serif)}
.click-card{display:flex;flex-direction:column;gap:6px;text-align:left;width:100%;background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:15px 16px;cursor:pointer;transition:transform .14s,border-color .14s,box-shadow .14s;box-shadow:var(--shadow-sm)}
.click-card:hover{transform:translateY(-2px);border-color:var(--brand);box-shadow:var(--shadow-md)}
.click-card.active-card{border-color:var(--brand);background:var(--brand-pale)}
.click-card .card-title{font-size:14.5px;font-weight:650;color:var(--brand-dark);line-height:1.4}
.click-card .card-desc{font-size:13px;color:var(--muted);line-height:1.55;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.click-card .card-foot{margin-top:auto;padding-top:6px;display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--brand)}

/* Interactive Image Canvas & Polygon Hotspots */
.hero-figure{margin:0 0 14px;background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:12px;box-shadow:var(--shadow-sm)}
.hero-figure img{display:block;width:100%;height:auto;border-radius:10px;border:1px solid var(--line)}
.hero-figure figcaption{padding:9px 4px 2px;font-size:12.5px;color:var(--muted)}
.canvas-wrap{position:relative;display:block;width:100%;border-radius:10px;overflow:hidden;background:var(--surface-soft);border:1px solid var(--line)}
.canvas-wrap img{display:block;width:100%;height:auto}
.hotspot{position:absolute;border:2px solid rgba(28,78,107,0.85);background:rgba(28,78,107,0.14);border-radius:6px;cursor:pointer;padding:0}
.hotspot span{position:absolute;top:4px;left:6px;font-size:11px;background:rgba(18,52,73,0.88);color:#fff;padding:2px 6px;border-radius:4px}
.hotspot-poly{position:absolute;inset:0;border:none;padding:0;background:transparent;cursor:pointer;transition:background .15s}
.hotspot-poly:hover,.hotspot-poly.is-active{background:var(--highlight)}
.hotspot-marker{position:absolute;display:grid;place-items:center;transform:translate(-50%,-50%);width:32px;height:32px;border:2px solid var(--brand);border-radius:50%;background:rgba(255,255,255,0.95);color:var(--brand);font-weight:700;font-size:13px;padding:0;cursor:pointer;box-shadow:0 2px 8px rgba(18,52,73,0.18);transition:all .15s}
.hotspot-marker:hover,.hotspot-marker.is-active{background:var(--brand);color:#fff;transform:translate(-50%,-50%) scale(1.1)}
.hotspot-nav{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;margin-top:10px}
.hotspot-nav button{display:flex;align-items:center;gap:7px;padding:9px 12px;border-radius:9px;border:1px solid var(--line);background:var(--surface-soft);color:var(--brand-dark);font-size:13px;font-weight:600;cursor:pointer;transition:all .15s}
.hotspot-nav button:hover{border-color:var(--brand);background:var(--brand-pale)}
.hotspot-nav button.is-active{background:var(--brand);border-color:var(--brand);color:#fff}

/* Focused Stage Showcase Card (replaces ugly stacked raw-text buttons!) */
.stage-focus{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:24px 26px;box-shadow:var(--shadow-sm)}
.stage-focus-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:10px;margin-bottom:12px}
.stage-focus h3{margin:0;font-size:20px;font-family:var(--serif);color:var(--brand-dark)}
.stage-focus-img{margin:14px 0;border-radius:10px;overflow:hidden;border:1px solid var(--line);background:var(--surface-soft)}
.stage-focus-img img{display:block;width:100%;height:auto}
.stage-focus-img figcaption{padding:8px 12px;font-size:12.5px;color:var(--muted);border-top:1px solid var(--line)}
.stage-footer{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-top:18px;padding-top:14px;border-top:1px solid var(--line)}

/* Callouts, Tags, Buttons, Tables */
.why-box{background:var(--brand-pale);border-left:4px solid var(--brand);padding:12px 14px;border-radius:0 8px 8px 0;margin:12px 0;font-size:13.5px}
.eq-card{background:var(--surface-soft);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:8px 0}
.eq-expr{font-family:Georgia,"Times New Roman",var(--mono);font-size:14.5px;color:var(--brand-dark);margin:5px 0;font-weight:600}
.tag{display:inline-block;font-size:11.5px;font-weight:600;margin:0 6px 5px 0;background:var(--brand-pale);color:var(--brand-dark);padding:3px 9px;border-radius:999px}
.tag-ok{background:var(--green-pale);color:var(--green)}
.tag-warn{background:var(--amber-pale);color:var(--amber)}
.tag-err{background:var(--red-pale);color:var(--red)}
.tag-neutral{background:#eceee9;color:#4e5c62}
button,select,input,textarea{font:inherit;padding:8px 11px;border:1px solid var(--line-strong);border-radius:8px;background:#fff;color:var(--ink)}
button{cursor:pointer}
.btn-primary{background:var(--brand);color:#fff;border-color:var(--brand);font-weight:600;padding:8px 16px}
.btn-primary:hover{background:var(--brand-dark)}
.btn-ghost{background:transparent;border:1px solid var(--line-strong);color:var(--brand-dark);padding:7px 13px}
.btn-ghost:hover{background:var(--brand-pale);border-color:var(--brand)}
.btn-sm{padding:4px 9px;font-size:12px;white-space:nowrap}
.table-wrap{overflow-x:auto;width:100%}
.status-table{width:100%;border-collapse:collapse;margin:8px 0;font-size:13px}
.status-table th,.status-table td{border-bottom:1px solid var(--line);padding:9px 8px;text-align:left;vertical-align:top;overflow-wrap:anywhere}
.status-table th{color:var(--muted);font-weight:600;font-size:12px;background:var(--surface-soft)}
.nowrap{white-space:nowrap}
.bar-row{margin:10px 0}.bar-label{display:flex;justify-content:space-between;font-size:12.5px;margin-bottom:4px;gap:8px}.bar-track{height:10px;background:#e6eae4;border-radius:999px;overflow:hidden;position:relative}.bar-fill{height:100%;border-radius:999px}
.fill-compute{background:var(--brand)}.fill-transfer{background:var(--amber)}.fill-cache{background:#2a8583}
.dual-grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:12px}
.form-row{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:8px 0}
.form-box{border:1px solid var(--line);border-radius:12px;padding:16px;background:var(--surface-soft);margin:12px 0}
.collapsible{border:1px solid var(--line);border-radius:12px;background:var(--surface);padding:12px 16px;margin:12px 0}
.collapsible summary{font-weight:600;color:var(--brand-dark);cursor:pointer;font-size:14px}
.stage-hi{outline:2px solid var(--amber);background:#fff9f0 !important}

/* Clean HTML/CSS Version Tree (zero inline SVG!) */
.tree-list{display:flex;flex-direction:column;gap:10px;margin:12px 0}
.tree-node{position:relative;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:13px 16px;border:1px solid var(--line);border-left:4px solid var(--brand);border-radius:10px;background:var(--surface);cursor:pointer;transition:all .14s;box-shadow:var(--shadow-sm)}
.tree-node:hover{border-color:var(--brand);background:var(--brand-pale);transform:translateX(2px)}
.tree-node.role-native{border-left-color:var(--green)}
.tree-node.role-optimized{border-left-color:#2a8583}
.tree-node.role-rejected{border-left-color:var(--red)}

/* Roofline Canvas */
.roofline-canvas{display:block;width:100%;max-width:660px;height:250px;background:var(--surface-soft);border:1px solid var(--line);border-radius:10px;margin:10px 0}

/* Slide-Over Detail Drawer (Hidden by default — opens smoothly ONLY on click!) */
#drawer-backdrop{position:fixed;inset:0;background:rgba(15,36,50,0.32);backdrop-filter:blur(2px);z-index:45;opacity:0;pointer-events:none;transition:opacity .2s}
#drawer-backdrop.open{opacity:1;pointer-events:auto}
#detail-drawer{position:fixed;top:0;right:0;bottom:0;width:min(580px,94vw);background:var(--surface);z-index:50;box-shadow:var(--shadow-drawer);transform:translateX(102%);transition:transform .24s cubic-bezier(.2,.8,.2,1);display:flex;flex-direction:column}
#detail-drawer.open{transform:translateX(0)}
.drawer-bar{display:flex;align-items:center;justify-content:space-between;padding:14px 20px;border-bottom:1px solid var(--line);background:var(--surface-soft)}
.drawer-bar span{font-size:12.5px;font-weight:700;color:var(--brand);letter-spacing:.04em}
.drawer-close{border:1px solid var(--line-strong);background:#fff;border-radius:8px;padding:5px 11px;font-size:13px;font-weight:600;color:var(--ink)}
.drawer-close:hover{background:var(--brand-pale);border-color:var(--brand)}
#detail{padding:20px 22px 36px;overflow:auto;flex:1}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12.5px;background:#f4f2eb;padding:12px;line-height:1.6;border-radius:8px;border:1px solid #e4e2da}
code{display:block;font-family:var(--mono)}
.line{display:block;padding:0 4px}
.highlight{background:#ffedaa;color:#1b1b1b;border-radius:2px}

/* Overview hero banner (raster <img> background) & thumbnail module cards */
.ov-hero{position:relative;border-radius:20px;overflow:hidden;min-height:250px;margin:0 0 20px;background:#0f3448;box-shadow:var(--shadow-md)}
.ov-hero img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:.9}
.ov-hero::after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,rgba(9,30,43,0.92) 0%,rgba(9,30,43,0.72) 42%,rgba(9,30,43,0.05) 78%)}
.ov-hero-body{position:relative;z-index:1;padding:34px 36px;max-width:560px;color:#fff}
.ov-hero-body .page-kicker{color:#ffd9b0}
.ov-hero-body h2{color:#fff;font-size:30px}
.ov-hero-body p{color:#d5e4ec;font-size:14px}
.ov-hero-stats{display:flex;flex-wrap:wrap;gap:22px;margin-top:16px}
.ov-hero-stats div{display:flex;flex-direction:column}
.ov-hero-stats b{font:700 22px/1.1 var(--serif);color:#fff}
.ov-hero-stats span{font-size:11.5px;color:#a9c4d3;letter-spacing:.04em}
.module-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px;margin:6px 0 18px}
.module-card{display:flex;flex-direction:column;text-align:left;padding:0;overflow:hidden;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);cursor:pointer;box-shadow:var(--shadow-sm);transition:transform .16s,box-shadow .16s,border-color .16s}
.module-card:hover{transform:translateY(-3px);box-shadow:var(--shadow-md);border-color:#b9cdd8}
.module-thumb{position:relative;height:132px;background:linear-gradient(140deg,#e8f1f6,#f6efe4);overflow:hidden}
.module-thumb img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .4s}
.module-card:hover .module-thumb img{transform:scale(1.04)}
.module-thumb .thumb-idx{position:absolute;left:12px;top:12px;font:700 11px/1 var(--mono);background:rgba(255,255,255,0.92);color:var(--brand-dark);padding:5px 8px;border-radius:7px}
.module-thumb .thumb-glyph{position:absolute;inset:0;display:grid;place-items:center;font:700 34px/1 var(--serif);color:rgba(27,90,122,0.32)}
.module-body{padding:14px 16px 16px;display:flex;flex-direction:column;gap:6px;flex:1}
.module-body .card-title{font-size:15px;font-weight:650;color:var(--brand-dark)}
.module-body .card-desc{font-size:12.8px;color:var(--muted);line-height:1.55}
.module-body .card-foot{margin-top:auto;padding-top:8px;display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--brand)}

/* 3D analysis process viewer (HTML5 canvas, zero SVG) */
.viz-layout{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px;align-items:start}
.viz-stage{position:relative;background:radial-gradient(900px 420px at 50% 0%,#1d4a63 0%,#0d2433 70%);border-radius:var(--radius);overflow:hidden;box-shadow:var(--shadow-md)}
.viz-stage canvas{display:block;width:100%;height:470px;cursor:grab;touch-action:none}
.viz-stage canvas:active{cursor:grabbing}
.viz-badge{position:absolute;left:14px;top:12px;font-size:11.5px;color:#cfe3ee;background:rgba(8,26,37,0.55);border:1px solid rgba(255,255,255,0.14);padding:5px 10px;border-radius:999px;backdrop-filter:blur(4px)}
.viz-tools{position:absolute;right:12px;top:10px;display:flex;gap:6px}
.viz-tools button{font-size:12px;padding:5px 10px;border-radius:8px;border:1px solid rgba(255,255,255,0.22);background:rgba(8,26,37,0.55);color:#e4f0f6;cursor:pointer}
.viz-tools button:hover,.viz-tools button.on{background:rgba(255,255,255,0.18)}
.viz-legend{position:absolute;left:14px;bottom:12px;display:flex;align-items:center;gap:8px;font-size:11px;color:#cfe3ee;background:rgba(8,26,37,0.55);padding:6px 10px;border-radius:10px}
.viz-legend i{display:block;width:120px;height:8px;border-radius:4px}
.viz-hint{position:absolute;right:14px;bottom:12px;font-size:11px;color:#9fbccc}
.step-rail{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin:14px 0 0}
.step-chip{display:flex;flex-direction:column;align-items:flex-start;gap:3px;text-align:left;padding:10px 12px;border-radius:12px;border:1px solid var(--line);background:var(--surface);cursor:pointer;transition:all .15s;position:relative;overflow:hidden}
.step-chip .sc-n{font:700 10.5px/1 var(--mono);color:var(--accent)}
.step-chip .sc-t{font-size:13px;font-weight:650;color:var(--brand-dark);line-height:1.3}
.step-chip:hover{border-color:var(--brand)}
.step-chip.active{background:var(--brand-dark);border-color:var(--brand-dark)}
.step-chip.active .sc-t{color:#fff}
.step-chip.active .sc-n{color:#ffd9b0}
.step-chip .sc-bar{position:absolute;left:0;bottom:0;height:3px;background:var(--accent);width:0}
.viz-panel{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:18px 18px 16px;box-shadow:var(--shadow-sm)}
.viz-panel h4{margin:2px 0 6px;font:700 17px/1.35 var(--serif);color:var(--brand-dark)}
.viz-panel .kv{display:grid;grid-template-columns:auto 1fr;gap:6px 12px;margin:12px 0;font-size:12.8px}
.viz-panel .kv dt{color:var(--muted)}
.viz-panel .kv dd{margin:0;font-weight:600;color:var(--ink);font-family:var(--mono);font-size:12.3px;overflow-wrap:anywhere}
.honest-note{font-size:11.8px;color:#7a5a2b;background:var(--amber-pale);border:1px solid #f1dcc0;border-radius:10px;padding:8px 10px;margin-top:10px;line-height:1.55}

/* Physical iteration process view */
.iter-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin:0 0 14px}
.iter-kpis .kpi-card{padding:12px 14px}
.iter-player{display:flex;flex-wrap:wrap;align-items:center;gap:12px;background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:12px 16px;box-shadow:var(--shadow-sm);margin-bottom:14px}
.iter-player input[type=range]{flex:1;min-width:200px;accent-color:var(--brand);padding:0;border:none}
.iter-step-lbl{font:700 15px/1 var(--mono);color:var(--brand-dark);min-width:118px}
.pipe{display:flex;align-items:stretch;gap:0;overflow-x:auto;padding:4px 2px 8px;margin:0 0 14px}
.pipe-node{flex:1;min-width:104px;display:flex;flex-direction:column;gap:3px;text-align:left;padding:11px 12px;border:1px solid var(--line);background:var(--surface);border-radius:12px;cursor:pointer;transition:all .18s;position:relative}
.pipe-node .pn-f{font:700 16px/1.1 var(--mono);color:var(--brand-dark)}
.pipe-node .pn-s{font-size:11.5px;color:var(--muted);line-height:1.35}
.pipe-node .pn-p{font-size:10.5px;color:var(--accent);font-weight:700;letter-spacing:.04em}
.pipe-node:hover{border-color:var(--brand)}
.pipe-node.done{background:#f3f8fa;border-color:#cfe0e8}
.pipe-node.run{background:var(--brand-dark);border-color:var(--brand-dark);box-shadow:0 6px 18px rgba(15,52,72,0.28);transform:translateY(-2px)}
.pipe-node.run .pn-f,.pipe-node.run .pn-s{color:#fff}
.pipe-node.run .pn-p{color:#ffd9b0}
.pipe-arrow{flex:none;align-self:center;width:18px;text-align:center;color:#a8b5bc;font-size:14px}
.iter-grid{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(0,1fr);gap:16px;align-items:start}
.flow-card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:14px;box-shadow:var(--shadow-sm)}
.flow-card canvas{display:block;width:100%;height:300px;border-radius:12px;background:#0f2a3a}
.flow-card .flow-cap{display:flex;justify-content:space-between;gap:10px;font-size:12px;color:var(--muted);margin-top:8px}
.nest{display:flex;flex-direction:column;gap:0}
.nest-lvl{border:1px solid var(--line);border-radius:12px;padding:10px 12px;background:var(--surface);cursor:pointer;transition:all .15s}
.nest-lvl:hover{border-color:var(--brand);background:var(--brand-pale)}
.nest-lvl .nl-h{display:flex;justify-content:space-between;gap:8px;font-size:13px;font-weight:650;color:var(--brand-dark)}
.nest-lvl .nl-h span:last-child{font:600 11.5px/1.6 var(--mono);color:var(--accent);white-space:nowrap}
.nest-lvl .nl-d{font-size:12px;color:var(--muted);margin-top:2px;line-height:1.5}
.nest-lvl.l1{margin-left:0}.nest-lvl.l2{margin-left:16px}.nest-lvl.l3{margin-left:32px}.nest-lvl.l4{margin-left:48px}
.nest-join{height:10px;margin-left:22px;border-left:2px dashed #c9d5db}
.resid-card canvas{display:block;width:100%;height:200px}

@media(max-width:1180px){.viz-layout,.iter-grid{grid-template-columns:1fr}.step-rail{grid-template-columns:repeat(3,1fr)}}
.viz-layout>*,.iter-grid>*{min-width:0}
.viz-stage canvas,.flow-card canvas,.resid-card canvas{max-width:100%}
@media(max-width:960px){
  .shell{grid-template-columns:1fr;padding:14px}
  nav#sidebar{position:static;display:flex;flex-wrap:wrap;gap:4px;padding:8px}
  .nav-group{display:none}
  .nav-btn{width:auto;padding:6px 10px;font-size:12.5px}
  .dual-grid,.form-row{grid-template-columns:1fr}
}
@media print{
  header .global-bar,nav#sidebar,#drawer-backdrop,#detail-drawer{display:none !important}
  .shell{display:block;padding:0}
  .view-page{display:block !important;break-inside:avoid}
}
</style>
</head>
<body>
<header>
  <div class="brand-wrap"><div class="brand-mark">S</div><div style="min-width:0"><h1 id="title">SciSim-Opt Workbench</h1><div class="sub" id="summary"></div></div></div>
  <div class="global-bar">
    <label>全局版本 <select id="global-version"><option value="__current__">当前工作区</option></select></label>
    <label>物理阶段 <select id="global-stage"><option value="__all__">全部阶段</option></select></label>
    <span id="server-badge" class="tag tag-neutral">单文件离线模式</span>
  </div>
</header>

<div class="shell">
  <nav id="sidebar"></nav>
  <main id="main-views">
    <div id="page-overview" class="view-page active"><div id="overview-body"></div></div>
    <div id="page-background" class="view-page"><div id="bg-section"></div></div>
    <div id="page-hw-research" class="view-page"><div id="hw-research-body"></div></div>
    <div id="page-hw-probing" class="view-page"><div id="hardware-status-section"></div><div id="hw-probing-body"></div></div>
    <div id="page-physical" class="view-page"><div id="physical-head"></div><div id="physical-switch"></div><div id="physical-canvas"></div><div id="physical-body"></div><div id="physical-3d"></div><div id="physical-iter"></div></div>
    <div id="page-dual" class="view-page"><div id="dual-head"></div><div id="visual-canvas"></div><div id="dual-body"></div></div>
    <div id="page-execution" class="view-page"><div id="execution-body"></div></div>
    <div id="page-dataflow" class="view-page"><div id="dataflow-body"></div></div>
    <div id="page-performance" class="view-page"><div id="perf-dashboard"></div><div id="roofline-section"></div><div id="bottleneck-section"></div><div id="runs"></div></div>
    <div id="page-ideas" class="view-page"><div id="ideas-body"></div></div>
    <div id="page-experiments" class="view-page"><div id="claims"></div></div>
    <div id="page-versions" class="view-page"><div id="versions-body"></div><div id="gaps"></div></div>
  </main>
</div>

<div id="drawer-backdrop"></div>
<aside id="detail-drawer" aria-label="详情与源码抽屉">
  <div class="drawer-bar">
    <span>证据、机理与源码详情</span>
    <button type="button" class="drawer-close" id="drawer-close-btn">✕ 关闭</button>
  </div>
  <div id="detail"></div>
</aside>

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
function truncate(text,limit){const s=String(text||'');return s.length>limit?s.slice(0,limit-1)+'…':s;}
function fmtBytes(b){
  if(b==null)return null;
  if(b>=1e9)return `${(b/1e9).toFixed(2)} GB (${b} B)`;
  if(b>=1e6)return `${(b/1e6).toFixed(2)} MB (${b} B)`;
  if(b>=1e3)return `${(b/1e3).toFixed(1)} KB`;
  return `${b} B`;
}

const NAV_GROUPS=[
  {title:'理解问题与物理',items:[['overview','00','项目总览'],['background','01','科学背景'],['physical','02','物理流程']]},
  {title:'代码、数据与并行',items:[['dual','03','双线分析'],['execution','04','执行流程'],['dataflow','05','数据流向']]},
  {title:'硬件与性能剖析',items:[['hw-research','06','硬件资料'],['hw-probing','07','硬件实测'],['performance','08','性能分析']]},
  {title:'优化实验与版本',items:[['ideas','09','优化思路池'],['experiments','10','优化实验'],['versions','11','版本管理']]},
];

let currentPage='overview', selectedStage='__all__', currentVersionKey='__current__';
let activeBgTab='story', activePhysTab=null, activeDualFilter='all', activeDualSelected=null;
let activeDataflowView='cards', activePerfTier='tier1', activeVerTab='tree';
let activePhysView='mechanism';
const ANIM={raf3d:0,rafIter:0,timerIter:0};
function stopPhysAnimations(){
  if(ANIM.raf3d)cancelAnimationFrame(ANIM.raf3d);
  if(ANIM.rafIter)cancelAnimationFrame(ANIM.rafIter);
  if(ANIM.timerIter)clearInterval(ANIM.timerIter);
  ANIM.raf3d=0;ANIM.rafIter=0;ANIM.timerIter=0;
}
let entities=[], byId=new Map(), runsById=new Map(), sources=new Map(), evidence=new Map();

if(api_base){$('server-badge').textContent='本地受控服务已连接';$('server-badge').className='tag tag-ok';}

function openDrawer(){$('detail-drawer').classList.add('open');$('drawer-backdrop').classList.add('open');}
function closeDrawer(){$('detail-drawer').classList.remove('open');$('drawer-backdrop').classList.remove('open');}
$('drawer-close-btn').onclick=closeDrawer;
$('drawer-backdrop').onclick=closeDrawer;
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawer();});

function navigateTo(key){
  currentPage=key;
  document.querySelectorAll('.view-page').forEach(p=>p.classList.remove('active'));
  $(`page-${key}`).classList.add('active');
  buildSidebar();
  if(key==='physical')renderPhysical();else stopPhysAnimations();
  window.scrollTo({top:0,behavior:'instant'});
}

function rebuildIndexes(){
  entities=[...(a.nodes||[]),...(a.data_objects||[])];
  byId=new Map(entities.map(x=>[x.id,x]));
  runsById=new Map((a.runs||[]).map(x=>[x.id,x]));
  sources=new Map((a.sources||[]).map(x=>[x.id,x]));
  evidence=new Map((a.evidence||[]).map(x=>[x.id,x]));
}

function buildSidebar(){
  const nav=$('sidebar');nav.replaceChildren();
  NAV_GROUPS.forEach(grp=>{
    append(nav,'div',grp.title,'nav-group');
    grp.items.forEach(([key,num,label])=>{
      const btn=append(nav,'button',undefined,`nav-btn${currentPage===key?' active':''}`);
      append(btn,'span',num,'nav-num');
      append(btn,'span',label);
      btn.onclick=()=>navigateTo(key);
    });
  });
}

function populateGlobalSelectors(){
  const vs=$('global-version');vs.replaceChildren();
  append(vs,'option','当前工作区').value='__current__';
  for(const v of BOOT.analysis.versions||[]){
    const hasSnap=Boolean(version_snapshots[v.id]);
    append(vs,'option',`${v.id} [${v.role}]${hasSnap?' (快照)':' (元数据)'}`).value=v.id;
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
    append(ss,'option',`${n.id} · ${truncate(n.label,22)}`).value=n.id;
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
  for(const e of a.edges||[]){if(rel.has(e.from))rel.add(e.to);}
  return rel;
}

function addPageHeader(host,kicker,title,subtitle){
  const hd=append(host,'div',undefined,'page-head');
  append(hd,'div',kicker,'page-kicker');
  append(hd,'h2',title);
  if(subtitle)append(hd,'p',subtitle,'muted');
  return hd;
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
  const d=$('detail');d.replaceChildren();
  append(d,'h2',item.title||item.label||item.name||item.text||item.change||item.id||'详情');
  const meta=[];
  if(item.kind)meta.push([`类型: ${item.kind}`,'tag']);
  if(item.status)meta.push([`状态: ${statusText(item.status)}`,statusTagClass(item.status)]);
  if(item.probe_status)meta.push([`探测状态: ${statusText(item.probe_status)}`,statusTagClass(item.probe_status)]);
  if(item.source_origin)meta.push([`来源: ${originText(item.source_origin)}`,'tag']);
  if(item.version_role||item.role)meta.push([`版本角色: ${item.version_role||item.role}`,'tag']);
  if(item.run_track)meta.push([`运行轨道: ${item.run_track==='clean_benchmark'?'纯净基准':'剖析采样'}`,'tag']);
  if(item.relation)meta.push([`关系: ${item.relation}`,'tag']);
  if(item.quality)meta.push([`质量: ${statusText(item.quality)}`,statusTagClass(item.quality)]);
  if(item.correctness)meta.push([`正确性: ${item.correctness}`,statusTagClass(item.correctness)]);
  if(item.outcome)meta.push([`实验结论: ${item.outcome}`,'tag']);
  if(item.user_decision)meta.push([`用户决策: ${item.user_decision}`,statusTagClass(item.user_decision)]);
  if(meta.length){const bar=append(d,'div');meta.forEach(([txt,cls])=>append(bar,'span',txt,cls));}
  if(item.description||item.meaning||item.hypothesis||item.caption||item.summary||item.notes){
    append(d,'p',item.description||item.meaning||item.hypothesis||item.caption||item.summary||item.notes);
  }
  if(item.observe){
    const ob=append(d,'div',undefined,'why-box');
    append(ob,'strong','怎样在模拟结果里核对：');
    append(ob,'span',item.observe);
  }
  if(item.source_attribution)append(d,'p',`图片来源标注：${item.source_attribution}`,'muted');
  if(item.value!==undefined){
    const valStr=item.value===null?`null（${statusText(item.probe_status||item.quality||'not_probed')}）`:`${item.value} ${item.unit||''}`;
    append(d,'p',`数值：${valStr}（方法：${item.method||item.command||'-'}，范围：${item.scope||item.conditions||'-'}）`);
  }
  if(item.theoretical_bytes!==undefined||item.instrumented_bytes!==undefined||item.measured_traffic_bytes!==undefined){
    const box=append(d,'div',undefined,'eq-card');
    append(box,'strong','三口径数据流量状态');
    append(box,'div',`理论字节量：${item.theoretical_bytes!=null?fmtBytes(item.theoretical_bytes):'null (未计算)'}`,'muted');
    append(box,'div',`插桩访问量：${item.instrumented_bytes!=null?fmtBytes(item.instrumented_bytes):`null (${statusText(item.instrumented_bytes_status||'not_probed')})`}`,'muted');
    append(box,'div',`硬件实测流量：${item.measured_traffic_bytes!=null?fmtBytes(item.measured_traffic_bytes):`null (${statusText(item.measured_traffic_status||'not_probed')})`}`,'muted');
    if(item.comm_pattern)append(box,'div',`通信模式：${item.comm_pattern}`,'muted');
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
  if(item.from){
    append(d,'h3','关联实体');
    for(const id of [item.from,item.to]){
      const node=byId.get(id);
      if(node){const b=append(d,'button',node.label,'btn-ghost');b.style.margin='4px 6px 4px 0';b.onclick=()=>show(node);}
    }
  }
  const raw=append(d,'details',undefined,'collapsible');append(raw,'summary','查看完整原始 JSON');append(raw,'pre',JSON.stringify(item,null,2));
  openDrawer();
}

function renderOverview(){
  const host=$('overview-body');host.replaceChildren();
  const cs=(a.extensions||{}).case_setup||{};
  const bgFigs=(a.background||{}).figures||[];
  const heroAsset=(bgFigs[0]&&bg_assets?.[bgFigs[0].id]?.state==='embedded')?bg_assets[bgFigs[0].id]:(canvas_asset?.state==='embedded'?canvas_asset:null);
  const hero=append(host,'section',undefined,'ov-hero');
  if(heroAsset){const im=append(hero,'img');im.src=heroAsset.data_uri;im.alt='项目科学背景主视觉';}
  const hb=append(hero,'div',undefined,'ov-hero-body');
  append(hb,'div','SciSim-Opt Unified Workbench','page-kicker');
  append(hb,'h2',a.project.name);
  append(hb,'p',(a.background||{}).subject?.summary||'从科学背景、物理机理到代码、数据流、硬件与性能的一体化分析工作台。点击下方模块进入，点击任意实体在右侧滑出详情与源码。');
  const st=append(hb,'div',undefined,'ov-hero-stats');
  [
    [cs.cells?cs.cells.toLocaleString('en-US'):`${(a.nodes||[]).length}`,cs.cells?'网格单元':'分析节点'],
    [cs.mpi_ranks?`${cs.mpi_ranks}`:`${(a.data_objects||[]).length}`,cs.mpi_ranks?'MPI 进程':'数据对象'],
    [cs.end_time?`${cs.end_time}`:`${(a.runs||[]).length}`,cs.end_time?'SIMPLEC 外层步':'运行记录'],
    [`${(a.optimization_ideas||[]).length}`,'优化思路'],
  ].forEach(([v,l])=>{const d=append(st,'div');append(d,'b',v);append(d,'span',l);});

  const thumbOf=k=>{
    if(k==='background')return heroAsset;
    if(k==='physical')return canvas_asset?.state==='embedded'?canvas_asset:null;
    if(k==='execution')return bg_assets?.['__mod_execution']||bg_assets?.['fig-drivaer-exec-flow'];
    if(k==='dataflow')return bg_assets?.['__mod_dataflow'];
    if(k==='hw-research')return hw_diag_asset;
    if(k==='dual')return bg_assets?.['__mod_stage:rear-separation']||bg_assets?.['fig-drivaer-rear-sep'];
    if(k==='performance')return bg_assets?.['__mod_stage:min-unit']||bg_assets?.['fig-drivaer-fvm-cell'];
    return null;
  };
  append(host,'div','分析模块','page-kicker');
  const grid=append(host,'div',undefined,'module-grid');
  [
    ['background','01','科学背景','现实问题、研究动机、概念配图与可配置联网查找渠道',a.analysis_status?.background?.status],
    ['physical','02','物理流程','2D 机理热区 · 3D 分析过程 · SIMPLEC 物理迭代过程',a.analysis_status?.numerical_method?.status],
    ['dual','03','双线分析','物理阶段与程序代码双栏联动，点击即高亮关联源码',a.analysis_status?.code_map?.status],
    ['execution','04','执行流程','程序执行主路径、多 Rank 统计与调用明细',a.analysis_status?.execution?.status],
    ['dataflow','05','数据流向','物理场布局、MPI 通信边界与理论/插桩/硬件三口径流量',a.analysis_status?.dataflow?.status],
    ['hw-research','06','硬件资料','目标平台架构、内存层次与官方规格调研',a.analysis_status?.hardware_research?.status],
    ['performance','08','性能分析','三档剖析指标、热点归因与诚实 Roofline 状态',a.analysis_status?.performance?.status],
    ['ideas','09','优化思路池','多来源候选优化假设管理、查重与实验结果回流',null],
    ['versions','11','版本管理','只读对象库演化树、五维对比与缺失项清单',null],
  ].forEach(([pg,idx,t,desc,stt])=>{
    const c=append(grid,'button',undefined,'module-card');
    const th=append(c,'div',undefined,'module-thumb');
    const asset=thumbOf(pg);
    if(asset?.state==='embedded'){const im=append(th,'img');im.src=asset.data_uri;im.alt=t;im.loading='lazy';}
    else append(th,'div',t.slice(0,2),'thumb-glyph');
    append(th,'span',idx,'thumb-idx');
    const body=append(c,'div',undefined,'module-body');
    append(body,'div',t,'card-title');
    append(body,'div',desc,'card-desc');
    const ft=append(body,'div',undefined,'card-foot');
    if(stt)append(ft,'span',statusText(stt),statusTagClass(stt));else append(ft,'span','点击进入','muted');
    append(ft,'span','进入模块 →');
    c.onclick=()=>navigateTo(pg);
  });
  const kpis=append(host,'div',undefined,'kpi-grid');
  [
    ['Schema 版本',`v${a.schema_version}`],['物理与代码节点',`${(a.nodes||[]).length}`],
    ['关键数据对象',`${(a.data_objects||[]).length}`],['运行记录',`${(a.runs||[]).length}`],
    ['优化思路池',`${(a.optimization_ideas||[]).length}`],['不可变版本',`${(a.versions||[]).length}`],
  ].forEach(([l,v])=>{const c=append(kpis,'div',undefined,'kpi-card');append(c,'div',l,'kpi-lbl');append(c,'div',v,'kpi-val');});

  if(a.project.competition_profile){
    const det=append(host,'details',undefined,'collapsible');
    append(det,'summary','展开赛题规则与红线约束');
    const cp=a.project.competition_profile;
    const bar=append(det,'div');bar.style.marginTop='10px';
    if(cp.series)append(bar,'span',`竞赛: ${cp.series}`,'tag');
    if(cp.task_type)append(bar,'span',`类型: ${cp.task_type}`,'tag');
    if(cp.allow_source_modification!==undefined)append(bar,'span',`允许改源码: ${cp.allow_source_modification}`,'tag');
    if(cp.allow_mixed_precision!==undefined)append(bar,'span',`允许混合精度: ${cp.allow_mixed_precision}`,'tag');
    if(cp.power_limit_watts)append(bar,'span',`功耗上限: ${cp.power_limit_watts}W`,'tag tag-warn');
  }
  if(project_config?.paths||a.analysis_status){
    const det=append(host,'details',undefined,'collapsible');
    append(det,'summary','展开项目根路径配置（project.config.json）与各模块状态');
    if(project_config?.paths){
      const tw=append(det,'div',undefined,'table-wrap');
      const tbl=append(tw,'table',undefined,'status-table');
      const hr=append(tbl,'tr');['配置项','解析后路径'].forEach(h=>append(hr,'th',h));
      ['project_root','source_root','analysis_root','versions_root','optimization_root','performance_root','build_root'].forEach(k=>{
        if(project_config.paths[k]){const tr=append(tbl,'tr');append(tr,'td',k,'nowrap');append(tr,'td',project_config.paths[k],'muted');}
      });
    }
    if(a.analysis_status){
      const tw=append(det,'div',undefined,'table-wrap');
      const tbl=append(tw,'table',undefined,'status-table');
      const hr=append(tbl,'tr');['模块','状态','摘要'].forEach(h=>append(hr,'th',h));
      for(const [mod,st] of Object.entries(a.analysis_status)){
        const tr=append(tbl,'tr');append(tr,'td',mod,'nowrap');
        const td=append(tr,'td',undefined,'nowrap');append(td,'span',statusText(st.status),statusTagClass(st.status));
        append(tr,'td',st.summary||'-','muted');
      }
    }
  }
}

function renderResearchChannels(host){
  const bg=a.background||{};
  const channels=(bg.search_channels&&bg.search_channels.length)?bg.search_channels:(project_config?.research_channels||[]);
  const box=append(host,'div',undefined,'surface-card');
  const enabledCnt=channels.filter(c=>c.enabled!==false).length;
  append(box,'h3',`联网资料查找渠道设置（已启用 ${enabledCnt}/${channels.length} 个站点）`);
  append(box,'p','支持按网站名称（如 IEEE Xplore / 中国知网 / LAMMPS）或网址人为增删检索站点；严格区分“真实联网抓取 (live_http)”与“本地离线快照 (local_snapshot)”。','muted');
  if(channels.length){
    const tw=append(box,'div',undefined,'table-wrap');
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
        const tBtn=append(actTd,'button',ch.enabled!==false?'停用':'启用','btn-sm');tBtn.style.marginRight='4px';
        tBtn.onclick=async()=>{const r=await fetch(`${api_base}/api/research/channels/toggle`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:ch.id,enabled:ch.enabled===false})});if(r.ok)location.reload();};
        const rBtn=append(actTd,'button','删除','btn-sm');
        rBtn.onclick=async()=>{const r=await fetch(`${api_base}/api/research/channels/remove`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:ch.id})});if(r.ok)location.reload();};
      }else{append(actTd,'span','CLI 管理','muted');}
    });
  }
  const formBox=append(box,'div',undefined,'form-box');
  append(formBox,'strong','+ 添加查找网站（可输入网站名称或网址）');
  const row=append(formBox,'div',undefined,'form-row');
  const siteIn=append(row,'input');siteIn.placeholder='如 IEEE Xplore / LAMMPS / 中国知网 / https://www.openlb.net';
  const catSel=append(row,'select');
  [['paper','论文/预印本 (paper)'],['background','科学背景 (background)'],['hardware','硬件手册 (hardware)'],['code','开源代码 (code)'],['general','综合 (general)']].forEach(([v,l])=>{append(catSel,'option',l).value=v;});
  const addBtn=append(formBox,'button','添加查找渠道','btn-primary');
  const msg=append(formBox,'div','','muted');msg.style.marginTop='6px';
  addBtn.onclick=async()=>{
    const val=siteIn.value.trim();if(!val){msg.textContent='请输入网站名称或完整网址。';return;}
    if(api_base){
      const resp=await fetch(`${api_base}/api/research/channels/add`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({site:val,category:catSel.value})});
      const res=await resp.json();if(resp.ok)location.reload();else msg.textContent=res.error||'添加失败';
    }else{
      msg.textContent=`离线模式命令：python scripts/web_research.py add-channel --workspace analysis --site "${val}" --category ${catSel.value}`;
    }
  };
}

function renderBackgroundSection(){
  const host=$('bg-section');host.replaceChildren();
  const bg=a.background||{};
  addPageHeader(host,'Module 01 · Background Research',bg.subject?.title||'科学背景与模型解读','按章节切换浏览，点击配图或文献卡片查看详细来源证据。');
  const tabs=append(host,'div',undefined,'sub-tabs');
  const tabDefs=[
    ['story','01','现实问题与动机'],
    ['physics','02','物理模型与物理量'],
    ['math','03','数学模型与方程'],
    ['media','04',`图集与文献 (${(bg.figures||[]).length + (bg.references||[]).length})`],
    ['channels','⚙','联网查找渠道'],
  ];
  tabDefs.forEach(([k,idx,lbl])=>{
    const b=append(tabs,'button',undefined,`tab-pill${activeBgTab===k?' active':''}`);
    append(b,'span',idx,'pill-idx');append(b,'span',lbl);
    b.onclick=()=>{activeBgTab=k;renderBackgroundSection();};
  });

  if(activeBgTab==='channels'){renderResearchChannels(host);return;}
  if(!bg.subject&&!bg.real_world_context&&!bg.physical_model&&!bg.mathematical_model&&!(bg.figures||[]).length&&!(bg.references||[]).length){
    append(host,'div','尚未录入科学背景研究内容（状态：未探测）。','surface-card muted');return;
  }

  if(activeBgTab==='story'){
    const card=append(host,'div',undefined,'surface-card');
    const bar=append(card,'div');
    if(bg.online_research_status)append(bar,'span',`联网资料调研: ${statusText(bg.online_research_status)}`,statusTagClass(bg.online_research_status));
    if(bg.subject?.domain)append(bar,'span',`领域: ${bg.subject.domain}`,'tag');
    const heroFig=(bg.figures||[])[0];
    if(heroFig&&bg_assets?.[heroFig.id]?.state==='embedded'){
      const fg=append(card,'figure',undefined,'stage-focus-img');
      const img=append(fg,'img');img.src=bg_assets[heroFig.id].data_uri;img.alt=heroFig.title;
      append(fg,'figcaption',`${heroFig.caption||heroFig.title}（${heroFig.source_attribution||''}）`);
    }
    if(bg.subject?.summary)append(card,'p',bg.subject.summary);
    if(bg.real_world_context?.summary)append(card,'p',bg.real_world_context.summary);
    if(bg.real_world_context?.why_compute){
      const wb=append(card,'div',undefined,'why-box');
      append(wb,'strong','为什么程序需要进行这些计算：');append(wb,'span',bg.real_world_context.why_compute);
    }
    if(bg.real_world_context?.applications?.length){
      const w=append(card,'div');bg.real_world_context.applications.forEach(x=>append(w,'span',`应用: ${x}`,'tag'));
    }
  }else if(activeBgTab==='physics'){
    const pm=bg.physical_model;
    const card=append(host,'div',undefined,'surface-card');
    if(!pm){append(card,'p','尚未录入物理模型。','muted');return;}
    if(pm.summary)append(card,'p',pm.summary);
    if(pm.phenomena?.length){append(card,'h3','涉及物理现象');const ul=append(card,'ul');pm.phenomena.forEach(p=>append(ul,'li',p));}
    if(pm.quantities?.length){
      append(card,'h3','核心物理量');
      const tw=append(card,'div',undefined,'table-wrap');const tbl=append(tw,'table',undefined,'status-table');
      const hr=append(tbl,'tr');['符号','名称','单位','物理含义'].forEach(h=>append(hr,'th',h));
      pm.quantities.forEach(q=>{const tr=append(tbl,'tr');append(tr,'td',q.symbol,'nowrap');append(tr,'td',q.name,'nowrap');append(tr,'td',q.unit||'-','nowrap');append(tr,'td',q.meaning);});
    }
    if(pm.interactions?.length){append(card,'h3','相互作用关系');const ul=append(card,'ul');pm.interactions.forEach(p=>append(ul,'li',p));}
  }else if(activeBgTab==='math'){
    const mm=bg.mathematical_model;
    const card=append(host,'div',undefined,'surface-card');
    if(!mm){append(card,'p','尚未录入数学模型。','muted');return;}
    if(mm.summary)append(card,'p',mm.summary);
    (mm.governing_equations||[]).forEach(eq=>{const c=append(card,'div',undefined,'eq-card');append(c,'strong',eq.name);append(c,'div',eq.expression,'eq-expr');append(c,'div',eq.meaning,'muted');});
    [['模型假设',mm.assumptions],['边界条件',mm.boundary_conditions],['初始条件',mm.initial_conditions]].forEach(([l,arr])=>{
      if(arr?.length){append(card,'h3',l);const ul=append(card,'ul');arr.forEach(x=>append(ul,'li',x));}
    });
  }else if(activeBgTab==='media'){
    if(bg.figures?.length){
      append(host,'h3',`科学背景与过程配图（点击卡片查看详情，共 ${bg.figures.length} 张）`);
      const grid=append(host,'div',undefined,'card-grid');
      bg.figures.forEach(fig=>{
        const c=append(grid,'button',undefined,'click-card');c.onclick=()=>show(fig);
        const asset=bg_assets?.[fig.id];
        if(asset?.state==='embedded'){const img=append(c,'img');img.src=asset.data_uri;img.alt=fig.title;img.style.width='100%';img.style.borderRadius='8px';img.style.marginBottom='6px';}
        append(c,'div',fig.title,'card-title');
        append(c,'div',fig.caption||fig.source_attribution||'','card-desc');
      });
    }
    if(bg.references?.length){
      append(host,'h3',`文献与证据资料（点击查看溯源，共 ${bg.references.length} 篇）`);
      const grid=append(host,'div',undefined,'card-grid');
      bg.references.forEach(ref=>{
        const ext=ref.extensions||{};
        const c=append(grid,'button',undefined,'click-card');c.onclick=()=>show(ref);
        append(c,'div',ref.title,'card-title');
        const bar=append(c,'div');
        if(ext.retrieval_mode==='live_http')append(bar,'span',`真实联网抓取 (HTTP ${ext.http_status??'-'})`,'tag tag-ok');
        else if(ext.retrieval_mode==='local_snapshot')append(bar,'span','本地离线快照','tag tag-warn');
        append(bar,'span',originText(ref.source_origin),'tag');
        append(c,'div',ref.locator,'card-desc');
      });
    }
  }
}

function renderVisualCanvasInto(host,onSelectHotspot,showNav=true){
  host.replaceChildren();
  const vc=a.visual_canvas;if(!vc)return;
  const fig=append(host,'figure',undefined,'hero-figure');
  if(!canvas_asset||canvas_asset.state!=='embedded'){append(fig,'p',canvas_asset?.error||`主体图 ${vc.image_path} 未嵌入。`,'warning');return;}
  const wrap=append(fig,'div',undefined,'canvas-wrap');
  const img=append(wrap,'img');img.src=canvas_asset.data_uri;img.alt=vc.alt||vc.caption||vc.image_path;
  const hotspots=vc.hotspots||[];
  const trigger=hs=>{
    if(onSelectHotspot){onSelectHotspot(hs);return;}
    const target=byId.get(hs.target_id);
    if(target)show(hs.observe?{...target,observe:hs.observe}:target);
  };
  hotspots.forEach((hs,idx)=>{
    const isAct=activePhysTab===hs.target_id;
    const isPoly=(hs.shape==='polygon')||(Array.isArray(hs.points)&&hs.points.length>=3);
    if(isPoly){
      const polyStr=hs.points.map(p=>`${(p[0]*100).toFixed(2)}% ${(p[1]*100).toFixed(2)}%`).join(', ');
      const polyBtn=append(wrap,'button',undefined,`hotspot-poly${isAct?' is-active':''}`);
      polyBtn.style.clipPath=`polygon(${polyStr})`;polyBtn.title=hs.label;
      polyBtn.setAttribute('aria-label',`${idx+1} ${hs.label}`);
      polyBtn.onclick=()=>trigger(hs);
      const mx=hs.marker?hs.marker[0]:hs.points.reduce((s,p)=>s+p[0],0)/hs.points.length;
      const my=hs.marker?hs.marker[1]:hs.points.reduce((s,p)=>s+p[1],0)/hs.points.length;
      const mk=append(wrap,'button',String(idx+1),`hotspot-marker${isAct?' is-active':''}`);
      mk.style.left=`${(mx*100).toFixed(2)}%`;mk.style.top=`${(my*100).toFixed(2)}%`;
      mk.title=hs.label;mk.setAttribute('aria-label',`${idx+1} ${hs.label}`);
      mk.onclick=()=>trigger(hs);
    }else{
      const btn=append(wrap,'button',undefined,'hotspot');
      btn.style.left=`${hs.x*100}%`;btn.style.top=`${hs.y*100}%`;btn.style.width=`${hs.w*100}%`;btn.style.height=`${hs.h*100}%`;
      btn.title=hs.label;append(btn,'span',hs.label);
      btn.onclick=()=>trigger(hs);
    }
  });
  if(vc.caption)append(fig,'figcaption',vc.caption);
  if(showNav&&hotspots.length){
    const nav=append(fig,'div',undefined,'hotspot-nav');
    hotspots.forEach((hs,idx)=>{
      const b=append(nav,'button',`${String(idx+1).padStart(2,'0')} · ${hs.label}`,activeDualSelected===hs.target_id?'is-active':'');
      b.onclick=()=>trigger(hs);
    });
  }
}

function renderVisualCanvas(){
  renderVisualCanvasInto($('visual-canvas'),hs=>{
    activeDualSelected=hs.target_id;
    renderDualLine();
    const target=byId.get(hs.target_id);
    if(target)show(hs.observe?{...target,observe:hs.observe}:target);
  },true);
}

function renderPhysical(){
  stopPhysAnimations();
  const headHost=$('physical-head');
  if(headHost){headHost.replaceChildren();addPageHeader(headHost,'Module 02 · Physical Process','物理过程与数值算法','三种视角按需切换：2D 机理热区（点击区域展开单个阶段）、3D 分析过程（可拖拽旋转的分步三维演示）、物理迭代过程（SIMPLEC 外层步与方程求解序列回放）。');}
  const sw=$('physical-switch');
  if(sw){
    sw.replaceChildren();
    const seg=append(sw,'div',undefined,'seg-switch');
    [['mechanism','2D','机理总览'],['3d','3D','3D 分析过程'],['iteration','∞','物理迭代过程']].forEach(([k,ico,l])=>{
      const b=append(seg,'button',undefined,activePhysView===k?'active':'');
      append(b,'span',ico,'seg-ico');append(b,'span',l);
      b.onclick=()=>{activePhysView=k;renderPhysical();};
    });
  }
  ['physical-canvas','physical-body','physical-3d','physical-iter'].forEach(id=>{if($(id))$(id).replaceChildren();});
  if(activePhysView==='3d'){renderPhys3D($('physical-3d'));return;}
  if(activePhysView==='iteration'){renderPhysIteration($('physical-iter'));return;}
  renderPhysMechanism();
}

function renderPhysMechanism(){
  const host=$('physical-body');host.replaceChildren();
  const nm=a.numerical_model;
  const phases=(a.nodes||[]).filter(n=>n.kind==='physical'||n.kind==='algorithm');
  const vcHotspots=(a.visual_canvas||{}).hotspots||[];
  const hsByTarget=new Map(vcHotspots.map(h=>[h.target_id,h]));

  if(!nm&&!phases.length){
    append(host,'div','尚未分析物理过程与数值算法（状态：未探测）。','surface-card muted');
    return;
  }

  const validIds=[...phases.map(p=>p.id),'__equations__'];
  if(activePhysTab&&!validIds.includes(activePhysTab))activePhysTab=null;

  // Render interactive overview image cleanly (no duplicate button bar below image — unified with stage-tabs below)
  if($('physical-canvas')){
    renderVisualCanvasInto($('physical-canvas'),hs=>{
      activePhysTab=hs.target_id;
      renderPhysical();
    },false);
  }

  // Sleek segmented pill bar: click any stage or equation tab to drill into ONLY that stage (click active tab again to collapse)
  const bar=append(host,'div',undefined,'stage-tabs');
  phases.forEach((p,idx)=>{
    const cleanLbl=p.label.replace(/^\d+\s*/,'');
    const b=append(bar,'button',undefined,`tab-pill${activePhysTab===p.id?' active':''}`);
    append(b,'span',p.kind==='physical'?String(idx+1).padStart(2,'0'):'ALG','pill-idx');
    append(b,'span',cleanLbl);
    b.onclick=()=>{activePhysTab=(activePhysTab===p.id)?null:p.id;renderPhysical();};
  });
  if(nm){
    const eqBtn=append(bar,'button',undefined,`tab-pill${activePhysTab==='__equations__'?' active':''}`);
    append(eqBtn,'span','∑','pill-idx');append(eqBtn,'span','最小计算单元与控制方程');
    eqBtn.onclick=()=>{activePhysTab=(activePhysTab==='__equations__')?null:'__equations__';renderPhysical();};
  }

  // Progressive disclosure: show calm 1-line prompt until the user clicks a hotspot or stage pill
  if(!activePhysTab){
    const hint=append(host,'div',undefined,'surface-card');
    hint.style.textAlign='center';hint.style.padding='22px 24px';hint.style.borderStyle='dashed';
    append(hint,'div','点击上方示意图中的 1–4 区域，或点击任意阶段标签，按需展开对应的物理机理、局部放大图与关联源码。','muted');
    return;
  }

  // Focused Single-Card Showcase (ONLY the one clicked stage!)
  const card=append(host,'div',undefined,'stage-focus');
  if(activePhysTab==='__equations__'){
    const hd=append(card,'div',undefined,'stage-focus-head');
    append(hd,'h3','最小计算单元、控制方程与迭代层次');
    const pills=append(hd,'div');
    append(pills,'span','数值模型','tag');
    const fold=append(pills,'button','收起','btn-ghost btn-sm');fold.onclick=()=>{activePhysTab=null;renderPhysical();};
    if(nm?.summary)append(card,'p',nm.summary);
    const cellAsset=bg_assets?.['fig-drivaer-fvm-cell']||bg_assets?.['__mod_stage:min-unit'];
    if(cellAsset?.state==='embedded'){
      const fg=append(card,'figure',undefined,'stage-focus-img');
      const img=append(fg,'img');img.src=cellAsset.data_uri;img.alt='最小计算单元示意';
      append(fg,'figcaption','有限体积控制体与相邻共用面通量交换示意（非规则多面体网格的最小守恒单元）。');
    }
    if(nm?.discretization_methods?.length){
      const dw=append(card,'div');nm.discretization_methods.forEach(m=>append(dw,'span',m,'tag'));
    }
    (nm?.governing_equations||[]).forEach(eq=>{
      const c=append(card,'div',undefined,'eq-card');
      append(c,'strong',eq.name||'方程');append(c,'div',eq.expression||'','eq-expr');
      if(eq.meaning)append(c,'div',eq.meaning,'muted');
    });
    if(nm?.iteration_hierarchy?.length){
      const det=append(card,'details',undefined,'collapsible');
      append(det,'summary',`展开迭代层次结构（${nm.iteration_hierarchy.length} 层）`);
      nm.iteration_hierarchy.forEach(lv=>{const p=append(det,'p');p.style.marginTop='8px';append(p,'strong',`${lv.level||'-'}：`);append(p,'span',lv.description||JSON.stringify(lv));});
    }
  }else{
    const idx=phases.findIndex(p=>p.id===activePhysTab);
    const cur=phases[idx]||phases[0];
    const hs=hsByTarget.get(cur.id);
    const hd=append(card,'div',undefined,'stage-focus-head');
    append(hd,'h3',cur.label);
    const pills=append(hd,'div');
    append(pills,'span',cur.kind==='physical'?'物理阶段':'数值算法','tag');
    append(pills,'span',statusText(cur.probe_status||cur.status),statusTagClass(cur.probe_status||cur.status));
    const fold=append(pills,'button','收起','btn-ghost btn-sm');fold.onclick=()=>{activePhysTab=null;renderPhysical();};
    if(cur.description)append(card,'p',cur.description);

    // Optional contextual detail PNG image for this specific stage
    const stageImg=bg_assets?.[`__mod_stage:${cur.id}`]||(cur.id==='rear-separation'?bg_assets?.['fig-drivaer-rear-sep']:null);
    if(stageImg?.state==='embedded'){
      const fg=append(card,'figure',undefined,'stage-focus-img');
      const img=append(fg,'img');img.src=stageImg.data_uri;img.alt=cur.label;
      append(fg,'figcaption',`局部放大机理图：${cur.label}`);
    }
    if(hs?.observe){
      const wb=append(card,'div',undefined,'why-box');
      append(wb,'strong','怎样在模拟结果里核对：');append(wb,'span',hs.observe);
    }

    // Linked code / data summary count + drawer trigger button
    const relEdges=(a.edges||[]).filter(e=>e.from===cur.id||e.to===cur.id);
    const ft=append(card,'div',undefined,'stage-footer');
    const actBtn=append(ft,'button',`查看关联源码与证据（${(cur.source_refs||[]).length} 处源码 · ${relEdges.length} 条映射） →`,'btn-primary');
    actBtn.onclick=()=>show(hs?.observe?{...cur,observe:hs.observe}:cur);
    const navWrap=append(ft,'div');
    if(idx>0){
      const prev=append(navWrap,'button','← 上一阶段','btn-ghost');prev.style.marginRight='6px';
      prev.onclick=()=>{activePhysTab=phases[idx-1].id;renderPhysical();};
    }
    if(idx<phases.length-1){
      const next=append(navWrap,'button','下一阶段 →','btn-ghost');
      next.onclick=()=>{activePhysTab=phases[idx+1].id;renderPhysical();};
    }
  }
}

/* ===================== Shared geometry: simplified DrivAer notchback (approximate main dimensions) ===================== */
const CAR_DIM={L:4.61,W:1.82,H:1.42,wb:2.786,fo:0.84,wr:0.33};
// [x/L, z_bottom(m), z_top(m), half_width(m)]
const CAR_PROF=[[0.00,0.34,0.52,0.50],[0.02,0.26,0.66,0.72],[0.06,0.21,0.78,0.84],[0.14,0.19,0.88,0.89],[0.26,0.18,0.97,0.91],[0.31,0.18,1.02,0.91],[0.40,0.18,1.31,0.91],[0.47,0.18,1.41,0.90],[0.60,0.18,1.42,0.90],[0.68,0.18,1.37,0.90],[0.76,0.19,1.16,0.89],[0.81,0.20,1.04,0.88],[0.90,0.22,1.01,0.86],[0.96,0.27,0.99,0.80],[1.00,0.36,0.92,0.68]];
function profAt(t){
  t=Math.max(0,Math.min(1,t));
  for(let i=0;i<CAR_PROF.length-1;i++){
    const A=CAR_PROF[i],B=CAR_PROF[i+1];
    if(t<=B[0]){const u=(t-A[0])/(B[0]-A[0]||1),s=u*u*(3-2*u);return [A[1]+(B[1]-A[1])*s,A[2]+(B[2]-A[2])*s,A[3]+(B[3]-A[3])*s];}
  }
  const Z=CAR_PROF[CAR_PROF.length-1];return [Z[1],Z[2],Z[3]];
}
function cmapSpeed(v){ // v in [0,1] -> deep blue → cyan → yellow → red
  const stops=[[0,[48,92,200]],[0.35,[64,200,230]],[0.62,[250,220,90]],[1,[235,80,50]]];
  v=Math.max(0,Math.min(1,v));
  for(let i=0;i<stops.length-1;i++){const [a,ca]=stops[i],[b,cb]=stops[i+1];if(v<=b){const u=(v-a)/(b-a);return ca.map((c,k)=>Math.round(c+(cb[k]-c)*u));}}
  return stops[stops.length-1][1];
}
function cmapCp(cp){ // diverging: -1.2 blue → 0 white → +1 red
  const v=cp<0?Math.max(-1,cp/1.2):Math.min(1,cp);
  const w=[244,244,240], neg=[40,90,190], pos=[205,55,45];
  const t=Math.abs(v), c=v<0?neg:pos;
  return w.map((x,k)=>Math.round(x+(c[k]-x)*t));
}
function rgb(c,a){return a===undefined?`rgb(${c[0]},${c[1]},${c[2]})`:`rgba(${c[0]},${c[1]},${c[2]},${a})`;}
function lcg(seed){let s=seed>>>0;return()=>{s=(s*1664525+1013904223)>>>0;return s/4294967296;};}

/* Analytic, illustrative streamline path around the simplified body (NOT a CFD solution). */
function flowPath(y0,z0,x,dev){
  const L=CAR_DIM.L, t=(x+L/2)/L;
  let zt,hw;
  if(t<0){const k=Math.exp(t*L/0.55);const p=profAt(0);zt=p[1]*k;hw=p[2]*k;}
  else if(t>1){const k=Math.exp(-(t-1)*L/1.7);const p=profAt(1);zt=Math.max(p[1],1.0)*k;hw=p[2]*k;}
  else{const p=profAt(t);zt=p[1];hw=p[2];}
  let y=y0,z=z0,sp=1;
  const inside=Math.abs(y0)<CAR_DIM.W/2+0.04;
  if(inside){
    if(z0<0.16){sp=1.08;}
    else{
      const gap=0.06+0.6*Math.max(0,z0-0.2)/1.9, zT=zt+gap;
      if(z0<zT){const lift=zT-z0;z=z0+lift;sp=1+0.55*Math.min(1,lift/0.9)*(t>=0&&t<=1?1:0.6);}
      if(t<0.02&&t>-0.12&&z0<0.75){sp*=0.55+0.45*Math.min(1,Math.abs(t+0.0)*9);} // stagnation slowdown at nose
    }
  }else{
    const gapY=0.05+0.55*(Math.abs(y0)-CAR_DIM.W/2), yT=hw+gapY;
    if(Math.abs(y0)<yT){y=Math.sign(y0)*yT;sp=1.25;}
  }
  if(t>1&&inside&&z0<1.35){
    const w=(t-1)*L, amp=dev*Math.exp(-w/3.2)*0.36*(1.35-z0)/1.35, ang=w*2.3+y0*3.1;
    y+=amp*Math.cos(ang)*(y0>=0?1:-1);z+=amp*Math.sin(ang)-dev*0.25*Math.exp(-w/2.2)*(z0>0.3?1:0);
    sp=1-dev*0.68*Math.exp(-w/2.6)*(1.35-z0)/1.35;
  }
  return [x,y,Math.max(0.02,z),Math.max(0.2,sp)];
}

/* ===================== 3D ANALYSIS PROCESS (HTML5 canvas, zero SVG) ===================== */
let phys3dStep=0, phys3dAuto=true, phys3dTour=false;
const PHYS3D_STEPS=[
  {t:'计算域与边界条件',k:'domain'},{t:'网格离散',k:'mesh'},{t:'MPI 区域分解',k:'decomp'},{t:'稳态迭代求解',k:'solve'},{t:'后处理与力系数',k:'post'},
];
function buildCarModel(){
  const V=[],F=[];const NS=34,NR=22;
  for(let i=0;i<=NS;i++){
    const t=i/NS,[zb,zt,hw]=profAt(t),x=t*CAR_DIM.L-CAR_DIM.L/2,zc=(zb+zt)/2,hz=(zt-zb)/2;
    for(let j=0;j<NR;j++){
      const th=2*Math.PI*j/NR,c=Math.cos(th),s=Math.sin(th);
      let y=hw*Math.sign(c)*Math.pow(Math.abs(c),0.42),z=zc+hz*Math.sign(s)*Math.pow(Math.abs(s),0.42);
      const belt=0.95;if(z>belt&&zt>belt+0.05){const f=(z-belt)/(zt-belt);y*=1-0.36*f*f;}
      V.push([x,y,z]);
    }
  }
  for(let i=0;i<NS;i++)for(let j=0;j<NR;j++){
    const a=i*NR+j,b=i*NR+(j+1)%NR,c=(i+1)*NR+(j+1)%NR,d=(i+1)*NR+j;
    F.push({p:[a,b,c,d],kind:'body'});
  }
  F.push({p:[...Array(NR).keys()].reverse(),kind:'body'});
  F.push({p:[...Array(NR).keys()].map(j=>NS*NR+j),kind:'body'});
  // wheels (tread quads + outer caps)
  const xf=-CAR_DIM.L/2+CAR_DIM.fo, xr=xf+CAR_DIM.wb, yw=CAR_DIM.W/2-0.13, WS=16;
  [[xf,yw],[xf,-yw],[xr,yw],[xr,-yw]].forEach(([wx,wy])=>{
    const base=V.length, yo=wy+Math.sign(wy)*0.11, yi=wy-Math.sign(wy)*0.11;
    for(let k=0;k<WS;k++){const th=2*Math.PI*k/WS;V.push([wx+CAR_DIM.wr*Math.cos(th),yo,CAR_DIM.wr+CAR_DIM.wr*Math.sin(th)]);V.push([wx+CAR_DIM.wr*Math.cos(th),yi,CAR_DIM.wr+CAR_DIM.wr*Math.sin(th)]);}
    for(let k=0;k<WS;k++){const k2=(k+1)%WS;F.push({p:[base+2*k,base+2*k2,base+2*k2+1,base+2*k+1],kind:'wheel'});}
    F.push({p:[...Array(WS).keys()].map(k=>base+2*k),kind:'wheelcap'});
  });
  // per-face centroid + outward normal
  F.forEach(f=>{
    const P=f.p.map(i=>V[i]);const c=[0,0,0];P.forEach(q=>{c[0]+=q[0];c[1]+=q[1];c[2]+=q[2];});c[0]/=P.length;c[1]/=P.length;c[2]/=P.length;
    const u=[P[1][0]-P[0][0],P[1][1]-P[0][1],P[1][2]-P[0][2]],w=[P[P.length-1][0]-P[0][0],P[P.length-1][1]-P[0][1],P[P.length-1][2]-P[0][2]];
    let n=[u[1]*w[2]-u[2]*w[1],u[2]*w[0]-u[0]*w[2],u[0]*w[1]-u[1]*w[0]];
    if(f.p.length>4){n=[0,0,0];for(let k=0;k<P.length;k++){const A=P[k],B=P[(k+1)%P.length];n[0]+=(A[1]-B[1])*(A[2]+B[2]);n[1]+=(A[2]-B[2])*(A[0]+B[0]);n[2]+=(A[0]-B[0])*(A[1]+B[1]);}}
    const m=Math.hypot(...n)||1;n=n.map(v=>v/m);
    const t=(c[0]+CAR_DIM.L/2)/CAR_DIM.L,[zb,zt]=profAt(t),axis=[c[0],0,f.kind==='body'?(zb+zt)/2:CAR_DIM.wr];
    const out=[c[0]-axis[0],c[1]-axis[1],c[2]-axis[2]];
    if(f.kind==='body'&&f.p.length>4){if((n[0]*(c[0]))<0)n=n.map(v=>-v);}
    else if(n[0]*out[0]+n[1]*out[1]+n[2]*out[2]<0)n=n.map(v=>-v);
    f.c=c;f.n=n;
    // qualitative Cp from surface orientation (potential-flow-like estimate; NOT solver output)
    const nx=n[0];
    if(f.kind!=='body')f.cp=0;
    else if(n[2]<-0.5)f.cp=-0.35;
    else if(nx<-0.5)f.cp=0.15+0.85*((-nx-0.5)/0.5);
    else if(nx<-0.25)f.cp=0.15-0.75*((nx+0.5)/0.25);
    else if(nx<=0.15)f.cp=n[2]>0.5?-0.9:-0.45;
    else f.cp=-0.22;
    if(f.kind==='body'&&t<0.07&&nx<-0.15&&c[2]<0.75)f.cp=Math.max(f.cp,0.95-t*6);
  });
  return {V,F};
}
let CAR_MODEL=null;

function renderPhys3D(host){
  if(!host)return;
  host.replaceChildren();
  const cs=(a.extensions||{}).case_setup||{};
  const layout=append(host,'div',undefined,'viz-layout');
  const left=append(layout,'div');
  const stage=append(left,'div',undefined,'viz-stage');
  const cv=append(stage,'canvas',undefined,'phys3d-canvas');cv.id='phys3d-canvas';
  const badge=append(stage,'div','','viz-badge');
  const tools=append(stage,'div',undefined,'viz-tools');
  const bAuto=append(tools,'button','⟳ 自动旋转',phys3dAuto?'on':'');
  const bTour=append(tools,'button',phys3dTour?'❚❚ 暂停演示':'▶ 分步演示',phys3dTour?'on':'');
  const bReset=append(tools,'button','重置视角');
  const legend=append(stage,'div',undefined,'viz-legend');legend.style.display='none';
  append(stage,'div','拖拽旋转 · 滚轮缩放','viz-hint');
  const rail=append(left,'div',undefined,'step-rail');
  const chips=PHYS3D_STEPS.map((s,i)=>{
    const c=append(rail,'button',undefined,`step-chip${phys3dStep===i?' active':''}`);
    append(c,'span',`STEP ${i+1}`,'sc-n');append(c,'span',s.t,'sc-t');const bar=append(c,'span',undefined,'sc-bar');
    c.onclick=()=>{phys3dStep=i;phys3dTour=false;syncUI();};
    return {c,bar};
  });
  const panel=append(layout,'div',undefined,'viz-panel');

  if(!CAR_MODEL)CAR_MODEL=buildCarModel();
  const {V,F}=CAR_MODEL;
  const DOM={x0:-6,x1:14,y0:-4.5,y1:4.5,z0:0,z1:5};
  const cam={yaw:-0.72,pitch:0.42,dist:14,tdist:14,zoom:1};
  const rnd=lcg(20261208);
  const seeds=[];
  for(let i=0;i<30;i++)seeds.push([-3+rnd()*7.6,(rnd()-0.5)*3.4,rnd()*2.2]);
  for(let i=0;i<14;i++)seeds.push([DOM.x0+rnd()*(DOM.x1-DOM.x0),(rnd()-0.5)*(DOM.y1-DOM.y0),rnd()*4.5]);
  const seedCol=seeds.map((_,i)=>`hsl(${(i*137.508)%360},58%,${60+((i*7)%3)*6}%)`);
  const nearestSeed=(x,y,z)=>{let b=0,bd=1e9;for(let i=0;i<seeds.length;i++){const s=seeds[i],d=(s[0]-x)**2+(s[1]-y)**2+((s[2]-z)*1.4)**2;if(d<bd){bd=d;b=i;}}return b;};
  F.forEach(f=>{f.dom=nearestSeed(f.c[0],f.c[1],f.c[2]);});
  const groundCells=[];for(let x=DOM.x0;x<DOM.x1;x+=0.5)for(let y=DOM.y0;y<DOM.y1;y+=0.5)groundCells.push([x,y,nearestSeed(x+0.25,y+0.25,0)]);
  const particles=[];
  for(let yi=-6;yi<=6;yi++)for(let zi=0;zi<9;zi++){const y0=yi*0.27,z0=0.1+zi*0.25;if(Math.abs(y0)>1.2&&zi>5)continue;particles.push({y0,z0,x:DOM.x0+((yi*7+zi*13)%20)/20*(DOM.x1-DOM.x0)});}
  for(let k=0;k<26;k++){const y0=(k%2?1:-1)*(1.3+(k>>1)*0.22),z0=0.25+(k%5)*0.3;particles.push({y0,z0,x:DOM.x0+(k*0.77)%20});}

  function syncUI(){
    chips.forEach((o,i)=>{o.c.className=`step-chip${phys3dStep===i?' active':''}`;if(!phys3dTour)o.bar.style.width='0';});
    bTour.textContent=phys3dTour?'❚❚ 暂停演示':'▶ 分步演示';bTour.className=phys3dTour?'on':'';
    bAuto.className=phys3dAuto?'on':'';
    cam.tdist=phys3dStep===0?27:8.6;
    badge.textContent=`STEP ${phys3dStep+1} / 5 · ${PHYS3D_STEPS[phys3dStep].t}（简化几何 · 定性示意）`;
    legend.replaceChildren();legend.style.display='none';
    if(PHYS3D_STEPS[phys3dStep].k==='solve'){legend.style.display='flex';append(legend,'span','慢');const i=append(legend,'i');i.style.background='linear-gradient(90deg,rgb(48,92,200),rgb(64,200,230),rgb(250,220,90),rgb(235,80,50))';append(legend,'span','快 · 相对速度（示意）');}
    if(PHYS3D_STEPS[phys3dStep].k==='post'){legend.style.display='flex';append(legend,'span','Cp −');const i=append(legend,'i');i.style.background='linear-gradient(90deg,rgb(40,90,190),rgb(244,244,240),rgb(205,55,45))';append(legend,'span','+ （定性估计）');}
    renderPanel();
  }
  function renderPanel(){
    panel.replaceChildren();
    const k=PHYS3D_STEPS[phys3dStep].k;
    append(panel,'div',`STEP ${phys3dStep+1} / 5`,'page-kicker');
    const kv=(rows)=>{const dl=append(panel,'dl',undefined,'kv');rows.forEach(([a1,b1])=>{append(dl,'dt',a1);append(dl,'dd',b1==null?'未记录':String(b1));});};
    const srcBtn=(label,item)=>{const b=append(panel,'button',label,'btn-primary');b.style.marginTop='4px';b.onclick=()=>show(item);};
    if(k==='domain'){
      append(panel,'h4','计算域与边界条件');
      append(panel,'p','外部绕流在一个长方体虚拟风洞中求解：入口给定均匀来流，出口给定参考压力，地面滑移，远场对称；车身与车轮为无滑移壁面并作为力系数积分面。','muted');
      kv([['求解器',cs.application],['来流速度 U∞',cs.u_inf_mps!=null?`${cs.u_inf_mps} m/s`:null],['运动黏度 ν',cs.nu_m2ps!=null?`${cs.nu_m2ps} m²/s`:null],['参考长度 / 面积',cs.l_ref_m!=null?`${cs.l_ref_m} m / ${cs.a_ref_m2} m²`:null],['雷诺数 Re = U∞·L/ν',cs.reynolds_number!=null?`≈ ${(cs.reynolds_number/1e6).toFixed(2)} × 10⁶`:null],['湍流模型',cs.turbulence_model]]);
      if(cs.boundaries?.length){const tw=append(panel,'div',undefined,'table-wrap');const tb=append(tw,'table',undefined,'status-table');cs.boundaries.forEach(bd=>{const tr=append(tb,'tr');append(tr,'td',bd.patch,'nowrap');append(tr,'td',`${bd.type}${bd.value&&bd.value!=='-'?` · ${bd.value}`:''}`,'muted');});}
      srcBtn('查看算例配置证据 →',{title:'DrivAer 算例配置（caseDefinition / controlDict）',kind:'case_setup',description:`证据位置：${(cs.evidence_locators||[]).join('；')}`,evidence_ids:['ev-drivaer-ref-readme'],source_refs:['src-of-createfields']});
    }else if(k==='mesh'){
      append(panel,'h4','有限体积网格离散');
      append(panel,'p','整个计算域被划分为非结构多面体控制体；越靠近车身与尾流区网格越密（画面中以两层加密盒示意）。每个控制体是守恒方程离散的最小计算单元。','muted');
      kv([['网格单元数',cs.cells!=null?cs.cells.toLocaleString('en-US'):null],['离散方法','有限体积法 (FVM)'],['梯度格式',cs.schemes?.['grad(U)']],['动量对流格式',cs.schemes?.['div(phi,U)']],['湍流对流格式',cs.schemes?.['div(phi,k|omega)']],['拉普拉斯格式',cs.schemes?.laplacian]]);
      srcBtn('查看场创建源码 createFields.H →',{title:'网格与物理场创建',kind:'source',description:'createFields.H 在网格上构造 p、U、phi 等体/面场。',source_refs:['src-of-createfields'],evidence_ids:['ev-src-of-createfields']});
    }else if(k==='decomp'){
      append(panel,'h4','MPI 区域分解与 Halo 交换');
      append(panel,'p','网格被 scotch 切分为多个子区域，每个 MPI 进程只持有自己子区域的单元；相邻子区域通过处理器边界面交换 halo 数据，lduMatrix::Amul 中以非阻塞通信与本地计算重叠。','muted');
      kv([['MPI 进程数',cs.mpi_ranks],['分解方法',cs.decomposition_method],['平均单元 / 进程',cs.cells_per_rank_avg!=null?`≈ ${cs.cells_per_rank_avg.toLocaleString('en-US')}`:null],['通信模式','initMatrixInterfaces → 本地 SpMV → updateMatrixInterfaces']]);
      append(panel,'div',`画面以 ${seeds.length} 种颜色示意分区形态，实际为 ${cs.mpi_ranks||'N'} 个 scotch 子区域。`,'honest-note');
      srcBtn('查看 lduMatrix::Amul 源码 →',{title:'LDU SpMV 与非阻塞 Halo 通信',kind:'source',description:'Amul 先发起邻居非阻塞交换，再做本地 SpMV，最后完成边界累加。',source_refs:['src-of-ldu-amul'],evidence_ids:['ev-src-of-ldu-amul']});
    }else if(k==='solve'){
      append(panel,'h4','SIMPLEC 稳态迭代求解');
      append(panel,'p','每个外层步依次求解动量（Ux/Uy/Uz）、压力校正（GAMG）并修正通量与速度，再更新 SST 湍流量（ω、k），直到 200 步结束。流线的弯折、加速与尾部回流随迭代逐步形成。','muted');
      kv([['外层步数',cs.end_time],['求解序列',(cs.equation_sequence||[]).map(e=>e.field).join(' → ')],['压力-速度耦合',cs.simple?.consistent?'SIMPLEC (consistent yes)':'SIMPLE'],['松弛因子',cs.relaxation?`U ${cs.relaxation.U} · k ${cs.relaxation.k} · ω ${cs.relaxation.omega}`:null],['第 1 步 p 内迭代',cs.first_step_p_inner_iterations]]);
      const b=append(panel,'button','进入「物理迭代过程」逐步回放 →','btn-primary');b.style.marginTop='4px';b.onclick=()=>{activePhysView='iteration';renderPhysical();};
    }else{
      append(panel,'h4','后处理：压力系数与力系数');
      append(panel,'p','求解结束后由函数对象在壁面上积分压力与剪切得到力系数，并输出表面压力系数与探针数据。','muted');
      kv([['力系数','forceCoeffsAll（lRef / ARef 归一化）'],['表面压力','calc_cp → Cp 场'],['壁面剪切','wallShearStress'],['探针','13 组 probes_6xx（Cp）'],['整车 Cd','未探测（本仓库无结果数据）']]);
      append(panel,'div','车身着色仅按表面朝向做定性 Cp 估计，用于说明“车头高压、车顶低压、车尾基压”的分布规律，并非求解结果。','honest-note');
      srcBtn('查看主循环源码 simpleFoam.C →',{title:'求解主循环与输出',kind:'source',description:'runTime.write() 与函数对象在主循环中触发。',source_refs:['src-of-simplefoam-loop'],evidence_ids:['ev-src-of-simplefoam-loop']});
    }
    append(panel,'div','几何为按 DrivAer 主尺度近似的简化外形；网格、分区、流线与 Cp 着色均为定性示意，参数取自仓库内真实算例配置。','honest-note');
  }

  // interaction
  let drag=null;
  cv.addEventListener('pointerdown',e=>{drag={x:e.clientX,y:e.clientY};cv.setPointerCapture(e.pointerId);});
  cv.addEventListener('pointermove',e=>{if(!drag)return;cam.yaw+=(e.clientX-drag.x)*0.008;cam.pitch=Math.max(0.04,Math.min(1.35,cam.pitch+(e.clientY-drag.y)*0.006));drag={x:e.clientX,y:e.clientY};});
  cv.addEventListener('pointerup',()=>{drag=null;});
  cv.addEventListener('wheel',e=>{e.preventDefault();cam.zoom=Math.max(0.5,Math.min(2.6,cam.zoom*(e.deltaY>0?0.92:1.08)));},{passive:false});
  bAuto.onclick=()=>{phys3dAuto=!phys3dAuto;syncUI();};
  bTour.onclick=()=>{phys3dTour=!phys3dTour;tourT0=performance.now();syncUI();};
  bReset.onclick=()=>{cam.yaw=-0.72;cam.pitch=0.42;cam.zoom=1;};

  const ctx=cv.getContext('2d');
  let W=0,H=0,last=performance.now(),tourT0=performance.now();
  const TOUR_MS=6500;
  function frame(now){
    if(currentPage!=='physical'||activePhysView!=='3d'||!document.body.contains(cv)){ANIM.raf3d=0;return;}
    const dt=Math.min(0.05,(now-last)/1000);last=now;
    const dpr=window.devicePixelRatio||1;
    if(cv.clientWidth!==W||cv.clientHeight!==H){W=cv.clientWidth;H=cv.clientHeight;cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr);}
    ctx.setTransform(dpr,0,0,dpr,0,0);
    if(phys3dTour){const p=(now-tourT0)/TOUR_MS;chips[phys3dStep].bar.style.width=`${Math.min(100,p*100)}%`;if(p>=1){chips[phys3dStep].bar.style.width='0';phys3dStep=(phys3dStep+1)%5;tourT0=now;syncUI();}}
    if(phys3dAuto&&!drag)cam.yaw+=dt*0.16;
    cam.dist+=(cam.tdist/cam.zoom-cam.dist)*Math.min(1,dt*3.5);
    draw3D(ctx,W,H,dt,now);
    ANIM.raf3d=requestAnimationFrame(frame);
  }
  function draw3D(ctx,W,H,dt,now){
    ctx.clearRect(0,0,W,H);
    const cy=Math.cos(cam.yaw),sy=Math.sin(cam.yaw),cp=Math.cos(cam.pitch),sp=Math.sin(cam.pitch);
    const f=Math.min(W,H)*1.25, cx0=W/2, cy0=H*0.56, step=PHYS3D_STEPS[phys3dStep].k, tx=phys3dStep===0?4:0.4;
    const P=(x,y,z)=>{x-=tx;const xr=x*cy-y*sy,yd=x*sy+y*cy,zr=z*cp+yd*sp-0.6*cp,dep=yd*cp-z*sp+cam.dist;const k=f/Math.max(0.5,dep);return [cx0+xr*k,cy0-zr*k,dep];};
    const line=(a1,b1,col,w)=>{const A=P(...a1),B=P(...b1);ctx.strokeStyle=col;ctx.lineWidth=w||1;ctx.beginPath();ctx.moveTo(A[0],A[1]);ctx.lineTo(B[0],B[1]);ctx.stroke();};
    const poly=(pts,fill,stroke)=>{const Q=pts.map(p=>P(...p));ctx.beginPath();Q.forEach((q,i)=>i?ctx.lineTo(q[0],q[1]):ctx.moveTo(q[0],q[1]));ctx.closePath();if(fill){ctx.fillStyle=fill;ctx.fill();}if(stroke){ctx.strokeStyle=stroke;ctx.stroke();}};
    const label=(x,y,z,txt,col)=>{const q=P(x,y,z);ctx.font='600 12px system-ui,"Microsoft YaHei",sans-serif';const w=ctx.measureText(txt).width+14;ctx.fillStyle='rgba(8,26,37,0.78)';ctx.beginPath();ctx.roundRect?ctx.roundRect(q[0]-w/2,q[1]-11,w,22,11):ctx.rect(q[0]-w/2,q[1]-11,w,22);ctx.fill();ctx.strokeStyle=col||'rgba(255,255,255,0.35)';ctx.lineWidth=1;ctx.stroke();ctx.fillStyle='#eef6fa';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(txt,q[0],q[1]+0.5);};
    const box=(b,col,w)=>{const [x0,x1,y0,y1,z0,z1]=b;[[x0,y0,z0,x1,y0,z0],[x0,y1,z0,x1,y1,z0],[x0,y0,z1,x1,y0,z1],[x0,y1,z1,x1,y1,z1],[x0,y0,z0,x0,y1,z0],[x1,y0,z0,x1,y1,z0],[x0,y0,z1,x0,y1,z1],[x1,y0,z1,x1,y1,z1],[x0,y0,z0,x0,y0,z1],[x1,y0,z0,x1,y0,z1],[x0,y1,z0,x0,y1,z1],[x1,y1,z0,x1,y1,z1]].forEach(s=>line([s[0],s[1],s[2]],[s[3],s[4],s[5]],col,w));};
    const gx0=step==='domain'?DOM.x0:-6,gx1=step==='domain'?DOM.x1:9,gy=step==='domain'?DOM.y1:4;

    // Ground
    if(step==='decomp'){
      groundCells.forEach(([x,y,d])=>{if(x<gx0||x>=gx1||Math.abs(y+0.25)>gy)return;poly([[x,y,0],[x+0.5,y,0],[x+0.5,y+0.5,0],[x,y+0.5,0]],seedCol[d].replace('hsl','hsla').replace('%)','%,0.55)'));});
    }else{
      ctx.globalAlpha=1;poly([[gx0,-gy,0],[gx1,-gy,0],[gx1,gy,0],[gx0,gy,0]],'rgba(255,255,255,0.05)');
      for(let x=Math.ceil(gx0);x<=gx1;x+=1)line([x,-gy,0],[x,gy,0],'rgba(180,215,235,0.12)');
      for(let y=-Math.floor(gy);y<=gy;y+=1)line([gx0,y,0],[gx1,y,0],'rgba(180,215,235,0.12)');
    }
    if(step==='mesh'){
      const fine=(xa,xb,ya,yb,h,col)=>{for(let x=xa;x<=xb+1e-6;x+=h)line([x,ya,0],[x,yb,0],col);for(let y=ya;y<=yb+1e-6;y+=h)line([xa,y,0],[xb,y,0],col);};
      fine(-3.4,5.0,-1.75,1.75,0.25,'rgba(120,200,240,0.28)');fine(-2.7,3.4,-1.15,1.15,0.125,'rgba(150,220,250,0.30)');
      box([-3.4,5.0,-1.75,1.75,0,2.3],'rgba(255,200,120,0.55)',1.2);box([-2.7,3.4,-1.15,1.15,0,1.75],'rgba(255,160,90,0.75)',1.2);
      label(5.0,1.75,2.3,'加密区 L1','rgba(255,200,120,0.7)');label(3.4,-1.15,1.75,'加密区 L2','rgba(255,160,90,0.8)');
    }
    if(step==='domain'){
      box([DOM.x0,DOM.x1,DOM.y0,DOM.y1,DOM.z0,DOM.z1],'rgba(200,230,245,0.55)',1.2);
      poly([[DOM.x0,DOM.y0,0],[DOM.x0,DOM.y1,0],[DOM.x0,DOM.y1,DOM.z1],[DOM.x0,DOM.y0,DOM.z1]],'rgba(70,160,235,0.22)','rgba(110,190,245,0.9)');
      poly([[DOM.x1,DOM.y0,0],[DOM.x1,DOM.y1,0],[DOM.x1,DOM.y1,DOM.z1],[DOM.x1,DOM.y0,DOM.z1]],'rgba(240,150,60,0.18)','rgba(245,170,90,0.9)');
      for(let y=-3;y<=3;y+=1.5)for(let z=0.8;z<=4.2;z+=1.2){line([DOM.x0,y,z],[DOM.x0+1.4,y,z],'rgba(130,200,250,0.85)',1.6);const T=P(DOM.x0+1.4,y,z),Q=P(DOM.x0+1.05,y,z+0.12),R=P(DOM.x0+1.05,y,z-0.12);ctx.fillStyle='rgba(130,200,250,0.9)';ctx.beginPath();ctx.moveTo(T[0],T[1]);ctx.lineTo(Q[0],Q[1]);ctx.lineTo(R[0],R[1]);ctx.fill();}
    }

    // particles split by depth (behind car first)
    const carDepth=P(0,0,0.7)[2];
    const drawParticles=(behind)=>{
      if(step!=='solve')return;
      particles.forEach(pt=>{
        const head=flowPath(pt.y0,pt.z0,pt.x,1);const hq=P(head[0],head[1],head[2]);
        if((hq[2]>carDepth)!==behind)return;
        let prev=hq;
        for(let k=1;k<16;k++){
          const q=flowPath(pt.y0,pt.z0,pt.x-k*0.2,1);if(q[0]<DOM.x0+1)break;const qq=P(q[0],q[1],q[2]);
          const col=cmapSpeed((q[3]-0.35)/1.15);ctx.strokeStyle=rgb(col,(1-k/16)*0.9);ctx.lineWidth=1.8*(1-k/20);
          ctx.beginPath();ctx.moveTo(prev[0],prev[1]);ctx.lineTo(qq[0],qq[1]);ctx.stroke();prev=qq;
        }
      });
    };
    if(step==='solve'){particles.forEach(pt=>{const s=flowPath(pt.y0,pt.z0,pt.x,1)[3];pt.x+=dt*4.2*s;if(pt.x>11)pt.x=-5.5;});}
    drawParticles(true);

    // car faces (painter's algorithm)
    const L0=[-0.35,-0.55,0.76];
    const proj=V.map(v=>P(v[0],v[1],v[2]));
    const order=F.map((f,i)=>{let d=0;f.p.forEach(k=>{d+=proj[k][2];});return [d/f.p.length,i];}).sort((x,y)=>y[0]-x[0]);
    const camDir=[sy*cp*-1,cy*cp*-1,sp];
    order.forEach(([,i])=>{
      const fc=F[i];const n=fc.n;
      const lam=Math.max(0,n[0]*L0[0]+n[1]*L0[1]+n[2]*L0[2]), sh=0.42+0.58*lam;
      let col;
      if(fc.kind!=='body'){col=fc.kind==='wheelcap'?[52,58,64]:[34,38,44];}
      else if(step==='post')col=cmapCp(fc.cp);
      else if(step==='decomp'){const h=(fc.dom*137.508)%360;ctx.fillStyle=`hsl(${h},55%,${42+lam*26}%)`;}
      else col=[214,220,226];
      ctx.beginPath();fc.p.forEach((k,j)=>{const q=proj[k];j?ctx.lineTo(q[0],q[1]):ctx.moveTo(q[0],q[1]);});ctx.closePath();
      if(col){const c2=step==='post'&&fc.kind==='body'?col.map(v=>Math.round(v*(0.62+0.38*sh))):col.map(v=>Math.round(v*sh));ctx.fillStyle=rgb(c2);}
      ctx.fill();
      if(step==='mesh'&&fc.kind==='body'){ctx.strokeStyle='rgba(20,60,85,0.55)';ctx.lineWidth=0.6;ctx.stroke();}
      else{ctx.strokeStyle=ctx.fillStyle;ctx.lineWidth=0.6;ctx.stroke();}
    });
    drawParticles(false);

    if(step==='domain'){
      label(DOM.x0,0,DOM.z1+0.5,`inlet · U∞ = ${cs.u_inf_mps||'?'} m/s`,'rgba(110,190,245,0.9)');
      label(DOM.x1,0,DOM.z1+0.5,'outlet · p = 0','rgba(245,170,90,0.9)');
      label(9,DOM.y1,0.2,'ground · slip');label(4,0,DOM.z1+0.1,'freestream · symmetry');
      label(0,0,CAR_DIM.H+0.55,'车身 / 车轮 · noSlip 壁面','rgba(255,255,255,0.6)');
    }else if(step==='mesh'){label(0,0,CAR_DIM.H+0.5,`${(cs.cells||0).toLocaleString('en-US')} 个多面体控制体`);}
    else if(step==='decomp'){label(0,0,CAR_DIM.H+0.5,`${cs.mpi_ranks||'?'} 个 MPI 子区域（scotch）`);}
    else if(step==='solve'){label(-0.1,0,CAR_DIM.H+0.75,'车顶加速');label(CAR_DIM.L/2+1.6,0,0.25,'尾流回流区（低速）');label(-CAR_DIM.L/2-0.5,0,0.35,'车头滞止');}
    else if(step==='post'){
      label(-CAR_DIM.L/2-0.4,0,0.5,'滞止高压 Cp→+1');label(0.1,0,CAR_DIM.H+0.45,'车顶负压');label(CAR_DIM.L/2+0.3,0,0.05,'车尾基压');
      const A=P(CAR_DIM.L/2+0.4,0,0.75),B=P(CAR_DIM.L/2+2.2,0,0.75);ctx.strokeStyle='#ffb35c';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(A[0],A[1]);ctx.lineTo(B[0],B[1]);ctx.stroke();
      ctx.fillStyle='#ffb35c';ctx.beginPath();ctx.arc(B[0],B[1],5,0,Math.PI*2);ctx.fill();label(CAR_DIM.L/2+2.6,0,1.9,'阻力 F_D → Cd（未探测）','rgba(255,179,92,0.9)');
    }
  }
  syncUI();
  if(currentPage==='physical'){last=performance.now();ANIM.raf3d=requestAnimationFrame(frame);}
}

/* ===================== PHYSICAL ITERATION PROCESS (SIMPLEC replay) ===================== */
let iterStep=1, iterPhase=0, iterPlaying=false, iterSpeed=5;
function renderPhysIteration(host){
  if(!host)return;
  host.replaceChildren();
  const cs=(a.extensions||{}).case_setup||{};
  const seq=(cs.equation_sequence||[]);
  const END=cs.end_time||200;
  if(!seq.length){append(host,'div','尚未录入算例求解序列（extensions.case_setup.equation_sequence），无法回放物理迭代过程。','surface-card muted');return;}
  const phases=[...seq.map(e=>({...e,label:e.field})),{field:'连续性',label:'连续性检查',phase:'continuityErrs',solver:'sum(phi) 守恒误差',source_ref:'src-of-peqn',line:41},{field:'write',label:'输出',phase:'函数对象 / 写出',solver:'forceCoeffs · solverInfo · probes',source_ref:'src-of-simplefoam-loop',line:119}];

  const kp=append(host,'div',undefined,'iter-kpis');
  [['SIMPLEC 外层步',`${END}`],['每步方程',`${seq.length} 个`],['第 1 步 p 内迭代',cs.first_step_p_inner_iterations!=null?`${cs.first_step_p_inner_iterations} 次`:'未记录'],['松弛因子 U / k,ω',cs.relaxation?`${cs.relaxation.U} / ${cs.relaxation.k}`:'-'],['p 求解容差','1e-8 (GAMG)'],['雷诺数',cs.reynolds_number?`${(cs.reynolds_number/1e6).toFixed(2)}×10⁶`:'-']].forEach(([l,v])=>{const c=append(kp,'div',undefined,'kpi-card');append(c,'div',l,'kpi-lbl');append(c,'div',v,'kpi-val');});

  const pl=append(host,'div',undefined,'iter-player');
  const bPlay=append(pl,'button',iterPlaying?'❚❚ 暂停':'▶ 播放','btn-primary');
  const bStep=append(pl,'button','单步 ⏭','btn-ghost');
  const lbl=append(pl,'span','','iter-step-lbl');
  const rng=append(pl,'input');rng.type='range';rng.min='1';rng.max=String(END);rng.value=String(iterStep);
  const spd=append(pl,'select');[[1,'1× 速度'],[5,'5× 速度'],[25,'25× 速度']].forEach(([v,l])=>{const o=append(spd,'option',l);o.value=String(v);});spd.value=String(iterSpeed);

  append(host,'div','单个外层步内的求解序列（点击任一方程查看求解器设置与源码）','page-kicker');
  const pipe=append(host,'div',undefined,'pipe');
  const nodes=phases.map((ph,i)=>{
    if(i)append(pipe,'span','→','pipe-arrow');
    const n=append(pipe,'button',undefined,'pipe-node');
    append(n,'span',ph.phase,'pn-p');append(n,'span',ph.label,'pn-f');
    append(n,'span',`${ph.solver}${ph.tolerance?` · tol ${ph.tolerance}`:''}${ph.relax!=null&&ph.relax!==undefined?` · α ${ph.relax}`:''}`,'pn-s');
    n.onclick=()=>show({title:`${ph.label} · ${ph.phase}`,kind:'equation_solve',description:`求解器：${ph.solver}${ph.smoother?`（平滑器 ${ph.smoother}）`:''}${ph.tolerance?`，绝对容差 ${ph.tolerance}`:''}${ph.relax!=null?`，松弛因子 ${ph.relax}`:''}。源码位置：第 ${ph.line} 行附近。`,source_refs:ph.source_ref?[ph.source_ref]:[],evidence_ids:[]});
    return n;
  });

  const grid=append(host,'div',undefined,'iter-grid');
  const fc=append(grid,'div',undefined,'flow-card');
  append(fc,'div','物理场随迭代发展（侧视 · 定性示意）','page-kicker');
  const cv=append(fc,'canvas');
  const cap=append(fc,'div',undefined,'flow-cap');const capL=append(cap,'span','');append(cap,'span','流线颜色：相对速度（蓝慢 → 红快）');
  append(fc,'div','流场形态按“初场近似势流 → 车顶加速与后窗分离出现 → 尾流回流区稳定”的物理规律示意，不是本仓库的求解结果；归档中没有逐步流场或残差数据。','honest-note');

  const right=append(grid,'div');
  append(right,'div','嵌套迭代层次（点击查看源码）','page-kicker');
  const nest=append(right,'div',undefined,'nest');
  [
    ['l1','外层 SIMPLEC 稳态步',`while (simple.loop()) · ${END} 步`,'每步完成一次动量预测、压力校正与湍流更新；稳态问题以伪时间推进到收敛。',['src-of-simplefoam-loop']],
    ['l2','方程求解序列',seq.map(e=>e.field).join('→'),'动量方程分量分别求解，压力方程保证连续性并回写通量 phi 与速度 U。',['src-of-ueqn','src-of-peqn']],
    ['l3','线性求解器内迭代',`GAMG · 第1步 ${cs.first_step_p_inner_iterations??'?'} 次`,'压力用代数多重网格（GAMG + symGaussSeidel 2 次后光顺），其余场用 smoothSolver 单次扫描。',['src-of-peqn']],
    ['l4','稀疏矩阵内核 + Halo 通信',`lduMatrix::Amul · ${cs.mpi_ranks||'?'} 进程`,'每次内迭代的矩阵向量乘先发起非阻塞 halo 交换，再计算本地单元，最后累加处理器边界。',['src-of-ldu-amul']],
  ].forEach(([cls,t,badge,d,refs],i)=>{
    if(i)append(nest,'div',undefined,'nest-join');
    const n=append(nest,'button',undefined,`nest-lvl ${cls}`);n.style.textAlign='left';n.style.width=`calc(100% - ${i*16}px)`;
    const h=append(n,'div',undefined,'nl-h');append(h,'span',t);append(h,'span',badge);
    append(n,'div',d,'nl-d');
    n.onclick=()=>show({title:t,kind:'iteration_level',description:d,source_refs:refs,evidence_ids:[]});
  });
  const rc=append(right,'div',undefined,'surface-card resid-card');rc.style.marginTop='14px';
  append(rc,'div','逐步残差收敛曲线','page-kicker');
  const hist=cs.residual_history;
  if(Array.isArray(hist)&&hist.length){
    const rcv=append(rc,'canvas');drawResiduals(rcv,hist);
    append(rc,'div','数据来源：solverInfo 实测导入','muted');
  }else{
    append(rc,'span',`残差历史：${statusText(cs.residual_history_status||'not_probed')}`,'tag tag-neutral');
    append(rc,'p',cs.residual_history_note||'未导入逐步残差数据。','muted');
    append(rc,'pre','# 目标机运行后（controlDict 已启用 solverInfo）：\npostProcessing/solverInfo/0/solverInfo.dat\n→ 导入 extensions.case_setup.residual_history 后此处绘制真实曲线');
  }

  const ctx=cv.getContext('2d');let W=0,H=0,acc=0,last=performance.now();
  const sync=()=>{
    lbl.textContent=`Time = ${iterStep} / ${END}`;rng.value=String(iterStep);
    nodes.forEach((n,i)=>{n.className=`pipe-node${i<iterPhase?' done':i===iterPhase?' run':''}`;});
    const dev=1-Math.exp(-iterStep/38);
    capL.textContent=`外层步 ${iterStep} · 当前：${phases[iterPhase].label} · 流场发展度（示意）${Math.round(dev*100)}%`;
    bPlay.textContent=iterPlaying?'❚❚ 暂停':'▶ 播放';
  };
  bPlay.onclick=()=>{if(!iterPlaying&&iterStep>=END){iterStep=1;iterPhase=0;}iterPlaying=!iterPlaying;sync();};
  bStep.onclick=()=>{iterPlaying=false;iterPhase=0;iterStep=Math.min(END,iterStep+1);sync();};
  rng.oninput=()=>{iterStep=Number(rng.value);iterPhase=0;sync();};
  spd.onchange=()=>{iterSpeed=Number(spd.value);};
  function frame(now){
    if(currentPage!=='physical'||activePhysView!=='iteration'||!document.body.contains(cv)){ANIM.rafIter=0;return;}
    const dt=now-last;last=now;
    if(iterPlaying){acc+=dt*iterSpeed;const PH=260;while(acc>=PH){acc-=PH;iterPhase++;if(iterPhase>=phases.length){iterPhase=0;iterStep++;if(iterStep>END){iterStep=END;iterPhase=phases.length-1;iterPlaying=false;}}}sync();}
    const dpr=window.devicePixelRatio||1;
    if(cv.clientWidth!==W||cv.clientHeight!==H){W=cv.clientWidth;H=cv.clientHeight;cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr);}
    ctx.setTransform(dpr,0,0,dpr,0,0);
    drawSideFlow(ctx,W,H,1-Math.exp(-iterStep/38),now,phases[iterPhase].field);
    ANIM.rafIter=requestAnimationFrame(frame);
  }
  sync();
  if(currentPage==='physical'){ANIM.rafIter=requestAnimationFrame(frame);}
}

function drawSideFlow(ctx,W,H,dev,now,field){
  const g=ctx.createLinearGradient(0,0,0,H);g.addColorStop(0,'#123a50');g.addColorStop(1,'#0b2230');ctx.fillStyle=g;ctx.fillRect(0,0,W,H);
  const L=CAR_DIM.L,xmin=-L/2-2.2,xmax=L/2+5.2,zmax=3.0;
  const sx=x=>(x-xmin)/(xmax-xmin)*W, s=W/(xmax-xmin), sz=z=>H-18-z*s;
  ctx.strokeStyle='rgba(180,215,235,0.25)';ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(0,sz(0));ctx.lineTo(W,sz(0));ctx.stroke();
  const t=now/1000;
  for(let z0=0.1;z0<=zmax;z0+=0.17){
    const pts=[];for(let x=xmin;x<=xmax;x+=0.08){const p=flowPath(0.0001,z0,x,dev);const lift=(p[2]-z0)*(0.35+0.65*Math.min(1,dev*3));pts.push([x,z0+lift,1+(p[3]-1)*Math.min(1,0.4+dev)]);}
    for(let i=1;i<pts.length;i++){
      const A=pts[i-1],B=pts[i];const c=cmapSpeed((B[2]-0.35)/1.15);
      ctx.strokeStyle=rgb(c,0.85);ctx.lineWidth=1.6;ctx.setLineDash([9,7]);ctx.lineDashOffset=-t*40*B[2];
      ctx.beginPath();ctx.moveTo(sx(A[0]),sz(A[1]));ctx.lineTo(sx(B[0]),sz(B[1]));ctx.stroke();
    }
  }
  ctx.setLineDash([]);
  // recirculation bubbles grow with development (illustrative)
  const vort=(cx,cz,rx,rz,col)=>{if(rx<0.02)return;for(let k=0;k<3;k++){const f=1-k*0.28;ctx.strokeStyle=col;ctx.lineWidth=1.5;ctx.setLineDash([6,6]);ctx.lineDashOffset=t*30*(k%2?1:-1);ctx.beginPath();ctx.ellipse(sx(cx),sz(cz),rx*f*s,rz*f*s,0,0,Math.PI*2);ctx.stroke();}ctx.setLineDash([]);};
  const wd=Math.max(0,(dev-0.08)/0.92);
  vort(L/2+0.75,0.55,0.95*wd,0.42*wd,'rgba(110,160,240,0.85)');
  vort(L/2+0.55,1.0,0.5*wd,0.2*wd,'rgba(110,160,240,0.6)');
  const rw=Math.max(0,(dev-0.25)/0.75);vort(-L/2+0.79*L,1.13,0.2*rw,0.06*rw,'rgba(255,190,90,0.9)');
  // car silhouette
  ctx.beginPath();const N=80;for(let i=0;i<=N;i++){const tt=i/N,p=profAt(tt),x=tt*L-L/2;i?ctx.lineTo(sx(x),sz(p[1])):ctx.moveTo(sx(x),sz(p[1]));}
  for(let i=N;i>=0;i--){const tt=i/N,p=profAt(tt),x=tt*L-L/2;ctx.lineTo(sx(x),sz(p[0]));}
  ctx.closePath();const cg=ctx.createLinearGradient(0,sz(1.4),0,sz(0.2));cg.addColorStop(0,'#e9eef2');cg.addColorStop(1,'#9fb0bc');ctx.fillStyle=cg;ctx.fill();ctx.strokeStyle='#ffffff';ctx.lineWidth=1;ctx.stroke();
  const xf=-L/2+CAR_DIM.fo;[xf,xf+CAR_DIM.wb].forEach(x=>{ctx.fillStyle='#222a31';ctx.beginPath();ctx.arc(sx(x),sz(CAR_DIM.wr),CAR_DIM.wr*s,0,Math.PI*2);ctx.fill();ctx.fillStyle='#8a98a3';ctx.beginPath();ctx.arc(sx(x),sz(CAR_DIM.wr),CAR_DIM.wr*s*0.45,0,Math.PI*2);ctx.fill();});
  // overlay text
  ctx.font='600 12px system-ui,"Microsoft YaHei",sans-serif';ctx.textBaseline='top';ctx.textAlign='left';
  ctx.fillStyle='rgba(8,26,37,0.7)';ctx.fillRect(10,10,218,24);ctx.fillStyle='#e6f2f8';ctx.fillText(`当前求解：${field}  ·  发展度 ${Math.round(dev*100)}%`,18,15);
  if(rw>0.3){ctx.fillStyle='rgba(255,200,120,0.95)';ctx.fillText('后窗分离泡',sx(-L/2+0.79*L)-30,sz(1.45));}
  if(wd>0.3){ctx.fillStyle='rgba(160,195,250,0.95)';ctx.fillText('尾流回流区',sx(L/2+0.5),sz(1.3));}
}

function drawResiduals(cv,hist){
  const ctx=cv.getContext('2d');const dpr=window.devicePixelRatio||1;const W=cv.clientWidth||520,H=cv.clientHeight||200;cv.width=W*dpr;cv.height=H*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);
  const all=hist.flatMap(h=>(h.values||[]).filter(v=>v>0));if(!all.length)return;
  const lmin=Math.floor(Math.log10(Math.min(...all))),lmax=Math.ceil(Math.log10(Math.max(...all)));const n=Math.max(...hist.map(h=>(h.values||[]).length));
  ctx.fillStyle='#fbfaf6';ctx.fillRect(0,0,W,H);
  const X=i=>40+i/(Math.max(1,n-1))*(W-50),Y=v=>10+(lmax-Math.log10(v))/(lmax-lmin||1)*(H-30);
  const cols=['#1b5a7a','#2a8583','#6b5ca5','#d9822b','#9b262a','#1f6a3e'];
  hist.forEach((h,k)=>{ctx.strokeStyle=cols[k%cols.length];ctx.lineWidth=1.5;ctx.beginPath();(h.values||[]).forEach((v,i)=>{if(v>0){i?ctx.lineTo(X(i),Y(v)):ctx.moveTo(X(i),Y(v));}});ctx.stroke();ctx.fillStyle=cols[k%cols.length];ctx.font='11px system-ui';ctx.fillText(h.field||`#${k}`,W-60,14+k*13);});
}

function renderDualLine(){
  const headHost=$('dual-head');if(headHost){headHost.replaceChildren();addPageHeader(headHost,'Module 03 · Physics ↔ Code Mapping','物理与代码双线映射','点击上方热区或左侧物理/算法卡片筛选关联代码；点击任意卡片在右侧抽屉查看高亮源码。');}
  const host=$('dual-body');host.replaceChildren();

  const phys=(a.nodes||[]).filter(n=>n.kind==='physical'||n.kind==='algorithm');
  const codes=(a.nodes||[]).filter(n=>n.kind==='code'||n.kind==='stage');
  const edges=a.edges||[];

  // Filter pills
  const fbar=append(host,'div',undefined,'sub-tabs');
  [['all','全部双线映射'],['physical','仅看物理阶段'],['algorithm','仅看数值算法'],['code','仅看代码函数']].forEach(([v,l])=>{
    const b=append(fbar,'button',l,`tab-pill${activeDualFilter===v?' active':''}`);
    b.onclick=()=>{activeDualFilter=v;activeDualSelected=null;renderDualLine();};
  });
  if(activeDualSelected){
    const clr=append(fbar,'button','✕ 清除筛选联动','btn-ghost btn-sm');
    clr.onclick=()=>{activeDualSelected=null;renderDualLine();};
  }

  const linkedSet=new Set();
  if(activeDualSelected){
    linkedSet.add(activeDualSelected);
    edges.forEach(e=>{if(e.from===activeDualSelected)linkedSet.add(e.to);if(e.to===activeDualSelected)linkedSet.add(e.from);});
    // 2-hop through algorithm nodes
    [...linkedSet].forEach(id=>edges.forEach(e=>{if(e.from===id)linkedSet.add(e.to);if(e.to===id)linkedSet.add(e.from);}));
  }

  const grid=append(host,'div',undefined,'dual-grid');
  const left=append(grid,'div');
  const right=append(grid,'div');
  append(left,'h3',`物理与数值算法线路（${phys.length}）`);
  append(right,'h3',`程序代码结构线路（${codes.length}）`);

  const shownPhys=phys.filter(n=>activeDualFilter==='all'||activeDualFilter===n.kind);
  if(!shownPhys.length)append(left,'p','当前筛选无物理/算法节点。','muted');
  shownPhys.forEach(n=>{
    const cnt=edges.filter(e=>e.to===n.id||e.from===n.id).length;
    const isSel=activeDualSelected===n.id||(activeDualSelected&&linkedSet.has(n.id));
    const c=append(left,'button',undefined,`click-card${isSel?' active-card':''}`);
    c.style.marginBottom='10px';
    append(c,'div',n.label,'card-title');
    append(c,'div',n.description||'','card-desc');
    const ft=append(c,'div',undefined,'card-foot');
    append(ft,'span',`${n.kind==='physical'?'物理':'算法'} · ${cnt} 条关联`,'muted');
    append(ft,'span','查看详情 →');
    c.onclick=()=>{activeDualSelected=n.id;renderDualLine();show(n);};
  });

  const shownCodes=codes.filter(n=>activeDualFilter==='all'||activeDualFilter==='code'||(activeDualSelected&&linkedSet.has(n.id)));
  if(!shownCodes.length)append(right,'p','当前筛选无代码节点。','muted');
  shownCodes.forEach(n=>{
    const isHit=activeDualSelected&&linkedSet.has(n.id);
    if(activeDualSelected&&!isHit)return;
    const c=append(right,'button',undefined,`click-card${isHit?' active-card':''}`);
    c.style.marginBottom='10px';
    append(c,'div',n.label,'card-title');
    append(c,'div',n.description||'','card-desc');
    const ft=append(c,'div',undefined,'card-foot');
    append(ft,'span',statusText(n.probe_status||n.status),statusTagClass(n.probe_status||n.status));
    append(ft,'span','查看源码 →');
    c.onclick=()=>show(n);
  });

  if(edges.length){
    const det=append(host,'details',undefined,'collapsible');
    append(det,'summary',`展开全部静态/动态关系列表（${edges.length} 条边）`);
    const list=append(det,'div');list.style.marginTop='10px';
    edges.forEach(e=>{
      const b=append(list,'button',`${byId.get(e.from)?.label||e.from}  →  ${byId.get(e.to)?.label||e.to}  [${e.relation}]`,'btn-ghost');
      b.style.display='block';b.style.width='100%';b.style.textAlign='left';b.style.margin='5px 0';
      b.onclick=()=>show(e);
    });
  }
}

function renderExecution(){
  const host=$('execution-body');host.replaceChildren();
  addPageHeader(host,'Module 04 · Execution Flow','实际程序执行流程与并行时间线','先通过执行主路径图建立全局认知，再按需展开多 Rank 统计与调用明细。');
  const execImg=bg_assets?.['__mod_execution']||bg_assets?.['fig-drivaer-exec-flow'];
  if(execImg?.state==='embedded'){
    const fig=append(host,'figure',undefined,'hero-figure');
    const img=append(fig,'img');img.src=execImg.data_uri;img.alt='程序执行主路径图';
    append(fig,'figcaption','程序执行主路径示意图（基于源码入口与归档运行记录）。');
  }
  const tr=a.execution_trace;
  if(!tr){
    append(host,'div','尚未采集动态执行轨迹（状态：未探测）。可在目标机运行 analyze_code_and_dataflow.py trace-python 或 stage_instrument.py ingest 导入。','surface-card muted');
    return;
  }
  const card=append(host,'div',undefined,'surface-card');
  const rsum=tr.extensions?.rank_summary;
  const rankInfo=rsum?` · Ranks: ${rsum.total_ranks} · 最大不均衡度: ${rsum.max_imbalance_ratio}x`:'';
  append(card,'span',`状态: ${statusText(tr.probe_status)} · 运行 ID: ${tr.run_id||'-'}${rankInfo}`,statusTagClass(tr.probe_status));
  if(tr.entry_command)append(card,'p',`入口命令：${tr.entry_command}`,'muted');

  const mpiStats=tr.extensions?.mpi_rank_stats||[];
  if(mpiStats.length){
    append(card,'h3','MPI 多 Rank 阶段耗时与负载均衡统计');
    const tw=append(card,'div',undefined,'table-wrap');const tbl=append(tw,'table',undefined,'status-table');
    const hr=append(tbl,'tr');['阶段','Rank 数','Min / Avg / Max (ms)','不均衡度 (Max/Avg)','最慢 Rank'].forEach(h=>append(hr,'th',h,'nowrap'));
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
      append(card,'h3',`并行 Rank 时间线泳道（${ranks.length} 个 MPI Rank）`);
      const maxEnd=Math.max(...tr.parallel_events.map(e=>e.end_ms||e.duration_ms||0),0.001);
      ranks.forEach(rk=>{
        const rkEvs=tr.parallel_events.filter(e=>(e.rank??0)===rk);
        const totalDur=rkEvs.reduce((s,e)=>s+(e.duration_ms||0),0);
        const row=append(card,'div',undefined,'bar-row');
        const lbl=append(row,'div',undefined,'bar-label');
        append(lbl,'span',`Rank ${rk} (${rkEvs.length} 个事件)`);append(lbl,'span',`累计 ${totalDur.toFixed(2)} ms`);
        const track=append(row,'div',undefined,'bar-track');track.style.height='14px';
        rkEvs.forEach(e=>{
          const seg=append(track,'div',undefined,'bar-fill fill-compute');
          seg.style.position='absolute';seg.style.left=`${((e.start_ms||0)/maxEnd)*100}%`;seg.style.width=`${Math.max(2,((e.duration_ms||0)/maxEnd)*100)}%`;
          seg.title=`Rank ${rk} · ${e.stage_id}: ${e.duration_ms} ms`;
        });
      });
    }
  }
  if(tr.iteration_counts?.length||tr.timeline_events?.length){
    const det=append(host,'details',undefined,'collapsible');
    append(det,'summary',`展开函数调用次数（${(tr.iteration_counts||[]).length}）与时间线事件（${(tr.timeline_events||[]).length}）`);
    if(tr.iteration_counts?.length){
      const tbl=append(det,'table',undefined,'status-table');
      const hr=append(tbl,'tr');['符号','实际调用次数'].forEach(h=>append(hr,'th',h));
      tr.iteration_counts.forEach(c=>{const r=append(tbl,'tr');append(r,'td',c.symbol);append(r,'td',String(c.count));});
    }
    (tr.timeline_events||[]).slice(0,25).forEach(e=>{
      const row=append(det,'div',undefined,'bar-row');
      const lbl=append(row,'div',undefined,'bar-label');
      append(lbl,'span',`${e.symbol} (${e.file||''})`);append(lbl,'span',`${e.start_ms}–${e.end_ms} ms (${e.duration_ms} ms)`);
    });
  }
}

function renderDataflow(){
  const host=$('dataflow-body');host.replaceChildren();
  addPageHeader(host,'Module 05 · Dataflow & Parallelism','完整数据流向与三口径流量','严格区分理论字节量、插桩访问量与硬件实测流量；点击任意数据对象卡片查看读写依赖与源码。');
  const dfImg=bg_assets?.['__mod_dataflow'];
  if(dfImg?.state==='embedded'){
    const fig=append(host,'figure',undefined,'hero-figure');
    const img=append(fig,'img');img.src=dfImg.data_uri;img.alt='并行区域分解与数据流向示意图';
    append(fig,'figcaption','MPI 区域分解与非阻塞 Halo 通信重叠示意图（基于 OpenFOAM 576 Rank 与 LDU 矩阵内核）。');
  }
  const objs=a.data_objects||[];
  if(!objs.length){append(host,'div','尚无数据对象与数据流记录（状态：未探测）。','surface-card muted');return;}

  const tabs=append(host,'div',undefined,'sub-tabs');
  [['cards','卡片视图（点击展开详情）'],['table','三口径流量对照表']].forEach(([v,l])=>{
    const b=append(tabs,'button',l,`tab-pill${activeDataflowView===v?' active':''}`);
    b.onclick=()=>{activeDataflowView=v;renderDataflow();};
  });

  const rel=stageRelatedIds();
  if(activeDataflowView==='cards'){
    const grid=append(host,'div',undefined,'card-grid');
    objs.forEach(o=>{
      const c=append(grid,'button',undefined,`click-card${rel&&rel.has(o.id)?' stage-hi':''}`);
      append(c,'div',o.label,'card-title');
      append(c,'div',o.meaning||'','card-desc');
      const tags=append(c,'div');
      append(tags,'span',`${o.memory_layout||'unknown'}`,'tag');
      append(tags,'span',`理论: ${o.theoretical_bytes!=null?fmtBytes(o.theoretical_bytes):'未计算'}`,'tag tag-neutral');
      append(tags,'span',`插桩: ${o.instrumented_bytes!=null?fmtBytes(o.instrumented_bytes):statusText(o.instrumented_bytes_status||'not_probed')}`,o.instrumented_bytes!=null?'tag tag-ok':'tag tag-neutral');
      append(tags,'span',`硬件: ${o.measured_traffic_bytes!=null?fmtBytes(o.measured_traffic_bytes):statusText(o.measured_traffic_status||'not_probed')}`,o.measured_traffic_bytes!=null?'tag tag-ok':'tag tag-neutral');
      const ft=append(c,'div',undefined,'card-foot');
      append(ft,'span',(o.shape||[]).join(' × '),'muted');append(ft,'span','查看详情 →');
      c.onclick=()=>show(o);
    });
  }else{
    const box=append(host,'div',undefined,'surface-card');
    const tw=append(box,'div',undefined,'table-wrap');const tbl=append(tw,'table',undefined,'status-table');
    const hr=append(tbl,'tr');['数据对象','类型 / 布局','形状','理论字节量','插桩访问量','硬件实测流量'].forEach(h=>append(hr,'th',h,'nowrap'));
    objs.forEach(o=>{
      const tr=append(tbl,'tr');tr.style.cursor='pointer';tr.onclick=()=>show(o);
      append(tr,'td',o.label);append(tr,'td',`${o.dtype} / ${o.memory_layout||'unknown'}`);append(tr,'td',(o.shape||[]).join(' × '));
      append(tr,'td',o.theoretical_bytes==null?'null (未计算)':`${o.theoretical_bytes} B`,'muted');
      append(tr,'td',o.instrumented_bytes==null?`null (${statusText(o.instrumented_bytes_status||'not_probed')})`:`${o.instrumented_bytes} B`,o.instrumented_bytes==null?'muted':'');
      append(tr,'td',o.measured_traffic_bytes==null?`null (${statusText(o.measured_traffic_status||'not_probed')})`:`${o.measured_traffic_bytes} B`,o.measured_traffic_bytes==null?'muted':'');
    });
  }
}

function renderHardwareResearch(){
  const host=$('hw-research-body');host.replaceChildren();
  const hw=a.hardware||{}, tp=hw.target_platform;
  addPageHeader(host,'Module 06 · Hardware Specs','硬件平台资料研究（官方规格）',tp?.name?`目标平台：${tp.name}（${tp.vendor||'-'} / ${tp.architecture||'-'}）`:'官方硬件架构规格与加速特性调研。');
  if(hw_diag_asset?.state==='embedded'){
    const fig=append(host,'figure',undefined,'hero-figure');
    const img=append(fig,'img');img.src=hw_diag_asset.data_uri;img.alt='目标硬件架构示意图';
    append(fig,'figcaption','目标硬件架构与内存层次示意图。');
  }
  const list=hw.research||[];
  if(!list.length){append(host,'div','尚未查证官方硬件架构与规格资料（状态：未查证）。','surface-card muted');return;}
  const grid=append(host,'div',undefined,'card-grid');
  list.forEach(it=>{
    const c=append(grid,'button',undefined,'click-card');c.onclick=()=>show(it);
    append(c,'div',it.name,'card-title');
    const val=it.value===null?`null（${statusText(it.probe_status)}）`:`${it.value} ${it.unit||''}`;
    append(c,'div',val,'card-desc');
    const ft=append(c,'div',undefined,'card-foot');
    append(ft,'span',statusText(it.probe_status),statusTagClass(it.probe_status));append(ft,'span','查看详情 →');
  });
}

function renderHardwareStatusSection(){
  const host=$('hardware-status-section');host.replaceChildren();
  addPageHeader(host,'Module 07 · Hardware Probing','硬件平台实际探测与对照','严格区分开发机探测与目标计算节点实测，未探测项固定显示 null。');
  const hw=a.hardware||{}, research=hw.research||[], probing=hw.probing||[];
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
  const card=append(host,'div',undefined,'surface-card');
  const tw=append(card,'div',undefined,'table-wrap');const tbl=append(tw,'table',undefined,'status-table');
  const hdr=append(tbl,'tr');['关键指标','数值 / 状态','状态标注','信息来源'].forEach(h=>append(hdr,'th',h));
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
  if(!probing.length){append(pBody,'div','尚无实际硬件探测记录（状态：未探测）。','surface-card muted');return;}
  const grid=append(pBody,'div',undefined,'card-grid');
  probing.forEach(item=>{
    const c=append(grid,'button',undefined,'click-card');c.onclick=()=>show(item);
    append(c,'div',`[${item.component}] ${item.name}`,'card-title');
    append(c,'div',item.value===null?`null（${statusText(item.probe_status)}）`:`${item.value} ${item.unit||''}`,'card-desc');
    const ft=append(c,'div',undefined,'card-foot');
    append(ft,'span',statusText(item.probe_status),statusTagClass(item.probe_status));append(ft,'span','查看详情 →');
  });
}

function inferTier(m){
  const ext=m.extensions||{};if(ext.perf_tier)return ext.perf_tier;
  const n=(m.name||'').toLowerCase();
  if(['compute','data_transfer','communication','io','wall_time'].includes(ext.perf_category)||/(wall_time|compute|transfer|memcpy|comm|io_time)/.test(n))return 'tier1';
  if(['cache','hw_event','sw_event','bandwidth'].includes(ext.perf_category)||/(cache|l1|llc|tlb|ipc|cycle|instr|branch|fault|switch|migrat|bandwidth)/.test(n))return 'tier2';
  return 'tier3';
}

function drawRooflineCanvas(canvas,rf){
  const ctx=canvas.getContext('2d');if(!ctx)return;
  const W=canvas.width=660, H=canvas.height=250;
  ctx.fillStyle='#fbfaf6';ctx.fillRect(0,0,W,H);
  const peak=rf.measured_peak_gflops, bw=rf.measured_bandwidth_gbs, ridge=peak/bw;
  const maxI=Math.max(ridge*4,rf.app_arithmetic_intensity*2,1), maxP=peak*1.2;
  const xOf=i=>62+Math.min(1,Math.max(0,Math.log10(Math.max(i,0.01)/0.01)/Math.log10(maxI/0.01)))*560;
  const yOf=p=>212-Math.min(1,Math.max(0,p/maxP))*175;
  ctx.strokeStyle='#7a8d99';ctx.lineWidth=1.5;
  ctx.beginPath();ctx.moveTo(62,212);ctx.lineTo(632,212);ctx.moveTo(62,24);ctx.lineTo(62,212);ctx.stroke();
  ctx.strokeStyle='#1c4e6b';ctx.lineWidth=2.8;
  ctx.beginPath();ctx.moveTo(62,yOf(bw*0.01));ctx.lineTo(xOf(ridge),yOf(peak));ctx.lineTo(632,yOf(peak));ctx.stroke();
  const ax=xOf(rf.app_arithmetic_intensity), ay=yOf(rf.app_gflops);
  ctx.fillStyle='#c94a38';ctx.beginPath();ctx.arc(ax,ay,6,0,Math.PI*2);ctx.fill();
  ctx.fillStyle='#1a2830';ctx.font='600 12.5px system-ui,sans-serif';
  const lbl=`实测点 (I=${rf.app_arithmetic_intensity}, P=${rf.app_gflops} GF/s)`;
  ctx.textAlign=ax>380?'right':'left';
  ctx.fillText(lbl,ax>380?ax-12:ax+12,Math.max(ay-10,36));
}

function renderPerfDashboard(){
  const host=$('perf-dashboard');host.replaceChildren();
  addPageHeader(host,'Module 08 · Performance & Roofline','性能剖析、热点与 Roofline 建模','点击三档指标卡片切换对应层级指标，绝不生成缺少实测依据的 Roofline 性能点。');
  const byTier={tier1:[],tier2:[],tier3:[]};
  (a.metrics||[]).forEach(m=>{const t=inferTier(m);(byTier[t]||byTier.tier3).push(m);});

  const grid=append(host,'div',undefined,'card-grid');
  [['tier1','一档：计算与搬运'],['tier2','二档：软硬件与缓存'],['tier3','三档：全量探测']].forEach(([k,t])=>{
    const cnt=byTier[k].filter(m=>m.value!==null).length;
    const c=append(grid,'button',undefined,`click-card${activePerfTier===k?' active-card':''}`);
    append(c,'div',t,'card-title');
    append(c,'div',cnt?`${cnt} 项有效实测指标`:'未探测','card-desc');
    const ft=append(c,'div',undefined,'card-foot');
    append(ft,'span',cnt?'点击查看':'未探测',cnt?'tag tag-ok':'tag tag-neutral');append(ft,'span','切换层级 →');
    c.onclick=()=>{activePerfTier=k;renderPerfDashboard();};
  });

  const list=byTier[activePerfTier]||[];
  if(list.length){
    const box=append(host,'div',undefined,'surface-card');
    const maxV=Math.max(...list.filter(m=>m.value!==null).map(m=>Math.abs(m.value)),1e-9);
    list.forEach(m=>{
      const row=append(box,'div',undefined,'bar-row');row.style.cursor='pointer';row.onclick=()=>show(m);
      const lbl=append(row,'div',undefined,'bar-label');
      append(lbl,'span',`${m.run_id||'static'} · ${m.name}`);
      append(lbl,'span',m.value===null?`null [${statusText(m.probe_status||m.quality)}]`:`${m.value} ${m.unit} [${statusText(m.quality)}]`);
      if(m.value!==null){
        const fill=append(append(row,'div',undefined,'bar-track'),'div',undefined,'bar-fill fill-compute');
        fill.style.width=`${Math.max(4,Math.min(100,(Math.abs(m.value)/maxV)*100))}%`;
      }
    });
  }

  const rHost=$('roofline-section');rHost.replaceChildren();
  const rCard=append(rHost,'div',undefined,'surface-card');
  append(rCard,'h3','Roofline 性能模型');
  const rf=(a.hardware||{}).roofline;
  if(!rf||rf.status!=='measured'||rf.app_gflops==null||rf.app_arithmetic_intensity==null||rf.measured_peak_gflops==null||rf.measured_bandwidth_gbs==null){
    append(rCard,'span','Roofline 实测性能点：数据不足，不生成','tag tag-neutral');
    if(rf?.notes)append(rCard,'p',rf.notes,'muted');
  }else{
    append(rCard,'p',rf.notes,'muted');
    const cv=append(rCard,'canvas',undefined,'roofline-canvas');
    drawRooflineCanvas(cv,rf);
  }

  const bHost=$('bottleneck-section');bHost.replaceChildren();
  if((a.bottlenecks||[]).length){
    append(bHost,'h3','证据化性能瓶颈诊断');
    const bg=append(bHost,'div',undefined,'card-grid');
    a.bottlenecks.forEach(bn=>{
      const c=append(bg,'button',undefined,'click-card');c.onclick=()=>show(bn);
      append(c,'div',`[${bn.category} / ${bn.severity||'-'}]`,'card-title');
      append(c,'div',bn.summary,'card-desc');
    });
  }

  const rList=$('runs');rList.replaceChildren();
  if((a.runs||[]).length){
    const det=append(rList,'details',undefined,'collapsible');
    append(det,'summary',`展开运行记录清单（${a.runs.length} 次运行）`);
    a.runs.forEach(run=>{
      const pc=run.parallel_config, pTxt=pc?` · ${pc.nodes||1}N/${pc.mpi_ranks||1}R/${pc.omp_threads||1}T`:'';
      const b=append(det,'button',`${run.id} [${run.version_role||'-'}] · ${run.status} · correctness=${run.correctness}${pTxt}`,'btn-ghost');
      b.style.display='block';b.style.width='100%';b.style.textAlign='left';b.style.margin='6px 0';
      b.onclick=()=>show(run);
    });
  }
}

function renderIdeas(){
  const host=$('ideas-body');host.replaceChildren();
  addPageHeader(host,'Module 09 · Optimization Idea Pool','优化思路池（Optimization Idea Pool）','点击任意优化思路卡片在右侧抽屉查看详细假设、目标源码与实验回流结果。');
  const bar=append(host,'div',undefined,'form-row');
  const kwIn=append(bar,'input');kwIn.placeholder='搜索思路标题或假设...';
  const srcSel=append(bar,'select');
  [['','全部来源'],['user','用户添加'],['ai','AI 分析'],['local_doc','本地文档'],['literature','文献'],['hardware','硬件特性'],['perf_bottleneck','性能瓶颈']].forEach(([v,l])=>{append(srcSel,'option',l).value=v;});

  const formBox=append(host,'details',undefined,'collapsible');
  append(formBox,'summary','+ 手动添加优化思路');
  const fTitle=append(formBox,'input');fTitle.placeholder='思路标题（如 SIMD 向量化 / AoS→SoA）';fTitle.style.width='100%';fTitle.style.margin='10px 0 6px';
  const fHyp=append(formBox,'textarea');fHyp.placeholder='优化假设与预期改善机制（系统自动标注为待验证假设）';fHyp.style.width='100%';fHyp.rows=2;
  const fRow=append(formBox,'div');fRow.style.marginTop='8px';
  const fCat=append(fRow,'select');['compute','memory','communication','parallel','algorithm','compiler','hardware_feature','other'].forEach(c=>append(fCat,'option',c).value=c);
  const fBtn=append(fRow,'button','保存思路','btn-primary');fBtn.style.marginLeft='8px';
  const fMsg=append(formBox,'div','','muted');fMsg.style.marginTop='6px';
  fBtn.onclick=async()=>{
    if(!fTitle.value.trim()||!fHyp.value.trim()){fMsg.textContent='请填写标题与假设。';return;}
    if(api_base){
      const resp=await fetch(`${api_base}/api/ideas/add`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:fTitle.value.trim(),hypothesis:fHyp.value.trim(),category:fCat.value,source_type:'user'})});
      const res=await resp.json();if(resp.ok)location.reload();else fMsg.textContent=res.error||'写入失败';
    }else{
      fMsg.textContent=`离线命令：python scripts/idea_pool.py add --workspace analysis --title "${fTitle.value.trim()}" --hypothesis "${fHyp.value.trim()}" --category ${fCat.value}`;
    }
  };

  const grid=append(host,'div',undefined,'card-grid');
  function drawIdeas(){
    grid.replaceChildren();
    const kw=kwIn.value.trim().toLowerCase(), st=srcSel.value;
    const items=(a.optimization_ideas||[]).filter(i=>(!st||i.source_type===st)&&(!kw||`${i.title} ${i.hypothesis}`.toLowerCase().includes(kw)));
    if(!items.length){append(grid,'p','当前没有匹配的优化思路。','muted');return;}
    items.forEach(idea=>{
      const c=append(grid,'button',undefined,'click-card');c.onclick=()=>show(idea);
      append(c,'div',`${idea.id} · ${idea.title}`,'card-title');
      append(c,'div',idea.hypothesis,'card-desc');
      const tags=append(c,'div');
      append(tags,'span',statusText(idea.status),statusTagClass(idea.status));
      append(tags,'span',idea.category||'other','tag');
      if(idea.priority)append(tags,'span',`优先级:${idea.priority}`,'tag tag-neutral');
      const ft=append(c,'div',undefined,'card-foot');
      append(ft,'span',idea.measured_results?.length?`实测 ${idea.measured_results.length} 次`:'收益: 未探测','muted');
      append(ft,'span','查看详情 →');
    });
  }
  kwIn.oninput=drawIdeas;srcSel.onchange=drawIdeas;drawIdeas();
}

function renderExperiments(){
  const host=$('claims');host.replaceChildren();
  addPageHeader(host,'Module 10 · Controlled Experiments','程序优化实验与正确性验证','点击实验卡片查看构建、正确性核验、加速比与复现命令。');
  function wallTimeOf(runIds){
    const vals=(a.metrics||[]).filter(m=>m.name==='wall_time'&&m.quality==='measured'&&m.value!==null&&runIds.includes(m.run_id)).map(m=>m.value).filter(v=>v>0);
    return vals.length?vals.reduce((s,v)=>s+v,0)/vals.length:null;
  }
  const exps=a.experiments||[], claims=a.claims||[];
  if(!exps.length&&!claims.length){append(host,'div','尚无优化实验与结论记录（未探测）。','surface-card muted');return;}
  if(exps.length){
    const grid=append(host,'div',undefined,'card-grid');
    exps.forEach(exp=>{
      const bt=wallTimeOf(exp.baseline_run_ids||[]), ct=wallTimeOf(exp.candidate_run_ids||[]);
      const sp=exp.speedup||((bt&&ct)?Number((bt/ct).toFixed(2)):null);
      const c=append(grid,'button',undefined,'click-card');c.onclick=()=>show(exp);
      append(c,'div',`${exp.id} · ${exp.change}`,'card-title');
      const tags=append(c,'div');
      append(tags,'span',exp.outcome,'tag');
      append(tags,'span',`正确性:${exp.correctness}`,statusTagClass(exp.correctness));
      if(sp)append(tags,'span',`加速比 ${sp}x`,'tag tag-ok');
      if(exp.user_decision)append(tags,'span',`决策:${exp.user_decision}`,statusTagClass(exp.user_decision));
      const ft=append(c,'div',undefined,'card-foot');
      append(ft,'span',`${exp.parent_version_id||'-'} → ${exp.candidate_version_id||'-'}`,'muted');append(ft,'span','详情 →');
    });
  }
  if(claims.length){
    const det=append(host,'details',undefined,'collapsible');append(det,'summary',`展开分析结论列表（${claims.length}）`);
    claims.forEach(cl=>{const b=append(det,'button',`${cl.text} [${cl.status}]`,'btn-ghost');b.style.display='block';b.style.margin='6px 0';b.onclick=()=>show(cl);});
  }
}

function renderVersions(){
  const host=$('versions-body');host.replaceChildren();
  const gHost=$('gaps');gHost.replaceChildren();
  addPageHeader(host,'Module 11 · Versions & Gaps','版本演化树、五维对比与缺失项清单','点击子标签切换视图；点击任意版本或缺失项在右侧抽屉查看不可变快照详情。');

  const vers=BOOT.analysis.versions||[], gaps=a.gaps||[];
  const tabs=append(host,'div',undefined,'sub-tabs');
  [['tree',`版本演化树 (${vers.length})`],['compare','任意两版本五维对比'],['gaps',`缺失与待探测清单 (${gaps.length})`]].forEach(([k,l])=>{
    const b=append(tabs,'button',l,`tab-pill${activeVerTab===k?' active':''}`);
    b.onclick=()=>{activeVerTab=k;renderVersions();};
  });

  if(activeVerTab==='tree'){
    if(!vers.length){append(host,'div','尚无版本快照记录。','surface-card muted');return;}
    const depthOf=(v,seen=new Set())=>!v.parent_version_id||seen.has(v.id)?0:1+depthOf(vers.find(x=>x.id===v.parent_version_id)||{id:''},new Set([...seen,v.id]));
    const list=append(host,'div',undefined,'tree-list');
    vers.forEach(v=>{
      const d=Math.min(depthOf(v),4);
      const roleCls=v.user_decision==='rejected'?'role-rejected':`role-${v.role}`;
      const node=append(list,'button',undefined,`tree-node ${roleCls}`);
      node.style.marginLeft=`${d*26}px`;
      const left=append(node,'div');left.style.textAlign='left';
      append(left,'div',`${v.id} [${v.role}]`,'card-title');
      append(left,'div',v.description||'无附加说明','muted');
      const right=append(node,'div');right.style.whiteSpace='nowrap';
      append(right,'span',v.user_decision||'pending',statusTagClass(v.user_decision||'pending'));
      node.onclick=()=>show(v);
    });
  }else if(activeVerTab==='compare'){
    const card=append(host,'div',undefined,'surface-card');
    if(vers.length<2){append(card,'p','至少需要两个版本快照才能执行五维对比。','muted');return;}
    const row=append(card,'div',undefined,'form-row');
    const sA=append(row,'select'), sB=append(row,'select');
    vers.forEach(v=>{append(sA,'option',v.id).value=v.id;append(sB,'option',v.id).value=v.id;});
    sB.selectedIndex=Math.min(1,vers.length-1);
    const cmpOut=append(card,'div');cmpOut.style.marginTop='12px';
    const cmpBtn=append(card,'button','执行五维对比','btn-primary');
    cmpBtn.onclick=()=>{
      cmpOut.replaceChildren();
      const va=sA.value, vb=sB.value, sa=version_snapshots[va], sb=version_snapshots[vb];
      if(!sa||!sb){append(cmpOut,'p',`请使用 CLI：python scripts/version_manager.py compare --workspace analysis --ver-a ${va} --ver-b ${vb}`,'muted');return;}
      append(cmpOut,'p',`节点数：${va} (${sa.analysis.nodes.length}) vs ${vb} (${sb.analysis.nodes.length}) · 数据对象：${sa.analysis.data_objects.length} vs ${sb.analysis.data_objects.length}`);
      append(cmpOut,'pre',sb.patch||'（目标版本无相对父版本补丁差异）');
    };
  }else if(activeVerTab==='gaps'){
    if(!gaps.length){append(gHost,'div','当前无待补采缺失项。','surface-card muted');return;}
    const grid=append(gHost,'div',undefined,'card-grid');
    gaps.forEach(gap=>{
      const c=append(grid,'button',undefined,'click-card');c.onclick=()=>show(gap);
      append(c,'div',`阶段：${gap.stage}`,'card-title');
      append(c,'div',gap.description,'card-desc');
      const ft=append(c,'div',undefined,'card-foot');
      append(ft,'span',statusText(gap.probe_status||'unverified'),statusTagClass(gap.probe_status||'unverified'));append(ft,'span','查看建议 →');
    });
  }
}

function renderAll(){
  rebuildIndexes();
  $('title').textContent=`SciSim-Opt · ${a.project.name}${currentVersionKey!=='__current__'?` [${currentVersionKey}]`:''}`;
  $('summary').textContent=`Schema v${a.schema_version} · 源码版本：${(a.project.source_revision||'未确认').slice(0,12)} · ${a.nodes.length} 节点 · ${a.data_objects.length} 数据对象 · ${(a.optimization_ideas||[]).length} 思路 · ${a.gaps.length} 缺失`;
  renderOverview();renderBackgroundSection();renderHardwareResearch();renderHardwareStatusSection();
  renderPhysical();renderVisualCanvas();renderDualLine();renderExecution();renderDataflow();
  renderPerfDashboard();renderIdeas();renderExperiments();renderVersions();
}
buildSidebar();populateGlobalSelectors();renderAll();
</script>
</body>
</html>'''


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
