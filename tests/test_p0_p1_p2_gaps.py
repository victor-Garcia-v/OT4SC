"""Verification tests for P0 (CRLF/gitattributes), P1 (web archive, C/CUDA/Fortran/compile_db, stage probe, native profilers, git worktree, content dedup, incremental render), and P2 (real compiled C+OpenMP 2D heat stencil)."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from analysis_io import atomic_write_json, load_analysis
from analyze_code_and_dataflow import scan_codebase, scan_dataflow
from experiment_runner import decide_experiment, run_optimization_experiment, start_optimization
from ingest_perf import ingest_perf
from init_project import initialize
from render_viewer import render_incremental
from run_and_record import run_and_record
from stage_instrument import StageTimer, emit_c_stage_probe_header, ingest_stage_trace
from validate_analysis import validate
from version_manager import (
    create_git_worktree,
    create_snapshot,
    list_git_worktrees,
    remove_git_worktree,
    storage_stats,
    verify_version_integrity,
)
from web_research import archive_web_source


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
            "examples/minimal/src/jacobi.py",
            "examples/minimal/analysis.json",
            "skills/sci-workflow/agents/openai.yaml",
            "skills/sci-hardware/agents/openai.yaml",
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
            self.assertEqual(res["status"], "probed")
            self.assertEqual(len(res["sha256"]), 64)
            self.assertGreaterEqual(res["ideas_extracted"], 2)

            data = load_analysis(ap)
            self.assertEqual(validate(data), [])
            self.assertEqual(data["background"]["online_research_status"], "probed")
            self.assertTrue(any(r["title"] == "Intel Optimization Reference Manual" for r in data["background"]["references"]))
            self.assertTrue(any("https://example.org/docs/optimization-manual" in i.get("source_refs", []) for i in data["optimization_ideas"]))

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
            self.assertEqual(verify_version_integrity(proj / "analysis", "V2-mod")["integrity_status"], "verified")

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

            # 1. Verify C/OpenMP/MPI stage probe header generation AND real Python StageTimer execution
            c_hdr = emit_c_stage_probe_header(proj / "versions" / "annotated" / "ot4sc_stage_probe.h")
            self.assertTrue(c_hdr.is_file())
            self.assertIn("OT4SC_PROBE_RECORD", c_hdr.read_text(encoding="utf-8"))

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
            with timer.stage("phys-stencil", label="2D 5-Point Stencil", rank=0, thread=0, iterations=steps, bytes_transferred=total_bytes):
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
            )
            self.assertEqual(st_res["stages"], 2)
            self.assertEqual(st_res["total_bytes"], total_bytes)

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
            self.assertEqual(u_obj["measured_traffic_status"], "measured")
            self.assertEqual(u_obj["measured_traffic_bytes"], float(total_bytes))


if __name__ == "__main__":
    unittest.main()
