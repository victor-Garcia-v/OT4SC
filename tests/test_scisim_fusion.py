"""Fusion regression tests: SciSim-Opt numbered layout, OpenFOAM DrivAer C++ (.C/.H) scan, polygon hotspots + markers in visual_canvas, and DrivAer 12-view Workbench."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from analysis_io import load_analysis
from project_config import load_project_config
from render_viewer import render
from validate_analysis import validate
from version_manager import verify_version_integrity


class SciSimOptFusionTests(unittest.TestCase):
    def test_scisim_opt_numbered_layout_and_drivaer_reports_complete(self):
        # Verify original SciSim-Opt 01-03 preserved AND 04-06 filled honestly
        for rel in (
            "analysis/01_background/report.md",
            "analysis/01_background/illustration.png",
            "analysis/02_physical_process/report.md",
            "analysis/02_physical_process/overview.png",
            "analysis/02_physical_process/hotspots.json",
            "analysis/02_physical_process/interactive.html",
            "analysis/03_code_analysis/physical_mapping.md",
            "analysis/03_code_analysis/execution_flow.md",
            "analysis/03_code_analysis/execution_overview.png",
            "analysis/04_data_parallelism/physical_dataflow.md",
            "analysis/04_data_parallelism/execution_hierarchy.md",
            "analysis/05_performance/baseline.md",
            "analysis/05_performance/performance_analysis.md",
            "analysis/06_optimization/optimization_recommendations.md",
            "analysis/analysis.json",
            "analysis/workbench.html",
        ):
            self.assertTrue((ROOT / rel).is_file(), f"Missing fused SciSim-Opt artifact: {rel}")

    def test_drivaer_analysis_validates_against_real_openfoam_cpp_source(self):
        src_root = ROOT / "example/openfoam/simpleFoam-submission"
        data = load_analysis(ROOT / "analysis/analysis.json")
        self.assertEqual(validate(data, src_root), [])

        # Real OpenFOAM C++ functions discovered by scanner (.C/.H Allman brace support)
        syms = {(n.get("extensions") or {}).get("symbol") for n in data["nodes"] if n.get("kind") == "code"}
        self.assertIn("main", syms)
        self.assertIn("Foam::lduMatrix::Amul", syms)

        # Honest unprobed policy: Roofline must remain insufficient_data and unprobed traffic null!
        self.assertEqual(data["hardware"]["roofline"]["status"], "insufficient_data")
        u_obj = next(d for d in data["data_objects"] if d["id"] == "data-drivaer-U")
        self.assertIsNotNone(u_obj["theoretical_bytes"])
        self.assertIsNone(u_obj["instrumented_bytes"])
        self.assertIsNone(u_obj["measured_traffic_bytes"])

        # Verify upstream Linux SHA-256 bit-for-bit consistency with example/openfoam/reference/README.md
        by_src = {s["id"]: s["sha256"] for s in data["sources"]}
        self.assertEqual(by_src["src-of-simplefoam-loop"], "8f04f0625e80ee1ba59d0bbabdddeaccd29a2fd278ec426c5cf31945d01f1398")
        self.assertEqual(by_src["src-of-ldu-amul"], "e2f1fb9de03bfbd7454ae5d98f1bdf91a105465d98aabfb10809ef13efbbfcae")

        # Verify immutable 0o444 read-only native baseline snapshot if built locally
        if (ROOT / "versions" / "native" / "V0-drivaer-native").is_dir():
            v_int = verify_version_integrity(ROOT / "analysis", "V0-drivaer-native")
            self.assertEqual(v_int["integrity_status"], "verified")
            self.assertTrue(v_int["readonly_enforced"])

    def test_polygon_hotspots_validation_and_workbench_rendering(self):
        src_root = ROOT / "example/openfoam/simpleFoam-submission"
        data = load_analysis(ROOT / "analysis/analysis.json")
        vc = data["visual_canvas"]
        self.assertEqual(len(vc["hotspots"]), 4)
        self.assertTrue(all(h.get("shape") == "polygon" and len(h.get("points", [])) >= 3 and len(h.get("marker", [])) == 2 for h in vc["hotspots"]))

        # Invalid polygon (< 3 points) MUST be rejected by validate()
        bad = json.loads(json.dumps(data))
        bad["visual_canvas"]["hotspots"][0]["points"] = [[0.1, 0.1], [0.2, 0.2]]
        self.assertNotEqual(validate(bad), [])

        # Rendered workbench uses ONLY real raster images (ZERO inline <svg> or SVG data URIs!), slide-over drawer, progressive disclosure, and all 12 views
        cfg = load_project_config(ROOT / "analysis")
        html = render(data, source_root=src_root, asset_root=ROOT / "analysis", project_config=cfg)
        self.assertNotIn("<svg", html.lower())
        self.assertNotIn("data:image/svg+xml", html.lower())
        self.assertIn("data:image/png;base64,", html)
        self.assertIn("data:image/jpeg;base64,", html)
        for marker in (
            "SciSim-Opt 统一科学计算分析工作台",
            "hotspot-poly",
            "hotspot-marker",
            "hotspot-nav",
            "detail-drawer",
            "stage-tabs",
            "tree-node",
            "roofline-canvas",
            "nose-stagnation",
            "rear-separation",
            "OpenFOAM Docs",
            "Foam::lduMatrix::Amul",
            "07_hardware/research/hardware_architecture.jpg",
            "04_data_parallelism/dataflow_overview.jpg",
        ):
            self.assertIn(marker, html)


if __name__ == "__main__":
    unittest.main()
