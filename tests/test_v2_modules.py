"""Comprehensive tests for Tasks 05-19: hardware, AST/C code scan, dataflow, tracing, Roofline, idea pool, versions, experiments, workbench server, and full end-to-end minimal case."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from analysis_io import atomic_write_json, load_analysis
from analyze_code_and_dataflow import (
    record_numerical_model,
    scan_codebase,
    scan_dataflow,
    trace_python_execution,
)
from experiment_runner import (
    decide_experiment,
    reproduce_experiment,
    run_optimization_experiment,
    start_optimization,
)
from generate_problem_rules import generate_problem_rules
from hardware_manager import (
    ingest_hardware_benchmark,
    probe_hardware_environment,
    record_hardware_research,
)
from idea_pool import (
    add_idea,
    extract_ideas_from_document,
    find_similar_ideas,
    merge_similar_ideas,
    query_ideas,
    update_idea,
)
from init_project import initialize
from perf_model import analyze_performance_model
from project_config import load_project_config
from record_background import record_background
from render_viewer import render
from run_and_record import run_and_record
from validate_analysis import validate
from version_manager import (
    compare_versions,
    create_snapshot,
    fork_version,
    inspect_version,
    restore_version,
    verify_version_integrity,
)
from workbench_server import create_server, dispatch_request


class V2ModulesAndE2ETests(unittest.TestCase):
    def test_19_04_hardware_research_probing_and_benchmark_separation(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "hw-proj"
            (proj / "src").mkdir(parents=True)
            ap = initialize(proj / "analysis", "HW Test", project_root=proj)

            res_payload = {
                "evidence": [{
                    "id": "ev-hw-doc", "kind": "document", "source_origin": "official_doc",
                    "locator": "Intel Xeon Datasheet Rev 2.1", "scope": "CPU 官方规格与 AVX-512 手册",
                }],
                "target_platform": {"name": "Dual-Socket Xeon Node", "model": "Xeon 8468", "vendor": "Intel", "architecture": "x86_64 Sapphire Rapids"},
                "research": [
                    {
                        "id": "hw-res-peak", "component": "cpu", "category": "theoretical_perf",
                        "name": "CPU 官方峰值算力 (FP64)", "value": 3072.0, "unit": "GFLOP/s",
                        "model": "Xeon 8468", "doc_version": "Rev 2.1", "conditions": "AVX-512 FMA all-core",
                        "probe_status": "source_confirmed", "source_origin": "official_doc", "evidence_ids": ["ev-hw-doc"],
                    },
                    {
                        "id": "hw-res-amx", "component": "cpu", "category": "special_feature",
                        "name": "AVX-512 / AMX 矩阵加速单元", "value": "supported", "unit": None,
                        "model": "Xeon 8468", "doc_version": "Rev 2.1", "conditions": "需编译开启 -march=sapphirerapids",
                        "probe_status": "source_confirmed", "source_origin": "official_doc", "evidence_ids": ["ev-hw-doc"],
                    },
                    {
                        "id": "hw-res-net-unv", "component": "interconnect", "category": "interconnect",
                        "name": "集群互连拓扑", "value": None, "unit": None,
                        "probe_status": "unverified", "source_origin": "official_doc", "evidence_ids": [],
                    },
                ],
            }
            _, rep = record_hardware_research(proj / "analysis", res_payload, generate_diagram=True, extract_ideas=True)
            self.assertTrue(rep.is_file())
            self.assertTrue((proj / "analysis/07_hardware/research/hardware_architecture.svg").is_file())

            # Real local environment probe (dev host -> is_target_env=False)
            _, log_file = probe_hardware_environment(proj / "analysis", target_platform_name="Dual-Socket Xeon Node", is_target_env=False)
            self.assertTrue(log_file.is_file())

            data = load_analysis(ap)
            self.assertEqual(validate(data), [])
            self.assertFalse(data["hardware"]["environment_identity"]["is_target_environment"])
            # Extracted hardware optimization idea must be in optimization_ideas
            self.assertTrue(any(i.get("source_type") == "hardware" for i in data["optimization_ideas"]))
            # Unprobed benchmarks must have value=None
            unprobed_benches = [p for p in data["hardware"]["probing"] if p["probe_status"] == "not_probed"]
            self.assertGreaterEqual(len(unprobed_benches), 3)
            self.assertTrue(all(p["value"] is None for p in unprobed_benches))

            # Ingest real hardware benchmarks
            bench_payload = {
                "host": "compute-node-01", "node": "compute-node-01", "command": "stream + dgemm",
                "benchmarks": [
                    {"id": "bench-fp64", "component": "cpu", "category": "compute_bench", "name": "CPU 实测算力", "value": 2100.0, "unit": "GFLOP/s", "precision": "FP64"},
                    {"id": "bench-bw", "component": "memory", "category": "bandwidth_bench", "name": "实际内存带宽", "value": 300.0, "unit": "GB/s", "memory_level": "DRAM"},
                ],
            }
            ingest_hardware_benchmark(proj / "analysis", bench_payload)
            updated = load_analysis(ap)
            self.assertEqual(validate(updated), [])
            self.assertEqual(updated["hardware"]["roofline"]["measured_peak_gflops"], 2100.0)
            self.assertEqual(updated["hardware"]["roofline"]["measured_bandwidth_gbs"], 300.0)

    def test_19_05_06_code_dataflow_numerical_and_python_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "code-proj"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "solver.py").write_text(
                "def step(u, rhs):\n"
                "    out = [0.0] * len(u)\n"
                "    for i in range(1, len(u) - 1):\n"
                "        out[i] = 0.5 * (u[i - 1] + u[i + 1] + rhs[i])\n"
                "    return out\n\n"
                "def unused_helper(x):\n"
                "    return x\n\n"
                "def main():\n"
                "    u = [0.0] * 12\n"
                "    rhs = [1.0] * 12\n"
                "    for _ in range(5):\n"
                "        u = step(u, rhs)\n"
                "    print(round(sum(u), 6))\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n",
                encoding="utf-8",
            )
            (src / "kernel.c").write_text(
                "#include <omp.h>\n"
                "void stencil_omp(double *a, int n) {\n"
                "  #pragma omp parallel for\n"
                "  for (int i = 1; i < n - 1; i++) { a[i] = a[i] * 0.5; }\n"
                "}\n",
                encoding="utf-8",
            )
            ap = initialize(proj / "analysis", "Code & Trace Case", project_root=proj)

            code_sum = scan_codebase(proj / "analysis")
            self.assertIn("python", code_sum["languages"])
            self.assertIn("c", code_sum["languages"])
            self.assertIn("openmp", code_sum["parallel_features"])
            self.assertGreaterEqual(code_sum["function_count"], 4)

            df_sum = scan_dataflow(proj / "analysis")
            self.assertGreaterEqual(df_sum["data_object_count"], 2)

            trace_res = trace_python_execution(proj / "analysis", "run-trace-1", src / "solver.py")
            self.assertEqual(trace_res["probe_status"], "probed")
            counts = {x["symbol"]: x["count"] for x in trace_res["iteration_counts"]}
            self.assertEqual(counts.get("step"), 5)
            self.assertNotIn("unused_helper", counts)

            data = load_analysis(ap)
            self.assertEqual(validate(data, src), [])
            # Dataflow measured traffic must stay null (not_probed)
            for dobj in data["data_objects"]:
                self.assertIsNone(dobj["measured_traffic_bytes"])
                self.assertEqual(dobj["measured_traffic_status"], "not_probed")

    def test_19_07_honest_roofline_and_bottleneck_to_ideas(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "roof-proj"
            (proj / "src").mkdir(parents=True)
            ap = initialize(proj / "analysis", "Roofline Case", project_root=proj)

            # Without measured FLOP/Byte/HW bounds -> MUST stay insufficient_data!
            res1 = analyze_performance_model(proj / "analysis")
            self.assertEqual(res1["roofline"]["status"], "insufficient_data")
            self.assertIsNone(res1["roofline"]["bound_classification"])

            # Now provide real measured hardware bounds + real measured app FLOP/Bytes/time
            ingest_hardware_benchmark(proj / "analysis", {
                "benchmarks": [
                    {"id": "b-peak", "component": "cpu", "category": "compute_bench", "name": "CPU 实测算力", "value": 1000.0, "unit": "GFLOP/s", "precision": "FP64"},
                    {"id": "b-bw", "component": "memory", "category": "bandwidth_bench", "name": "实际内存带宽", "value": 200.0, "unit": "GB/s", "memory_level": "DRAM"},
                ],
            })
            data = load_analysis(ap)
            data["runs"].append({
                "id": "run-r1", "status": "observed", "source_revision": "v1", "command": "./solver",
                "working_directory": ".", "input_hash": None, "environment": {}, "correctness": "pass", "run_track": "profiling",
            })
            data["evidence"].append({
                "id": "ev-r1", "kind": "measurement", "source_origin": "actual_probe",
                "locator": "performance/run-r1/likwid.txt", "scope": "likwid", "run_id": "run-r1",
            })
            data["metrics"].extend([
                {"id": "m-flops", "run_id": "run-r1", "region_id": None, "name": "flops", "value": 1e11, "unit": "FLOP", "scope": "whole", "method": "likwid", "quality": "measured", "source_origin": "actual_probe", "evidence_ids": ["ev-r1"]},
                {"id": "m-bytes", "run_id": "run-r1", "region_id": None, "name": "dram_bytes", "value": 1e11, "unit": "B", "scope": "whole", "method": "likwid", "quality": "measured", "source_origin": "actual_probe", "evidence_ids": ["ev-r1"]},
                {"id": "m-time", "run_id": "run-r1", "region_id": None, "name": "wall_time", "value": 1.0, "unit": "s", "scope": "whole", "method": "timer", "quality": "measured", "source_origin": "actual_probe", "evidence_ids": ["ev-r1"]},
            ])
            atomic_write_json(ap, data)

            res2 = analyze_performance_model(proj / "analysis", run_id="run-r1", push_to_ideas=True)
            self.assertEqual(res2["roofline"]["status"], "measured")
            self.assertEqual(res2["roofline"]["app_arithmetic_intensity"], 1.0)
            self.assertEqual(res2["roofline"]["app_gflops"], 100.0)
            self.assertEqual(res2["roofline"]["ridge_point_measured"], 5.0)
            self.assertEqual(res2["roofline"]["bound_classification"], "memory_bound")
            self.assertGreaterEqual(res2["ideas_pushed"], 1)
            self.assertEqual(validate(load_analysis(ap)), [])

    def test_19_08_idea_pool_crud_extract_dedup_merge_and_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "idea-proj"
            (proj / "src").mkdir(parents=True)
            ap = initialize(proj / "analysis", "Idea Pool Case", project_root=proj)

            i1 = add_idea(proj / "analysis", "SIMD 向量化内层循环", "使用 AVX-512 向量化主循环提高算力吞吐", source_type="user", category="compute", priority="high")
            i2 = add_idea(proj / "analysis", "SIMD 向量化主计算循环", "通过 AVX-512 向量化主循环提升浮点吞吐", source_type="ai", category="compute", priority="medium")
            self.assertIn("假设", i1["expected_effect"])

            doc = proj / "guide.md"
            doc.write_text("# 优化指南\n- 建议使用 AoS 转 SoA 数据布局提升缓存命中率。\n- 使用非阻塞 MPI 通信重叠计算。\n", encoding="utf-8")
            extracted = extract_ideas_from_document(proj / "analysis", doc)
            self.assertEqual(len(extracted), 2)

            pairs = find_similar_ideas(proj / "analysis", threshold=0.45)
            self.assertTrue(any({p["idea_a"], p["idea_b"]} == {i1["id"], i2["id"]} for p in pairs))

            merged_idea = merge_similar_ideas(proj / "analysis", i1["id"], i2["id"])
            self.assertIn(i2["id"], merged_idea["notes"])

            update_idea(proj / "analysis", i1["id"], status="to_verify", user_decision="accepted")
            queried = query_ideas(proj / "analysis", category="compute", status="to_verify")
            self.assertEqual(len(queried), 1)
            self.assertEqual(queried[0]["id"], i1["id"])
            self.assertEqual(validate(load_analysis(ap)), [])

    def test_19_09_to_12_versions_snapshots_restore_fork_and_5d_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "ver-proj"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "app.py").write_text("def calc(n):\n    return sum(i for i in range(n))\n", encoding="utf-8")
            ap = initialize(proj / "analysis", "Version Case", project_root=proj)

            v0 = create_snapshot(proj / "analysis", "V0-native", "native", src, description="原始基线")
            self.assertEqual(verify_version_integrity(proj / "analysis", "V0-native")["integrity_status"], "verified")

            # Fork two independent optimization branches from V0-native
            b1 = fork_version(proj / "analysis", "V0-native", "V1-branch-a", role="experimental", description="路线 A")
            b2 = fork_version(proj / "analysis", "V0-native", "V1-branch-b", role="experimental", description="路线 B")
            self.assertTrue(Path(b1["branch_work_dir"]).is_dir())
            self.assertTrue(Path(b2["branch_work_dir"]).is_dir())

            # Modify branch A and snapshot V2-A
            (Path(b1["branch_work_dir"]) / "app.py").write_text("def calc(n):\n    return n * (n - 1) // 2\n", encoding="utf-8")
            create_snapshot(proj / "analysis", "V2-A", "experimental", b1["branch_work_dir"], parent_version_id="V1-branch-a", description="闭式求和")

            # Non-destructive restore refuses overwriting source_root
            with self.assertRaises(ValueError):
                restore_version(proj / "analysis", "V0-native", src, reason="should block")

            restore_target = Path(tmp) / "restored-v0"
            rst = restore_version(proj / "analysis", "V0-native", restore_target, reason="验证历史版本恢复")
            self.assertTrue((Path(rst["restored_dir"]) / "app.py").is_file())

            # 5-dimension compare V0-native vs V2-A
            cmp_res = compare_versions(proj / "analysis", "V0-native", "V2-A")
            self.assertIn("app.py", cmp_res["source_diff"]["modified"])
            self.assertIn("n * (n - 1) // 2", cmp_res["source_diff"]["unified_diff"])
            self.assertFalse(cmp_res["performance_diff"]["comparable"])
            self.assertIsNone(cmp_res["performance_diff"]["speedup"])
            self.assertEqual(validate(load_analysis(ap)), [])

    def test_19_13_14_full_end_to_end_minimal_case_and_workbench_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "jacobi-e2e"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "solver.py").write_text(
                "import sys\n"
                "def jacobi_step(u, rhs, h):\n"
                "    out = [0.0] * len(u)\n"
                "    hh = h * h\n"
                "    for i in range(1, len(u) - 1):\n"
                "        out[i] = 0.5 * (u[i - 1] + u[i + 1] + hh * rhs[i])\n"
                "    return out\n\n"
                "def main():\n"
                "    n = 120\n"
                "    u = [0.0] * n\n"
                "    rhs = [1.0] * n\n"
                "    for _ in range(40):\n"
                "        u = jacobi_step(u, rhs, 1.0 / n)\n"
                "    with open('out.txt', 'w') as f:\n"
                "        f.write(f'{sum(u):.8f}\\n')\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n",
                encoding="utf-8",
            )
            (src / "verify.py").write_text(
                "val = float(open('out.txt').read().strip())\n"
                "assert val > 0.0, f'bad value: {val}'\n",
                encoding="utf-8",
            )
            prob = proj / "problem.md"
            prob.write_text("# 1D Poisson Jacobi 赛题\n允许修改 solver.py，禁止降精度。\n", encoding="utf-8")

            # 1. Intake + unified project.config.json + problem rules
            ap = initialize(proj / "analysis", "1D Poisson Jacobi E2E", project_root=proj, source_revision="rev-e2e-0")
            generate_problem_rules(
                proj / "analysis", prob, series="custom", task_type="scientific_app",
                allow_source_modification=True, allow_mixed_precision=False,
            )

            # 2. Background + schematic SVG
            record_background(proj / "analysis", {
                "evidence": [{"id": "ev-bg-e2e", "kind": "document", "source_origin": "official_doc", "locator": "problem.md", "scope": "一维泊松方程背景"}],
                "background": {
                    "online_research_status": "source_confirmed",
                    "subject": {"title": "一维稳态泊松方程 Jacobi 求解", "domain": "数值偏微分方程", "summary": "求解一维恒定源项下的稳态场分布。", "evidence_ids": ["ev-bg-e2e"]},
                    "real_world_context": {"summary": "一维杆件稳态热传导温度分布。", "why_compute": "示范迭代松弛法求解离散线性系统。", "applications": ["热传导教学与基准"], "evidence_ids": ["ev-bg-e2e"]},
                    "physical_model": {"summary": "热扩散与源项平衡。", "quantities": [{"symbol": "u", "name": "温度场", "unit": "K", "meaning": "一维节点温度"}], "evidence_ids": ["ev-bg-e2e"]},
                    "mathematical_model": {"summary": "二阶常微分边界值问题。", "governing_equations": [{"name": "1D Poisson", "expression": "-u'' = f", "meaning": "扩散平衡"}], "evidence_ids": ["ev-bg-e2e"]},
                },
            }, generate_schematic=True)

            # 3. Hardware probe + static code & dataflow + numerical model + dynamic trace
            probe_hardware_environment(proj / "analysis", target_platform_name="Local E2E Host", is_target_env=True)
            scan_codebase(proj / "analysis")
            scan_dataflow(proj / "analysis")
            record_numerical_model(proj / "analysis", {
                "evidence": [{"id": "ev-num-e2e", "kind": "document", "source_origin": "source_analysis", "locator": "src/solver.py", "scope": "Jacobi 离散模型"}],
                "nodes": [{"id": "phys-poisson", "kind": "physical", "label": "一维泊松稳态求解", "status": "observed", "probe_status": "source_confirmed", "evidence_ids": ["ev-num-e2e"], "source_refs": []}],
                "edges": [{"id": "edge-impl-jacobi", "from": "code-solver-jacobi_step", "to": "phys-poisson", "relation": "implements", "status": "observed", "evidence_ids": ["ev-num-e2e"]}],
                "numerical_model": {"summary": "中心差分 + Jacobi 迭代", "discretization_methods": ["有限差分"], "phase_ids": ["phys-poisson"], "evidence_ids": ["ev-num-e2e"]},
            })
            trace_python_execution(proj / "analysis", "run-trace-e2e", src / "solver.py")

            # 4. Native snapshot & clean baseline run
            create_snapshot(proj / "analysis", "V0-e2e", "native", src, description="E2E 原始基线")
            run_and_record(
                proj / "analysis", "run-base-clean", [sys.executable, "solver.py"], src,
                version_role="native", run_track="clean_benchmark", repeats=2,
                check_command=f'"{sys.executable}" verify.py',
            )

            # 5. Idea Pool -> Controlled Optimization -> Run -> User Accept -> Reproduce
            idea = add_idea(proj / "analysis", "减少列表反复分配（双缓冲）", "复用两个缓冲区避免每步迭代新建列表", source_type="ai", category="memory", priority="high", applicable_versions=["V0-e2e"])
            started = start_optimization(proj / "analysis", "exp-e2e-01", "V0-e2e", "双缓冲减少每步列表分配", idea_id=idea["id"])
            cand_dir = Path(started["work_dir"])
            (cand_dir / "solver.py").write_text(
                "def main():\n"
                "    n = 120\n"
                "    u = [0.0] * n\n"
                "    buf = [0.0] * n\n"
                "    c = 0.5 / (n * n)\n"
                "    for _ in range(40):\n"
                "        for i in range(1, n - 1):\n"
                "            buf[i] = 0.5 * (u[i - 1] + u[i + 1]) + c\n"
                "        u, buf = buf, u\n"
                "    with open('out.txt', 'w') as f:\n"
                "        f.write(f'{sum(u):.8f}\\n')\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n",
                encoding="utf-8",
            )
            exp_res = run_optimization_experiment(
                proj / "analysis", "exp-e2e-01", "run-base-clean", "run-cand-clean", cand_dir,
                [sys.executable, "solver.py"], check_command=f'"{sys.executable}" verify.py', repeats=2,
            )
            self.assertEqual(exp_res["correctness"], "pass")
            self.assertTrue((proj / "analysis/experiments/exp-e2e-01/EXPERIMENT_REPORT.md").is_file())

            dec_res = decide_experiment(proj / "analysis", "exp-e2e-01", "accepted", notes="验证正确且结构清晰，正式采用")
            self.assertIsNotNone(dec_res["promoted_version"])

            repro_res = reproduce_experiment(proj / "analysis", "exp-e2e-01", "run-repro-01", Path(tmp) / "repro-dir")
            self.assertEqual(repro_res["repro_run"]["correctness"], "pass")

            # 6. Render 12-view offline workbench & test live loopback HTTP workbench server
            final_data = load_analysis(ap)
            self.assertEqual(validate(final_data), [])
            cfg = load_project_config(proj / "analysis")
            html = render(final_data, source_root=src, asset_root=proj / "analysis", project_config=cfg)
            for marker in ("page-overview", "page-background", "page-hw-research", "page-hw-probing", "page-physical", "page-dual", "page-execution", "page-dataflow", "page-performance", "page-ideas", "page-experiments", "page-versions", "global-version", "global-stage"):
                self.assertIn(marker, html)

            # Verify server loopback guard & all workbench interactive write APIs
            with self.assertRaises(ValueError):
                create_server(proj / "analysis", host="0.0.0.0", port=0)

            code, ctype, raw = dispatch_request(proj / "analysis", "GET", "/", source_root=src, api_base="http://127.0.0.1:8765")
            self.assertEqual(code, 200)
            self.assertIn("text/html", ctype)
            self.assertIn("本地受控服务已连接", raw.decode("utf-8"))

            code, _, raw = dispatch_request(
                proj / "analysis", "POST", "/api/ideas/add",
                body={"title": "通过工作台新增思路", "hypothesis": "循环展开测试", "category": "compute"},
                source_root=src,
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])

            code, _, raw = dispatch_request(
                proj / "analysis", "POST", "/api/versions/compare",
                body={"ver_a": "V0-e2e", "ver_b": "ver-exp-e2e-01"},
                source_root=src,
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])

            code, _, raw = dispatch_request(proj / "analysis", "POST", "/api/rerender", source_root=src)
            self.assertEqual(code, 200)
            self.assertTrue(Path(json.loads(raw.decode("utf-8"))["output"]).is_file())


if __name__ == "__main__":
    unittest.main()
