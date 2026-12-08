"""Hardware platform research (Task 05) and actual environment probing + benchmark ingestion (Task 06)."""
import argparse
import ctypes
from datetime import datetime, timezone
from html import escape
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import tempfile

from analysis_io import atomic_write_json, load_analysis, validate_relative_source_path
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"hw-{cleaned or 'item'}"


def _atomic_write_text(path, content):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".hw-", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def _run_cmd(argv, timeout=8):
    exe = shutil.which(argv[0])
    if not exe:
        return None, f"tool not found: {argv[0]}"
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
        if proc.returncode != 0:
            return None, f"exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:240]}"
        return proc.stdout.strip(), None
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)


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


def generate_hardware_diagram_svg(output_path, target_platform, research_items):
    """Generate an adaptive-border SVG hardware architecture & memory hierarchy diagram (Task 05.10)."""
    plat_name = (target_platform or {}).get("name") or "目标计算平台"
    cpu_items = [x for x in research_items if x.get("component") == "cpu"]
    gpu_items = [x for x in research_items if x.get("component") in ("gpu", "npu")]
    mem_items = [x for x in research_items if x.get("component") in ("memory", "cache")]
    net_items = [x for x in research_items if x.get("component") == "interconnect"]

    def _brief_lines(items, fallback, max_units):
        vals = []
        for it in items[:3]:
            v = "未查证" if it.get("value") is None else f"{it['value']}{(' ' + it['unit']) if it.get('unit') else ''}"
            vals.append(f"{it['name']}: {v}")
        return _wrap_svg_lines(" | ".join(vals) if vals else fallback, max_units)

    cpu_lines = _brief_lines(cpu_items, "CPU 规格：未查证", 44)
    gpu_lines = _brief_lines(gpu_items, "加速器规格：未查证或无", 44)
    mem_lines = _brief_lines(mem_items, "内存与带宽规格：未查证", 98)
    net_lines = _brief_lines(net_items, "互连拓扑与带宽：未查证", 98)

    top_h = max(120, 88 + max(len(cpu_lines), len(gpu_lines)) * 18)
    sub_y = 54 + top_h - 46
    mem_y = 54 + top_h + 36
    mem_h = max(68, 44 + len(mem_lines) * 18)
    net_y = mem_y + mem_h + 26
    net_h = max(64, 44 + len(net_lines) * 18)
    total_h = net_y + net_h + 44

    def _render_lines(lines, x, start_y):
        return "\n".join(
            f'<text x="{x}" y="{start_y + i * 18}" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="12" fill="#334e68">{escape(ln)}</text>'
            for i, ln in enumerate(lines)
        )

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 820 {total_h}" width="820" height="{total_h}">
<rect width="100%" height="100%" fill="#fafcfe" rx="10"/>
<text x="410" y="30" text-anchor="middle" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="18" font-weight="700" fill="#132d46">{escape(plat_name)} · 硬件架构与数据路径示意图</text>
<defs>
<marker id="hw-arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="#4b6584"/></marker>
</defs>
<rect x="40" y="54" width="340" height="{top_h}" rx="8" fill="#e8f2fb" stroke="#2d6ca2" stroke-width="2"/>
<text x="58" y="80" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="15" font-weight="700" fill="#132d46">CPU 计算核心 &amp; 向量/缓存层次</text>
{_render_lines(cpu_lines, 58, 104)}
<rect x="58" y="{sub_y}" width="304" height="34" rx="5" fill="#fff" stroke="#8fb3d4"/>
<text x="72" y="{sub_y + 21}" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="12" fill="#203042">L1 / L2 / LLC 缓存层次 → 向量单元 (SIMD/Matrix)</text>
<rect x="440" y="54" width="340" height="{top_h}" rx="8" fill="#f3effa" stroke="#6b5ca5" stroke-width="2"/>
<text x="458" y="80" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="15" font-weight="700" fill="#132d46">GPU / NPU 加速器 &amp; 专用单元</text>
{_render_lines(gpu_lines, 458, 104)}
<rect x="458" y="{sub_y}" width="304" height="34" rx="5" fill="#fff" stroke="#b6a6d8"/>
<text x="472" y="{sub_y + 21}" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="12" fill="#203042">SM/Compute Units · Tensor/Matrix · HBM/GDDR</text>
<line x1="380" y1="{54 + top_h // 2}" x2="440" y2="{54 + top_h // 2}" stroke="#4b6584" stroke-width="2" marker-start="url(#hw-arr)" marker-end="url(#hw-arr)"/>
<rect x="40" y="{mem_y}" width="740" height="{mem_h}" rx="8" fill="#eef6ec" stroke="#4f8a5b" stroke-width="2"/>
<text x="58" y="{mem_y + 26}" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="15" font-weight="700" fill="#132d46">主存 / NUMA / HBM 内存子系统</text>
{_render_lines(mem_lines, 58, mem_y + 50)}
<line x1="210" y1="{54 + top_h}" x2="210" y2="{mem_y}" stroke="#4b6584" stroke-width="2" marker-start="url(#hw-arr)" marker-end="url(#hw-arr)"/>
<line x1="610" y1="{54 + top_h}" x2="610" y2="{mem_y}" stroke="#4b6584" stroke-width="2" marker-start="url(#hw-arr)" marker-end="url(#hw-arr)"/>
<rect x="40" y="{net_y}" width="740" height="{net_h}" rx="8" fill="#fff4e5" stroke="#c47a27" stroke-width="2"/>
<text x="58" y="{net_y + 26}" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="15" font-weight="700" fill="#132d46">互连与集群网络 (PCIe / NVLink / InfiniBand / RoCE)</text>
{_render_lines(net_lines, 58, net_y + 50)}
<line x1="410" y1="{mem_y + mem_h}" x2="410" y2="{net_y}" stroke="#4b6584" stroke-width="2" marker-start="url(#hw-arr)" marker-end="url(#hw-arr)"/>
<text x="410" y="{total_h - 14}" text-anchor="middle" font-family="system-ui, Microsoft YaHei, sans-serif" font-size="11" fill="#627d98">基于硬件资料生成的架构原理示意图（官方资料与实测数据独立存储，未查证项已标注）</text>
</svg>
'''
    return _atomic_write_text(output_path, svg)


def record_hardware_research(workspace, payload, generate_diagram=False, extract_ideas=False):
    """Record official hardware architecture/spec research (Task 05) independently from probing."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)
    res_dir = Path(cfg["paths"]["hardware_research_root"]).resolve() if cfg else (workspace / "hardware" / "research")
    res_dir.mkdir(parents=True, exist_ok=True)

    target_platform = payload.get("target_platform") or {}
    research_items = list(payload.get("research") or [])
    evidence_in = list(payload.get("evidence") or [])
    ideas_in = list(payload.get("optimization_ideas") or [])

    now_iso = _now_iso()
    diag_rel = payload.get("architecture_diagram")
    if diag_rel:
        validate_relative_source_path(diag_rel)
    if generate_diagram:
        diag_path = res_dir / "hardware_architecture.svg"
        generate_hardware_diagram_svg(diag_path, target_platform, research_items)
        diag_rel = diag_path.relative_to(workspace).as_posix() if diag_path.is_relative_to(workspace) else "hardware/research/hardware_architecture.svg"
        validate_relative_source_path(diag_rel)

    if extract_ideas:
        for item in research_items:
            cat = item.get("category") or ""
            if cat in ("special_feature", "optimization_guide") and item.get("value") is not None:
                idea_id = _slug(f"idea-hw-{item['id']}")
                if not any(i.get("id") == idea_id for i in ideas_in):
                    ideas_in.append({
                        "id": idea_id,
                        "title": f"利用硬件特性：{item['name']}",
                        "description": f"基于官方硬件资料提取：{item['name']} = {item['value']} {item.get('unit') or ''}",
                        "hypothesis": f"在热点计算或访存阶段利用 {item['name']}（{item.get('conditions') or '需先在目标机验证可用性'}）可能降低耗时（待验证假设）。",
                        "source_type": "hardware",
                        "author": "OT4SC-hardware-research",
                        "source_refs": [f"{item.get('model') or target_platform.get('name', 'platform')} ({item.get('doc_version') or 'doc'})"],
                        "category": "hardware_feature",
                        "hardware_features": [item["name"]],
                        "preconditions": item.get("conditions") or "需通过实际探测确认该硬件功能在目标节点可用且程序尚未利用。",
                        "expected_effect": "待实测验证（假设）",
                        "priority": "medium",
                        "source_origin": "official_doc",
                        "status": "to_research",
                        "user_decision": "pending",
                        "evidence_ids": list(item.get("evidence_ids") or []),
                        "created_at": now_iso,
                        "updated_at": now_iso,
                    })

    # Extract theoretical peak/bandwidth into roofline object without touching measured fields
    existing_roof = dict((data.get("hardware") or {}).get("roofline") or {})
    for item in research_items:
        if item.get("value") is None or not isinstance(item.get("value"), (int, float)):
            continue
        lname = (item.get("name") or "").lower()
        if any(k in lname for k in ("peak", "峰值算力", "theoretical_gflops", "fp64_peak")):
            existing_roof["theoretical_peak_gflops"] = float(item["value"])
        elif any(k in lname for k in ("bandwidth", "理论带宽", "mem_bw")):
            existing_roof["theoretical_bandwidth_gbs"] = float(item["value"])
    existing_roof.setdefault("status", (data.get("hardware") or {}).get("roofline_status", "insufficient_data"))

    hw_patch = {"research": research_items, "roofline": existing_roof}
    if target_platform:
        hw_patch["target_platform"] = target_platform
    if diag_rel:
        hw_patch["architecture_diagram"] = diag_rel

    has_verified = any(i.get("probe_status") not in ("unverified", "not_probed", "probe_failed") for i in research_items)
    patch = {
        "evidence": evidence_in,
        "hardware": hw_patch,
        "optimization_ideas": ideas_in,
        "analysis_status": {
            "hardware_research": {
                "status": "source_confirmed" if has_verified else "unverified",
                "summary": f"已收录 {len(research_items)} 项硬件资料条目（提取优化思路 {len(ideas_in)} 项）。",
                "updated_at": now_iso,
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Hardware research failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)

    md_lines = [
        f"# 硬件平台资料研究报告：{target_platform.get('name') or merged['project']['name']}",
        "",
        f"- 平台型号：{target_platform.get('model') or '未查证'}",
        f"- 厂商/架构：{target_platform.get('vendor') or '未查证'} / {target_platform.get('architecture') or '未查证'}",
        "",
        "| 组件 | 类别 | 指标/特性 | 数值 | 状态 | 来源 | 文档版本/条件 |",
        "|---|---|---|---|---|---|---|",
    ]
    for it in research_items:
        val_txt = "null (未查证)" if it.get("value") is None else f"{it['value']} {it.get('unit') or ''}".strip()
        md_lines.append(
            f"| {it['component']} | {it.get('category', '-')} | {it['name']} | {val_txt} | `{it['probe_status']}` | `{it['source_origin']}` | {it.get('doc_version') or '-'} / {it.get('conditions') or '-'} |"
        )
    report_path = _atomic_write_text(res_dir / "HARDWARE_RESEARCH.md", "\n".join(md_lines) + "\n")
    return analysis_path, report_path


def _probe_windows_memory_gb():
    if os.name != "nt":
        return None
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return round(stat.ullTotalPhys / (1024 ** 3), 2)
    return None


def probe_hardware_environment(workspace, target_platform_name=None, is_target_env=False, runtime_node=None):
    """Actively probe local/target hardware & software environment with honest failure/unprobed reporting (Task 06)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)
    probe_dir = Path(cfg["paths"]["hardware_probing_root"]).resolve() if cfg else (workspace / "hardware" / "probing")
    probe_dir.mkdir(parents=True, exist_ok=True)

    now_iso = _now_iso()
    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    host = socket.gethostname()
    node_name = runtime_node or os.environ.get("SLURMD_NODENAME") or host
    raw_log_lines = [
        f"# OT4SC Hardware Probe Log ({now_iso})",
        f"# current_host={host} runtime_node={node_name} is_target_environment={is_target_env}",
        "",
    ]

    log_file = probe_dir / f"probe-{ts_tag}.log"
    rel_log = log_file.relative_to(workspace).as_posix() if log_file.is_relative_to(workspace) else f"hardware/probing/probe-{ts_tag}.log"
    validate_relative_source_path(rel_log)
    ev_id = _slug(f"ev-hw-probe-{ts_tag}")

    probing_items = []
    gaps = []

    def _add_item(item_id, component, category, name, value, unit, status, cmd, notes=""):
        probing_items.append({
            "id": _slug(item_id),
            "component": component,
            "category": category,
            "name": name,
            "value": value,
            "unit": unit,
            "probe_status": status,
            "source_origin": "actual_probe",
            "host": host,
            "node": node_name,
            "probed_at": now_iso,
            "command": cmd,
            "raw_log": rel_log,
            "evidence_ids": [ev_id],
            "notes": notes,
        })

    # 06.02 CPU actual probing
    cpu_count = os.cpu_count()
    cpu_arch = platform.machine() or platform.processor() or "unknown"
    lscpu_out, lscpu_err = _run_cmd(["lscpu"])
    raw_log_lines.append(f"## lscpu\n{lscpu_out or lscpu_err}\n")
    _add_item(
        f"hw-probe-cpu-arch-{ts_tag}", "cpu", "cpu", "CPU 架构与处理器标识",
        f"{platform.processor() or cpu_arch} ({cpu_arch})", None, "probed", "python platform + lscpu",
        notes="lscpu 可用" if lscpu_out else f"非 Linux 或 lscpu 不可用 ({lscpu_err})"
    )
    _add_item(
        f"hw-probe-cpu-cores-{ts_tag}", "cpu", "cpu", "逻辑 CPU 核心数",
        cpu_count, "cores", "probed" if cpu_count else "probe_failed", "os.cpu_count()",
    )

    # 06.03 GPU / NPU probing (NVIDIA, AMD, Ascend adapters)
    gpu_found = False
    for tool_name, argv, comp, label in (
        ("nvidia-smi", ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"], "gpu", "NVIDIA GPU 探测"),
        ("rocm-smi", ["rocm-smi", "--showproductname"], "gpu", "AMD ROCm GPU 探测"),
        ("npu-smi", ["npu-smi", "info"], "npu", "华为昇腾 NPU 探测"),
    ):
        out, err = _run_cmd(argv)
        raw_log_lines.append(f"## {tool_name}\n{out or err}\n")
        if out:
            gpu_found = True
            _add_item(f"hw-probe-{tool_name}-{ts_tag}", comp, "gpu_npu", label, out.splitlines()[0][:180], None, "probed", " ".join(argv))
    if not gpu_found:
        _add_item(
            f"hw-probe-accel-{ts_tag}", "gpu", "gpu_npu", "GPU/NPU 加速器探测",
            None, None, "probe_failed", "nvidia-smi / rocm-smi / npu-smi",
            notes="当前环境未检测到可用的 nvidia-smi / rocm-smi / npu-smi 工具或设备。",
        )

    # 06.04 Memory & NUMA probing
    mem_gb = _probe_windows_memory_gb()
    if mem_gb is None:
        free_out, free_err = _run_cmd(["free", "-b"])
        raw_log_lines.append(f"## free -b\n{free_out or free_err}\n")
        if free_out:
            for line in free_out.splitlines():
                if line.lower().startswith("mem:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        mem_gb = round(int(parts[1]) / (1024 ** 3), 2)
    _add_item(
        f"hw-probe-mem-total-{ts_tag}", "memory", "memory_numa", "物理内存总容量",
        mem_gb, "GiB", "probed" if mem_gb is not None else "probe_failed", "GlobalMemoryStatusEx / free -b",
    )
    numa_out, numa_err = _run_cmd(["numactl", "--hardware"])
    raw_log_lines.append(f"## numactl --hardware\n{numa_out or numa_err}\n")
    if numa_out:
        first_line = numa_out.splitlines()[0]
        _add_item(f"hw-probe-numa-{ts_tag}", "memory", "memory_numa", "NUMA 节点拓扑", first_line, None, "probed", "numactl --hardware")
    else:
        _add_item(f"hw-probe-numa-{ts_tag}", "memory", "memory_numa", "NUMA 节点拓扑", None, None, "probe_failed", "numactl --hardware", notes=numa_err or "")

    # 06.05 Interconnect probing
    ib_out, ib_err = _run_cmd(["ibstat"])
    raw_log_lines.append(f"## ibstat\n{ib_out or ib_err}\n")
    if ib_out:
        _add_item(f"hw-probe-interconnect-{ts_tag}", "interconnect", "interconnect", "InfiniBand/集群互连状态", ib_out.splitlines()[0][:160], None, "probed", "ibstat")
    else:
        _add_item(f"hw-probe-interconnect-{ts_tag}", "interconnect", "interconnect", "InfiniBand/集群互连状态", None, None, "probe_failed", "ibstat", notes=ib_err or "")

    # 06.06 Software environment probing
    sw_tools = {}
    for tool, argv in (
        ("python", ["python", "--version"]),
        ("gcc", ["gcc", "--version"]),
        ("clang", ["clang", "--version"]),
        ("gfortran", ["gfortran", "--version"]),
        ("mpirun", ["mpirun", "--version"]),
        ("nvcc", ["nvcc", "--version"]),
        ("cmake", ["cmake", "--version"]),
    ):
        out, err = _run_cmd(argv)
        raw_log_lines.append(f"## {tool}\n{out or err}\n")
        if out:
            sw_tools[tool] = out.splitlines()[0][:120]
    _add_item(
        f"hw-probe-sw-env-{ts_tag}", "software", "software_env", "已探测编译与运行时工具链",
        ", ".join(f"{k}: {v}" for k, v in sw_tools.items()) if sw_tools else None,
        None, "probed" if sw_tools else "probe_failed", "toolchain --version probes",
    )

    # 06.07 Resource allocation & scheduler limits
    alloc_vars = {
        k: os.environ[k] for k in (
            "SLURM_JOB_ID", "SLURM_NTASKS", "SLURM_CPUS_PER_TASK", "PBS_JOBID",
            "OMP_NUM_THREADS", "OMP_PROC_BIND", "CUDA_VISIBLE_DEVICES",
        ) if k in os.environ
    }
    _add_item(
        f"hw-probe-alloc-{ts_tag}", "node", "resource_alloc", "调度器与并行资源分配环境变量",
        ", ".join(f"{k}={v}" for k, v in alloc_vars.items()) if alloc_vars else "无调度器环境变量（本地交互环境）",
        None, "probed", "os.environ resource inspection",
    )

    # 06.08 / 06.09 / 06.10 Explicitly mark unexecuted compute/bandwidth/comm benchmarks as not_probed (null!)
    for bid, comp, cat, label, unit in (
        (f"hw-bench-cpu-flops-{ts_tag}", "cpu", "compute_bench", "CPU 实测算力", "GFLOP/s"),
        (f"hw-bench-mem-bw-{ts_tag}", "memory", "bandwidth_bench", "实际内存带宽", "GB/s"),
        (f"hw-bench-comm-{ts_tag}", "interconnect", "comm_bench", "节点/设备通信带宽", "GB/s"),
    ):
        _add_item(bid, comp, cat, label, None, unit, "not_probed", "未执行基准测试（需通过 ingest-bench 导入实测结果）")

    if not is_target_env:
        gaps.append({
            "id": "gap-hw-not-target-env",
            "stage": "hardware_probing",
            "probe_status": "not_probed",
            "description": f"当前硬件探测执行于开发/本地主机 {host}，尚未在目标运行节点上完成实测。",
            "impact": "开发机配置不能替代目标超算平台实测性能与带宽上限。",
            "next_action": "在目标运行节点执行 hardware_manager.py probe --is-target-env 并导入算力/带宽基准。",
        })

    _atomic_write_text(log_file, "\n".join(raw_log_lines))

    env_identity = {
        "target_platform": target_platform_name or ((data.get("hardware") or {}).get("target_platform") or {}).get("name") or "未指定目标平台",
        "current_host": host,
        "runtime_node": node_name,
        "os": platform.platform(),
        "is_target_environment": bool(is_target_env),
        "probed_at": now_iso,
    }

    patch = {
        "evidence": [{
            "id": ev_id,
            "kind": "document",
            "source_origin": "actual_probe",
            "locator": rel_log,
            "scope": f"主机 {host}（节点 {node_name}）硬件与软件环境实际探测日志",
            "command": "hardware_manager.py probe",
            "artifact_path": rel_log,
        }],
        "hardware": {
            "environment_identity": env_identity,
            "probing": probing_items,
        },
        "gaps": gaps,
        "analysis_status": {
            "hardware_probing": {
                "status": "probed" if is_target_env else "unverified",
                "summary": f"已在 {host} 完成基础环境探测（is_target_environment={is_target_env}）；算力/带宽基准待实测导入。",
                "updated_at": now_iso,
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Hardware probing failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return analysis_path, log_file


def ingest_hardware_benchmark(workspace, payload):
    """Ingest real compute/bandwidth/communication/feature-usage benchmark results into hardware.probing (Tasks 06.08-06.12)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)
    probe_dir = Path(cfg["paths"]["hardware_probing_root"]).resolve() if cfg else (workspace / "hardware" / "probing")
    probe_dir.mkdir(parents=True, exist_ok=True)

    now_iso = _now_iso()
    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bench_file = probe_dir / f"bench-{ts_tag}.json"
    atomic_write_json(bench_file, payload)
    rel_bench = bench_file.relative_to(workspace).as_posix() if bench_file.is_relative_to(workspace) else f"hardware/probing/bench-{ts_tag}.json"

    ev_id = _slug(f"ev-hw-bench-{ts_tag}")
    host = payload.get("host") or socket.gethostname()
    node = payload.get("node") or host
    items = []
    existing_roof = dict((data.get("hardware") or {}).get("roofline") or {})

    for idx, rec in enumerate(payload.get("benchmarks", []), start=1):
        val = rec.get("value")
        status = rec.get("probe_status") or ("measured" if val is not None else "not_probed")
        item = {
            "id": _slug(rec.get("id") or f"hw-bench-{ts_tag}-{idx}"),
            "component": rec.get("component", "cpu"),
            "category": rec.get("category", "compute_bench"),
            "name": rec["name"],
            "value": val,
            "unit": rec.get("unit"),
            "conditions": rec.get("conditions"),
            "host": host,
            "node": node,
            "probed_at": now_iso,
            "probe_status": status,
            "source_origin": "actual_probe",
            "command": rec.get("command") or payload.get("command") or "benchmark",
            "raw_log": rel_bench,
            "evidence_ids": [ev_id],
            "notes": rec.get("notes", ""),
        }
        items.append(item)
        if val is not None and isinstance(val, (int, float)):
            if item["category"] == "compute_bench":
                existing_roof["measured_peak_gflops"] = float(val)
                if rec.get("precision"):
                    existing_roof["precision"] = rec["precision"]
            elif item["category"] == "bandwidth_bench":
                existing_roof["measured_bandwidth_gbs"] = float(val)
                if rec.get("memory_level"):
                    existing_roof["memory_level"] = rec["memory_level"]

    patch = {
        "evidence": [{
            "id": ev_id,
            "kind": "document",
            "source_origin": "actual_probe",
            "locator": rel_bench,
            "scope": f"硬件实测基准导入 ({host}/{node})",
            "command": payload.get("command") or "hardware_manager.py ingest-bench",
            "artifact_path": rel_bench,
        }],
        "hardware": {"probing": items, "roofline": existing_roof},
        "analysis_status": {
            "hardware_probing": {
                "status": "measured",
                "summary": f"已导入 {len(items)} 项硬件实测基准数据。",
                "updated_at": now_iso,
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Hardware benchmark ingestion failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return analysis_path, len(items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_res = sub.add_parser("record-research", help="Record official hardware specs (Task 05)")
    p_res.add_argument("--workspace", type=Path, required=True)
    p_res.add_argument("--input", type=Path, required=True)
    p_res.add_argument("--generate-diagram", action="store_true")
    p_res.add_argument("--extract-ideas", action="store_true")

    p_probe = sub.add_parser("probe", help="Probe actual hardware/software environment (Task 06)")
    p_probe.add_argument("--workspace", type=Path, required=True)
    p_probe.add_argument("--target-platform", help="Name of the target HPC platform")
    p_probe.add_argument("--is-target-env", action="store_true", help="Mark current host as the actual target runtime environment")
    p_probe.add_argument("--runtime-node", help="Explicit runtime node name")

    p_bench = sub.add_parser("ingest-bench", help="Ingest compute/bandwidth/communication benchmark JSON (Task 06)")
    p_bench.add_argument("--workspace", type=Path, required=True)
    p_bench.add_argument("--input", type=Path, required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "record-research":
            ap, rp = record_hardware_research(
                args.workspace, load_analysis(args.input),
                generate_diagram=args.generate_diagram, extract_ideas=args.extract_ideas,
            )
            print(f"PASS: recorded hardware research -> {ap}, report={rp}")
        elif args.cmd == "probe":
            ap, lf = probe_hardware_environment(
                args.workspace, target_platform_name=args.target_platform,
                is_target_env=args.is_target_env, runtime_node=args.runtime_node,
            )
            print(f"PASS: probed environment -> {ap}, raw_log={lf}")
        elif args.cmd == "ingest-bench":
            ap, cnt = ingest_hardware_benchmark(args.workspace, load_analysis(args.input))
            print(f"PASS: ingested {cnt} hardware benchmarks -> {ap}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Hardware operation failed: {exc}\n")


if __name__ == "__main__":
    main()
