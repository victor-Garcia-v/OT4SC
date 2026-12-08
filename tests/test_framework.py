"""Behavior checks for evidence integrity, source mappings, merge, packaging and standalone tools."""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from analysis_io import atomic_write_json, inspect_source, load_analysis, source_path
from generate_problem_rules import generate_problem_rules
from ingest_perf import ingest_perf
from init_project import initialize
from install_skills import install
from link_perf_opt import link_perf_and_optimization
from merge_analysis import merge_analysis
from migrate_analysis import migrate_v1_to_v2
from package_toolkit import build_zip
from project_config import (
    CONFIG_FILENAME,
    assert_safe_delete_target,
    assert_safe_write_target,
    build_project_config,
    load_project_config,
    validate_path_safety,
)
from record_background import record_background
from render_viewer import render, write_html
from run_and_record import run_and_record
from validate_analysis import validate


class FrameworkTests(unittest.TestCase):
    def setUp(self):
        self.example = ROOT / "example/minimal"
        self.data = load_analysis(self.example / "analysis.json")

    def test_initialization_is_honest_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "analysis-work"
            path = initialize(output, "测试项目")
            data = load_analysis(path)
            self.assertEqual(validate(data), [])
            self.assertEqual(data["runs"], [])
            with self.assertRaises(FileExistsError):
                initialize(output, "overwrite")
            self.assertEqual(load_analysis(path)["project"]["name"], "测试项目")

    def test_demo_source_mapping_and_numerical_step(self):
        self.assertEqual(validate(self.data, self.example), [])
        import importlib.util
        spec = importlib.util.spec_from_file_location("demo_jacobi", self.example / "src/jacobi.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = module.jacobi_step([0.0] * 5, [1.0] * 5, 0.25)
        self.assertEqual(result, [0.0, 0.03125, 0.03125, 0.03125, 0.0])

    def test_detects_duplicate_and_dangling_ids(self):
        self.data["nodes"].append(copy.deepcopy(self.data["nodes"][0]))
        self.data["edges"][0]["to"] = "missing-node"
        errors = validate(self.data)
        self.assertTrue(any("Duplicate entity" in error for error in errors))
        self.assertTrue(any("unknown reference" in error for error in errors))

    def test_static_evidence_cannot_prove_runtime_call(self):
        edge = self.data["edges"][0]
        edge["relation"] = "observed_call"
        edge["status"] = "observed"
        self.assertTrue(any("observed_call" in error for error in validate(self.data)))

    def test_observed_stage_requires_runtime_evidence(self):
        self.data["nodes"].append({
            "id": "stage-fake", "kind": "stage", "label": "伪造执行阶段",
            "status": "observed", "evidence_ids": ["ev-code"], "source_refs": ["src-jacobi"],
        })
        self.assertTrue(any("observed stage node" in error for error in validate(self.data)))

    def test_edge_endpoint_semantics(self):
        self.data["edges"].append({
            "id": "edge-bad-read", "from": "code-step", "to": "algorithm-jacobi",
            "relation": "reads", "status": "observed", "evidence_ids": ["ev-code"],
        })
        self.data["edges"].append({
            "id": "edge-bad-call", "from": "data-old", "to": "code-step",
            "relation": "possible_call", "status": "observed", "evidence_ids": ["ev-code"],
        })
        errors = validate(self.data)
        self.assertTrue(any("edge-bad-read" in error for error in errors))
        self.assertTrue(any("edge-bad-call" in error for error in errors))

    def test_measured_metric_cannot_use_planned_run_but_static_estimate_allows_null_run(self):
        self.data["runs"] = [{
            "id": "run-plan", "status": "planned", "source_revision": None,
            "command": "python src/jacobi.py", "working_directory": ".",
            "input_hash": None, "environment": {}, "correctness": "unknown",
        }]
        self.data["metrics"] = [{
            "id": "metric-fake", "run_id": "run-plan", "region_id": None,
            "name": "wall_time", "value": 1.0, "unit": "s", "scope": "whole run",
            "method": "not actually measured", "quality": "measured", "evidence_ids": ["ev-code"],
        }]
        self.assertTrue(any("measured metric" in error for error in validate(self.data)))

        self.data["runs"] = []
        self.data["metrics"] = [{
            "id": "metric-static-est", "run_id": None, "region_id": "code-step",
            "name": "flops_per_step", "value": 12.0, "unit": "FLOP", "scope": "inner loop",
            "method": "static operation count", "quality": "estimated", "evidence_ids": ["ev-code"],
        }]
        self.assertEqual(validate(self.data), [])

    def test_started_at_requires_valid_rfc3339_datetime(self):
        self.data["runs"] = [{
            "id": "run-bad-ts", "status": "observed", "source_revision": "v1",
            "command": "python src/jacobi.py", "working_directory": ".",
            "input_hash": None, "environment": {}, "correctness": "pass",
            "started_at": "NOT-A-DATE",
        }]
        self.assertTrue(any("started_at" in error for error in validate(self.data)))
        self.data["runs"][0]["started_at"] = "2026-12-04T02:40:00Z"
        self.assertEqual(validate(self.data), [])

    def test_rejects_secrets_in_environment_and_commands(self):
        self.data["project"]["environment"] = {"API_KEY": "real-secret-12345"}
        self.assertTrue(any("potential secret" in error for error in validate(self.data)))
        self.data["project"]["environment"] = {"API_KEY": "<redacted>"}
        self.assertEqual(validate(self.data), [])

    def test_rejects_unsupported_or_incomparable_improvement_claim(self):
        self.data["experiments"] = [{
            "id": "exp-fake", "change": "unmeasured change", "baseline_run_ids": [],
            "candidate_run_ids": [], "correctness": "unknown", "outcome": "improved", "evidence_ids": [],
        }]
        self.assertTrue(any("improved requires" in error for error in validate(self.data)))

        # Comparable check: different metric names between baseline and candidate must fail.
        self.data["runs"] = [
            {
                "id": "run-base", "status": "observed", "source_revision": "v1",
                "command": "python src/jacobi.py", "working_directory": ".",
                "input_hash": None, "environment": {}, "correctness": "pass",
            },
            {
                "id": "run-cand", "status": "observed", "source_revision": "v2",
                "command": "python src/jacobi.py", "working_directory": ".",
                "input_hash": None, "environment": {}, "correctness": "pass",
            },
        ]
        self.data["evidence"].extend([
            {"id": "ev-m-base", "kind": "measurement", "locator": "runs/base/log", "scope": "base", "run_id": "run-base"},
            {"id": "ev-m-cand", "kind": "measurement", "locator": "runs/cand/log", "scope": "cand", "run_id": "run-cand"},
        ])
        self.data["metrics"] = [
            {
                "id": "m-base", "run_id": "run-base", "region_id": None, "name": "wall_time",
                "value": 1.0, "unit": "s", "scope": "whole", "method": "timer",
                "quality": "measured", "evidence_ids": ["ev-m-base"],
            },
            {
                "id": "m-cand", "run_id": "run-cand", "region_id": None, "name": "memory_mb",
                "value": 10.0, "unit": "MB", "scope": "whole", "method": "rss",
                "quality": "measured", "evidence_ids": ["ev-m-cand"],
            },
        ]
        self.data["experiments"] = [{
            "id": "exp-mismatch", "change": "opt", "baseline_run_ids": ["run-base"],
            "candidate_run_ids": ["run-cand"], "correctness": "pass", "outcome": "improved",
            "evidence_ids": ["ev-m-base", "ev-m-cand"],
        }]
        self.assertTrue(any("comparable measured metrics" in error for error in validate(self.data)))

        # Fixing candidate metric to match name/unit/region makes it pass.
        self.data["metrics"][1]["name"] = "wall_time"
        self.data["metrics"][1]["unit"] = "s"
        self.assertEqual(validate(self.data), [])

    def test_detects_stale_hash_and_suppresses_source_highlight(self):
        self.data["sources"][0]["sha256"] = "0" * 64
        self.assertTrue(any("hash mismatch" in error for error in validate(self.data, self.example)))
        html = render(self.data, self.example)
        self.assertIn('"state": "stale"', html)
        self.assertIn("if(state==='stale')", html)

    def test_non_utf8_source_encoding_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src_file = root / "legacy.f90"
            src_file.write_bytes("! 中文GBK注释\nprogram test\nend program\n".encode("gb18030"))
            info = inspect_source(root, {
                "id": "src-f90", "path": "legacy.f90", "start_line": 1, "end_line": 2, "sha256": None,
            })
            self.assertEqual(info["encoding"], "gb18030")
            self.assertEqual(info["state"], "unverified")

    def test_rejects_path_escape(self):
        for relative in ("../outside.py", "/absolute.py", "C:/outside.py", "src/../../outside.py", "src\\jacobi.py"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                source_path(self.example, relative)

    def test_untrusted_text_cannot_break_payload_and_overwrite_works(self):
        self.data["project"]["name"] = '</script><script>alert("payload")</script>'
        html = render(self.data, self.example)
        payload = html.split('<script type="application/json" id="payload">', 1)[1].split('</script>', 1)[0]
        self.assertNotIn("<", payload)
        self.assertEqual(json.loads(payload)["analysis"]["project"]["name"], self.data["project"]["name"])
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "report.html"
            write_html(out, html, overwrite=False)
            with self.assertRaises(FileExistsError):
                write_html(out, html, overwrite=False)
            write_html(out, html + "<!-- updated -->", overwrite=True)
            self.assertTrue(out.read_text(encoding="utf-8").endswith("<!-- updated -->"))

    def test_rejects_duplicate_json_properties_and_nonfinite_values(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "invalid.json"
            for content in ('{"schema_version":"1.0","schema_version":"2.0"}', '{"value":NaN}'):
                target.write_text(content, encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_analysis(target)

    def test_merge_analysis_incremental_and_sha256_backfill(self):
        patch = {
            "sources": [{
                "id": "src-main", "path": "src/jacobi.py", "start_line": 13, "end_line": 14, "sha256": None,
            }],
            "claims": [{
                "id": "claim-added", "text": "模块入口演示单步更新。", "status": "observed", "evidence_ids": ["ev-code"],
            }],
        }
        merged = merge_analysis(self.data, patch, source_root=self.example)
        self.assertEqual(validate(merged, self.example), [])
        src_main = next(s for s in merged["sources"] if s["id"] == "src-main")
        self.assertIsNotNone(src_main["sha256"])
        # Conflicting existing ID fails unless update_existing=True.
        conflict = {"claims": [{"id": "claim-added", "text": "modified", "status": "inferred", "evidence_ids": []}]}
        with self.assertRaises(ValueError):
            merge_analysis(merged, conflict)
        updated = merge_analysis(merged, conflict, update_existing=True)
        self.assertEqual(next(c for c in updated["claims"] if c["id"] == "claim-added")["text"], "modified")

    def test_install_is_repeatable_preflights_collisions_and_supports_force_upgrade(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            destination = Path(directory) / "skills"
            self.assertEqual(install(destination), 12)
            self.assertEqual(install(destination), 12)
            protected = destination / "workbench-workflow/SKILL.md"
            protected.write_text("existing custom version", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                install(destination)
            self.assertEqual(protected.read_text(encoding="utf-8"), "existing custom version")
            self.assertEqual(install(destination, force=True), 12)
            self.assertNotEqual(protected.read_text(encoding="utf-8"), "existing custom version")
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            destination = Path(directory) / "skills"
            collision = destination / "workbench-workflow"
            collision.mkdir(parents=True)
            (collision / "SKILL.md").write_text("existing", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                install(destination)
            self.assertEqual([item.name for item in destination.iterdir()], ["workbench-workflow"])

    def test_package_toolkit_excludes_caches(self):
        with tempfile.TemporaryDirectory() as directory:
            out_zip = Path(directory) / "toolkit.zip"
            zip_path, count = build_zip(out_zip)
            self.assertGreater(count, 50)
            with zipfile.ZipFile(zip_path) as archive:
                names = archive.namelist()
                self.assertFalse(any("__pycache__" in n or n.endswith(".pyc") for n in names))
                self.assertTrue(any(n.endswith("scripts/merge_analysis.py") for n in names))
                self.assertTrue(any(n.endswith("scripts/generate_problem_rules.py") for n in names))
                self.assertTrue(any(n.endswith("scripts/link_perf_opt.py") for n in names))

    def test_native_baseline_problem_rules_and_perf_opt_linking(self):
        with tempfile.TemporaryDirectory() as directory:
            ws = Path(directory) / "case-01"
            analysis_path = initialize(ws, "SCC 试点赛题", source_revision="rev-native-001")
            self.assertTrue((ws / "versions/native/MANIFEST.json").is_file())
            self.assertTrue((ws / "versions/opt").is_dir())
            self.assertTrue((ws / "perf").is_dir())
            self.assertTrue((ws / "PROBLEM_RULES.md").is_file())

            # Auto-generate PROBLEM_RULES.md from a supplied problem statement.
            problem_file = Path(directory) / "raw_problem.md"
            problem_file.write_text(
                "# SCC 算例说明\n允许修改：src/solver.cpp 循环优化。\n禁止修改：输入数据与验证脚本。\n"
                "正确性要求：L2 相对误差 < 1e-6。\n评分指标：端到端 wall_time 加速比。\n",
                encoding="utf-8",
            )
            rules_path, digest = generate_problem_rules(ws, problem_file)
            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertIn(digest, rules_text)
            self.assertIn("允许修改：src/solver.cpp 循环优化。", rules_text)
            self.assertIn("正确性要求：L2 相对误差 < 1e-6。", rules_text)

            data = load_analysis(analysis_path)
            self.assertEqual(data["project"]["problem_rules_doc"], "PROBLEM_RULES.md")
            self.assertFalse(any(g["id"] == "gap-problem-rules" for g in data["gaps"]))
            self.assertTrue(any(e["id"] == "ev-problem-rules" for e in data["evidence"]))

            # Register a native run, candidate run, experiment, perf files and opt patch.
            (ws / "perf/run-native").mkdir(parents=True)
            (ws / "perf/run-native/perf-stat.txt").write_text("cycles: 1000\n", encoding="utf-8")
            (ws / "versions/opt/exp-001").mkdir(parents=True)
            (ws / "versions/opt/exp-001/loop_fuse.patch").write_text("--- a/s.cpp\n+++ b/s.cpp\n", encoding="utf-8")

            patch = {
                "runs": [
                    {
                        "id": "run-native", "status": "observed", "source_revision": "rev-native-001",
                        "command": "./solver", "working_directory": ".", "input_hash": None,
                        "environment": {}, "correctness": "pass", "version_role": "native",
                    },
                    {
                        "id": "run-opt-001", "status": "observed", "source_revision": "rev-opt-001",
                        "command": "./solver", "working_directory": ".", "input_hash": None,
                        "environment": {}, "correctness": "pass", "version_role": "optimized",
                    },
                ],
                "experiments": [{
                    "id": "exp-001", "change": "融合主循环减少缓存未命中",
                    "baseline_run_ids": ["run-native"], "candidate_run_ids": ["run-opt-001"],
                    "correctness": "pass", "outcome": "inconclusive", "evidence_ids": [],
                }],
            }
            merged = merge_analysis(data, patch)
            from analysis_io import atomic_write_json
            atomic_write_json(analysis_path, merged)

            card_path = link_perf_and_optimization(
                ws,
                experiment_id="exp-001",
                perf_refs=["perf/run-native/perf-stat.txt"],
                opt_files=["versions/opt/exp-001/loop_fuse.patch"],
                run_id="run-native",
                hypothesis="perf stat 显示 L3 cache miss 偏高，融合相邻遍历循环以提升局部性",
            )
            self.assertTrue(card_path.is_file())
            card_text = card_path.read_text(encoding="utf-8")
            self.assertIn("perf/run-native/perf-stat.txt", card_text)
            self.assertIn("versions/opt/exp-001/loop_fuse.patch", card_text)
            self.assertIn("rev-native-001", card_text)

            updated = load_analysis(analysis_path)
            self.assertEqual(validate(updated), [])
            # Verify native baseline immutability & revision guard.
            bad_native = copy.deepcopy(updated)
            bad_native["runs"][0]["source_revision"] = "rev-mutated"
            self.assertTrue(any("native run source_revision" in e for e in validate(bad_native)))
            bad_mut = copy.deepcopy(updated)
            bad_mut["project"]["native_baseline"]["immutable"] = False
            self.assertTrue(any("must remain immutable" in e for e in validate(bad_mut)))

    def test_ingest_perf_tiers_and_render_dashboard(self):
        with tempfile.TemporaryDirectory() as directory:
            ws = Path(directory) / "perf-case"
            analysis_path = initialize(ws, "Tier 1-3 性能测试案例", source_revision="rev-001")
            data = load_analysis(analysis_path)
            data["runs"].append({
                "id": "run-native", "status": "observed", "source_revision": "rev-001",
                "command": "./solver", "working_directory": ".", "input_hash": None,
                "environment": {}, "correctness": "pass", "version_role": "native",
            })
            atomic_write_json(analysis_path, data)

            # Tier 1: compute vs data transfer timing (JSON)
            t1_file = Path(directory) / "tier1-nsys.json"
            t1_file.write_text(json.dumps({
                "tool": "nsys",
                "scope": "whole run, 1 GPU",
                "metrics": [
                    {"name": "compute_time", "value": 1.45, "unit": "s", "category": "compute"},
                    {"name": "data_transfer_time", "value": 0.35, "unit": "s", "category": "data_transfer"},
                ],
            }), encoding="utf-8")
            c1, art1, _ = ingest_perf(ws, "run-native", t1_file, tier="tier1")
            self.assertEqual(c1, 2)
            self.assertEqual(art1, "perf/run-native/tier1-nsys.json")

            # Tier 2: Linux perf stat with cache misses, IPC, software events, and <not supported>
            t2_file = Path(directory) / "tier2-perf-stat.txt"
            t2_file.write_text(
                " Performance counter stats for './solver':\n\n"
                "         1,800.50 msec task-clock                #    1.000 CPUs utilized\n"
                "               12      context-switches          #    0.007 K/sec\n"
                "            1,024      page-faults               #    0.569 K/sec\n"
                "    4,000,000,000      cycles                    #    2.222 GHz\n"
                "    6,000,000,000      instructions              #    1.50  insn per cycle\n"
                "      100,000,000      cache-references          #   55.540 M/sec\n"
                "        5,000,000      cache-misses              #    5.000 % of all cache refs\n"
                "    <not supported>    LLC-load-misses\n"
                "       1.801234567 seconds time elapsed\n",
                encoding="utf-8",
            )
            c2, art2, _ = ingest_perf(ws, "run-native", t2_file, tier="tier2")
            self.assertGreaterEqual(c2, 9)
            self.assertEqual(art2, "perf/run-native/tier2-perf-stat.txt")

            # Tier 3: full probe summary (JSON)
            t3_file = Path(directory) / "tier3-ncu.json"
            t3_file.write_text(json.dumps({
                "tool": "ncu --set full",
                "scope": "jacobi_kernel",
                "metrics": [
                    {"name": "warp_stall_long_scoreboard", "value": 41.2, "unit": "%", "category": "full_probe"},
                ],
            }), encoding="utf-8")
            c3, _, _ = ingest_perf(ws, "run-native", t3_file, tier="tier3")
            self.assertEqual(c3, 1)

            final_data = load_analysis(analysis_path)
            self.assertEqual(validate(final_data), [])
            metric_map = {m["name"]: m for m in final_data["metrics"]}
            self.assertAlmostEqual(metric_map["IPC"]["value"], 1.5)
            self.assertAlmostEqual(metric_map["cache_hit_rate"]["value"], 95.0)
            self.assertNotIn("LLC-load-misses", metric_map)
            self.assertIn("perf/run-native/tier2-perf-stat.txt", final_data["runs"][0]["perf_artifacts"])

            html = render(final_data)
            self.assertIn("renderPerfDashboard", html)
            self.assertIn("cache_hit_rate", html)
            self.assertIn("compute_time", html)
            self.assertIn("warp_stall_long_scoreboard", html)

    def test_multi_problem_execution_and_hybrid_perf_parsing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Problem A: Python numerical solver with correctness check
            src_a = root / "prob_a_src"
            src_a.mkdir()
            (src_a / "solve_a.py").write_text("print(sum(i * i for i in range(500)))\n", encoding="utf-8")
            (src_a / "check_a.py").write_text("import sys; sys.exit(0)\n", encoding="utf-8")
            prob_a_doc = root / "prob_a.md"
            prob_a_doc.write_text("# 赛题 A\n```bash\npython solve_a.py\n```\n允许修改：solve_a.py\n", encoding="utf-8")

            ws_a = root / "work/problem-a"
            init_a = initialize(ws_a, "Problem-A-PDE", source_root=src_a, source_revision="rev-a1")
            rules_a, _ = generate_problem_rules(ws_a, prob_a_doc)
            # Fenced code block must use 4+ backticks because raw problem contains ```
            self.assertIn("````text", rules_a.read_text(encoding="utf-8"))

            summary_a = run_and_record(
                ws_a, "run-native-a", [sys.executable, "solve_a.py"], src_a,
                version_role="native", repeats=2, check_command=f'"{sys.executable}" check_a.py',
            )
            self.assertEqual(summary_a["status"], "observed")
            self.assertEqual(summary_a["correctness"], "pass")
            self.assertEqual(len(summary_a["timings_s"]), 2)

            # Problem B: Completely independent second problem with different project ID
            src_b = root / "prob_b_src"
            src_b.mkdir()
            (src_b / "solve_b.py").write_text("print('monte carlo ok')\n", encoding="utf-8")
            ws_b = root / "work/problem-b"
            init_b = initialize(ws_b, "Problem-B-MC", source_root=src_b, source_revision="rev-b1")
            summary_b = run_and_record(
                ws_b, "run-native-b", [sys.executable, "solve_b.py"], src_b,
                version_role="native", repeats=1,
            )
            self.assertEqual(summary_b["status"], "observed")
            self.assertEqual(summary_b["correctness"], "unknown")

            data_a, data_b = load_analysis(init_a), load_analysis(init_b)
            self.assertNotEqual(data_a["project"]["id"], data_b["project"]["id"])
            self.assertEqual(validate(data_a), [])
            self.assertEqual(validate(data_b), [])

            # Verify hybrid CPU (cpu_core/cycles/) + perf stat -r 3 (+- stddev) parsing
            hybrid_perf = root / "tier2-hybrid.txt"
            hybrid_perf.write_text(
                "    2,000,000,000      cpu_core/cycles/          ( +-  0.85% )\n"
                "    3,000,000,000      cpu_core/instructions/    #    1.50  insn per cycle ( +-  0.50% )\n"
                "       1.2345 +- 0.0123 seconds time elapsed  ( +-  1.00% )\n",
                encoding="utf-8",
            )
            count, _, _ = ingest_perf(ws_a, "run-native-a", hybrid_perf, tier="tier2")
            self.assertGreaterEqual(count, 4)
            updated_a = load_analysis(init_a)
            self.assertEqual(validate(updated_a), [])
            names = {m["name"] for m in updated_a["metrics"]}
            self.assertIn("IPC", names)
            self.assertIn("cycles", names)

    def test_hpc_competition_profile_parallel_config_and_speedup_render(self):
        with tempfile.TemporaryDirectory() as directory:
            ws = Path(directory) / "hpc-case"
            analysis_path = initialize(ws, "HPC-Gravitational-Wave", source_revision="rev-gw-native")
            prob_doc = Path(directory) / "hpc_rules.md"
            prob_doc.write_text(
                "# 引力波数值模拟赛题\n并行环境：多节点 MPI + OpenMP + GPU。\n"
                "精度红线：保持 FP64，禁止擅自降精度。\n支持神秘应用与论文复现流程。\n",
                encoding="utf-8",
            )
            rules_path, _ = generate_problem_rules(
                ws, prob_doc, series="custom", task_type="scientific_app",
            )
            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertIn("FP64", rules_text)
            self.assertNotIn("5000", rules_text)

            data = load_analysis(analysis_path)
            data["runs"] = [
                {
                    "id": "run-native", "status": "observed", "source_revision": "rev-gw-native",
                    "command": "mpirun -np 12 ./gw", "working_directory": ".", "input_hash": None,
                    "environment": {}, "correctness": "pass", "version_role": "native",
                    "parallel_config": {"nodes": 2, "mpi_ranks": 12, "omp_threads": 8, "gpus": 2},
                },
                {
                    "id": "run-opt-1", "status": "observed", "source_revision": "rev-gw-opt1",
                    "command": "mpirun -np 12 ./gw", "working_directory": ".", "input_hash": None,
                    "environment": {}, "correctness": "pass", "version_role": "optimized",
                    "parallel_config": {"nodes": 2, "mpi_ranks": 12, "omp_threads": 8, "gpus": 2},
                },
            ]
            data["evidence"].extend([
                {"id": "ev-b", "kind": "measurement", "locator": "runs/b", "scope": "base", "run_id": "run-native"},
                {"id": "ev-c", "kind": "measurement", "locator": "runs/c", "scope": "cand", "run_id": "run-opt-1"},
            ])
            data["metrics"] = [
                {
                    "id": "m-b", "run_id": "run-native", "region_id": None, "name": "wall_time",
                    "value": 100.0, "unit": "s", "scope": "2 nodes", "method": "timer",
                    "quality": "measured", "evidence_ids": ["ev-b"],
                },
                {
                    "id": "m-c", "run_id": "run-opt-1", "region_id": None, "name": "wall_time",
                    "value": 70.0, "unit": "s", "scope": "2 nodes", "method": "timer",
                    "quality": "measured", "evidence_ids": ["ev-c"],
                },
            ]
            data["experiments"] = [{
                "id": "exp-mpi-overlap", "change": "非阻塞通信与计算重叠",
                "baseline_run_ids": ["run-native"], "candidate_run_ids": ["run-opt-1"],
                "correctness": "pass", "outcome": "improved", "evidence_ids": ["ev-b", "ev-c"],
            }]
            self.assertEqual(validate(data), [])
            html = render(data)
            self.assertIn("parallel_config", html)
            self.assertIn("wallTimeOf", html)

            # Optional power cap: inactive by default, enforced only when power_limit_watts is explicitly configured.
            data["project"]["competition_profile"]["power_limit_watts"] = 3000.0
            data["runs"][1]["power_measurement"] = {"peak_w": 3200.0, "source": "PDU"}
            self.assertTrue(any("exceeds optional power_limit_watts" in e for e in validate(data)))
            data["runs"][1]["power_measurement"]["peak_w"] = 2900.0
            self.assertEqual(validate(data), [])

    def test_clean_vs_profiling_track_user_decision_and_visual_canvas(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            proj_root = Path(directory) / "AMSS"
            proj_root.mkdir()
            (proj_root / "overview.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"></svg>', encoding="utf-8"
            )
            # Project-embedded single-problem CLI init: --project-root creates <proj_root>/analysis/
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts/init_project.py"), "--project-root", str(proj_root)],
                capture_output=True, text=True, check=True,
            )
            analysis_path = proj_root / "analysis/analysis.json"
            self.assertTrue(analysis_path.is_file())
            self.assertIn("analysis.json", proc.stdout)

            data = load_analysis(analysis_path)
            self.assertEqual(data["project"]["name"], "AMSS")
            data["nodes"].append({
                "id": "phys-bbh", "kind": "physical", "label": "双黑洞演化",
                "status": "inferred", "evidence_ids": [], "source_refs": [],
            })
            data["runs"] = [
                {
                    "id": "run-annotated", "status": "observed", "source_revision": "rev-ann",
                    "command": "./amss", "working_directory": ".", "input_hash": None,
                    "environment": {}, "correctness": "pass", "version_role": "annotated",
                    "run_track": "clean_benchmark",
                },
                {
                    "id": "run-opt-prof", "status": "observed", "source_revision": "rev-opt",
                    "command": "perf record ./amss", "working_directory": ".", "input_hash": None,
                    "environment": {}, "correctness": "pass", "version_role": "optimized",
                    "run_track": "profiling",
                },
            ]
            data["evidence"].extend([
                {"id": "ev-b", "kind": "measurement", "locator": "runs/b", "scope": "base", "run_id": "run-annotated"},
                {"id": "ev-c", "kind": "measurement", "locator": "runs/c", "scope": "cand", "run_id": "run-opt-prof"},
            ])
            data["metrics"] = [
                {
                    "id": "m-b", "run_id": "run-annotated", "region_id": None, "name": "wall_time",
                    "value": 50.0, "unit": "s", "scope": "whole", "method": "timer",
                    "quality": "measured", "evidence_ids": ["ev-b"],
                },
                {
                    "id": "m-c", "run_id": "run-opt-prof", "region_id": None, "name": "wall_time",
                    "value": 40.0, "unit": "s", "scope": "whole", "method": "timer",
                    "quality": "measured", "evidence_ids": ["ev-c"],
                },
            ]
            data["experiments"] = [{
                "id": "exp-01", "change": "向量化内层循环",
                "baseline_run_ids": ["run-annotated"], "candidate_run_ids": ["run-opt-prof"],
                "correctness": "pass", "outcome": "improved", "user_decision": "accepted",
                "evidence_ids": ["ev-b", "ev-c"],
            }]
            # Must reject profiling track run used to claim wall_time improved!
            self.assertTrue(any("profiling track" in e for e in validate(data)))

            # Switching candidate to clean_benchmark makes it pass.
            data["runs"][1]["run_track"] = "clean_benchmark"
            # Test visual_canvas hotspot bounds & embedding.
            data["visual_canvas"] = {
                "image_path": "overview.svg",
                "caption": "物理模拟总览图",
                "hotspots": [{"id": "hs-1", "label": "双黑洞", "target_id": "phys-bbh", "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.4}],
            }
            self.assertEqual(validate(data), [])
            html = render(data, source_root=proj_root)
            self.assertIn("data:image/svg+xml;base64,", html)
            self.assertIn("renderVisualCanvas", html)

            # user_decision=accepted with correctness=unknown must fail.
            data["experiments"][0]["correctness"] = "unknown"
            data["experiments"][0]["outcome"] = "inconclusive"
            self.assertTrue(any("user_decision=accepted" in e for e in validate(data)))

    def test_v2_unprobed_null_policy_and_source_origin_separation(self):
        with tempfile.TemporaryDirectory() as directory:
            ws = Path(directory) / "v2-unprobed"
            analysis_path = initialize(ws, "Unprobed Policy Case", source_revision="rev-v2")
            data = load_analysis(analysis_path)
            self.assertEqual(data["schema_version"], "2.0")
            self.assertEqual(validate(data), [])

            # 1) Unprobed metric with null value is valid; with 0 is rejected.
            data["runs"].append({
                "id": "run-prof", "status": "observed", "source_revision": "rev-v2",
                "command": "./solver", "working_directory": ".", "input_hash": None,
                "environment": {}, "correctness": "pass", "run_track": "profiling",
            })
            data["evidence"].append({
                "id": "ev-prof", "kind": "measurement", "source_origin": "actual_probe",
                "locator": "performance/run-prof/perf.txt", "scope": "perf stat", "run_id": "run-prof",
            })
            data["metrics"].append({
                "id": "m-unprobed", "run_id": "run-prof", "region_id": None,
                "name": "LLC-load-misses", "value": None, "unit": "count",
                "scope": "whole run", "method": "perf stat",
                "quality": "probe_failed", "probe_status": "probe_failed",
                "source_origin": "actual_probe", "evidence_ids": ["ev-prof"],
            })
            self.assertEqual(validate(data), [])

            data["metrics"][0]["value"] = 0.0
            self.assertTrue(any("must have null value" in e for e in validate(data)))
            data["metrics"][0]["value"] = None

            # 2) AI hypothesis / theoretical calculation cannot masquerade as measured/probed.
            data["metrics"].append({
                "id": "m-fake-measured", "run_id": "run-prof", "region_id": None,
                "name": "app_gflops", "value": 120.5, "unit": "GFLOP/s",
                "scope": "whole run", "method": "guess",
                "quality": "measured", "probe_status": "measured",
                "source_origin": "ai_hypothesis", "evidence_ids": ["ev-prof"],
            })
            self.assertTrue(any("cannot have source_origin=ai_hypothesis" in e for e in validate(data)))
            data["metrics"].pop()

            data["hardware"]["probing"].append({
                "id": "hw-bad-probe", "component": "cpu", "name": "CPU 实测算力",
                "value": 800.0, "unit": "GFLOP/s", "probe_status": "probed",
                "source_origin": "theoretical_calculation", "evidence_ids": ["ev-prof"],
            })
            self.assertTrue(any("hardware.probing cannot contain" in e for e in validate(data)))
            data["hardware"]["probing"].clear()
            atomic_write_json(analysis_path, data)

            # 3) ingest_perf with record_unprobed=True records <not supported> as null + probe_failed.
            perf_txt = Path(directory) / "tier2-unp.txt"
            perf_txt.write_text(
                "    2,000,000,000      cycles\n"
                "    <not supported>    LLC-load-misses\n",
                encoding="utf-8",
            )
            ingest_perf(ws, "run-prof", perf_txt, tier="tier2", record_unprobed=True)
            updated = load_analysis(analysis_path)
            self.assertEqual(validate(updated), [])
            llc = next(m for m in updated["metrics"] if m["name"] == "LLC-load-misses")
            self.assertIsNone(llc["value"])
            self.assertEqual(llc["quality"], "probe_failed")

    def test_migrate_v1_to_v2_preserves_data_without_fabrication(self):
        self.assertEqual(self.data["schema_version"], "1.0")
        migrated = migrate_v1_to_v2(self.data)
        self.assertEqual(migrated["schema_version"], "2.0")
        self.assertEqual(validate(migrated, self.example), [])
        self.assertEqual(migrated["hardware"]["research"], [])
        self.assertEqual(migrated["hardware"]["probing"], [])
        self.assertEqual(migrated["hardware"]["roofline_status"], "insufficient_data")
        self.assertEqual(migrated["analysis_status"]["hardware_probing"]["status"], "not_probed")
        self.assertEqual(migrated["analysis_status"]["roofline"]["status"], "insufficient_data")
        self.assertEqual(migrated["runs"], [])
        self.assertEqual(migrated["metrics"], [])

    def test_project_config_unified_roots_and_path_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proj = root / "my-hpc-problem"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
            custom_versions = root / "external-versions"
            custom_opt = root / "external-opt"

            analysis_path = initialize(
                proj / "analysis",
                "HPC Problem",
                project_root=proj,
                versions_root=custom_versions,
                optimization_root=custom_opt,
                source_revision="git-abc123",
            )
            cfg_file = proj / CONFIG_FILENAME
            self.assertTrue(cfg_file.is_file())
            cfg = load_project_config(proj / "analysis")
            self.assertIsNotNone(cfg)
            self.assertEqual(Path(cfg["paths"]["versions_root"]), custom_versions.resolve())
            self.assertEqual(Path(cfg["paths"]["optimization_root"]), custom_opt.resolve())
            for expected_dir in (
                proj / "analysis/01_background",
                proj / "analysis/02_physical_process",
                proj / "analysis/03_code_analysis",
                proj / "analysis/04_data_parallelism",
                proj / "analysis/05_performance",
                proj / "analysis/06_optimization",
                proj / "analysis/07_hardware/research",
                proj / "analysis/07_hardware/probing",
                proj / "analysis/08_versions",
                custom_versions / "native",
                custom_versions / "annotated",
                custom_versions / "experimental",
                custom_versions / "optimized",
                custom_opt,
                proj / "build",
            ):
                self.assertTrue(expected_dir.is_dir(), f"Missing directory: {expected_dir}")
            self.assertTrue((custom_versions / "native/MANIFEST.json").is_file())

            # Path safety checks: block writing into source_root or native, block unsafe deletes.
            with self.assertRaises(ValueError):
                assert_safe_write_target(cfg, proj / "src/main.py")
            with self.assertRaises(ValueError):
                assert_safe_write_target(cfg, custom_versions / "native/main.py")
            with self.assertRaises(ValueError):
                assert_safe_delete_target(cfg, proj / "src")
            with self.assertRaises(ValueError):
                assert_safe_delete_target(cfg, custom_versions / "native")

            unsafe_cfg = build_project_config(proj, source_root=proj / "src", optimization_root=proj / "src")
            self.assertTrue(validate_path_safety(unsafe_cfg))

            # Problem rules management with allowed optimization scope & runtime limits.
            prob_doc = proj / "problem.md"
            prob_doc.write_text("# 赛题\n允许修改 solver.c，禁止降精度至 FP16。\n", encoding="utf-8")
            generate_problem_rules(
                proj / "analysis", prob_doc, series="ASC", task_type="scientific_app",
                allow_source_modification=True, allow_mixed_precision=False,
                allowed_optimization_scope=["OpenMP 并行化", "缓存分块"],
                runtime_limits={"max_runtime_s": 600},
            )
            data = load_analysis(analysis_path)
            self.assertEqual(validate(data), [])
            cp = data["project"]["competition_profile"]
            self.assertIs(cp["allow_source_modification"], True)
            self.assertIs(cp["allow_mixed_precision"], False)
            self.assertEqual(cp["runtime_limits"]["max_runtime_s"], 600)

    def test_background_research_schematic_and_viewer_rendering(self):
        with tempfile.TemporaryDirectory() as directory:
            proj = Path(directory) / "heat-project"
            (proj / "src").mkdir(parents=True)
            analysis_path = initialize(proj / "analysis", "二维热传导求解器", project_root=proj)

            bg_payload = {
                "evidence": [{
                    "id": "ev-bg-textbook",
                    "kind": "document",
                    "source_origin": "official_doc",
                    "locator": "Incropera Fundamentals of Heat and Mass Transfer Ch.2",
                    "scope": "热传导物理规律与傅里叶定律背景",
                }],
                "background": {
                    "online_research_status": "probed",
                    "subject": {
                        "title": "二维稳态与瞬态热传导模拟",
                        "domain": "计算传热学 / 偏微分方程",
                        "summary": "模拟芯片或金属平板内部热量随空间与时间的扩散分布。",
                        "probe_status": "source_confirmed",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-bg-textbook"],
                    },
                    "real_world_context": {
                        "summary": "在芯片散热设计中，需要预测高功耗核心周边的稳态温度场以避免过热损坏。",
                        "why_compute": "复杂几何与非均匀热源下无法写出解析温度公式，必须将空间离散成网格并反复迭代求解。",
                        "applications": ["芯片热管理", "航空发动机叶片冷却"],
                        "probe_status": "source_confirmed",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-bg-textbook"],
                    },
                    "physical_model": {
                        "summary": "热量从高温区自发流向低温区，单位面积热流密度与温度梯度成正比。",
                        "phenomena": ["热传导（Fourier 扩散）", "热源生热"],
                        "quantities": [
                            {"symbol": "T", "name": "温度", "unit": "K", "meaning": "空间各点的热力学温度"},
                            {"symbol": "k", "name": "导热系数", "unit": "W/(m·K)", "meaning": "材料导热能力"},
                        ],
                        "interactions": ["相邻网格单元之间通过温度差交换热通量"],
                        "probe_status": "source_confirmed",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-bg-textbook"],
                    },
                    "mathematical_model": {
                        "summary": "由能量守恒与傅里叶定律联立得到泊松/拉普拉斯偏微分方程。",
                        "governing_equations": [
                            {"name": "稳态热传导方程", "expression": "-k * nabla^2(T) = q", "meaning": "净导出热量等于内部热源产热率"},
                        ],
                        "assumptions": ["材料各向同性", "导热系数 k 为常数"],
                        "boundary_conditions": ["四周边界维持恒定温度（Dirichlet 边界）"],
                        "initial_conditions": ["初始场 T=0 作为迭代初值"],
                        "probe_status": "source_confirmed",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-bg-textbook"],
                    },
                    "references": [{
                        "id": "ref-heat-book",
                        "title": "Fundamentals of Heat and Mass Transfer",
                        "authors_or_org": "Incropera et al.",
                        "locator": "Chapter 2, Fourier's Law",
                        "scope": "连续介质热传导方程与边界条件定义",
                        "source_origin": "official_doc",
                        "evidence_ids": ["ev-bg-textbook"],
                    }],
                },
            }
            _, report_md = record_background(proj / "analysis", bg_payload, generate_schematic=True)
            self.assertTrue(report_md.is_file())
            self.assertTrue((proj / "analysis/01_background/schematic_overview.svg").is_file())

            data = load_analysis(analysis_path)
            self.assertEqual(validate(data), [])
            html = render(data, asset_root=proj / "analysis")
            self.assertIn("renderBackgroundSection", html)
            self.assertIn("renderHardwareStatusSection", html)
            self.assertIn("data:image/svg+xml;base64,", html)
            self.assertIn("未查证", html)
            self.assertIn("未探测", html)
            self.assertIn("数据不足，不生成", html)


if __name__ == "__main__":
    unittest.main()
