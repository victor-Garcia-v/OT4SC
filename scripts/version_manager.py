"""Version snapshots, evolution tree, integrity check, non-destructive restore, branch fork, and 5-dimension comparison (Tasks 14 & 15)."""
import argparse
from datetime import datetime, timezone
import difflib
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

from analysis_io import atomic_write_json, decode_source_bytes, load_analysis
from merge_analysis import merge_analysis
from project_config import assert_safe_write_target, load_project_config
from validate_analysis import validate

SKIP_COPY_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "build", "analysis", "versions", "dist", "work", "OT4SC", "SciSim-Opt"}
READONLY_FILE_MODE = stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH
WRITABLE_FILE_MODE = stat.S_IREAD | stat.S_IWRITE | stat.S_IRGRP | stat.S_IROTH


def _set_readonly(path):
    """Apply OS-level read-only permissions (0o444) to protect immutable objects and snapshots."""
    try:
        os.chmod(path, READONLY_FILE_MODE)
    except OSError:
        pass


def _is_readonly(path):
    """Return True when the file does not have user write permission."""
    try:
        return not bool(Path(path).stat().st_mode & stat.S_IWRITE)
    except OSError:
        return False


def _lock_snapshot_tree_readonly(snap_dir):
    """Lock all files inside a completed version snapshot read-only (0o444)."""
    for entry in sorted(Path(snap_dir).rglob("*")):
        if entry.is_file():
            _set_readonly(entry)


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _versions_root(workspace):
    cfg = load_project_config(workspace)
    return Path(cfg["paths"]["versions_root"]).resolve() if cfg else (Path(workspace).resolve() / "versions")


def _load_index(vroot):
    idx_file = vroot / "index.json"
    if idx_file.is_file():
        return load_analysis(idx_file)
    return {"schema_version": "1.0", "versions": [], "rollback_logs": []}


def _git_info(directory):
    try:
        commit = subprocess.run(["git", "-C", str(directory), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5)
        if commit.returncode != 0:
            return None, None, False
        branch = subprocess.run(["git", "-C", str(directory), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, timeout=5)
        status = subprocess.run(["git", "-C", str(directory), "status", "--porcelain"], capture_output=True, text=True, timeout=5)
        return commit.stdout.strip(), branch.stdout.strip() if branch.returncode == 0 else None, bool(status.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return None, None, False


def _objects_root(vroot):
    obj_root = Path(vroot).resolve() / "objects"
    obj_root.mkdir(parents=True, exist_ok=True)
    return obj_root


def _store_object(objects_root, raw_bytes, digest):
    """Store an immutable, OS-read-only (0o444) content-addressed object blob and verify existing blobs."""
    blob = Path(objects_root) / digest[:2] / digest
    if blob.is_file():
        actual = hashlib.sha256(blob.read_bytes()).hexdigest()
        if actual != digest:
            raise ValueError(
                f"Corrupted shared object detected in object store: {blob} (expected {digest}, got {actual})"
            )
        _set_readonly(blob)
        return blob
    blob.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".obj-", suffix=".tmp", dir=blob.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw_bytes)
        _set_readonly(tmp_path)
        os.replace(tmp_path, blob)
        _set_readonly(blob)
    except Exception:
        try:
            os.chmod(tmp_path, WRITABLE_FILE_MODE)
        except OSError:
            pass
        tmp_path.unlink(missing_ok=True)
        raise
    return blob


def _archive_tree_to_objects(src_dir, objects_root):
    """Archive all source files into the read-only content-addressed object store without creating writable hardlinks."""
    src_dir = Path(src_dir).resolve()
    file_hashes = {}
    for entry in sorted(src_dir.rglob("*")):
        if not entry.is_file() or entry.is_symlink():
            continue
        rel = entry.relative_to(src_dir)
        if any(part in SKIP_COPY_DIRS for part in rel.parts):
            continue
        raw = entry.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        _store_object(objects_root, raw, digest)
        file_hashes[rel.as_posix()] = digest
    return file_hashes


def _read_snapshot_files(snap_dir, objects_root):
    """Read verified {rel_posix: bytes} from a snapshot's content-addressed object store (with legacy source/ fallback)."""
    snap_dir = Path(snap_dir).resolve()
    fh_path = snap_dir / "file_hashes.json"
    result = {}
    if fh_path.is_file():
        expected = load_analysis(fh_path)
        for rel, exp_hash in sorted(expected.items()):
            blob = Path(objects_root) / exp_hash[:2] / exp_hash
            legacy_file = snap_dir / "source" / rel
            if blob.is_file():
                raw = blob.read_bytes()
            elif legacy_file.is_file():
                raw = legacy_file.read_bytes()
            else:
                raise FileNotFoundError(f"Missing immutable object {exp_hash} for snapshot file {rel}")
            actual = hashlib.sha256(raw).hexdigest()
            if actual != exp_hash:
                raise ValueError(f"Snapshot object hash mismatch for {rel}: expected {exp_hash}, got {actual}")
            result[rel] = raw
        return result
    legacy_dir = snap_dir / "source"
    if legacy_dir.is_dir():
        for entry in sorted(legacy_dir.rglob("*")):
            if entry.is_file() and not entry.is_symlink():
                result[entry.relative_to(legacy_dir).as_posix()] = entry.read_bytes()
    return result


def _materialize_snapshot_to_dir(snap_dir, objects_root, target_dir):
    """Materialize independent writable (0o644) working copies from immutable objects (never hardlinked)."""
    target_dir = Path(target_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    files = _read_snapshot_files(snap_dir, objects_root)
    for rel, raw in files.items():
        dst = target_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        try:
            os.chmod(dst, WRITABLE_FILE_MODE)
        except OSError:
            pass
    return len(files)


def _compute_filemap_diff(files_a, files_b):
    all_keys = sorted(set(files_a) | set(files_b))
    diff_lines = []
    added, removed, modified = [], [], []

    for rel in all_keys:
        if rel not in files_a:
            added.append(rel)
            text_b, _ = decode_source_bytes(files_b[rel])
            diff_lines.extend(difflib.unified_diff([], text_b.splitlines(keepends=True), fromfile="/dev/null", tofile=f"b/{rel}"))
        elif rel not in files_b:
            removed.append(rel)
            text_a, _ = decode_source_bytes(files_a[rel])
            diff_lines.extend(difflib.unified_diff(text_a.splitlines(keepends=True), [], fromfile=f"a/{rel}", tofile="/dev/null"))
        else:
            raw_a, raw_b = files_a[rel], files_b[rel]
            if raw_a != raw_b:
                modified.append(rel)
                text_a, _ = decode_source_bytes(raw_a)
                text_b, _ = decode_source_bytes(raw_b)
                diff_lines.extend(difflib.unified_diff(text_a.splitlines(keepends=True), text_b.splitlines(keepends=True), fromfile=f"a/{rel}", tofile=f"b/{rel}"))

    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "unified_diff": "".join(diff_lines),
    }


def create_snapshot(
    workspace,
    version_id,
    role,
    source_dir,
    parent_version_id=None,
    description="",
    optimization_md="",
    decision_md="",
    user_decision="pending",
    from_version_id=None,
):
    """Create a complete 6-category immutable, OS-read-only version snapshot backed by the content-addressed object store (Appendices C & D, Task 14)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    vroot = _versions_root(workspace)
    objects_root = _objects_root(vroot)
    snap_dir = (vroot / role / version_id).resolve()
    if (snap_dir / "manifest.json").exists():
        raise FileExistsError(f"Immutable snapshot already exists for version {version_id}: {snap_dir}")

    now_iso = _now_iso()
    if from_version_id:
        integrity = verify_version_integrity(workspace, from_version_id)
        if integrity["integrity_status"] != "verified":
            raise ValueError(f"Cannot promote corrupted source version {from_version_id}: {integrity}")
        src_ver = next((v for v in data.get("versions", []) if v["id"] == from_version_id), None)
        if not src_ver or not src_ver.get("snapshot_dir"):
            raise ValueError(f"Source version snapshot not found: {from_version_id}")
        src_snap = Path(src_ver["snapshot_dir"]).resolve()
        src_files = _read_snapshot_files(src_snap, objects_root)
        file_hashes = {}
        for rel, raw in src_files.items():
            digest = hashlib.sha256(raw).hexdigest()
            _store_object(objects_root, raw, digest)
            file_hashes[rel] = digest
        git_commit = src_ver.get("git_commit")
        git_branch = src_ver.get("git_branch")
    else:
        if source_dir is None:
            raise ValueError("Either source_dir or from_version_id must be provided")
        src_dir = Path(source_dir).resolve()
        if not src_dir.is_dir():
            raise FileNotFoundError(f"Source directory not found: {src_dir}")
        git_commit, git_branch, _ = _git_info(src_dir)
        file_hashes = _archive_tree_to_objects(src_dir, objects_root)

    snap_dir.mkdir(parents=True, exist_ok=True)
    # 1. Immutable content-addressed file hash index + patch vs parent
    atomic_write_json(snap_dir / "file_hashes.json", file_hashes)
    source_digest = hashlib.sha256(
        "\n".join(f"{k}:{v}" for k, v in sorted(file_hashes.items())).encode("utf-8")
    ).hexdigest()[:16]
    resolved_rev = git_commit or f"snap:{source_digest}"

    patch_text = ""
    if parent_version_id:
        parent_rec = next((v for v in data.get("versions", []) if v["id"] == parent_version_id), None)
        if parent_rec and parent_rec.get("snapshot_dir"):
            parent_snap = Path(parent_rec["snapshot_dir"]).resolve()
            if parent_snap.is_dir():
                try:
                    parent_files = _read_snapshot_files(parent_snap, objects_root)
                    cur_files = _read_snapshot_files(snap_dir, objects_root)
                    patch_text = _compute_filemap_diff(parent_files, cur_files)["unified_diff"]
                except (OSError, ValueError):
                    patch_text = ""
    (snap_dir / "changes.patch").write_text(patch_text, encoding="utf-8", newline="\n")

    # 2. Environment & Hardware snapshot
    atomic_write_json(snap_dir / "environment.json", {
        "captured_at": now_iso,
        "project_environment": data["project"].get("environment", {}),
        "commands": data["project"].get("commands", {}),
        "correctness_criteria": data["project"].get("correctness_criteria", []),
    })
    atomic_write_json(snap_dir / "hardware.json", data.get("hardware", {}))

    # 3. Analysis snapshot (physical, code-map, execution, dataflow, full analysis)
    (snap_dir / "analysis").mkdir(parents=True, exist_ok=True)
    atomic_write_json(snap_dir / "analysis" / "analysis.json", data)
    atomic_write_json(snap_dir / "analysis" / "physical.json", data.get("numerical_model", {}))
    atomic_write_json(snap_dir / "analysis" / "code-map.json", {
        "sources": data.get("sources", []),
        "code_nodes": [n for n in data.get("nodes", []) if n.get("kind") == "code"],
        "edges": data.get("edges", []),
    })
    atomic_write_json(snap_dir / "analysis" / "execution.json", data.get("execution_trace", {}))
    atomic_write_json(snap_dir / "analysis" / "dataflow.json", data.get("data_objects", []))

    # 4. Performance & Correctness snapshot
    (snap_dir / "performance").mkdir(parents=True, exist_ok=True)
    (snap_dir / "correctness").mkdir(parents=True, exist_ok=True)
    ver_runs = [r for r in data.get("runs", []) if r.get("version_id") == version_id or r.get("version_role") == role]
    ver_run_ids = {r["id"] for r in ver_runs}
    ver_metrics = [m for m in data.get("metrics", []) if m.get("run_id") in ver_run_ids]
    atomic_write_json(snap_dir / "performance" / "metrics.json", {"runs": ver_runs, "metrics": ver_metrics, "bottlenecks": data.get("bottlenecks", [])})
    atomic_write_json(snap_dir / "correctness" / "runs.json", [
        {"run_id": r["id"], "status": r["status"], "correctness": r["correctness"], "artifacts": r.get("artifacts", [])}
        for r in ver_runs
    ])

    # 5. Ideas snapshot
    atomic_write_json(snap_dir / "ideas.snapshot.json", {
        "captured_at": now_iso,
        "version_id": version_id,
        "ideas": data.get("optimization_ideas", []),
    })

    # 6. Optimization & Decision snapshot
    (snap_dir / "optimization.md").write_text(
        optimization_md or f"# 版本优化说明：{version_id}\n\n- 角色：`{role}`\n- 父版本：`{parent_version_id or '无'}`\n- 说明：{description or '无'}\n",
        encoding="utf-8", newline="\n",
    )
    (snap_dir / "decision.md").write_text(
        decision_md or f"# 版本决策记录：{version_id}\n\n- 用户决策：`{user_decision}`\n- 创建时间：{now_iso}\n",
        encoding="utf-8", newline="\n",
    )

    manifest = {
        "id": version_id,
        "role": role,
        "parent_version_id": parent_version_id,
        "source_revision": resolved_rev,
        "git_commit": git_commit,
        "git_branch": git_branch,
        "immutable": True,
        "storage_mode": "object_store_readonly",
        "readonly_enforced": True,
        "created_at": now_iso,
        "description": description,
        "user_decision": user_decision,
        "file_count": len(file_hashes),
        "snapshots": {
            "source_hashes": "file_hashes.json",
            "objects_store": "../../objects",
            "patch": "changes.patch",
            "environment": "environment.json",
            "hardware": "hardware.json",
            "analysis": "analysis/analysis.json",
            "performance": "performance/metrics.json",
            "correctness": "correctness/runs.json",
            "ideas": "ideas.snapshot.json",
            "optimization": "optimization.md",
            "decision": "decision.md",
        },
    }
    atomic_write_json(snap_dir / "manifest.json", manifest)
    _lock_snapshot_tree_readonly(snap_dir)

    # Update versions/index.json
    index_data = _load_index(vroot)
    index_data["versions"] = [v for v in index_data.get("versions", []) if v.get("id") != version_id]
    index_data["versions"].append({
        "id": version_id, "role": role, "parent_version_id": parent_version_id,
        "snapshot_dir": str(snap_dir), "source_revision": resolved_rev,
        "created_at": now_iso, "user_decision": user_decision,
    })
    atomic_write_json(vroot / "index.json", index_data)

    # Register in analysis.json
    ver_record = {
        "id": version_id,
        "role": role,
        "path": f"versions/{role}/{version_id}",
        "snapshot_dir": str(snap_dir),
        "source_revision": resolved_rev,
        "git_commit": git_commit,
        "git_branch": git_branch,
        "patch_path": f"versions/{role}/{version_id}/changes.patch",
        "immutable": True,
        "parent_version_id": parent_version_id,
        "description": description or f"{role} 版本不可变快照",
        "created_at": now_iso,
        "user_decision": user_decision,
        "integrity_status": "verified",
        "snapshots": manifest["snapshots"],
        "rollback_log": [],
        "evidence_ids": [],
    }
    merged = merge_analysis(data, {"versions": [ver_record]}, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Version snapshot failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return ver_record


def verify_version_integrity(workspace, version_id):
    """Check recoverability, SHA-256 integrity, and OS read-only immutability of a stored version snapshot (Task 14.15 & P0-1)."""
    workspace = Path(workspace).resolve()
    data = load_analysis(workspace / "analysis.json")
    ver = next((v for v in data.get("versions", []) if v["id"] == version_id), None)
    if not ver or not ver.get("snapshot_dir"):
        raise ValueError(f"Snapshot directory not found for version: {version_id}")

    vroot = _versions_root(workspace)
    objects_root = _objects_root(vroot)
    snap_dir = Path(ver["snapshot_dir"]).resolve()
    missing = []
    mismatched = []
    permission_warnings = []

    for req in ("manifest.json", "file_hashes.json", "environment.json", "analysis/analysis.json", "ideas.snapshot.json"):
        req_path = snap_dir / req
        if not req_path.is_file():
            missing.append(req)
        elif not _is_readonly(req_path):
            permission_warnings.append(f"snapshot_file_writable:{req}")

    if (snap_dir / "file_hashes.json").is_file():
        expected = load_analysis(snap_dir / "file_hashes.json")
        for rel, exp_hash in expected.items():
            blob = objects_root / exp_hash[:2] / exp_hash
            legacy_file = snap_dir / "source" / rel
            if blob.is_file():
                act = hashlib.sha256(blob.read_bytes()).hexdigest()
                if act != exp_hash:
                    mismatched.append(f"object:{exp_hash[:12]}({rel})")
                if not _is_readonly(blob):
                    permission_warnings.append(f"object_writable:{exp_hash[:12]}({rel})")
                if legacy_file.is_file():
                    try:
                        b_st, l_st = blob.stat(), legacy_file.stat()
                        if b_st.st_ino and b_st.st_ino == l_st.st_ino and b_st.st_dev == l_st.st_dev:
                            permission_warnings.append(f"shared_hardlink_exposure:source/{rel}")
                    except OSError:
                        pass
                    if hashlib.sha256(legacy_file.read_bytes()).hexdigest() != exp_hash:
                        mismatched.append(f"source/{rel}")
            elif legacy_file.is_file():
                act = hashlib.sha256(legacy_file.read_bytes()).hexdigest()
                if act != exp_hash:
                    mismatched.append(f"source/{rel}")
            else:
                missing.append(f"object:{exp_hash[:12]}({rel})")

    status = "verified" if (not missing and not mismatched) else "corrupted"
    return {
        "version_id": version_id,
        "integrity_status": status,
        "readonly_enforced": len(permission_warnings) == 0,
        "missing": missing,
        "mismatched": mismatched,
        "permission_warnings": permission_warnings,
    }


def inspect_version(workspace, version_id):
    """Read-only inspection of a historical version snapshot without mutating workspace (Appendix C Inspect)."""
    data = load_analysis(Path(workspace).resolve() / "analysis.json")
    ver = next((v for v in data.get("versions", []) if v["id"] == version_id), None)
    if not ver or not ver.get("snapshot_dir"):
        raise ValueError(f"Version snapshot not found: {version_id}")
    snap_dir = Path(ver["snapshot_dir"]).resolve()
    return {
        "manifest": load_analysis(snap_dir / "manifest.json"),
        "environment": load_analysis(snap_dir / "environment.json"),
        "hardware": load_analysis(snap_dir / "hardware.json"),
        "performance": load_analysis(snap_dir / "performance" / "metrics.json"),
        "correctness": load_analysis(snap_dir / "correctness" / "runs.json"),
        "ideas_snapshot": load_analysis(snap_dir / "ideas.snapshot.json"),
        "analysis": load_analysis(snap_dir / "analysis" / "analysis.json"),
    }


def restore_version(workspace, version_id, target_dir, reason="", check_dirty_dir=None, allow_dirty=False):
    """Non-destructively restore a historical version to an independent target_dir with dirty-worktree protection (Tasks 15.11, 15.14, 15.15)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)

    if check_dirty_dir and not allow_dirty:
        _, _, is_dirty = _git_info(check_dirty_dir)
        if is_dirty:
            raise ValueError(f"Uncommitted modifications detected in {check_dirty_dir}; commit/stash or pass allow_dirty=True before restore")

    target = Path(target_dir).resolve()
    if cfg:
        assert_safe_write_target(cfg, target)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"Restore target directory is not empty (non-destructive policy): {target}")

    integrity = verify_version_integrity(workspace, version_id)
    if integrity["integrity_status"] != "verified":
        raise ValueError(f"Cannot restore corrupted snapshot {version_id}: {integrity}")

    ver = next(v for v in data["versions"] if v["id"] == version_id)
    vroot = _versions_root(workspace)
    objects_root = _objects_root(vroot)
    snap_dir = Path(ver["snapshot_dir"]).resolve()
    _materialize_snapshot_to_dir(snap_dir, objects_root, target)
    env_dst = target / ".restored_environment.json"
    shutil.copyfile(snap_dir / "environment.json", env_dst)
    try:
        os.chmod(env_dst, WRITABLE_FILE_MODE)
    except OSError:
        pass

    log_entry = {
        "action": "restore",
        "timestamp": _now_iso(),
        "version_id": version_id,
        "target_dir": str(target),
        "reason": reason or "非破坏性历史版本恢复",
    }
    ver.setdefault("rollback_log", []).append(log_entry)
    atomic_write_json(analysis_path, data)

    vroot = _versions_root(workspace)
    idx = _load_index(vroot)
    idx.setdefault("rollback_logs", []).append(log_entry)
    atomic_write_json(vroot / "index.json", idx)
    return {"restored_dir": str(target), "log": log_entry}


def fork_version(workspace, parent_version_id, new_version_id, role="experimental", target_dir=None, idea_id=None, description=""):
    """Create a new optimization branch from ANY historical version without overwriting sibling/failed branches (Tasks 15.12, 15.13)."""
    workspace = Path(workspace).resolve()
    cfg = load_project_config(workspace)
    vroot = _versions_root(workspace)
    parent_info = inspect_version(workspace, parent_version_id)
    parent_ideas = [
        i for i in parent_info["ideas_snapshot"].get("ideas", [])
        if i.get("status") in ("to_research", "to_verify", "deferred", "proposed", "planned")
    ]

    if target_dir:
        branch_dir = Path(target_dir).resolve()
    elif cfg and role == "optimized":
        branch_dir = (Path(cfg["paths"]["optimization_root"]).resolve() / new_version_id).resolve()
    else:
        branch_dir = (vroot / role / f"{new_version_id}_work").resolve()

    res = restore_version(
        workspace, parent_version_id, branch_dir,
        reason=f"从历史版本 {parent_version_id} 创建新分支 {new_version_id}" + (f" (思路 {idea_id})" if idea_id else ""),
    )
    snap = create_snapshot(
        workspace, new_version_id, role, branch_dir,
        parent_version_id=parent_version_id,
        description=description or f"从 {parent_version_id} 分叉的新优化分支",
    )
    return {
        "new_version": snap,
        "branch_work_dir": res["restored_dir"],
        "historical_unattempted_ideas": parent_ideas,
    }


def compare_versions(workspace, ver_a_id, ver_b_id):
    """5-dimension version comparison (Source, Algorithm, Dataflow, Performance with comparability check, Correctness) (Task 15.05-15.10)."""
    info_a = inspect_version(workspace, ver_a_id)
    info_b = inspect_version(workspace, ver_b_id)
    data = load_analysis(Path(workspace).resolve() / "analysis.json")
    rec_a = next(v for v in data["versions"] if v["id"] == ver_a_id)
    rec_b = next(v for v in data["versions"] if v["id"] == ver_b_id)

    # 1. Source diff (directly from immutable content-addressed objects)
    vroot = _versions_root(workspace)
    objects_root = _objects_root(vroot)
    files_a = _read_snapshot_files(Path(rec_a["snapshot_dir"]), objects_root)
    files_b = _read_snapshot_files(Path(rec_b["snapshot_dir"]), objects_root)
    src_diff = _compute_filemap_diff(files_a, files_b)

    # 2. Algorithm / physical nodes diff
    alg_a = {n["id"]: n["label"] for n in info_a["analysis"].get("nodes", []) if n.get("kind") in ("physical", "algorithm")}
    alg_b = {n["id"]: n["label"] for n in info_b["analysis"].get("nodes", []) if n.get("kind") in ("physical", "algorithm")}
    algo_diff = {
        "added_nodes": sorted(set(alg_b) - set(alg_a)),
        "removed_nodes": sorted(set(alg_a) - set(alg_b)),
        "modified_labels": [k for k in sorted(set(alg_a) & set(alg_b)) if alg_a[k] != alg_b[k]],
    }

    # 3. Dataflow diff
    df_a = {d["id"]: (d.get("memory_layout"), d.get("dtype"), tuple(d.get("shape", []))) for d in info_a["analysis"].get("data_objects", [])}
    df_b = {d["id"]: (d.get("memory_layout"), d.get("dtype"), tuple(d.get("shape", []))) for d in info_b["analysis"].get("data_objects", [])}
    dataflow_diff = {
        "added_objects": sorted(set(df_b) - set(df_a)),
        "removed_objects": sorted(set(df_a) - set(df_b)),
        "layout_or_shape_changed": [k for k in sorted(set(df_a) & set(df_b)) if df_a[k] != df_b[k]],
    }

    # 4. Comparability check & Performance diff
    def _clean_wall(perf_snap):
        clean_ids = {r["id"] for r in perf_snap.get("runs", []) if r.get("run_track", "clean_benchmark") == "clean_benchmark" and r.get("status") == "observed"}
        vals = [m["value"] for m in perf_snap.get("metrics", []) if m.get("name") == "wall_time" and m.get("quality") == "measured" and m.get("value") and m.get("run_id") in clean_ids]
        return round(sum(vals) / len(vals), 6) if vals else None, [r for r in perf_snap.get("runs", []) if r["id"] in clean_ids]

    wt_a, runs_a = _clean_wall(info_a["performance"])
    wt_b, runs_b = _clean_wall(info_b["performance"])
    issues = []
    if not runs_a or not runs_b:
        issues.append("至少一个版本缺少 clean_benchmark 实测运行记录（未探测）")
    else:
        ra, rb = runs_a[-1], runs_b[-1]
        if ra.get("input_hash") != rb.get("input_hash"):
            issues.append(f"输入哈希不一致 ({ra.get('input_hash')} vs {rb.get('input_hash')})")
        if ra.get("parallel_config") != rb.get("parallel_config"):
            issues.append("并行配置不一致")
    hw_a = (info_a["hardware"].get("environment_identity") or {}).get("runtime_node")
    hw_b = (info_b["hardware"].get("environment_identity") or {}).get("runtime_node")
    if hw_a and hw_b and hw_a != hw_b:
        issues.append(f"运行节点不一致 ({hw_a} vs {hw_b})")

    comparable = len(issues) == 0 and wt_a is not None and wt_b is not None
    speedup = round(wt_a / wt_b, 4) if (comparable and wt_b > 0) else None
    perf_diff = {
        "comparable": comparable,
        "comparability_issues": issues,
        "wall_time_a_s": wt_a,
        "wall_time_b_s": wt_b,
        "speedup": speedup,
        "status": "measured" if comparable else ("not_probed" if (wt_a is None or wt_b is None) else "insufficient_data"),
    }

    # 5. Correctness diff
    corr_diff = {
        "version_a": info_a["correctness"],
        "version_b": info_b["correctness"],
    }

    return {
        "version_a": ver_a_id,
        "version_b": ver_b_id,
        "source_diff": src_diff,
        "algorithm_diff": algo_diff,
        "dataflow_diff": dataflow_diff,
        "performance_diff": perf_diff,
        "correctness_diff": corr_diff,
    }


def storage_stats(workspace):
    """Report content-addressed deduplication savings across stored snapshots (Task 14.16)."""
    vroot = _versions_root(workspace)
    obj_root = vroot / "objects"
    data = load_analysis(Path(workspace).resolve() / "analysis.json")
    logical_files = 0
    logical_bytes = 0
    referenced_hashes = set()
    for ver in data.get("versions", []):
        sdir = ver.get("snapshot_dir")
        if not sdir:
            continue
        fh_path = Path(sdir) / "file_hashes.json"
        if not fh_path.is_file():
            continue
        fhashes = load_analysis(fh_path)
        for rel, digest in fhashes.items():
            logical_files += 1
            referenced_hashes.add(digest)
            blob = obj_root / digest[:2] / digest
            if blob.is_file():
                logical_bytes += blob.stat().st_size
            else:
                src_f = Path(sdir) / "source" / rel
                if src_f.is_file():
                    logical_bytes += src_f.stat().st_size

    unique_objects = 0
    unique_bytes = 0
    if obj_root.is_dir():
        for entry in obj_root.rglob("*"):
            if entry.is_file():
                unique_objects += 1
                unique_bytes += entry.stat().st_size
    saved = max(0, logical_bytes - unique_bytes)
    ratio = round((logical_bytes / unique_bytes), 3) if unique_bytes > 0 else 1.0
    return {
        "logical_files": logical_files,
        "logical_bytes": logical_bytes,
        "unique_objects": unique_objects,
        "unique_bytes": unique_bytes,
        "saved_bytes": saved,
        "dedup_ratio": ratio,
    }


def list_git_worktrees(repo_dir):
    """List active Git worktrees for a Git-backed scientific project (Task 14.05)."""
    proc = subprocess.run(
        ["git", "-C", str(Path(repo_dir).resolve()), "worktree", "list", "--porcelain"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git worktree list failed: {proc.stderr.strip()}")
    worktrees = []
    cur = {}
    for line in proc.stdout.splitlines():
        if not line.strip():
            if cur:
                worktrees.append(cur)
                cur = {}
        elif line.startswith("worktree "):
            cur["path"] = line.split(" ", 1)[1].strip()
        elif line.startswith("HEAD "):
            cur["head"] = line.split(" ", 1)[1].strip()
        elif line.startswith("branch "):
            cur["branch"] = line.split(" ", 1)[1].strip()
        elif line.strip() == "detached":
            cur["detached"] = True
    if cur:
        worktrees.append(cur)
    return worktrees


def create_git_worktree(
    workspace,
    repo_dir,
    target_dir,
    branch_name=None,
    base_ref="HEAD",
    version_id=None,
    role="experimental",
    parent_version_id=None,
    description="",
):
    """Create an isolated Git worktree for optimization/experimentation and register an immutable version snapshot (Task 14.05)."""
    workspace = Path(workspace).resolve()
    repo = Path(repo_dir).resolve()
    target = Path(target_dir).resolve()
    cfg = load_project_config(workspace)
    if cfg:
        assert_safe_write_target(cfg, target)
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"Worktree target directory is not empty: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    argv = ["git", "-C", str(repo), "worktree", "add"]
    if branch_name:
        argv.extend(["-b", branch_name, str(target), base_ref])
    else:
        argv.extend(["--detach", str(target), base_ref])

    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {proc.stderr.strip() or proc.stdout.strip()}")

    ver_rec = None
    if version_id:
        ver_rec = create_snapshot(
            workspace, version_id, role, target,
            parent_version_id=parent_version_id,
            description=description or f"Git worktree ({branch_name or base_ref})",
        )
        # Attach worktree path metadata
        analysis_path = workspace / "analysis.json"
        data = load_analysis(analysis_path)
        rec = next(v for v in data["versions"] if v["id"] == version_id)
        rec.setdefault("extensions", {})["worktree_path"] = str(target)
        atomic_write_json(analysis_path, data)
        ver_rec = rec

    return {
        "worktree_path": str(target),
        "branch": branch_name,
        "base_ref": base_ref,
        "version": ver_rec,
    }


def remove_git_worktree(repo_dir, target_dir, force=False):
    """Safely detach/remove a managed Git worktree (Task 14.05)."""
    argv = ["git", "-C", str(Path(repo_dir).resolve()), "worktree", "remove"]
    if force:
        argv.append("--force")
    argv.append(str(Path(target_dir).resolve()))
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
    if proc.returncode != 0:
        raise RuntimeError(f"git worktree remove failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_snap = sub.add_parser("snapshot", help="Create a 6-category immutable version snapshot with content dedup")
    p_snap.add_argument("--workspace", type=Path, required=True)
    p_snap.add_argument("--version-id", required=True)
    p_snap.add_argument("--role", choices=("native", "annotated", "experimental", "optimized"), required=True)
    p_snap.add_argument("--source-dir", type=Path, required=True)
    p_snap.add_argument("--parent")
    p_snap.add_argument("--description", default="")
    p_snap.add_argument("--decision", choices=("pending", "accepted", "rejected"), default="pending")

    p_ver = sub.add_parser("verify", help="Verify snapshot integrity")
    p_ver.add_argument("--workspace", type=Path, required=True)
    p_ver.add_argument("--version-id", required=True)

    p_rst = sub.add_parser("restore", help="Non-destructively restore a version snapshot")
    p_rst.add_argument("--workspace", type=Path, required=True)
    p_rst.add_argument("--version-id", required=True)
    p_rst.add_argument("--target-dir", type=Path, required=True)
    p_rst.add_argument("--reason", default="")
    p_rst.add_argument("--check-dirty-dir", type=Path)
    p_rst.add_argument("--allow-dirty", action="store_true")

    p_fk = sub.add_parser("fork", help="Fork a new branch from any historical version")
    p_fk.add_argument("--workspace", type=Path, required=True)
    p_fk.add_argument("--parent", required=True)
    p_fk.add_argument("--new-id", required=True)
    p_fk.add_argument("--role", choices=("annotated", "experimental", "optimized"), default="experimental")
    p_fk.add_argument("--target-dir", type=Path)
    p_fk.add_argument("--idea-id")
    p_fk.add_argument("--description", default="")

    p_cmp = sub.add_parser("compare", help="5-dimension comparison of two versions")
    p_cmp.add_argument("--workspace", type=Path, required=True)
    p_cmp.add_argument("--ver-a", required=True)
    p_cmp.add_argument("--ver-b", required=True)

    p_st = sub.add_parser("storage-stats", help="Show content-addressed object store deduplication stats")
    p_st.add_argument("--workspace", type=Path, required=True)

    p_wt_add = sub.add_parser("worktree-add", help="Create an isolated Git worktree for a version branch")
    p_wt_add.add_argument("--workspace", type=Path, required=True)
    p_wt_add.add_argument("--repo-dir", type=Path, required=True)
    p_wt_add.add_argument("--target-dir", type=Path, required=True)
    p_wt_add.add_argument("--branch")
    p_wt_add.add_argument("--base-ref", default="HEAD")
    p_wt_add.add_argument("--version-id")
    p_wt_add.add_argument("--role", choices=("annotated", "experimental", "optimized"), default="experimental")
    p_wt_add.add_argument("--parent")
    p_wt_add.add_argument("--description", default="")

    p_wt_ls = sub.add_parser("worktree-list", help="List Git worktrees")
    p_wt_ls.add_argument("--repo-dir", type=Path, required=True)

    p_wt_rm = sub.add_parser("worktree-remove", help="Remove a Git worktree")
    p_wt_rm.add_argument("--repo-dir", type=Path, required=True)
    p_wt_rm.add_argument("--target-dir", type=Path, required=True)
    p_wt_rm.add_argument("--force", action="store_true")

    args = parser.parse_args()
    try:
        if args.cmd == "snapshot":
            rec = create_snapshot(
                args.workspace, args.version_id, args.role, args.source_dir,
                parent_version_id=args.parent, description=args.description, user_decision=args.decision,
            )
            print(f"PASS: snapshot {rec['id']} -> {rec['snapshot_dir']}")
        elif args.cmd == "verify":
            res = verify_version_integrity(args.workspace, args.version_id)
            print(f"INTEGRITY {res['version_id']}: {res['integrity_status']}")
            if res["integrity_status"] != "verified":
                parser.exit(1, f"Corrupted snapshot: {res}\n")
        elif args.cmd == "restore":
            res = restore_version(
                args.workspace, args.version_id, args.target_dir,
                reason=args.reason, check_dirty_dir=args.check_dirty_dir, allow_dirty=args.allow_dirty,
            )
            print(f"PASS: restored {args.version_id} -> {res['restored_dir']}")
        elif args.cmd == "fork":
            res = fork_version(
                args.workspace, args.parent, args.new_id,
                role=args.role, target_dir=args.target_dir, idea_id=args.idea_id, description=args.description,
            )
            print(f"PASS: forked {args.parent} -> {res['new_version']['id']} at {res['branch_work_dir']}")
        elif args.cmd == "compare":
            res = compare_versions(args.workspace, args.ver_a, args.ver_b)
            print(f"COMPARE {args.ver_a} vs {args.ver_b}: modified_files={len(res['source_diff']['modified'])}, comparable={res['performance_diff']['comparable']}, speedup={res['performance_diff']['speedup']}")
        elif args.cmd == "storage-stats":
            st = storage_stats(args.workspace)
            print(f"STORAGE: logical={st['logical_bytes']}B unique={st['unique_bytes']}B saved={st['saved_bytes']}B ratio={st['dedup_ratio']}x")
        elif args.cmd == "worktree-add":
            res = create_git_worktree(
                args.workspace, args.repo_dir, args.target_dir,
                branch_name=args.branch, base_ref=args.base_ref,
                version_id=args.version_id, role=args.role,
                parent_version_id=args.parent, description=args.description,
            )
            print(f"PASS: worktree created at {res['worktree_path']} (branch={res['branch']})")
        elif args.cmd == "worktree-list":
            for wt in list_git_worktrees(args.repo_dir):
                print(wt)
        elif args.cmd == "worktree-remove":
            remove_git_worktree(args.repo_dir, args.target_dir, force=args.force)
            print(f"PASS: removed worktree {args.target_dir}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Version operation failed: {exc}\n")


if __name__ == "__main__":
    main()
