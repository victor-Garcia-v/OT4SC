"""Synchronize canonical contracts, schema, and engineering scripts into independently distributable SciSim-Opt skills."""
import argparse
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent.parent


def resource_pairs():
    for skill in sorted((ROOT / "skills").iterdir()):
        if not skill.is_dir():
            continue
        skill_md = (skill / "SKILL.md").read_text(encoding="utf-8")
        yield ROOT / "contracts/data-contract.md", skill / "references/data-contract.md"
        if "adapter-protocol.md" in skill_md:
            yield ROOT / "contracts/adapter-protocol.md", skill / "references/adapter-protocol.md"
        if "perf-profiling-guide.md" in skill_md:
            yield ROOT / "contracts/perf-profiling-guide.md", skill / "references/perf-profiling-guide.md"
        if "hpc-competition-guide.md" in skill_md:
            yield ROOT / "contracts/hpc-competition-guide.md", skill / "references/hpc-competition-guide.md"

    workflow = ROOT / "skills/workbench-workflow"
    yield ROOT / "schemas/analysis.schema.json", workflow / "references/analysis.schema.json"
    for name in (
        "init_project.py", "analysis_io.py", "project_config.py", "validate_analysis.py",
        "merge_analysis.py", "migrate_analysis.py", "record_background.py", "web_research.py",
        "hardware_manager.py", "analyze_code_and_dataflow.py", "stage_instrument.py", "perf_model.py",
        "idea_pool.py", "version_manager.py", "experiment_runner.py",
        "generate_problem_rules.py", "run_and_record.py", "ingest_perf.py",
        "link_perf_opt.py", "render_viewer.py", "workbench_server.py", "import_scisim_example.py",
    ):
        src = ROOT / "scripts" / name
        if src.is_file():
            yield src, workflow / "scripts" / name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale = []
    count = 0
    for source, target in resource_pairs():
        if not target.is_file() or source.read_bytes() != target.read_bytes():
            if args.check:
                stale.append(str(target.relative_to(ROOT)))
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        count += 1
    if stale:
        parser.exit(1, "Out-of-sync resources:\n" + "\n".join(stale) + "\n")
    print(f"PASS: {count} bundled resources {'checked' if args.check else 'synchronized'}")


if __name__ == "__main__":
    main()
