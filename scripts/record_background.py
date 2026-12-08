"""Record multi-layered scientific background research, schematic diagrams, and references into analysis.json."""
import argparse
from datetime import datetime, timezone
from html import escape
import os
from pathlib import Path
import tempfile

from analysis_io import atomic_write_json, load_analysis, validate_relative_source_path
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate


def _atomic_write_text(path, content):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".bg-", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def _wrap_svg_lines(text, max_units):
    lines = []
    cur = []
    units = 0.0
    for ch in str(text or ""):
        u = 2.0 if ord(ch) > 255 else 1.0
        if cur and units + u > max_units:
            lines.append("".join(cur))
            cur = [ch]
            units = u
        else:
            cur.append(ch)
            units += u
    if cur:
        lines.append("".join(cur))
    return lines or [""]


def generate_schematic_svg(output_path, title, layers, attribution="原理示意图（基于模型结构自动生成，非实验实拍图）"):
    """Generate a clean, adaptive-height SVG schematic diagram illustrating multi-layer scientific concepts."""
    boxes = layers or [
        ("现实问题", "程序模拟的现实场景与目标"),
        ("物理模型", "核心物理现象、物理量与相互作用"),
        ("数学模型", "控制方程、边界/初始条件与假设"),
        ("数值计算", "离散求解与性能优化目标"),
    ]
    width = 760
    box_w = width - 120
    gap = 24
    title_lines = _wrap_svg_lines(title, 62)
    top = 34 + len(title_lines) * 24 + 8
    colors = [("#e8f4fd", "#2d6ca2"), ("#eef6ec", "#4f8a5b"), ("#f3effa", "#7859a8"), ("#fff4e5", "#c47a27")]

    laid_out = []
    cur_y = top
    for idx, (heading, detail) in enumerate(boxes):
        d_lines = _wrap_svg_lines(detail, 76)
        box_h = max(68, 42 + len(d_lines) * 20)
        laid_out.append((idx, cur_y, box_h, heading, d_lines))
        cur_y += box_h + gap
    height = cur_y + 24

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">',
        '<rect width="100%" height="100%" fill="#fafcfe" rx="10"/>',
    ]
    for ti, tline in enumerate(title_lines):
        parts.append(
            f'<text x="{width // 2}" y="{30 + ti * 24}" text-anchor="middle" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="17" font-weight="700" fill="#132d46">{escape(tline)}</text>'
        )
    parts.extend([
        '<defs><marker id="bg-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">',
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#4b6584"/></marker></defs>',
    ])
    for idx, y, box_h, heading, d_lines in laid_out:
        fill, stroke = colors[idx % len(colors)]
        parts.append(f'<rect x="60" y="{y}" width="{box_w}" height="{box_h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')
        parts.append(f'<text x="82" y="{y + 26}" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="15" font-weight="700" fill="#132d46">{escape(heading)}</text>')
        for li, ln in enumerate(d_lines):
            parts.append(f'<text x="82" y="{y + 48 + li * 20}" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="13" fill="#334e68">{escape(ln)}</text>')
        if idx < len(laid_out) - 1:
            ay1 = y + box_h
            ay2 = y + box_h + gap - 4
            parts.append(f'<line x1="{width // 2}" y1="{ay1}" x2="{width // 2}" y2="{ay2}" stroke="#4b6584" stroke-width="2" marker-end="url(#bg-arrow)"/>')

    parts.append(
        f'<text x="{width // 2}" y="{height - 14}" text-anchor="middle" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="11" fill="#627d98">{escape(attribution)}</text>'
    )
    parts.append("</svg>\n")
    return _atomic_write_text(output_path, "\n".join(parts))


def _render_background_markdown(project_name, bg):
    lines = [f"# 科学背景研究报告：{project_name}", ""]
    online = bg.get("online_research_status", "not_probed")
    lines.append(f"> 联网资料调研状态：`{online}`")
    lines.append("")

    subj = bg.get("subject") or {}
    if subj:
        lines.extend([
            "## 1. 研究对象识别",
            f"- **研究主题**：{subj.get('title', '待补充')}",
            f"- **所属领域**：{subj.get('domain', '待补充')}",
            f"- **概述**：{subj.get('summary', '待补充')}",
            "",
        ])

    rw = bg.get("real_world_context") or {}
    if rw:
        lines.append("## 2. 现实背景与应用场景")
        if rw.get("summary"):
            lines.append(rw["summary"])
            lines.append("")
        if rw.get("why_compute"):
            lines.append(f"**为什么需要这些计算**：{rw['why_compute']}")
            lines.append("")
        for app in rw.get("applications", []):
            lines.append(f"- 应用场景：{app}")
        lines.append("")

    phys = bg.get("physical_model") or {}
    if phys:
        lines.append("## 3. 物理知识与相互作用")
        if phys.get("summary"):
            lines.append(phys["summary"])
            lines.append("")
        if phys.get("phenomena"):
            lines.append("### 涉及物理现象")
            lines.extend(f"- {item}" for item in phys["phenomena"])
            lines.append("")
        if phys.get("quantities"):
            lines.append("### 核心物理量")
            lines.append("| 符号 | 名称 | 单位 | 含义 |")
            lines.append("|---|---|---|---|")
            for q in phys["quantities"]:
                lines.append(f"| `{q['symbol']}` | {q['name']} | {q.get('unit', '-')} | {q['meaning']} |")
            lines.append("")
        if phys.get("interactions"):
            lines.append("### 物理相互作用")
            lines.extend(f"- {item}" for item in phys["interactions"])
            lines.append("")

    math_m = bg.get("mathematical_model") or {}
    if math_m:
        lines.append("## 4. 数学模型与控制方程")
        if math_m.get("summary"):
            lines.append(math_m["summary"])
            lines.append("")
        if math_m.get("governing_equations"):
            lines.append("### 控制方程")
            for eq in math_m["governing_equations"]:
                lines.append(f"- **{eq['name']}**：`{eq['expression']}` — {eq['meaning']}")
            lines.append("")
        if math_m.get("assumptions"):
            lines.append("### 模型假设")
            lines.extend(f"- {item}" for item in math_m["assumptions"])
            lines.append("")
        if math_m.get("boundary_conditions"):
            lines.append("### 边界条件")
            lines.extend(f"- {item}" for item in math_m["boundary_conditions"])
            lines.append("")
        if math_m.get("initial_conditions"):
            lines.append("### 初始条件")
            lines.extend(f"- {item}" for item in math_m["initial_conditions"])
            lines.append("")

    figs = bg.get("figures") or []
    if figs:
        lines.append("## 5. 科学背景配图与原理示意图")
        for fig in figs:
            lines.append(f"- **{fig['title']}**（`{fig['image_path']}`，类型：`{fig['kind']}`，来源：`{fig['source_attribution']}`）")
            if fig.get("caption"):
                lines.append(f"  - 说明：{fig['caption']}")
        lines.append("")

    refs = bg.get("references") or []
    if refs:
        lines.append("## 6. 文献与证据索引")
        for ref in refs:
            org = f"（{ref['authors_or_org']}）" if ref.get("authors_or_org") else ""
            lines.append(f"- **{ref['title']}**{org}：`{ref['locator']}` — 适用范围：{ref['scope']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def record_background(workspace, payload, generate_schematic=False):
    """Merge structured background payload into analysis.json, optionally generate schematic SVG, and write Markdown report."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)
    bg_dir = Path(cfg["paths"]["background_root"]).resolve() if cfg else (workspace / "background")
    bg_dir.mkdir(parents=True, exist_ok=True)

    bg_in = dict(payload.get("background") or payload)
    evidence_in = list(payload.get("evidence") or [])
    nodes_in = list(payload.get("nodes") or [])
    claims_in = list(payload.get("claims") or [])

    if generate_schematic:
        subj_title = (bg_in.get("subject") or {}).get("title") or data["project"]["name"]
        layers = [
            ("1. 现实问题与应用场景", (bg_in.get("real_world_context") or {}).get("summary") or "现实物理/工程问题"),
            ("2. 物理模型与相互作用", (bg_in.get("physical_model") or {}).get("summary") or "核心物理量与守恒/输运过程"),
            ("3. 数学模型与控制方程", (bg_in.get("mathematical_model") or {}).get("summary") or "控制方程、边界与初始条件"),
            ("4. 为什么需要数值计算", (bg_in.get("real_world_context") or {}).get("why_compute") or "解析解不可得，需离散数值求解"),
        ]
        svg_path = bg_dir / "schematic_overview.svg"
        generate_schematic_svg(svg_path, f"{subj_title} · 科学背景层次示意图", layers)
        rel_svg = svg_path.relative_to(workspace).as_posix() if svg_path.is_relative_to(workspace) else "background/schematic_overview.svg"
        validate_relative_source_path(rel_svg)

        ev_id = "ev-bg-schematic"
        if not any(e.get("id") == ev_id for e in evidence_in):
            evidence_in.append({
                "id": ev_id,
                "kind": "document",
                "source_origin": "source_analysis",
                "locator": rel_svg,
                "scope": "根据科学背景多层次结构自动生成的标注原理示意图",
            })
        figs = list(bg_in.get("figures") or [])
        if not any(f.get("id") == "fig-bg-schematic" for f in figs):
            figs.append({
                "id": "fig-bg-schematic",
                "title": f"{subj_title} 原理层次示意图",
                "image_path": rel_svg,
                "caption": "从现实问题、物理模型、数学模型到数值计算的分层原理示意图。",
                "kind": "schematic_svg",
                "source_origin": "source_analysis",
                "source_attribution": "由 OT4SC record_background.py 根据已分析模型自动生成的原理示意图（非实验实拍图）",
                "scope": "帮助不了解该领域的开发者快速理解计算背景与建模层次",
                "evidence_ids": [ev_id],
            })
        bg_in["figures"] = figs

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    online_status = bg_in.get("online_research_status") or "source_confirmed"
    patch = {
        "background": bg_in,
        "evidence": evidence_in,
        "nodes": nodes_in,
        "claims": claims_in,
        "analysis_status": {
            "background": {
                "status": online_status,
                "summary": f"已记录科学背景多层次结构（配图 {len(bg_in.get('figures', []))} 张，文献 {len(bg_in.get('references', []))} 篇）。",
                "updated_at": now_iso,
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Updated analysis.json failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)

    report_path = _atomic_write_text(
        bg_dir / "BACKGROUND_REPORT.md",
        _render_background_markdown(merged["project"]["name"], merged.get("background") or {}),
    )
    return analysis_path, report_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Analysis workspace containing analysis.json")
    parser.add_argument("--input", type=Path, required=True, help="JSON file containing background research payload")
    parser.add_argument("--generate-schematic", action="store_true", help="Auto-generate a clearly attributed multi-layer SVG schematic diagram")
    args = parser.parse_args()
    try:
        payload = load_analysis(args.input)
        analysis_path, report_path = record_background(args.workspace, payload, generate_schematic=args.generate_schematic)
        print(f"PASS: recorded background into {analysis_path} and wrote {report_path}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Record background failed: {exc}\n")


if __name__ == "__main__":
    main()
