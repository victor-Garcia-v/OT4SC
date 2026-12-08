"""Verification tests for P0 (CRLF/gitattributes, object-store immutability, content-based render cache invalidation, 3-way byte traffic separation) and P1 (configurable web search channels & live/local provenance, Clang AST & C/CUDA/Fortran/compile_db, MPI multi-rank trace stats, native profilers, git worktree, SVG layout regression) + P2 (real 2D heat PDE case)."""
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from analysis_io import atomic_write_json, load_analysis
from analyze_code_and_dataflow import parse_clang_ast_json, scan_codebase, scan_dataflow
from experiment_runner import decide_experiment, run_optimization_experiment, start_optimization
from hardware_manager import record_hardware_research
from ingest_perf import ingest_perf
from init_project import initialize
from perf_model import analyze_performance_model
from project_config import assert_safe_write_target, load_project_config
from record_background import record_background
from render_viewer import render, render_incremental
from run_and_record import run_and_record
from stage_instrument import StageTimer, emit_c_stage_probe_header, ingest_stage_trace
from validate_analysis import validate
from version_manager import (
    create_git_worktree,
    create_snapshot,
    list_git_worktrees,
    remove_git_worktree,
    restore_version,
    storage_stats,
    verify_version_integrity,
)
from web_research import (
    add_research_channel,
    archive_web_source,
    build_channel_search_urls,
    list_research_channels,
    remove_research_channel,
    toggle_research_channel,
)
from workbench_server import dispatch_request


class P0P1P2GapClosureTests(unittest.TestCase):
    def test_p0_gitattributes_and_zero_crlf_in_repo(self):
        ga = ROOT / ".gitattributes"
        self.assertTrue(ga.is_file(), ".gitattributes must exist in repository root")
        text = ga.read_text(encoding="utf-8")
        self.assertIn("*.py text eol=lf", text)
        self.assertIn("*.json text eol=lf", text)
        self.assertIn("*.yaml text eol=lf", text)

        # Ensure key demo & skill metadata files have pure LF endings
        for rel in (
            "example/minimal/src/jacobi.py",
            "example/minimal/analysis.json",
            "skills/workbench-workflow/agents/openai.yaml",
            "skills/hardware-platform/agents/openai.yaml",
            "skills/background-research/agents/openai.yaml",
        ):
            raw = (ROOT / rel).read_bytes()
            self.assertNotIn(b"\r\n", raw, f"Unexpected CRLF found in {rel}")

    def test_p1_web_research_archiver_snapshot_and_idea_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "web-proj"
            (proj / "src").mkdir(parents=True)
            ap = initialize(proj / "analysis", "Web Archive Test", project_root=proj)

            html_snap = Path(tmp) / "guide.html"
            html_snap.write_text(
                "<html><head><title>Intel Optimization Reference Manual</title></head>"
                "<body><h1>Memory Bandwidth Optimization</h1>"
                "<p>Use cache blocking and AoS to SoA layout transformation to maximize L1 cache hit rate.</p>"
                "<p>Apply AVX-512 SIMD vectorization to inner stencil loops.</p>"
                "</body></html>",
                encoding="utf-8",
            )
            res = archive_web_source(
                proj / "analysis",
                "https://example.org/docs/optimization-manual",
                target_module="background",
                authors_or_org="Intel Corp",
                local_snapshot=html_snap,
                extract_ideas=True,
            )
            # Local snapshot MUST be explicitly marked local_snapshot with http_status=None (never faked as live_http/probed)
            self.assertEqual(res["status"], "archived_local_snapshot")
            self.assertEqual(res["retrieval_mode"], "local_snapshot")
            self.assertIsNone(res["http_status"])
            self.assertEqual(len(res["sha256"]), 64)
            self.assertGreaterEqual(res["ideas_extracted"], 2)

            data = load_analysis(ap)
            self.assertEqual(validate(data), [])
            self.assertEqual(data["background"]["online_research_status"], "source_confirmed")
            self.assertTrue(any(r["title"] == "Intel Optimization Reference Manual" for r in data["background"]["references"]))
            self.assertTrue(any("https://example.org/docs/optimization-manual" in i.get("source_refs", []) for i in data["optimization_ideas"]))

    def test_p1_configurable_web_channels_and_live_http_provenance(self):
        class _FakeHTTPResp:
            status = 200

            def __init__(self, url, body, content_type="text/html; charset=utf-8"):
                self._url = url
                self._body = body.encode("utf-8")
                self.headers = {"Content-Type": content_type, "ETag": '"test-etag-1"'}

            def geturl(self):
                return self._url

            def read(self, _limit=-1):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "web-ch-proj"
            (proj / "src").mkdir(parents=True)
            ap = initialize(proj / "analysis", "Channel Config Test", project_root=proj)

            # 1. Default channels exist
            defaults = list_research_channels(proj / "analysis")
            self.assertGreaterEqual(len(defaults), 5)

            # 2. Add channels by website name (known directory), direct URL, and arbitrary custom site name
            ch_ieee = add_research_channel(proj / "analysis", "IEEE Xplore")
            self.assertEqual(ch_ieee["url"], "https://ieeexplore.ieee.org")
            self.assertEqual(ch_ieee["resolution"], "known_directory")

            ch_cnki = add_research_channel(proj / "analysis", "知网")
            self.assertEqual(ch_cnki["url"], "https://www.cnki.net")

            ch_openlb = add_research_channel(proj / "analysis", "https://www.openlb.net", category="code")
            self.assertEqual(ch_openlb["url"], "https://www.openlb.net")
            self.assertEqual(ch_openlb["category"], "code")

            ch_custom = add_research_channel(proj / "analysis", "课题组内部HPC知识库", category="background")
            self.assertIsNone(ch_custom["url"])
            self.assertEqual(ch_custom["resolution"], "custom_name_only")

            # 3. Search URL expansion + toggle + remove + workbench API
            urls = build_channel_search_urls(proj / "analysis", "lattice boltzmann")
            self.assertTrue(any("ieeexplore.ieee.org" in (u["search_url"] or "") for u in urls))

            toggle_research_channel(proj / "analysis", ch_custom["id"], False)
            self.assertFalse(next(c for c in list_research_channels(proj / "analysis") if c["id"] == ch_custom["id"])["enabled"])

            code, _, raw = dispatch_request(
                proj / "analysis", "POST", "/api/research/channels/add",
                body={"site": "LAMMPS", "category": "code"},
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            remove_research_channel(proj / "analysis", ch_custom["id"])

            # 4. Strict channel enforcement blocks unlisted URL when strict_channels=True
            with self.assertRaises(ValueError):
                archive_web_source(proj / "analysis", "https://unlisted-random-host.invalid/doc", strict_channels=True)

            # 5. Live HTTP fetch records retrieval_mode=live_http, http_status=200, matched channel, and online_research_status=probed
            fake_html = "<html><head><title>OpenLB User Guide</title></head><body><h1>Lattice Boltzmann Method</h1><p>BGK collision operator.</p></body></html>"
            with patch("web_research.urlopen", return_value=_FakeHTTPResp("https://www.openlb.net/user-guide/", fake_html)):
                live_res = archive_web_source(
                    proj / "analysis",
                    "https://www.openlb.net/user-guide/",
                    target_module="background",
                    strict_channels=True,
                )
            self.assertEqual(live_res["status"], "probed")
            self.assertEqual(live_res["retrieval_mode"], "live_http")
            self.assertEqual(live_res["http_status"], 200)
            self.assertEqual(live_res["channel_name"], "OpenLB")
            self.assertIsNotNone(live_res["elapsed_ms"])

            data = load_analysis(ap)
            self.assertEqual(validate(data), [])
            self.assertEqual(data["background"]["online_research_status"], "probed")
            self.assertTrue(any(c["name"] == "IEEE Xplore" for c in data["background"]["search_channels"]))

            # Rendered HTML shows channel management UI and live HTTP provenance badge
            html = render(data, asset_root=proj / "analysis", project_config=load_project_config(proj / "analysis"))
            self.assertIn("联网资料查找渠道设置", html)
            self.assertIn("IEEE Xplore", html)
            self.assertIn("live_http", html)

    def test_p1_compile_commands_and_c_cuda_fortran_dataflow_adapters(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "multi-lang"
            src = proj / "src"
            src.mkdir(parents=True)

            (src / "solver.c").write_text(
                "#include <mpi.h>\n#include <omp.h>\n"
                "struct ParticleAoS { double x; double y; double z; };\n"
                "struct ParticleSoA { double *x; double *y; double *z; };\n"
                "void exchange_and_update(double *field, double *rhs, int n) {\n"
                "    MPI_Isend(field, n, MPI_DOUBLE, 1, 0, MPI_COMM_WORLD, NULL);\n"
                "    #pragma omp parallel for\n"
                "    for (int i = 1; i < n - 1; i++) {\n"
                "        field[i] = 0.5 * (field[i-1] + field[i+1] + rhs[i]);\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "gpu_kernel.cu").write_text(
                "__global__ void saxpy(double *y, double *x, int n) {\n"
                "    int i = blockIdx.x * blockDim.x + threadIdx.x;\n"
                "    if (i < n) y[i] = 2.0 * x[i] + y[i];\n"
                "}\n"
                "void launch_gpu(double *d_x, double *h_x, int n) {\n"
                "    cudaMemcpy(d_x, h_x, n * sizeof(double), cudaMemcpyHostToDevice);\n"
                "}\n",
                encoding="utf-8",
            )
            (src / "grid.f90").write_text(
                "subroutine init_grid(temp, nx, ny)\n"
                "  integer, intent(in) :: nx, ny\n"
                "  real(8), dimension(nx, ny), intent(inout) :: temp\n"
                "  temp = 0.0d0\n"
                "end subroutine init_grid\n",
                encoding="utf-8",
            )
            compile_db = src / "compile_commands.json"
            compile_db.write_text(json.dumps([
                {"directory": str(src), "command": "gcc -O3 -march=native -fopenmp -DUSE_MPI -c solver.c", "file": "solver.c"},
            ]), encoding="utf-8")

            ap = initialize(proj / "analysis", "Multi-Lang HPC", project_root=proj)
            code_sum = scan_codebase(proj / "analysis")
            self.assertEqual(set(code_sum["languages"]), {"c", "cuda", "fortran"})
            self.assertIn("openmp", code_sum["parallel_features"])
            self.assertIn("mpi", code_sum["parallel_features"])
            self.assertIn("cuda", code_sum["parallel_features"])
            self.assertIsNotNone(code_sum["compile_database"])
            self.assertIn("-O3", code_sum["compile_database"]["optimization_flags"])
            self.assertIn("-fopenmp", code_sum["compile_database"]["optimization_flags"])

            df_sum = scan_dataflow(proj / "analysis")
            self.assertGreaterEqual(df_sum["data_object_count"], 5)

            data = load_analysis(ap)
            self.assertEqual(validate(data, src), [])
            by_id = {d["id"]: d for d in data["data_objects"]}
            self.assertEqual(by_id["data-solver-struct-ParticleAoS"]["memory_layout"], "AoS")
            self.assertEqual(by_id["data-solver-struct-ParticleSoA"]["memory_layout"], "SoA")
            self.assertIn("MPI_Isend", by_id["data-solver-field"].get("comm_pattern", ""))
            self.assertTrue(any(e["relation"] == "communicates" for e in data["edges"]))
            self.assertIn("cudaMemcpyHostToDevice", by_id["data-gpu_kernel-d_x"].get("device_transfer", ""))
            self.assertEqual(by_id["data-grid-temp"]["memory_layout"], "multidim")
            self.assertIsNone(by_id["data-solver-field"]["measured_traffic_bytes"])

    def test_p1_native_profiler_parsers_and_data_traffic_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "prof-proj"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "solver.py").write_text("def run(arr):\n    arr[0] = arr[1] + 1\n", encoding="utf-8")
            ap = initialize(proj / "analysis", "Multi-Profiler Test", project_root=proj)
            scan_codebase(proj / "analysis")
            scan_dataflow(proj / "analysis")

            data = load_analysis(ap)
            data["runs"].append({
                "id": "run-p1", "status": "observed", "source_revision": "v1", "command": "./solver",
                "working_directory": ".", "input_hash": None, "environment": {}, "correctness": "pass", "run_track": "profiling",
            })
            atomic_write_json(ap, data)

            # 1) perf report
            f_rep = Path(tmp) / "perf-report.txt"
            f_rep.write_text("# Overhead  Command  Shared Object  Symbol\n  62.40%  solver  solver  [.] stencil_kernel\n  18.10%  solver  libm    [.] exp\n", encoding="utf-8")
            c_rep, _, _ = ingest_perf(proj / "analysis", "run-p1", f_rep, tier="tier3")
            self.assertEqual(c_rep, 2)

            # 2) LIKWID + bind real DRAM bytes to data-solver-arr
            f_lik = Path(tmp) / "likwid.txt"
            f_lik.write_text(
                "LIKWID Group MEM_DP\n"
                "| Metric | Value |\n"
                "| DP [MFLOP/s] | 45000.0 |\n"
                "| Memory bandwidth [MBytes/s] | 120000.0 |\n"
                "| Memory data volume [GBytes] | 4.5 |\n"
                "| Operational intensity | 0.375 |\n",
                encoding="utf-8",
            )
            c_lik, _, _ = ingest_perf(proj / "analysis", "run-p1", f_lik, tier="tier2", bind_data_object="data-solver-arr")
            self.assertEqual(c_lik, 4)

            # 3) nsys stats CSV
            f_nsys = Path(tmp) / "nsys.csv"
            f_nsys.write_text(
                "Time (%),Total Time (ns),Instances,Operation,Total (MB)\n"
                "75.0,1500000000,10,jacobi_kernel,\n"
                "25.0,500000000,4,[CUDA memcpy HtoD],512.0\n",
                encoding="utf-8",
            )
            c_nsys, _, _ = ingest_perf(proj / "analysis", "run-p1", f_nsys, tier="tier1")
            self.assertEqual(c_nsys, 3)

            # 4) ncu CSV
            f_ncu = Path(tmp) / "ncu.csv"
            f_ncu.write_text(
                '"Kernel Name","Metric Name","Metric Unit","Metric Value"\n'
                '"jacobi_kernel","sm__throughput.avg.pct_of_peak_sustained_elapsed","%","68.4"\n'
                '"jacobi_kernel","l1tex__t_sector_hit_rate.pct","%","81.2"\n',
                encoding="utf-8",
            )
            c_ncu, _, _ = ingest_perf(proj / "analysis", "run-p1", f_ncu, tier="tier3")
            self.assertEqual(c_ncu, 2)

            # 5) mpiP report
            f_mpip = Path(tmp) / "mpip.txt"
            f_mpip.write_text(
                "@ mpiP\n"
                "Task    AppTime    MPITime     MPI%\n"
                "   *      12.50       2.50    20.00\n"
                "Aggregate Sent Message Size : 256.0 MB\n",
                encoding="utf-8",
            )
            c_mpip, _, _ = ingest_perf(proj / "analysis", "run-p1", f_mpip, tier="tier1")
            self.assertEqual(c_mpip, 5)

            final = load_analysis(ap)
            self.assertEqual(validate(final), [])
            arr_obj = next(d for d in final["data_objects"] if d["id"] == "data-solver-arr")
            self.assertAlmostEqual(arr_obj["measured_traffic_bytes"], 4.5e9)
            self.assertEqual(arr_obj["measured_traffic_status"], "measured")

    def test_p1_git_worktree_and_content_addressed_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "wt-proj"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "shared_lib.py").write_text("X = " + ("1" * 4096) + "\n", encoding="utf-8")
            (src / "main.py").write_text("print('v0')\n", encoding="utf-8")

            # Make proj a real Git repo
            subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "tester"], cwd=proj, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "tester@example.com"], cwd=proj, check=True, capture_output=True)
            subprocess.run(["git", "add", "."], cwd=proj, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=proj, check=True, capture_output=True)

            ap = initialize(proj / "analysis", "Worktree & Dedup Test", project_root=proj)
            create_snapshot(proj / "analysis", "V0-base", "native", src, description="base")

            # Create a second snapshot where shared_lib.py is unchanged -> content dedup saves bytes!
            wt_dir = proj / "versions" / "experimental" / "wt-opt-1"
            wt_res = create_git_worktree(
                proj / "analysis", proj, wt_dir, branch_name="opt/test-branch",
                version_id="V1-wt", role="experimental", parent_version_id="V0-base",
            )
            self.assertTrue(Path(wt_res["worktree_path"]).is_dir())
            wts = list_git_worktrees(proj)
            self.assertGreaterEqual(len(wts), 2)

            # Modify only main.py in another dir and snapshot V2 to verify dedup ratio > 1.0
            mod_dir = Path(tmp) / "mod-src"
            shutil.copytree(src, mod_dir)
            (mod_dir / "main.py").write_text("print('v2')\n", encoding="utf-8")
            create_snapshot(proj / "analysis", "V2-mod", "experimental", mod_dir, parent_version_id="V0-base")

            stats = storage_stats(proj / "analysis")
            self.assertGreater(stats["saved_bytes"], 4000)
            self.assertGreater(stats["dedup_ratio"], 1.2)
            v2_int = verify_version_integrity(proj / "analysis", "V2-mod")
            self.assertEqual(v2_int["integrity_status"], "verified")
            self.assertTrue(v2_int["readonly_enforced"])

            # P0-1: Verify object-store immutability & zero writable hardlinks
            v0_snap = proj / "versions" / "native" / "V0-base"
            self.assertFalse((v0_snap / "source").exists(), "Snapshot must not expose hardlinked source/ directory")
            self.assertFalse(bool((v0_snap / "manifest.json").stat().st_mode & stat.S_IWRITE))
            obj_files = [p for p in (proj / "versions" / "objects").rglob("*") if p.is_file()]
            self.assertGreaterEqual(len(obj_files), 3)
            for blob in obj_files:
                self.assertFalse(bool(blob.stat().st_mode & stat.S_IWRITE), f"Object blob must be OS read-only: {blob}")
                with self.assertRaises(PermissionError):
                    blob.write_bytes(b"corrupted")

            # project_config write guardrail blocks writing into objects store or any existing snapshot
            cfg = load_project_config(proj / "analysis")
            with self.assertRaises(ValueError):
                assert_safe_write_target(cfg, proj / "versions" / "objects" / "ab" / "test")
            with self.assertRaises(ValueError):
                assert_safe_write_target(cfg, proj / "versions" / "experimental" / "V2-mod" / "hack.txt")

            # Restoring a version creates fresh writable copies; editing them NEVER mutates objects or historical versions
            restored_dir = Path(tmp) / "restored-v0"
            restore_version(proj / "analysis", "V0-base", restored_dir)
            (restored_dir / "shared_lib.py").write_text("MUTATED_WORKING_COPY\n", encoding="utf-8")
            self.assertEqual(verify_version_integrity(proj / "analysis", "V0-base")["integrity_status"], "verified")
            self.assertEqual(verify_version_integrity(proj / "analysis", "V2-mod")["integrity_status"], "verified")

            # Forced tampering (after explicit chmod) is caught immediately by verify_version_integrity!
            victim = obj_files[0]
            orig_bytes = victim.read_bytes()
            os.chmod(victim, stat.S_IREAD | stat.S_IWRITE)
            victim.write_bytes(b"TAMPERED")
            os.chmod(victim, stat.S_IREAD)
            # At least one version referencing victim must now report corrupted
            statuses = [verify_version_integrity(proj / "analysis", vid)["integrity_status"] for vid in ("V0-base", "V2-mod")]
            self.assertIn("corrupted", statuses)
            # Restore blob before cleanup
            os.chmod(victim, stat.S_IREAD | stat.S_IWRITE)
            victim.write_bytes(orig_bytes)
            os.chmod(victim, stat.S_IREAD)

            remove_git_worktree(proj, wt_dir, force=True)
            self.assertEqual(validate(load_analysis(ap)), [])

    def test_p1_incremental_render_cache_hit_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "inc-proj"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "app.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
            ap = initialize(proj / "analysis", "Incremental Render Test", project_root=proj)
            scan_codebase(proj / "analysis")
            out_html = proj / "analysis" / "reports" / "workbench.html"

            r1 = render_incremental(ap, out_html, source_root=src, asset_root=proj / "analysis")
            self.assertEqual(len(r1["rebuilt_modules"]), 5)
            self.assertEqual(r1["cached_modules"], [])

            r2 = render_incremental(ap, out_html, source_root=src, asset_root=proj / "analysis")
            self.assertEqual(r2["rebuilt_modules"], [])
            self.assertEqual(len(r2["cached_modules"]), 5)

            r3 = render_incremental(ap, out_html, source_root=src, asset_root=proj / "analysis", changed_modules=["sources"])
            self.assertEqual(r3["rebuilt_modules"], ["sources"])
            self.assertEqual(len(r3["cached_modules"]), 4)

            # P0-2: Modify source file on disk WITHOUT modifying analysis.json -> cache MUST invalidate automatically and mark stale!
            (src / "app.py").write_text("def f(x):\n    return x + 999  # modified on disk\n", encoding="utf-8")
            r4 = render_incremental(ap, out_html, source_root=src, asset_root=proj / "analysis")
            self.assertEqual(r4["rebuilt_modules"], ["sources"])
            self.assertEqual(len(r4["cached_modules"]), 4)

            html_text = out_html.read_text(encoding="utf-8")
            m = re.search(r'<script type="application/json" id="payload">(.*?)</script>', html_text, re.S)
            self.assertIsNotNone(m)
            payload = json.loads(m.group(1))
            src_snap = payload["snapshots"]["src-app-f"]
            self.assertEqual(src_snap["state"], "stale")
            self.assertEqual(src_snap["snippet_lines"], [])

    def test_p2_real_2d_heat_pde_stage_probe_and_vectorized_optimization(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "heat2d-pde-real"
            src = proj / "src"
            src.mkdir(parents=True)

            # Real 2D Heat Diffusion Stencil Solver (pure Python baseline)
            (src / "heat2d.py").write_text(
                "import sys\n"
                "def stencil_step(u, un, n):\n"
                "    for i in range(1, n - 1):\n"
                "        row = i * n\n"
                "        for j in range(1, n - 1):\n"
                "            idx = row + j\n"
                "            un[idx] = 0.25 * (u[idx - n] + u[idx + n] + u[idx - 1] + u[idx + 1])\n\n"
                "def main():\n"
                "    n, steps = 64, 40\n"
                "    u = [0.0] * (n * n)\n"
                "    un = [0.0] * (n * n)\n"
                "    for j in range(n):\n"
                "        u[j] = 100.0\n"
                "        un[j] = 100.0\n"
                "    for _ in range(steps):\n"
                "        stencil_step(u, un, n)\n"
                "        u, un = un, u\n"
                "    with open('checksum.txt', 'w') as f:\n"
                "        f.write(f'{sum(u):.10f}\\n')\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n",
                encoding="utf-8",
            )
            (src / "verify_checksum.py").write_text(
                "import sys\n"
                "val = float(open('checksum.txt').read().strip())\n"
                "ref = float(open(sys.argv[1]).read().strip()) if len(sys.argv) > 1 else val\n"
                "assert abs(val - ref) < 1e-8 and val > 6000.0, f'mismatch: {val} vs {ref}'\n",
                encoding="utf-8",
            )

            ap = initialize(proj / "analysis", "2D Heat Diffusion PDE Real Case", project_root=proj, source_revision="heat2d-v0")
            scan_codebase(proj / "analysis")
            scan_dataflow(proj / "analysis")
            create_snapshot(proj / "analysis", "V0-heat-native", "native", src, description="纯 Python 二维热传导基线")

            # 1. Verify C/OpenMP/MPI stage probe header generation (including MPI per-rank init) AND real Python StageTimer execution
            c_hdr = emit_c_stage_probe_header(proj / "versions" / "annotated" / "ot4sc_stage_probe.h")
            self.assertTrue(c_hdr.is_file())
            hdr_text = c_hdr.read_text(encoding="utf-8")
            self.assertIn("OT4SC_PROBE_RECORD", hdr_text)
            self.assertIn("OT4SC_PROBE_INIT_MPI", hdr_text)

            trace_jsonl = proj / "versions" / "annotated" / "stage-events.jsonl"
            timer = StageTimer(trace_jsonl, run_id="run-stage-probe", version_id="V0-heat-native")
            n, steps = 64, 40
            u = [0.0] * (n * n)
            un = [0.0] * (n * n)
            with timer.stage("phys-init", label="Boundary Init", rank=0, thread=0, iterations=n):
                for j in range(n):
                    u[j] = 100.0
                    un[j] = 100.0
            total_bytes = steps * (n - 2) * (n - 2) * 5 * 8
            # Analytical byte count is strictly marked bytes_kind="theoretical", NEVER hardware measured DRAM traffic!
            with timer.stage("phys-stencil", label="2D 5-Point Stencil", rank=0, thread=0, iterations=steps, bytes_transferred=total_bytes, bytes_kind="theoretical"):
                for _ in range(steps):
                    for i in range(1, n - 1):
                        row = i * n
                        for j in range(1, n - 1):
                            idx = row + j
                            un[idx] = 0.25 * (u[idx - n] + u[idx + n] + u[idx - 1] + u[idx + 1])
                    u, un = un, u

            st_res = ingest_stage_trace(
                proj / "analysis", "run-stage-probe", trace_jsonl,
                command="python heat2d.py (StageTimer instrumented)", cwd=src,
                bind_data_object="data-heat2d-u",
                traffic_kind="theoretical",
            )
            self.assertEqual(st_res["stages"], 2)
            self.assertEqual(st_res["theoretical_bytes"], float(total_bytes))
            self.assertIsNone(st_res["instrumented_bytes"])

            # 2. Clean native baseline (3 repeats)
            run_and_record(
                proj / "analysis", "run-heat-base", [sys.executable, "heat2d.py"], src,
                version_role="native", run_track="clean_benchmark", repeats=3,
                check_command=f'"{sys.executable}" verify_checksum.py',
            )
            ref_chk_file = proj / "build" / "ref_checksum.txt"
            ref_chk_file.write_text((src / "checksum.txt").read_text(encoding="utf-8"), encoding="utf-8")

            # 3. Controlled optimization experiment (NumPy vectorized 5-point stencil if available, else local-var/slice optimized Python)
            started = start_optimization(proj / "analysis", "exp-heat-vec", "V0-heat-native", "向量化五点差分更新内核")
            cand_dir = Path(started["work_dir"])
            (cand_dir / "heat2d.py").write_text(
                "import numpy as np\n"
                "def main():\n"
                "    n, steps = 64, 40\n"
                "    u = np.zeros((n, n), dtype=np.float64)\n"
                "    un = np.zeros((n, n), dtype=np.float64)\n"
                "    u[0, :] = 100.0\n"
                "    un[0, :] = 100.0\n"
                "    for _ in range(steps):\n"
                "        un[1:-1, 1:-1] = 0.25 * (u[:-2, 1:-1] + u[2:, 1:-1] + u[1:-1, :-2] + u[1:-1, 2:])\n"
                "        u, un = un, u\n"
                "    with open('checksum.txt', 'w') as f:\n"
                "        f.write(f'{float(u.sum()):.10f}\\n')\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n",
                encoding="utf-8",
            )
            exp_res = run_optimization_experiment(
                proj / "analysis", "exp-heat-vec", "run-heat-base", "run-heat-opt", cand_dir,
                [sys.executable, "heat2d.py"],
                check_command=f'"{sys.executable}" verify_checksum.py "{ref_chk_file}"',
                repeats=3,
            )
            self.assertEqual(exp_res["correctness"], "pass")
            self.assertIsNotNone(exp_res["speedup"])

            decide_experiment(proj / "analysis", "exp-heat-vec", "accepted")
            data = load_analysis(ap)
            self.assertEqual(validate(data), [])
            u_obj = next(d for d in data["data_objects"] if d["id"] == "data-heat2d-u")
            # P0-3 strict separation: theoretical formula populates ONLY theoretical_bytes, NOT hardware measured_traffic_bytes!
            self.assertEqual(u_obj["theoretical_bytes"], float(total_bytes))
            self.assertIsNone(u_obj["instrumented_bytes"])
            self.assertEqual(u_obj["instrumented_bytes_status"], "not_probed")
            self.assertIsNone(u_obj["measured_traffic_bytes"])
            self.assertEqual(u_obj["measured_traffic_status"], "not_probed")

    def test_p0_3_three_way_traffic_separation_and_roofline_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "traffic-proj"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "solver.py").write_text("def step(u):\n    u[0] = u[1]\n", encoding="utf-8")
            ap = initialize(proj / "analysis", "3-Way Traffic Separation", project_root=proj)
            scan_codebase(proj / "analysis")
            scan_dataflow(proj / "analysis")

            # 1. Software-instrumented transfer bytes -> instrumented_bytes ONLY (hardware measured_traffic_bytes stays null!)
            tr_file = Path(tmp) / "inst.jsonl"
            tr_file.write_text(
                json.dumps({"stage_id": "halo", "label": "Halo Exchange", "start_ms": 0.0, "end_ms": 5.0, "duration_ms": 5.0, "rank": 0, "iterations": 1, "bytes_transferred": 1048576, "bytes_kind": "instrumented"}) + "\n",
                encoding="utf-8",
            )
            ingest_stage_trace(proj / "analysis", "run-inst", tr_file, bind_data_object="data-solver-u", traffic_kind="instrumented")
            d1 = load_analysis(ap)
            u1 = next(d for d in d1["data_objects"] if d["id"] == "data-solver-u")
            self.assertEqual(u1["instrumented_bytes"], 1048576.0)
            self.assertEqual(u1["instrumented_bytes_status"], "measured")
            self.assertIsNone(u1["measured_traffic_bytes"])
            self.assertEqual(u1["measured_traffic_status"], "not_probed")

            # 2. mpiP message volume -> instrumented_bytes (NOT hardware DRAM counter)
            f_mpip = Path(tmp) / "mpip.txt"
            f_mpip.write_text("@ mpiP\nTask    AppTime    MPITime     MPI%\n   *      10.00       2.00    20.00\nAggregate Sent Message Size : 2.0 MB\n", encoding="utf-8")
            ingest_perf(proj / "analysis", "run-inst", f_mpip, tier="tier1", bind_data_object="data-solver-u")
            d2 = load_analysis(ap)
            u2 = next(d for d in d2["data_objects"] if d["id"] == "data-solver-u")
            self.assertAlmostEqual(u2["instrumented_bytes"], 2e6)
            self.assertIsNone(u2["measured_traffic_bytes"])

            # 3. Roofline MUST refuse to generate point from instrumented_bytes alone (requires hardware dram_bytes)
            rm = analyze_performance_model(proj / "analysis", run_id="run-inst")
            self.assertEqual(rm["roofline"]["status"], "insufficient_data")

            # 4. LIKWID hardware counter -> measured_traffic_bytes
            f_lik = Path(tmp) / "likwid.txt"
            f_lik.write_text("LIKWID Group MEM_DP\n| Metric | Value |\n| Memory data volume [GBytes] | 3.2 |\n", encoding="utf-8")
            ingest_perf(proj / "analysis", "run-inst", f_lik, tier="tier2", bind_data_object="data-solver-u")
            d3 = load_analysis(ap)
            self.assertEqual(validate(d3), [])
            u3 = next(d for d in d3["data_objects"] if d["id"] == "data-solver-u")
            self.assertAlmostEqual(u3["measured_traffic_bytes"], 3.2e9)
            self.assertEqual(u3["measured_traffic_status"], "measured")

    def test_p1_1_mpi_multi_rank_logs_and_imbalance_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "mpi-ranks"
            (proj / "src").mkdir(parents=True)
            ap = initialize(proj / "analysis", "MPI Multi-Rank Case", project_root=proj)
            rank_dir = Path(tmp) / "rank-traces"
            rank_dir.mkdir()

            # 4 per-rank JSONL logs (simulating OT4SC_PROBE_INIT_MPI) with Rank 2 slow (load imbalance!)
            durations = {0: 10.0, 1: 10.5, 2: 18.5, 3: 11.0}  # avg=12.5, max=18.5, imbalance=1.48x
            for rk, dur in durations.items():
                (rank_dir / f"stage-events.rank{rk}.jsonl").write_text(
                    json.dumps({"stage_id": "compute-stencil", "label": "Stencil Kernel", "start_ms": 0.0, "end_ms": dur, "duration_ms": dur, "rank": rk, "thread": 0, "iterations": 50}) + "\n"
                    + json.dumps({"stage_id": "mpi-halo", "label": "MPI Halo Exchange", "start_ms": dur, "end_ms": dur + 2.0, "duration_ms": 2.0, "rank": rk, "thread": 0, "iterations": 50, "bytes_transferred": 65536}) + "\n",
                    encoding="utf-8",
                )

            res = ingest_stage_trace(proj / "analysis", "run-mpi-4r", rank_dir, command="mpirun -np 4 ./solver")
            self.assertEqual(res["rank_count"], 4)
            self.assertEqual(res["stages"], 2)
            self.assertGreaterEqual(res["max_imbalance_ratio"], 1.45)

            stencil_stat = next(s for s in res["mpi_rank_stats"] if s["stage_id"] == "compute-stencil")
            self.assertEqual(stencil_stat["slowest_rank"], 2)
            self.assertEqual(stencil_stat["fastest_rank"], 0)
            self.assertAlmostEqual(stencil_stat["avg_ms"], 12.5)
            self.assertAlmostEqual(stencil_stat["imbalance_ratio"], 1.48)

            data = load_analysis(ap)
            self.assertEqual(validate(data), [])
            self.assertTrue(any(b["category"] == "load_imbalance" for b in data["bottlenecks"]))
            self.assertTrue(all("start_ms" in e and "end_ms" in e for e in data["execution_trace"]["parallel_events"]))
            html = render(data, asset_root=proj / "analysis")
            self.assertIn("MPI 多 Rank 阶段耗时与负载均衡统计", html)
            self.assertIn("并行 Rank 时间线泳道", html)

    def test_p1_2_clang_ast_json_parser_and_honest_fallback(self):
        c_code = (
            "#include <mpi.h>\n"
            "void helper(double *a, int n) {\n"
            "    for (int i = 0; i < n; i++) { a[i] *= 2.0; }\n"
            "}\n"
            "void compute_step(double *a, int n) {\n"
            "    #pragma omp parallel for\n"
            "    for (int i = 0; i < n; i++) {\n"
            "        helper(a, n);\n"
            "    }\n"
            "    MPI_Allreduce(a, a, n, MPI_DOUBLE, MPI_SUM, MPI_COMM_WORLD);\n"
            "}\n"
        )
        # Genuine Clang `-Xclang -ast-dump=json` AST structure
        fake_clang_ast = {
            "kind": "TranslationUnitDecl",
            "inner": [
                # Included system header decl (MUST be skipped!)
                {
                    "kind": "FunctionDecl",
                    "name": "MPI_Allreduce",
                    "loc": {"file": "/usr/include/mpi.h", "line": 42, "includedFrom": {"file": "solver.c"}},
                    "inner": [{"kind": "CompoundStmt"}],
                },
                {
                    "kind": "FunctionDecl",
                    "name": "helper",
                    "loc": {"file": "solver.c", "line": 2},
                    "range": {"begin": {"file": "solver.c", "line": 2}, "end": {"line": 4}},
                    "inner": [
                        {"kind": "ParmVarDecl", "name": "a"},
                        {"kind": "ParmVarDecl", "name": "n"},
                        {"kind": "CompoundStmt", "inner": [{"kind": "ForStmt", "inner": []}]},
                    ],
                },
                {
                    "kind": "FunctionDecl",
                    "name": "compute_step",
                    "loc": {"file": "solver.c", "line": 5},
                    "range": {"begin": {"file": "solver.c", "line": 5}, "end": {"line": 11}},
                    "inner": [
                        {"kind": "ParmVarDecl", "name": "a"},
                        {"kind": "ParmVarDecl", "name": "n"},
                        {
                            "kind": "CompoundStmt",
                            "inner": [
                                {
                                    "kind": "OMPParallelForDirective",
                                    "inner": [
                                        {
                                            "kind": "ForStmt",
                                            "inner": [
                                                {
                                                    "kind": "CallExpr",
                                                    "inner": [{"kind": "ImplicitCastExpr", "inner": [{"kind": "DeclRefExpr", "referencedDecl": {"name": "helper"}}]}],
                                                }
                                            ],
                                        }
                                    ],
                                },
                                {
                                    "kind": "CallExpr",
                                    "inner": [{"kind": "ImplicitCastExpr", "inner": [{"kind": "DeclRefExpr", "referencedDecl": {"name": "MPI_Allreduce"}}]}],
                                },
                            ],
                        },
                    ],
                },
            ],
        }
        funcs, calls, has_entry, par = parse_clang_ast_json(fake_clang_ast, "solver.c", c_code, "0" * 64)
        self.assertEqual([f["symbol"] for f in funcs], ["helper", "compute_step"])
        self.assertEqual(funcs[1]["loops"], 1)
        self.assertEqual(funcs[1]["args"], ["a", "n"])
        self.assertIn("helper", calls["compute_step"])
        self.assertIn("MPI_Allreduce", calls["compute_step"])
        self.assertIn("openmp", par)
        self.assertIn("mpi", par)
        self.assertFalse(has_entry)

        # End-to-end scan_codebase using clang_ast_map vs honest regex fallback when clang is absent
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "clang-proj"
            src = proj / "src"
            src.mkdir(parents=True)
            (src / "solver.c").write_text(c_code, encoding="utf-8")
            ap = initialize(proj / "analysis", "Clang AST Test", project_root=proj)

            res_ast = scan_codebase(proj / "analysis", clang_ast_map={"solver.c": fake_clang_ast})
            self.assertEqual(res_ast["adapters_used"]["solver.c"], "clang-ast")
            self.assertEqual(res_ast["static_call_edges"], 1)

            with patch("analyze_code_and_dataflow.shutil.which", return_value=None):
                res_fb = scan_codebase(proj / "analysis")
            self.assertEqual(res_fb["adapters_used"]["solver.c"], "regex-fallback")
            data = load_analysis(ap)
            self.assertEqual(validate(data, src), [])
            self.assertTrue(any(g["id"] == "gap-clang-ast-unavailable" for g in data["gaps"]))

    def test_p1_4_svg_adaptive_layout_and_12_view_regression(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "svg-layout-proj"
            (proj / "src").mkdir(parents=True)
            ap = initialize(proj / "analysis", "超长中英文混合科学计算名称 (OpenLB / LAMMPS 2D Thermal-Fluid Solver Benchmark)", project_root=proj)

            # Generate schematic SVG & hardware architecture SVG with long CJK+English labels
            record_background(proj / "analysis", {
                "evidence": [{"id": "ev-bg-svg", "kind": "document", "source_origin": "official_doc", "locator": "doc.md", "scope": "test"}],
                "background": {
                    "online_research_status": "source_confirmed",
                    "subject": {"title": "超长科学背景标题：三维非定常纳维-斯托克斯与格子玻尔兹曼多相流耦合求解模型", "domain": "计算流体力学 (CFD)", "summary": "测试长文本自适应边框", "evidence_ids": ["ev-bg-svg"]},
                    "mathematical_model": {
                        "summary": "控制方程测试",
                        "governing_equations": [{"name": "Boltzmann-BGK Transport Equation (D3Q19)", "expression": "f_i(x + c_i dt, t + dt) - f_i(x, t) = -(f_i - f_i^eq) / tau", "meaning": "碰撞与迁移演化"}],
                        "evidence_ids": ["ev-bg-svg"],
                    },
                },
            }, generate_schematic=True)
            record_hardware_research(proj / "analysis", {
                "evidence": [{"id": "ev-hw-svg", "kind": "document", "source_origin": "official_doc", "locator": "spec.pdf", "scope": "hw"}],
                "target_platform": {"name": "Dual-Socket Intel Xeon Platinum 8468 + NVIDIA H100 SXM5 80GB (NVLink 4.0)"},
                "research": [{
                    "id": "hw-svg-1", "component": "gpu", "name": "H100 SXM5 HBM3 Bandwidth", "value": 3350.0, "unit": "GB/s",
                    "probe_status": "source_confirmed", "source_origin": "official_doc", "evidence_ids": ["ev-hw-svg"],
                }],
            }, generate_diagram=True)

            # Validate generated SVG XML viewBox bounds contain all rects and wrapped text cleanly
            bg_svg = proj / "analysis" / "01_background" / "schematic_overview.svg"
            hw_svg = proj / "analysis" / "07_hardware" / "research" / "hardware_architecture.svg"
            for svg_path in (bg_svg, hw_svg):
                self.assertTrue(svg_path.is_file(), f"Missing generated SVG: {svg_path}")
                root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
                vb = [float(x) for x in root.attrib["viewBox"].split()]
                vb_w, vb_h = vb[2], vb[3]
                for el in root.iter():
                    tag = el.tag.split("}")[-1]
                    if tag == "rect":
                        w_raw = el.attrib.get("width", "0")
                        h_raw = el.attrib.get("height", "0")
                        if "%" in w_raw or "%" in h_raw:
                            continue
                        rx = float(el.attrib.get("x", 0))
                        ry = float(el.attrib.get("y", 0))
                        rw = float(w_raw)
                        rh = float(h_raw)
                        self.assertLessEqual(rx + rw, vb_w + 1.0, f"rect exceeds SVG width in {svg_path.name}")
                        self.assertLessEqual(ry + rh, vb_h + 1.0, f"rect exceeds SVG height in {svg_path.name}")

            # Verify 12-view Workbench HTML contains all views, progressive-disclosure drawer, zero inline SVG, channel UI, 3-way traffic, and MPI stats
            html = render(load_analysis(ap), asset_root=proj / "analysis", project_config=load_project_config(proj / "analysis"))
            self.assertNotIn("<svg", html.lower())
            for marker in (
                "page-overview", "page-background", "page-hw-research", "page-hw-probing",
                "page-physical", "page-dual", "page-execution", "page-dataflow",
                "page-performance", "page-ideas", "page-experiments", "page-versions",
                "detail-drawer", "stage-tabs", "tree-node", "roofline-canvas",
                "renderResearchChannels", "理论字节量", "插桩访问量", "硬件实测流量",
            ):
                self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main()
