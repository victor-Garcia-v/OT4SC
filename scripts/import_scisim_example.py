"""Build the unified Schema v2.0 analysis.json, read-only native baseline snapshot, and 12-view Workbench HTML for the built-in OpenFOAM DrivAer example."""
import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import shutil
import stat
import os

from analysis_io import atomic_write_json, load_analysis
from analyze_code_and_dataflow import record_numerical_model, scan_codebase, scan_dataflow
from hardware_manager import record_hardware_research
from idea_pool import add_idea
from init_project import initialize
from merge_analysis import merge_analysis
from perf_model import analyze_performance_model
from project_config import load_project_config
from record_background import record_background
from render_viewer import render_incremental
from validate_analysis import validate
from version_manager import create_snapshot
from web_research import add_research_channel

ROOT = Path(__file__).resolve().parent.parent


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _unlock_and_remove(path):
    p = Path(path)
    if not p.exists():
        return

    def _onexc(func, fpath, _exc):
        os.chmod(fpath, stat.S_IWRITE | stat.S_IREAD)
        func(fpath)

    if p.is_dir():
        shutil.rmtree(p, onexc=_onexc)
    else:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        p.unlink()


def _drivaer_case_setup():
    """Real DrivAer case parameters transcribed from example/openfoam/reference/system/* and reference/README.md.

    Residual history is NOT archived in this repository, so it stays not_probed (no fabricated curve).
    """
    u_inf, l_ref, nu = 38.889, 2.78618, 1.507e-05
    return {
        "application": "simpleFoam (OpenFOAM v2606)",
        "turbulence_model": "kOmegaSST",
        "u_inf_mps": u_inf,
        "nu_m2ps": nu,
        "l_ref_m": l_ref,
        "a_ref_m2": 2.17,
        "reynolds_number": round(u_inf * l_ref / nu),
        "cells": 21303139,
        "mpi_ranks": 576,
        "decomposition_method": "scotch",
        "cells_per_rank_avg": round(21303139 / 576),
        "end_time": 200,
        "velocity_damping_umax_mps": 300,
        "boundaries": [
            {"patch": "inlet", "type": "固定来流速度", "value": "U = (38.889 0 0) m/s"},
            {"patch": "outlet", "type": "固定参考压力", "value": "p = 0 m²/s²"},
            {"patch": "ground", "type": "滑移地面 (slip)", "value": "-"},
            {"patch": "freestream", "type": "对称/远场 (symmetry)", "value": "-"},
            {"patch": "Body.* / Wheel.* / Mirror.* …", "type": "无滑移壁面 (noSlip)", "value": "力系数积分面"},
        ],
        "schemes": {
            "ddt": "steadyState",
            "grad(U)": "cellLimited Gauss linear 1",
            "div(phi,U)": "bounded Gauss linearUpwindV grad(U)",
            "div(phi,k|omega)": "bounded Gauss upwind",
            "laplacian": "Gauss linear corrected",
        },
        "relaxation": {"U": 0.9, "k": 0.6, "omega": 0.6},
        "simple": {"consistent": True, "nNonOrthogonalCorrectors": 0},
        "equation_sequence": [
            {"field": "Ux", "solver": "smoothSolver", "smoother": "symGaussSeidel", "tolerance": "1e-4", "relax": 0.9, "source_ref": "src-of-ueqn", "line": 21, "phase": "动量预测"},
            {"field": "Uy", "solver": "smoothSolver", "smoother": "symGaussSeidel", "tolerance": "1e-4", "relax": 0.9, "source_ref": "src-of-ueqn", "line": 21, "phase": "动量预测"},
            {"field": "Uz", "solver": "smoothSolver", "smoother": "symGaussSeidel", "tolerance": "1e-4", "relax": 0.9, "source_ref": "src-of-ueqn", "line": 21, "phase": "动量预测"},
            {"field": "p", "solver": "GAMG", "smoother": "symGaussSeidel", "tolerance": "1e-8", "relax": None, "source_ref": "src-of-peqn", "line": 33, "phase": "压力校正 + 通量/速度修正"},
            {"field": "omega", "solver": "smoothSolver", "smoother": "symGaussSeidel", "tolerance": "1e-4", "relax": 0.6, "source_ref": "src-of-simplefoam-loop", "line": 117, "phase": "SST 湍流更新"},
            {"field": "k", "solver": "smoothSolver", "smoother": "symGaussSeidel", "tolerance": "1e-4", "relax": 0.6, "source_ref": "src-of-simplefoam-loop", "line": 117, "phase": "SST 湍流更新"},
        ],
        "first_step_p_inner_iterations": 45,
        "residual_history": None,
        "residual_history_status": "not_probed",
        "residual_history_note": "归档仅保留每步求解顺序与第 1 步压力 45 次内迭代；逐步残差需在目标机由 solverInfo 函数对象输出后导入。",
        "evidence_locators": [
            "example/openfoam/reference/system/include/caseDefinition",
            "example/openfoam/reference/system/fvSolution",
            "example/openfoam/reference/system/fvSchemes",
            "example/openfoam/reference/system/controlDict",
            "example/openfoam/reference/README.md",
        ],
    }


def build_drivaer_workbench(repo_root=None, include_snapshot=True):
    """Assemble honest Schema v2.0 analysis.json + polygon visual_canvas + 12-view Workbench for example/openfoam."""
    repo = Path(repo_root).resolve() if repo_root else ROOT
    analysis_dir = repo / "analysis"
    src_root = repo / "example" / "openfoam" / "simpleFoam-submission"
    hotspots_file = analysis_dir / "02_physical_process" / "hotspots.json"

    if not src_root.is_dir():
        raise FileNotFoundError(f"OpenFOAM DrivAer submission source not found: {src_root}")

    # Rebuild analysis.json cleanly while preserving all original Markdown reports and PNG illustrations
    analysis_json = analysis_dir / "analysis.json"
    if analysis_json.exists():
        analysis_json.unlink()

    ap = initialize(
        analysis_dir,
        "OpenFOAM DrivAer 21M 外部绕流求解器",
        project_root=repo,
        source_root=src_root,
        source_revision="95f0c8fd74bc477eb9910338ad26d96adb0b763f",
        exist_ok=True,
    )

    # Configure domain-relevant web research channels (user-editable in UI & CLI)
    add_research_channel(analysis_dir, "https://doc.openfoam.com", name="OpenFOAM Docs", category="code")
    add_research_channel(analysis_dir, "IEEE Xplore", category="paper")
    add_research_channel(analysis_dir, "OpenFOAM", category="code")

    # 1. Background research (grounded in 01_background/report.md & illustration.png — no fabricated live_http)
    record_background(
        analysis_dir,
        {
            "evidence": [
                {
                    "id": "ev-drivaer-bg-report",
                    "kind": "document",
                    "source_origin": "official_doc",
                    "locator": "01_background/report.md",
                    "scope": "DrivAer 三厢车外部绕流背景与风洞文献综述（TUM / Varney et al. / OpenFOAM）",
                    "artifact_path": "01_background/report.md",
                },
                {
                    "id": "ev-drivaer-ref-readme",
                    "kind": "document",
                    "source_origin": "official_doc",
                    "locator": "example/openfoam/reference/README.md",
                    "scope": "KunPengHPCGame S3 2026-11-12 OpenFOAM v2606 576 进程归档对照运行摘录与五份源码 SHA-256",
                },
            ],
            "background": {
                "online_research_status": "source_confirmed",
                "subject": {
                    "title": "DrivAer 三厢乘用车外部空气动力学绕流与风阻评估",
                    "domain": "计算流体力学（CFD）与汽车空气动力学",
                    "summary": "研究匀速行驶下空气如何绕过 DrivAer 三厢车身、在车尾形成尾流，并将车身各小块表面的压力与黏性摩擦汇总为整车风阻系数 Cd。",
                    "probe_status": "source_confirmed",
                    "source_origin": "official_doc",
                    "evidence_ids": ["ev-drivaer-bg-report"],
                },
                "real_world_context": {
                    "summary": "在汽车外形设计中，仅改变车尾造型即可改变空气离壁方式、车尾压力分布与整车风阻。",
                    "why_compute": "单看风洞总阻力只能比较结果，而数值模拟可以同时给出整车周围的速度/压力流场与局部表面受力分布，从而把阻力差异追溯到车头、后窗和尾板等具体部位。",
                    "applications": ["整车气动减阻与续航优化", "车尾造型对比（三厢 vs 溜背）", "风洞实验前的方案筛选"],
                    "probe_status": "source_confirmed",
                    "source_origin": "official_doc",
                    "evidence_ids": ["ev-drivaer-bg-report"],
                },
                "physical_model": {
                    "summary": "定常不可压缩雷诺平均湍流（RANS）绕流，以三维多面体控制体为最小计算单元，相邻控制体经公共面交换通量。",
                    "phenomena": [
                        "车头迎风面气流减速、动能转静压并形成滞止区与分流",
                        "车身贴壁黏性拖慢形成边界层与壁面剪切摩擦",
                        "后窗斜坡逆压梯度（dP/ds > 0）引发近壁减速、分离剪切层与局部回流/再贴附",
                        "车后慢流混合形成尾流，尾板低压区与前部高压共同决定压差阻力",
                    ],
                    "quantities": [
                        {"symbol": "U", "name": "平均速度向量", "unit": "m/s", "meaning": "体单元中心的三维平均气流速度"},
                        {"symbol": "p", "name": "运动学压力", "unit": "m²/s²", "meaning": "OpenFOAM 压力场 p = P/rho，恒密度下 Delta P = rho * Delta p"},
                        {"symbol": "phi", "name": "面体积通量", "unit": "m³/s", "meaning": "穿过公共网格面的有向体积流量 (U_f · n_f) A_f"},
                        {"symbol": "k, omega", "name": "SST 湍流量", "unit": "m²/s², s⁻¹", "meaning": "单位质量湍动能与比耗散率，用于估算湍流运动黏度 nu_t"},
                        {"symbol": "Cd", "name": "整车风阻系数", "unit": "1", "meaning": "沿来流方向汇总车身小面压力与剪切受力后经动压与迎风面积归一化"},
                    ],
                    "interactions": [
                        "上游边界层动量损耗直接决定后窗逆压梯度下是否分离",
                        "后窗与尾板不同朝向表面上的静压分布共同抵消或放大整车压差阻力",
                    ],
                    "probe_status": "source_confirmed",
                    "source_origin": "official_doc",
                    "evidence_ids": ["ev-drivaer-bg-report"],
                },
                "mathematical_model": {
                    "summary": "稳态不可压缩 RANS 连续方程、动量守恒方程与 k-omega SST 湍流闭合模型，经有限体积法（FVM）离散为稀疏线性系统。",
                    "governing_equations": [
                        {"name": "质量守恒（连续方程）", "expression": "div(U) = 0  ==>  sum_{f in dV} phi_f = 0", "meaning": "每个三维控制体各面净流出与流入体积通量平衡"},
                        {"name": "动量守恒（RANS）", "expression": "rho (U · grad) U = -grad(P) + div(tau_eff)", "meaning": "对流动量变化与压力梯度、黏性及湍流有效应力平衡"},
                        {"name": "整车阻力汇总", "expression": "D = sum_{f in body} [-(P_f - P_ref) n_{b,f} + tau_{w,f}] · e_D A_f", "meaning": "沿来流方向投影累加车身全部边界面上的压力与壁面摩擦"},
                    ],
                    "assumptions": ["恒密度不可压缩空气", "稳态雷诺平均（不解析瞬态涡脱落时间历程）", "无额外体积力"],
                    "boundary_conditions": ["来流参考速度 U_inf = 38.889 m/s，参考迎风面积 A_ref = 2.17 m²", "车身固定无滑移壁面，穿面通量为零"],
                    "initial_conditions": ["归档运行从 Time = 0 初始场开始，迭代执行 Time = 1..200"],
                    "probe_status": "source_confirmed",
                    "source_origin": "official_doc",
                    "evidence_ids": ["ev-drivaer-bg-report", "ev-drivaer-ref-readme"],
                },
                "figures": [
                    {
                        "id": "fig-drivaer-bg-3panel",
                        "title": "从一辆车算到整车风阻（三步概念分镜）",
                        "image_path": "01_background/illustration.png",
                        "caption": "从左往右读：1) 放入车身划定空气域；2) 蓝色流线展示绕流与车尾尾流；3) 右侧剖面用橙色箭头展示局部垂直压力与沿面摩擦。",
                        "kind": "scientific_image",
                        "source_origin": "source_analysis",
                        "source_attribution": "SciSim-Opt ImageGen 生成的概念分镜示意图（非风洞实拍或仿真云图）",
                        "scope": "面向零领域基础读者建立整车绕流与风阻概念",
                        "evidence_ids": ["ev-drivaer-bg-report"],
                    },
                    {
                        "id": "fig-drivaer-fvm-cell",
                        "title": "有限体积最小计算单元（控制体与共用面通量）",
                        "image_path": "02_physical_process/detail_02.png",
                        "caption": "相邻两控制体通过橙色共用面交换通量，对左单元为流出、对右单元为流入。",
                        "kind": "diagram",
                        "source_origin": "source_analysis",
                        "source_attribution": "SciSim-Opt ImageGen 生成的控制体原理示意（实际算例使用多面体网格）",
                        "scope": "解释 FVM 守恒离散的最小计算单元",
                        "evidence_ids": ["ev-drivaer-bg-report"],
                    },
                    {
                        "id": "fig-drivaer-rear-sep",
                        "title": "后窗逆压梯度与局部近壁回流放大示意",
                        "image_path": "02_physical_process/detail_01.png",
                        "caption": "外层主流继续向后掠过，后窗近壁低动量气流在逆压梯度下减速甚至倒流形成局部回流区。",
                        "kind": "diagram",
                        "source_origin": "source_analysis",
                        "source_attribution": "SciSim-Opt ImageGen 生成的后窗局部机理示意",
                        "scope": "对应物理阶段 rear-separation 的局部机理说明",
                        "evidence_ids": ["ev-drivaer-bg-report"],
                    },
                    {
                        "id": "fig-drivaer-exec-flow",
                        "title": "DrivAer 稳态求解器执行主路径",
                        "image_path": "03_code_analysis/execution_overview.png",
                        "caption": "从 Allrun-solve 启动 576 进程到 simple.loop() 200 步迭代（UEqn -> pEqn -> SST -> write）并输出 End。",
                        "kind": "diagram",
                        "source_origin": "source_analysis",
                        "source_attribution": "SciSim-Opt 根据 simpleFoam.C 与归档运行日志绘制的执行主路径图",
                        "scope": "对应模块 03 执行流程总览",
                        "evidence_ids": ["ev-drivaer-ref-readme"],
                    },
                ],
                "references": [
                    {
                        "id": "ref-drivaer-varney-2020",
                        "title": "Varney et al., DrivAer 风洞实验（不同车尾对尾流、表面压力与风阻的影响）",
                        "authors_or_org": "Loughborough University / Fluids 2020",
                        "locator": "https://doi.org/10.3390/fluids5040236 (报告引用: 01_background/report.md)",
                        "scope": "支持三厢与溜背车尾的滞止区、后窗分离再贴附及风阻抵消现象",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-drivaer-bg-report"],
                    },
                    {
                        "id": "ref-drivaer-tum-2012",
                        "title": "Heft et al., DrivAer 通用乘用车研究模型原始说明",
                        "authors_or_org": "Technical University of Munich (TUM)",
                        "locator": "https://doi.org/10.4271/2012-01-0168",
                        "scope": "说明 DrivAer 的设计动机与可更换车尾构型",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-drivaer-bg-report"],
                    },
                    {
                        "id": "ref-openfoam-v2606-docs",
                        "title": "OpenFOAM v2606 压力-速度耦合（SIMPLE/SIMPLEC）与力系数文档",
                        "authors_or_org": "OpenCFD / OpenFOAM",
                        "locator": "https://doc.openfoam.com/2606/tools/processing/solvers/pressure-velocity/",
                        "scope": "核对 UEqn/pEqn 离散、运动学压力约定及 forceCoeffs 归一化",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-drivaer-bg-report"],
                    },
                ],
            },
        },
        generate_schematic=False,
    )

    # 2. Hardware platform section (honestly marking unprobed target cluster metrics as null/not_probed!)
    record_hardware_research(
        analysis_dir,
        {
            "evidence": [{
                "id": "ev-hw-drivaer-archive",
                "kind": "document",
                "source_origin": "official_doc",
                "locator": "example/openfoam/reference/README.md",
                "scope": "归档对照记录确认目标环境运行 576 进程 MPI 并通过 bind_hbm.sh 绑定 HBM 内存",
            }],
            "target_platform": {
                "name": "KunPeng HPC Cluster (576 MPI Ranks / HBM)",
                "model": "未披露具体 CPU 型号（待目标机探测确认）",
                "vendor": "KunPeng / ARM64 HPC",
                "architecture": "aarch64 (unverified on current host)",
            },
            "research": [
                {
                    "id": "hw-drivaer-peak-unv",
                    "component": "cpu",
                    "category": "theoretical_perf",
                    "name": "目标节点 CPU 官方峰值算力 (FP64)",
                    "value": None,
                    "unit": "GFLOP/s",
                    "probe_status": "unverified",
                    "source_origin": "official_doc",
                    "evidence_ids": [],
                    "notes": "待确认目标集群节点具体芯片型号与频点后录入官方规格",
                },
                {
                    "id": "hw-drivaer-hbm-unv",
                    "component": "memory",
                    "category": "memory_bandwidth",
                    "name": "目标节点 HBM 官方理论带宽",
                    "value": None,
                    "unit": "GB/s",
                    "probe_status": "unverified",
                    "source_origin": "official_doc",
                    "evidence_ids": [],
                    "notes": "启动脚本含 bind_hbm.sh 提示目标平台具备 HBM 内存，但具体型号与带宽待目标机核实",
                },
            ],
            "architecture_diagram": "07_hardware/research/hardware_architecture.jpg",
            "probing": [
                {
                    "id": "hw-drivaer-probe-cpu",
                    "component": "cpu",
                    "category": "compute_bench",
                    "name": "CPU 实测算力",
                    "value": None,
                    "unit": "GFLOP/s",
                    "probe_status": "not_probed",
                    "source_origin": "actual_probe",
                    "evidence_ids": [],
                    "notes": "尚未在目标 576 核计算节点运行 DGEMM/HPL 微基准",
                },
                {
                    "id": "hw-drivaer-probe-bw",
                    "component": "memory",
                    "category": "bandwidth_bench",
                    "name": "实际内存带宽",
                    "value": None,
                    "unit": "GB/s",
                    "probe_status": "not_probed",
                    "source_origin": "actual_probe",
                    "evidence_ids": [],
                    "notes": "尚未在目标节点运行 STREAM HBM/DRAM 带宽微基准",
                },
            ],
        },
        generate_diagram=False,
        extract_ideas=False,
    )

    # 3. Static scan of real OpenFOAM C++ submission source (.C / .H)
    scan_codebase(analysis_dir, source_root=src_root)
    scan_dataflow(analysis_dir, source_root=src_root)

    # 4. Register exact DrivAer source spans (simpleFoam.C, UEqn.H, pEqn.H, lduMatrixATmul.C), physical stages, implements edges, and polygon visual_canvas!
    data = load_analysis(ap)
    core_sources = [
        ("src-of-simplefoam-loop", "simpleFoam.C", 98, 126, "main::simple.loop"),
        ("src-of-ueqn", "UEqn.H", 1, 24, "UEqn.H"),
        ("src-of-peqn", "pEqn.H", 1, 50, "pEqn.H"),
        ("src-of-createfields", "createFields.H", 1, 46, "createFields.H"),
        ("src-of-ldu-amul", "matrices/lduMatrix/lduMatrix/lduMatrixATmul.C", 37, 152, "Foam::lduMatrix::Amul"),
    ]
    src_records = []
    ev_records = [
        {
            "id": "ev-of-phys-report",
            "kind": "document",
            "source_origin": "source_analysis",
            "locator": "02_physical_process/report.md",
            "scope": "DrivAer 四大物理绕流区域与有限体积守恒方程分析",
            "artifact_path": "02_physical_process/report.md",
        },
        {
            "id": "ev-of-code-map",
            "kind": "document",
            "source_origin": "source_analysis",
            "locator": "03_code_analysis/physical_mapping.md",
            "scope": "DrivAer 物理阶段与 OpenFOAM simpleFoam/UEqn/pEqn/lduMatrix 映射",
            "artifact_path": "03_code_analysis/physical_mapping.md",
        },
    ]
    for sid, rel, s_ln, e_ln, sym in core_sources:
        full_p = src_root / rel
        src_records.append({
            "id": sid,
            "path": rel,
            "start_line": s_ln,
            "end_line": e_ln,
            "sha256": _file_sha256(full_p),
            "symbol": sym,
        })
        ev_records.append({
            "id": f"ev-{sid}",
            "kind": "source",
            "source_origin": "source_analysis",
            "locator": f"{rel}:{s_ln}-{e_ln}",
            "scope": f"OpenFOAM DrivAer 核心源码段落 {sym}",
            "source_ref": sid,
        })

    phys_nodes = [
        {
            "id": "nose-stagnation",
            "kind": "physical",
            "label": "01 车头减速与分流（滞止区）",
            "description": "迎风面外部气流减速、动压转静压形成滞止区高压并向车顶、车底和两侧分流；源码由 UEqn.H 动量平衡、pEqn.H 连续性压力校正与 calc_cp 共同呈现。",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-of-phys-report", "ev-src-of-ueqn", "ev-src-of-peqn"],
            "source_refs": ["src-of-ueqn", "src-of-peqn"],
        },
        {
            "id": "surface-flow",
            "kind": "physical",
            "label": "02 沿车身绕行与边界层",
            "description": "外层气流随车身转弯加速/减速，近壁受黏性拖慢形成边界层并产生表面摩擦；源码通过 UEqn.H 的 turbulence->divDevReff(U) 与 SST 更新体现。",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-of-phys-report", "ev-src-of-ueqn", "ev-src-of-simplefoam-loop"],
            "source_refs": ["src-of-ueqn", "src-of-simplefoam-loop"],
        },
        {
            "id": "rear-separation",
            "kind": "physical",
            "label": "03 后窗逆压梯度与气流分离",
            "description": "车顶过渡至斜后窗时压力沿程回升（dP/ds > 0），低动量近壁气流减速、离壁甚至形成局部回流与再贴附；由全域动量/压力通量耦合与 SST 湍流模型共同求得。",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-of-phys-report", "ev-src-of-peqn", "ev-src-of-simplefoam-loop"],
            "source_refs": ["src-of-peqn", "src-of-simplefoam-loop"],
        },
        {
            "id": "wake",
            "kind": "physical",
            "label": "04 车后尾流混合与风阻汇总",
            "description": "车后慢流与外围快流混合并出现局部回流；尾板低压与车头高压及车身剪切经 forceCoeffsAll 投影汇总得到整车风阻系数 Cd。",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-of-phys-report", "ev-of-code-map"],
            "source_refs": ["src-of-simplefoam-loop"],
        },
        {
            "id": "alg-simplec-loop",
            "kind": "algorithm",
            "label": "SIMPLEC 压力-速度耦合迭代（200 步）",
            "description": "每轮外层步顺序执行：动量预测（UEqn.H, smoothSolver Ux/Uy/Uz）→ 压力与通量校正（pEqn.H, consistent yes, GAMG）→ SST 湍流更新（omega → k → nut）。",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-of-code-map", "ev-src-of-simplefoam-loop", "ev-src-of-ueqn", "ev-src-of-peqn"],
            "source_refs": ["src-of-simplefoam-loop", "src-of-ueqn", "src-of-peqn"],
        },
        {
            "id": "alg-ldu-spmv",
            "kind": "algorithm",
            "label": "LDU 稀疏矩阵向量乘与非阻塞 Halo 通信",
            "description": "lduMatrix::Amul/Tmul 先调用 initMatrixInterfaces 发起邻居 MPI 非阻塞交换，再执行本地内部单元（hasLowerCSR）或面循环 SpMV，最后 updateMatrixInterfaces 完成边界累加。",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-src-of-ldu-amul"],
            "source_refs": ["src-of-ldu-amul"],
        },
    ]

    # Link existing scanned code nodes to DrivAer physical/algorithm nodes
    code_by_sym = {
        (n.get("extensions") or {}).get("symbol"): n["id"]
        for n in data.get("nodes", [])
        if n.get("kind") == "code"
    }
    impl_edges = [
        {"id": "edge-simplec-nose", "from": "alg-simplec-loop", "to": "nose-stagnation", "relation": "implements", "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis", "evidence_ids": ["ev-of-code-map"]},
        {"id": "edge-simplec-surface", "from": "alg-simplec-loop", "to": "surface-flow", "relation": "implements", "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis", "evidence_ids": ["ev-of-code-map"]},
        {"id": "edge-simplec-rear", "from": "alg-simplec-loop", "to": "rear-separation", "relation": "implements", "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis", "evidence_ids": ["ev-of-code-map"]},
        {"id": "edge-simplec-wake", "from": "alg-simplec-loop", "to": "wake", "relation": "implements", "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis", "evidence_ids": ["ev-of-code-map"]},
        {"id": "edge-spmv-simplec", "from": "alg-ldu-spmv", "to": "alg-simplec-loop", "relation": "implements", "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis", "evidence_ids": ["ev-src-of-ldu-amul"]},
    ]
    if "main" in code_by_sym:
        impl_edges.append({"id": "edge-main-simplec", "from": code_by_sym["main"], "to": "alg-simplec-loop", "relation": "implements", "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis", "evidence_ids": ["ev-src-of-simplefoam-loop"]})
    if "Foam::lduMatrix::Amul" in code_by_sym:
        impl_edges.append({"id": "edge-amul-spmv", "from": code_by_sym["Foam::lduMatrix::Amul"], "to": "alg-ldu-spmv", "relation": "implements", "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis", "evidence_ids": ["ev-src-of-ldu-amul"]})

    # Convert SciSim-Opt's exact polygon hotspots.json into Schema v2.0 visual_canvas!
    hs_raw = load_analysis(hotspots_file)
    observe_map = {
        "nose-stagnation": "对照车头附近的速度矢量和车身静压，找迎面减速、局部高压以及气流转向的位置。",
        "surface-flow": "从车顶或侧面沿法向向空气中取线，看速度从壁面升到外层的剖面并与壁面剪切对应。",
        "rear-separation": "比较后窗中央与偏离中央的速度矢量切面和沿壁剪切方向，区分后窗回流与更下游尾流。",
        "wake": "用沿来流方向的速度分量 Ux < 0 识别回流，再检查车尾各分区的表面压力与受力贡献。",
    }
    canvas_hotspots = []
    for item in hs_raw.get("hotspots", []):
        sid = item["stage_id"]
        canvas_hotspots.append({
            "id": f"hs-{sid}",
            "label": item["label"],
            "target_id": sid,
            "shape": item.get("shape", "polygon"),
            "points": item["points"],
            "marker": item.get("marker"),
            "observe": observe_map.get(sid, ""),
            "target_url": f"02_physical_process/{item.get('target', 'interactive.html')}",
        })

    # Add semantic CFD field data objects (honestly separating theoretical footprint vs null unprobed traffic!)
    cfd_data_objects = [
        {
            "id": "data-drivaer-U",
            "label": "速度体场 U (volVectorField, 21.3M 单元)",
            "meaning": "单元中心三维平均速度向量（m/s），在 UEqn.H 预测并在 pEqn.H:47 校正",
            "dtype": "volVectorField (3 × float64)",
            "shape": ["21,303,139 cells", "3"],
            "ownership": "576 MPI Ranks 区域分解（均摊 ~36,985 cells/rank）",
            "memory_layout": "AoS",
            "size_bytes_expr": "21303139 * 3 * 8 ≈ 511.28 MB",
            "parallel_distribution": "MPI domain decomposition (576 ranks)",
            "comm_pattern": "lduInterfaceField non-blocking halo + solver Allreduce",
            "theoretical_bytes": 511275336.0,
            "instrumented_bytes": None,
            "instrumented_bytes_status": "not_probed",
            "measured_traffic_bytes": None,
            "measured_traffic_status": "not_probed",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-src-of-createfields", "ev-src-of-ueqn", "ev-src-of-peqn"],
            "source_refs": ["src-of-createfields", "src-of-ueqn", "src-of-peqn"],
            "lifetime": "常驻整个 200 步 SIMPLEC 外层循环",
        },
        {
            "id": "data-drivaer-p",
            "label": "运动学压力体场 p (volScalarField, 21.3M 单元)",
            "meaning": "单元中心运动学压力 p = P/rho（m²/s²），由 GAMG 在 pEqn.H:33 求解",
            "dtype": "volScalarField (float64)",
            "shape": ["21,303,139 cells"],
            "ownership": "576 MPI Ranks 区域分解",
            "memory_layout": "contiguous_1d",
            "size_bytes_expr": "21303139 * 8 ≈ 170.43 MB",
            "parallel_distribution": "MPI domain decomposition (576 ranks)",
            "comm_pattern": "GAMG multi-level halo + coarse-grid MPI_Allreduce",
            "theoretical_bytes": 170425112.0,
            "instrumented_bytes": None,
            "instrumented_bytes_status": "not_probed",
            "measured_traffic_bytes": None,
            "measured_traffic_status": "not_probed",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-src-of-createfields", "ev-src-of-peqn"],
            "source_refs": ["src-of-createfields", "src-of-peqn"],
            "lifetime": "常驻整个 200 步 SIMPLEC 外层循环",
        },
        {
            "id": "data-drivaer-phi",
            "label": "面体积通量场 phi (surfaceScalarField)",
            "meaning": "公共网格面上的有向体积通量（m³/s），在 pEqn.H:37 写回并驱动动量对流项",
            "dtype": "surfaceScalarField (float64)",
            "shape": ["nFaces (internal + boundary)"],
            "ownership": "576 MPI Ranks（含处理器边界面）",
            "memory_layout": "contiguous_1d",
            "parallel_distribution": "MPI domain decomposition (576 ranks)",
            "comm_pattern": "processor patch flux exchange",
            "theoretical_bytes": None,
            "instrumented_bytes": None,
            "instrumented_bytes_status": "not_probed",
            "measured_traffic_bytes": None,
            "measured_traffic_status": "not_probed",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": ["ev-src-of-ueqn", "ev-src-of-peqn"],
            "source_refs": ["src-of-ueqn", "src-of-peqn"],
            "lifetime": "常驻整个 200 步 SIMPLEC 外层循环",
        },
    ]

    # Register core DrivAer source spans BEFORE record_numerical_model so all source_refs validate cleanly
    pre_merged = merge_analysis(load_analysis(ap), {"sources": src_records}, source_root=src_root, update_existing=True)
    atomic_write_json(ap, pre_merged)

    # Merge numerical model, sources, visual_canvas, data_objects, and honest gaps
    record_numerical_model(
        analysis_dir,
        {
            "evidence": ev_records,
            "nodes": phys_nodes,
            "edges": impl_edges,
            "numerical_model": {
                "summary": "稳态不可压缩 RANS + k-omega SST，采用有限体积法（FVM）与 SIMPLEC（consistent yes）压力-速度耦合迭代，21,303,139 单元、576 MPI 进程运行 200 步。",
                "governing_equations": [
                    {"name": "连续方程", "expression": "sum_f phi_f = 0", "meaning": "每个多面体控制体净通量守恒"},
                    {"name": "动量方程", "expression": "fvm::div(phi, U) + turbulence->divDevReff(U) == -fvc::grad(p)", "meaning": "UEqn.H 动量预测"},
                    {"name": "压力泊松方程", "expression": "fvm::laplacian(rAtU(), p) == fvc::div(phiHbyA)", "meaning": "pEqn.H GAMG 压力与通量校正"},
                ],
                "discretization_methods": ["有限体积法 (FVM, 多面体控制体)", "SIMPLEC (consistent yes)", "GAMG + symGaussSeidel", "k-omega SST"],
                "solvers": [
                    {"field": "U, k, omega", "solver": "smoothSolver", "smoother": "symGaussSeidel", "tolerance": "1e-4"},
                    {"field": "p", "solver": "GAMG", "smoother": "symGaussSeidel", "tolerance": "1e-8", "post_sweeps": 2},
                ],
                "iteration_hierarchy": [
                    {"level": "外层稳态循环", "description": "while (simple.loop()) 执行 Time = 1..200（归档无提前收敛退出）"},
                    {"level": "单步内方程顺序", "description": "Ux -> Uy -> Uz (smoothSolver) -> p (GAMG, 第1步45内迭代) -> omega -> k (smoothSolver)"},
                    {"level": "线性代数内核", "description": "lduMatrix::Amul / Tmul / residual（非阻塞 halo 重叠本地 SpMV）"},
                ],
                "phase_ids": ["nose-stagnation", "surface-flow", "rear-separation", "wake", "alg-simplec-loop", "alg-ldu-spmv"],
                "evidence_ids": ["ev-of-phys-report", "ev-of-code-map", "ev-drivaer-ref-readme"],
            },
        },
    )

    data = load_analysis(ap)
    now_iso = _now_iso()
    patch = {
        "sources": src_records,
        "data_objects": cfd_data_objects,
        "visual_canvas": {
            "image_path": "02_physical_process/overview.png",
            "caption": "DrivAer 三厢车外部绕流概念总览（来自模块 02 hotspots.json 的 4 处多边形热区与编号标记）。",
            "alt": "三厢车朝左，蓝色来流分流绕过车顶与车底，琥珀色线在后窗离壁，淡蓝色尾流位于车尾下游。",
            "hotspots": canvas_hotspots,
        },
        "extensions": {
            "execution_diagram": "03_code_analysis/execution_overview.png",
            "dataflow_diagram": "04_data_parallelism/dataflow_overview.jpg",
            "stage_images": {
                "rear-separation": "02_physical_process/detail_01.png",
                "min-unit": "02_physical_process/detail_02.png",
            },
            "case_setup": _drivaer_case_setup(),
        },
        "gaps": [
            {
                "id": "gap-drivaer-target-perf",
                "stage": "performance",
                "probe_status": "not_probed",
                "description": "当前本地仓库仅含 DrivAer 求解器源码与历史运行摘录，缺少 21M 网格与 576 核集群原始计时/Profiling 日志。",
                "impact": "纯净基准 wall_time、阶段耗时占比、多 Rank 负载均衡与 Roofline 实测点均保持 null / insufficient_data。",
                "next_action": "在目标 Linux/MPI 集群运行 run_and_record.py、stage_instrument.py 与 ingest_perf.py 补采真实数据。",
            },
            {
                "id": "gap-drivaer-target-hw",
                "stage": "hardware_probing",
                "probe_status": "not_probed",
                "description": "尚未在目标 576 核计算节点执行硬件探测与 DGEMM/STREAM HBM 微基准。",
                "impact": "硬件实测算力、实际内存带宽与 Roofline 上界保持 null。",
                "next_action": "在目标节点运行 hardware_manager.py probe-env --is-target 与 ingest-benchmark。",
            },
        ],
        "analysis_status": {
            "background": {"status": "source_confirmed", "summary": "已完成 01 科学背景报告、三步概念分镜图与文献溯源（可配置联网渠道已启用）。", "updated_at": now_iso},
            "hardware_research": {"status": "unverified", "summary": "已知目标环境使用 576 MPI 进程与 HBM 绑定，具体芯片官方峰值规格待确认。", "updated_at": now_iso},
            "hardware_probing": {"status": "not_probed", "summary": "尚未在目标计算节点探测硬件与实测微基准（严格保持 null）。", "updated_at": now_iso},
            "dataflow": {"status": "source_confirmed", "summary": "已识别 U/p/phi 与 LDU 矩阵对象及非阻塞 halo 通信边界；插桩与硬件实测流量均保持 null。", "updated_at": now_iso},
            "performance": {"status": "not_probed", "summary": "已整理 576 核 200 步求解序列与三档 Profiling 采集方案，实测耗时待目标机补采。", "updated_at": now_iso},
            "roofline": {"status": "insufficient_data", "summary": "缺少目标节点实测硬件上界与程序硬件 DRAM 流量，按契约不生成 Roofline 实测点。", "updated_at": now_iso},
        },
    }
    merged = merge_analysis(data, patch, source_root=src_root, update_existing=True)
    errors = validate(merged, src_root)
    if errors:
        raise ValueError("DrivAer analysis.json failed validation:\n" + "\n".join(errors))
    atomic_write_json(ap, merged)

    # 5. Populate evidence-bounded optimization ideas into the Idea Pool
    add_idea(
        analysis_dir,
        "优化 lduMatrix::Amul/Tmul 稀疏矩阵向量乘访存与循环结构",
        "核查 hasLowerCSR() 单元聚集路径与面分散写加路径在目标 CPU/HBM 上的带宽利用率，评估 SIMD 向量化与预取，保留非阻塞 halo 重叠（待实测验证假设）。",
        source_type="ai",
        author="SciSim-Opt",
        category="memory",
        priority="high",
        status="to_verify",
        target_region_ids=["alg-ldu-spmv"],
        target_source_refs=["src-of-ldu-amul"],
        target_data_objects=["data-drivaer-U", "data-drivaer-p"],
        source_refs=["analysis/06_optimization/optimization_recommendations.md"],
    )
    add_idea(
        analysis_dir,
        "排查 576 进程 GAMG 压力求解的多 Rank 负载不均与粗网格全局归约",
        "先用 OT4SC_PROBE_INIT_MPI 与 mpiP 区分计算负载不均与全局归约开销，再定向优化分区权重或赛题允许范围内的 GAMG 粗化策略（待实测验证假设）。",
        source_type="ai",
        author="SciSim-Opt",
        category="communication",
        priority="high",
        status="to_research",
        target_region_ids=["alg-simplec-loop", "rear-separation"],
        target_source_refs=["src-of-peqn"],
        target_data_objects=["data-drivaer-p"],
        source_refs=["analysis/06_optimization/optimization_recommendations.md"],
    )
    add_idea(
        analysis_dir,
        "评估 SIMPLEC 校正阶段临时体场（rAU/rAtU/HbyA）复用与算子融合",
        "在 2130 万单元规模下排查 pEqn.H 临时场瞬态 HBM 流量与分配开销，确保与 consistent yes 数学等价（待实测验证假设）。",
        source_type="ai",
        author="SciSim-Opt",
        category="memory",
        priority="medium",
        status="to_research",
        target_region_ids=["alg-simplec-loop"],
        target_source_refs=["src-of-peqn", "src-of-ueqn"],
        target_data_objects=["data-drivaer-U", "data-drivaer-p", "data-drivaer-phi"],
        source_refs=["analysis/06_optimization/optimization_recommendations.md"],
    )

    # 6. Run honest Roofline check (must stay insufficient_data!)
    analyze_performance_model(analysis_dir)

    # 7. Create immutable 0o444 read-only native baseline snapshot for DrivAer submission
    if include_snapshot:
        snap_target = repo / "versions" / "native" / "V0-drivaer-native"
        if snap_target.exists():
            _unlock_and_remove(snap_target)
        create_snapshot(
            analysis_dir,
            "V0-drivaer-native",
            "native",
            src_root,
            description="OpenFOAM v2606 DrivAer 固定提交基线（95f0c8fd，0o444 只读对象库不可变快照）",
        )

    # Final validation & incremental Workbench render
    final_data = load_analysis(ap)
    final_errors = validate(final_data, src_root)
    if final_errors:
        raise ValueError("Final DrivAer analysis.json validation failed:\n" + "\n".join(final_errors))

    cfg = load_project_config(analysis_dir)
    render_res = render_incremental(
        ap,
        analysis_dir / "workbench.html",
        source_root=src_root,
        asset_root=analysis_dir,
        project_config=cfg,
        overwrite=True,
    )
    return {
        "analysis": str(ap),
        "workbench": render_res["output"],
        "nodes": len(final_data["nodes"]),
        "sources": len(final_data["sources"]),
        "data_objects": len(final_data["data_objects"]),
        "ideas": len(final_data.get("optimization_ideas", [])),
        "versions": len(final_data.get("versions", [])),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--no-snapshot", action="store_true", help="Skip creating versions/native snapshot")
    args = parser.parse_args()
    res = build_drivaer_workbench(args.repo_root, include_snapshot=not args.no_snapshot)
    print(f"PASS: built DrivAer unified analysis & workbench -> {res}")


if __name__ == "__main__":
    main()
