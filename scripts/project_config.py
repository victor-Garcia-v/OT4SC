"""Unified root path configuration (project.config.json) and path safety guardrails for OT4SC."""
import argparse
from datetime import datetime, timezone
from pathlib import Path

from analysis_io import atomic_write_json, load_analysis

CONFIG_SCHEMA_VERSION = "1.0"
CONFIG_FILENAME = "project.config.json"

ANALYSIS_SUBDIRS = (
    "01_background",
    "02_physical_process",
    "03_code_analysis",
    "04_data_parallelism",
    "05_performance",
    "06_optimization",
    "07_hardware/research",
    "07_hardware/probing",
    "08_versions",
    "runs",
    "experiments",
    "reports",
)

VERSION_SUBDIRS = ("native", "annotated", "experimental", "optimized")

DEFAULT_RESEARCH_CHANNELS = [
    {
        "id": "ch-arxiv",
        "name": "arXiv",
        "url": "https://arxiv.org",
        "search_url_template": "https://arxiv.org/search/?query={query}&searchtype=all",
        "category": "paper",
        "enabled": True,
        "added_by": "default",
        "resolution": "known_directory",
        "notes": "学术论文与预印本检索渠道",
    },
    {
        "id": "ch-github",
        "name": "GitHub",
        "url": "https://github.com",
        "search_url_template": "https://github.com/search?q={query}",
        "category": "code",
        "enabled": True,
        "added_by": "default",
        "resolution": "known_directory",
        "notes": "开源科学计算仓库与优化实现参考",
    },
    {
        "id": "ch-wikipedia",
        "name": "Wikipedia",
        "url": "https://en.wikipedia.org",
        "search_url_template": "https://en.wikipedia.org/w/index.php?search={query}",
        "category": "background",
        "enabled": True,
        "added_by": "default",
        "resolution": "known_directory",
        "notes": "物理概念、数学模型与方程背景参考",
    },
    {
        "id": "ch-nvidia-docs",
        "name": "NVIDIA Docs",
        "url": "https://docs.nvidia.com",
        "search_url_template": "https://docs.nvidia.com/search/index.html?q={query}",
        "category": "hardware",
        "enabled": True,
        "added_by": "default",
        "resolution": "known_directory",
        "notes": "NVIDIA GPU/CUDA/Nsight 官方硬件与编程手册",
    },
    {
        "id": "ch-intel-dev",
        "name": "Intel Developer",
        "url": "https://www.intel.com/content/www/us/en/developer",
        "search_url_template": "https://www.intel.com/content/www/us/en/search.html?ws=text#q={query}",
        "category": "hardware",
        "enabled": True,
        "added_by": "default",
        "resolution": "known_directory",
        "notes": "Intel CPU/AVX-512/AMX/oneAPI 官方架构与优化手册",
    },
    {
        "id": "ch-amd-rocm",
        "name": "AMD ROCm Docs",
        "url": "https://rocm.docs.amd.com",
        "search_url_template": "https://rocm.docs.amd.com/en/latest/search.html?q={query}",
        "category": "hardware",
        "enabled": True,
        "added_by": "default",
        "resolution": "known_directory",
        "notes": "AMD Instinct GPU/ROCm 官方文档",
    },
]


def _resolve_path(base, value):
    path = Path(value)
    if not path.is_absolute():
        path = Path(base) / path
    return path.resolve()


def _paths_overlap(a, b):
    a, b = Path(a).resolve(), Path(b).resolve()
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def build_project_config(
    project_root,
    project_name=None,
    source_root=None,
    toolkit_root=None,
    analysis_root=None,
    versions_root=None,
    optimization_root=None,
    performance_root=None,
    build_root=None,
    references_root=None,
    runs_root=None,
    experiments_root=None,
    reports_root=None,
):
    """Build a normalized project.config.json dict from explicit or default paths (Appendix A compatible)."""
    proj = Path(project_root).resolve()
    src = _resolve_path(proj, source_root) if source_root else (proj / "src").resolve()
    toolkit = _resolve_path(proj, toolkit_root) if toolkit_root else (proj / "SciSim-Opt").resolve()
    analysis = _resolve_path(proj, analysis_root) if analysis_root else (proj / "analysis").resolve()
    versions = _resolve_path(proj, versions_root) if versions_root else (proj / "versions").resolve()
    opt = _resolve_path(proj, optimization_root) if optimization_root else (versions / "optimized").resolve()
    perf = _resolve_path(proj, performance_root) if performance_root else (analysis / "05_performance").resolve()
    build = _resolve_path(proj, build_root) if build_root else (proj / "build").resolve()
    refs = _resolve_path(proj, references_root) if references_root else (proj / "references").resolve()
    runs = _resolve_path(proj, runs_root) if runs_root else (analysis / "runs").resolve()
    exps = _resolve_path(proj, experiments_root) if experiments_root else (analysis / "experiments").resolve()
    reports = _resolve_path(proj, reports_root) if reports_root else (analysis / "reports").resolve()
    ideas = (analysis / "06_optimization").resolve()

    config = {
        "config_version": CONFIG_SCHEMA_VERSION,
        "project_name": project_name or proj.name,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "paths": {
            "project_root": str(proj),
            "source_root": str(src),
            "toolkit_root": str(toolkit),
            "analysis_root": str(analysis),
            "versions_root": str(versions),
            "version_root": str(versions),
            "optimization_root": str(opt),
            "performance_root": str(perf),
            "build_root": str(build),
            "references_root": str(refs),
            "runs_root": str(runs),
            "run_root": str(runs),
            "experiments_root": str(exps),
            "experiment_root": str(exps),
            "reports_root": str(reports),
            "report_root": str(reports),
            "background_root": str((analysis / "01_background").resolve()),
            "physical_root": str((analysis / "02_physical_process").resolve()),
            "code_root": str((analysis / "03_code_analysis").resolve()),
            "dataflow_root": str((analysis / "04_data_parallelism").resolve()),
            "ideas_root": str(ideas),
            "idea_root": str(ideas),
            "hardware_research_root": str((analysis / "07_hardware" / "research").resolve()),
            "hardware_probing_root": str((analysis / "07_hardware" / "probing").resolve()),
            "version_reports_root": str((analysis / "08_versions").resolve()),
            "version_dirs": {
                role: str((versions / role).resolve()) for role in VERSION_SUBDIRS
            },
        },
        "safety": {
            "protect_source_root": True,
            "native_immutable": True,
            "objects_store_readonly": True,
            "allow_unmanaged_opt_dirs": False,
        },
        "research_channels": [dict(ch) for ch in DEFAULT_RESEARCH_CHANNELS],
    }
    return config


def validate_path_safety(config):
    """Return a list of path safety violations to prevent overwriting source_root or native baseline."""
    errors = []
    paths = config.get("paths") or {}
    required_keys = (
        "project_root", "source_root", "analysis_root", "versions_root",
        "optimization_root", "performance_root", "build_root",
        "runs_root", "experiments_root", "reports_root",
    )
    for key in required_keys:
        if not paths.get(key):
            errors.append(f"Missing required path in project.config.json: {key}")
    if errors:
        return errors

    proj = Path(paths["project_root"]).resolve()
    src = Path(paths["source_root"]).resolve()
    analysis = Path(paths["analysis_root"]).resolve()
    versions = Path(paths["versions_root"]).resolve()
    opt = Path(paths["optimization_root"]).resolve()
    build = Path(paths["build_root"]).resolve()
    native_dir = Path((paths.get("version_dirs") or {}).get("native") or (versions / "native")).resolve()

    # Never allow optimization/build/versions/analysis to equal source_root
    for label, candidate in (
        ("optimization_root", opt),
        ("versions_root", versions),
        ("build_root", build),
        ("analysis_root", analysis),
    ):
        if candidate == src:
            errors.append(f"Unsafe path collision: {label} ({candidate}) must not equal source_root ({src})")

    # If source_root is a dedicated subdirectory (not project_root itself), forbid overlap with writable roots
    if src != proj:
        for label, candidate in (
            ("optimization_root", opt),
            ("versions_root", versions),
            ("build_root", build),
            ("analysis_root", analysis),
        ):
            if _paths_overlap(src, candidate):
                errors.append(
                    f"Unsafe path overlap: {label} ({candidate}) overlaps protected source_root ({src})"
                )

    # Protect immutable native version directory from optimization or build outputs
    for label, candidate in (("optimization_root", opt), ("build_root", build)):
        if _paths_overlap(native_dir, candidate):
            errors.append(
                f"Unsafe path overlap: {label} ({candidate}) overlaps immutable native directory ({native_dir})"
            )

    return errors


def _is_inside_immutable_snapshot(target, versions_root):
    """Return the enclosing immutable snapshot directory if target falls inside any existing snapshot."""
    target = Path(target).resolve()
    versions_root = Path(versions_root).resolve()
    if not target.is_relative_to(versions_root):
        return None
    cur = target
    while cur != versions_root and cur.is_relative_to(versions_root):
        mf = cur / "manifest.json"
        if mf.is_file():
            try:
                meta = load_analysis(mf)
                if meta.get("immutable", True):
                    return cur
            except (OSError, ValueError):
                return cur
        cur = cur.parent
    return None


def assert_safe_write_target(config, target_path, allowed_root_key=None):
    """Verify target_path does not overwrite protected source_root, immutable native baseline, objects store, or any immutable historical snapshot."""
    paths = config.get("paths") or {}
    target = Path(target_path).resolve()
    proj = Path(paths["project_root"]).resolve()
    src = Path(paths["source_root"]).resolve()
    versions = Path(paths["versions_root"]).resolve()
    objects_dir = (versions / "objects").resolve()
    native_dir = Path((paths.get("version_dirs") or {}).get("native") or (versions / "native")).resolve()

    if src != proj and (target == src or target.is_relative_to(src)):
        raise ValueError(f"Refusing to write inside protected source_root: {target}")
    if target == native_dir or target.is_relative_to(native_dir):
        raise ValueError(f"Refusing to write inside immutable native version directory: {target}")
    if target == objects_dir or target.is_relative_to(objects_dir):
        raise ValueError(f"Refusing to write inside immutable content-addressed object store: {target}")
    imm_snap = _is_inside_immutable_snapshot(target, versions)
    if imm_snap is not None:
        raise ValueError(f"Refusing to write inside immutable historical version snapshot ({imm_snap}): {target}")

    if allowed_root_key:
        allowed_root = Path(paths[allowed_root_key]).resolve()
        if target != allowed_root and not target.is_relative_to(allowed_root):
            raise ValueError(
                f"Write target {target} is outside configured {allowed_root_key} ({allowed_root})"
            )
    return target


def assert_safe_delete_target(config, target_path):
    """Prevent accidental deletion of project_root, source_root, versions_root, objects store, immutable snapshots, or native baseline."""
    paths = config.get("paths") or {}
    target = Path(target_path).resolve()
    versions = Path(paths["versions_root"]).resolve()
    objects_dir = (versions / "objects").resolve()
    protected = [
        ("project_root", Path(paths["project_root"]).resolve()),
        ("source_root", Path(paths["source_root"]).resolve()),
        ("versions_root", versions),
        ("objects_store", objects_dir),
        ("analysis_root", Path(paths["analysis_root"]).resolve()),
        ("native_version_dir", Path((paths.get("version_dirs") or {}).get("native") or (versions / "native")).resolve()),
    ]
    for label, prot in protected:
        if target == prot or prot.is_relative_to(target):
            raise ValueError(f"Refusing to delete protected directory ({label}): {target}")
        if label in ("source_root", "native_version_dir", "objects_store"):
            if prot != Path(paths["project_root"]).resolve() and target.is_relative_to(prot):
                raise ValueError(f"Refusing to delete inside protected directory ({label}): {target}")
    imm_snap = _is_inside_immutable_snapshot(target, versions)
    if imm_snap is not None:
        raise ValueError(f"Refusing to delete inside immutable historical snapshot ({imm_snap}): {target}")
    return target


def find_project_config(start_path):
    """Locate project.config.json starting from a workspace or project directory."""
    current = Path(start_path).resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current / CONFIG_FILENAME, current.parent / CONFIG_FILENAME):
        if candidate.is_file():
            return candidate
    return None


def load_project_config(path_or_dir):
    """Load and safety-check project.config.json from a file or directory."""
    target = Path(path_or_dir).resolve()
    config_file = target if target.is_file() else find_project_config(target)
    if not config_file or not config_file.is_file():
        return None
    config = load_analysis(config_file)
    errors = validate_path_safety(config)
    if errors:
        raise ValueError("Invalid project.config.json:\n" + "\n".join(errors))
    return config


def save_project_config(config, config_path):
    """Validate safety and atomically persist project.config.json."""
    errors = validate_path_safety(config)
    if errors:
        raise ValueError("Unsafe project.config.json:\n" + "\n".join(errors))
    return atomic_write_json(config_path, config)


def ensure_workspace_directories(config):
    """Create all configured analysis, version, and engineering directories."""
    paths = config["paths"]
    analysis_root = Path(paths["analysis_root"])
    analysis_root.mkdir(parents=True, exist_ok=True)
    for sub in ANALYSIS_SUBDIRS:
        (analysis_root / sub).mkdir(parents=True, exist_ok=True)
    for key in ("versions_root", "optimization_root", "performance_root", "build_root", "runs_root", "experiments_root", "reports_root"):
        Path(paths[key]).mkdir(parents=True, exist_ok=True)
    for role_dir in (paths.get("version_dirs") or {}).values():
        Path(role_dir).mkdir(parents=True, exist_ok=True)
    index_file = Path(paths["versions_root"]) / "index.json"
    if not index_file.exists():
        atomic_write_json(index_file, {"schema_version": "1.0", "versions": [], "rollback_logs": []})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True, help="Scientific computing project root")
    parser.add_argument("--name", help="Project name")
    parser.add_argument("--source-root", type=Path, help="Original source directory (default: <project-root>/src)")
    parser.add_argument("--analysis-root", type=Path, help="Analysis artifacts root (default: <project-root>/analysis)")
    parser.add_argument("--versions-root", type=Path, help="Version management root (default: <project-root>/versions)")
    parser.add_argument("--optimization-root", type=Path, help="Optimization files root (default: <versions-root>/optimized)")
    parser.add_argument("--performance-root", type=Path, help="Performance artifacts root (default: <analysis-root>/performance)")
    parser.add_argument("--build-root", type=Path, help="Build outputs root (default: <project-root>/build)")
    parser.add_argument("--references-root", type=Path, help="References root (default: <project-root>/references)")
    parser.add_argument("--create-dirs", action="store_true", help="Also create all configured directories")
    args = parser.parse_args()
    try:
        cfg = build_project_config(
            args.project_root,
            project_name=args.name,
            source_root=args.source_root,
            analysis_root=args.analysis_root,
            versions_root=args.versions_root,
            optimization_root=args.optimization_root,
            performance_root=args.performance_root,
            build_root=args.build_root,
            references_root=args.references_root,
        )
        cfg_path = save_project_config(cfg, Path(args.project_root).resolve() / CONFIG_FILENAME)
        if args.create_dirs:
            ensure_workspace_directories(cfg)
        print(f"PASS: wrote {cfg_path}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Config failed: {exc}\n")


if __name__ == "__main__":
    main()
