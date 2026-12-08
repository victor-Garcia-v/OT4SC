"""Static code & parallel scanner (Task 08), numerical phase mapper (Task 07), dynamic execution tracer (Task 09), and dataflow analyzer (Task 10)."""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from analysis_io import atomic_write_json, decode_source_bytes, load_analysis, validate_relative_source_path
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "build", "analysis", "versions", "dist", "work", "OT4SC", "SciSim-Opt"}
EXT_LANG = {
    ".py": "python", ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".C": "cpp", ".H": "cpp",
    ".cu": "cuda", ".cuh": "cuda", ".f": "fortran", ".f90": "fortran", ".f95": "fortran", ".F90": "fortran",
}
BUILD_FILES = {"CMakeLists.txt", "Makefile", "makefile", "GNUmakefile", "pyproject.toml", "setup.py", "meson.build", "files", "options"}

C_FUNC_RE = re.compile(r"^\s*(?:__global__\s+|__device__\s+|static\s+|inline\s+|virtual\s+)*[A-Za-z_][A-Za-z0-9_:*&\s<>]*?\s+([A-Za-z_][A-Za-z0-9_:]*)\s*\([^;]*\)\s*(?:const\s*)?\{")
FORTRAN_SUB_RE = re.compile(r"^\s*(?:recursive\s+|pure\s+|elemental\s+)?(subroutine|function|program)\s+([A-Za-z_][A-Za-z0-9_]*)", re.I)
PARALLEL_PATTERNS = {
    "openmp": re.compile(r"(#pragma\s+omp|!\$omp)", re.I),
    "mpi": re.compile(r"\b(MPI_[A-Za-z0-9_]+|mpi4py)\b"),
    "cuda": re.compile(r"\b(__global__|cudaMemcpy|cudaMalloc|<<<|cupy)\b"),
    "simd": re.compile(r"(#pragma\s+omp\s+simd|#pragma\s+ivdep|__m256|__m512|svfloat64_t)"),
}


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"n-{cleaned or 'item'}"


def _iter_source_files(source_root):
    root = Path(source_root).resolve()
    files = []
    build_files = []
    for entry in sorted(root.rglob("*")):
        if not entry.is_file() or entry.is_symlink():
            continue
        rel = entry.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if entry.name in BUILD_FILES:
            build_files.append(rel.as_posix())
        if entry.suffix in EXT_LANG:
            files.append((entry, rel.as_posix(), EXT_LANG[entry.suffix]))
    return files, build_files


def _scan_python_ast(rel_path, text, sha256_hex):
    tree = ast.parse(text, filename=rel_path)
    lines = text.splitlines()
    funcs = []
    calls_by_func = {}
    loops_by_func = {}
    parallel_hits = [k for k, pat in PARALLEL_PATTERNS.items() if pat.search(text)]
    has_main_guard = "__name__" in text and "__main__" in text

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = node.lineno
            end = getattr(node, "end_lineno", start) or start
            end = max(start, min(end, len(lines)))
            called = []
            loop_cnt = 0
            for child in ast.walk(node):
                if isinstance(child, (ast.For, ast.AsyncFor, ast.While)):
                    loop_cnt += 1
                elif isinstance(child, ast.Call):
                    if isinstance(child.func, ast.Name):
                        called.append(child.func.id)
                    elif isinstance(child.func, ast.Attribute):
                        called.append(child.func.attr)
            funcs.append({
                "symbol": node.name,
                "path": rel_path,
                "start_line": start,
                "end_line": end,
                "sha256": sha256_hex,
                "loops": loop_cnt,
                "args": [a.arg for a in node.args.args],
                "parallel": parallel_hits,
                "is_entry": node.name == "main",
            })
            calls_by_func[node.name] = sorted(set(called))
            loops_by_func[node.name] = loop_cnt
    return funcs, calls_by_func, has_main_guard, parallel_hits


def _scan_generic_source(rel_path, text, sha256_hex, lang):
    lines = text.splitlines()
    funcs = []
    calls_by_func = {}
    parallel_hits = [k for k, pat in PARALLEL_PATTERNS.items() if pat.search(text)]
    has_entry = False

    if lang == "fortran":
        for idx, line in enumerate(lines, start=1):
            m = FORTRAN_SUB_RE.match(line)
            if m:
                kind, name = m.group(1).lower(), m.group(2)
                end_line = min(len(lines), idx + 1)
                for j in range(idx + 1, len(lines) + 1):
                    if re.match(rf"^\s*end\s+{kind}\b", lines[j - 1], re.I):
                        end_line = j
                        break
                body = "\n".join(lines[idx - 1:end_line])
                loops = len(re.findall(r"^\s*do\b", body, re.I | re.M))
                called = sorted(set(re.findall(r"\bcall\s+([A-Za-z_][A-Za-z0-9_]*)", body, re.I)))
                is_entry = kind == "program"
                has_entry = has_entry or is_entry
                funcs.append({
                    "symbol": name, "path": rel_path, "start_line": idx, "end_line": end_line,
                    "sha256": sha256_hex, "loops": loops, "args": [],
                    "parallel": [k for k, p in PARALLEL_PATTERNS.items() if p.search(body)],
                    "is_entry": is_entry,
                })
                calls_by_func[name] = called
    else:
        # Strip C/C++ comments while preserving newlines so comment prose never interferes with function parsing
        cleaned_text = re.sub(
            r"/\*.*?\*/|//[^\n]*",
            lambda m: "\n" * m.group(0).count("\n"),
            text,
            flags=re.S,
        )
        matched_starts = set()
        # Match both single-line K&R and multi-line OpenFOAM/Allman C++ function definitions
        multi_fn_re = re.compile(
            r"^[ \t]*(?:(?:__global__|__device__|static|inline|virtual|const)\s+)*"
            r"[A-Za-z_][A-Za-z0-9_:*&<> \t]*?[ \t\r\n]+([A-Za-z_][A-Za-z0-9_:]*)[ \t\r\n]*\([^;{}#]*?\)[ \t\r\n]*(?:const[ \t\r\n]*)?\{",
            re.M,
        )
        candidates = []
        for m in multi_fn_re.finditer(cleaned_text):
            name = m.group(1)
            if name in ("if", "for", "while", "switch", "catch", "else", "do", "namespace", "class", "struct", "enum"):
                continue
            start_ln = cleaned_text[:m.start()].count("\n") + 1
            brace_ln = cleaned_text[:m.end() - 1].count("\n") + 1
            if start_ln in matched_starts:
                continue
            matched_starts.add(start_ln)
            candidates.append((start_ln, brace_ln, name))

        for start_ln, brace_ln, name in candidates:
            depth = lines[brace_ln - 1].count("{") - lines[brace_ln - 1].count("}")
            end_line = brace_ln
            for j in range(brace_ln + 1, len(lines) + 1):
                depth += lines[j - 1].count("{") - lines[j - 1].count("}")
                end_line = j
                if depth <= 0:
                    break
            body = "\n".join(lines[start_ln - 1:end_line])
            loops = len(re.findall(r"\b(?:for|while)\s*\(", body))
            called = sorted(set(re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", body)) - {name.split("::")[-1], "if", "for", "while", "switch", "return", "sizeof"})
            short_sym = name.split("::")[-1]
            is_entry = short_sym == "main"
            has_entry = has_entry or is_entry
            funcs.append({
                "symbol": name, "path": rel_path, "start_line": start_ln, "end_line": end_line,
                "sha256": sha256_hex, "loops": loops, "args": [],
                "parallel": [k for k, p in PARALLEL_PATTERNS.items() if p.search(body)],
                "is_entry": is_entry,
            })
            calls_by_func[name] = called
    return funcs, calls_by_func, has_entry, parallel_hits


def parse_clang_ast_json(ast_doc, rel_path, source_text, sha256_hex):
    """Parse real `clang -Xclang -ast-dump=json -fsyntax-only` output into functions, AST loop counts, static call edges, parameters, and OpenMP/MPI/CUDA features (P1-2)."""
    if not isinstance(ast_doc, dict) or ast_doc.get("kind") != "TranslationUnitDecl":
        raise ValueError("Expected Clang JSON AST root with kind='TranslationUnitDecl'")

    lines = source_text.splitlines()
    target_name = Path(rel_path).name.lower()
    funcs = []
    calls_by_func = {}
    file_parallel = set(k for k, pat in PARALLEL_PATTERNS.items() if pat.search(source_text))
    has_entry = False

    def _loc_file(loc):
        if not isinstance(loc, dict):
            return None
        if loc.get("file"):
            return loc["file"]
        exp = loc.get("expansionLoc") or loc.get("spellingLoc")
        if isinstance(exp, dict) and exp.get("file"):
            return exp["file"]
        return None

    def _loc_line(loc):
        if not isinstance(loc, dict):
            return None
        if isinstance(loc.get("line"), int):
            return loc["line"]
        exp = loc.get("expansionLoc") or loc.get("spellingLoc")
        if isinstance(exp, dict) and isinstance(exp.get("line"), int):
            return exp["line"]
        return None

    def _belongs_to_target(node, current_file):
        loc = node.get("loc") or {}
        if loc.get("includedFrom"):
            return False
        f = _loc_file(loc) or _loc_file((node.get("range") or {}).get("begin")) or current_file
        if f is None:
            return True
        return Path(f).name.lower() == target_name

    def _walk_body(node, stats):
        if not isinstance(node, dict):
            return
        kind = node.get("kind", "")
        if kind in ("ForStmt", "WhileStmt", "DoStmt", "CXXForRangeStmt"):
            stats["loops"] += 1
        elif kind.startswith("OMP"):
            stats["parallel"].add("openmp")
            if "Simd" in kind:
                stats["parallel"].add("simd")
        elif kind in ("CUDAGlobalAttr", "CUDADeviceAttr", "CUDAKernelCallExpr"):
            stats["parallel"].add("cuda")
        elif kind == "CallExpr":
            # Callee is usually inside first inner child (ImplicitCastExpr -> DeclRefExpr / MemberExpr)
            inner = node.get("inner") or []
            if inner:
                callee = _extract_callee_name(inner[0])
                if callee:
                    stats["calls"].add(callee)
                    if callee.startswith("MPI_"):
                        stats["parallel"].add("mpi")
                    elif callee.startswith(("cuda", "hip")):
                        stats["parallel"].add("cuda")
        elif kind == "CUDAKernelCallExpr":
            inner = node.get("inner") or []
            if inner:
                callee = _extract_callee_name(inner[0])
                if callee:
                    stats["calls"].add(callee)
        for ch in node.get("inner") or []:
            _walk_body(ch, stats)

    def _extract_callee_name(node):
        if not isinstance(node, dict):
            return None
        kind = node.get("kind", "")
        if kind == "DeclRefExpr":
            ref = node.get("referencedDecl") or {}
            return ref.get("name")
        if kind == "MemberExpr":
            return node.get("name")
        for ch in node.get("inner") or []:
            found = _extract_callee_name(ch)
            if found:
                return found
        return None

    def _visit_top(nodes, current_file=None):
        nonlocal has_entry
        active_file = current_file
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            nf = _loc_file(node.get("loc")) or _loc_file((node.get("range") or {}).get("begin"))
            if nf:
                active_file = nf
            kind = node.get("kind", "")
            if kind in ("NamespaceDecl", "LinkageSpecDecl", "CXXRecordDecl", "FunctionTemplateDecl"):
                _visit_top(node.get("inner"), active_file)
                continue
            if kind in ("FunctionDecl", "CXXMethodDecl"):
                if node.get("isImplicit") or not _belongs_to_target(node, active_file):
                    continue
                inner = node.get("inner") or []
                body = next((c for c in inner if isinstance(c, dict) and c.get("kind") == "CompoundStmt"), None)
                if body is None:
                    continue  # skip forward declarations
                name = node.get("name")
                if not name:
                    continue
                rng = node.get("range") or {}
                start_ln = _loc_line(rng.get("begin")) or _loc_line(node.get("loc")) or 1
                end_ln = _loc_line(rng.get("end")) or _loc_line((body.get("range") or {}).get("end")) or start_ln
                start_ln = max(1, min(start_ln, max(1, len(lines))))
                end_ln = max(start_ln, min(end_ln, max(1, len(lines))))

                args = [
                    c.get("name") for c in inner
                    if isinstance(c, dict) and c.get("kind") == "ParmVarDecl" and c.get("name")
                ]
                stats = {"loops": 0, "calls": set(), "parallel": set()}
                for c in inner:
                    if isinstance(c, dict) and c.get("kind") in ("CUDAGlobalAttr", "CUDADeviceAttr"):
                        stats["parallel"].add("cuda")
                _walk_body(body, stats)
                body_text = "\n".join(lines[start_ln - 1:end_ln])
                for pk, pat in PARALLEL_PATTERNS.items():
                    if pat.search(body_text):
                        stats["parallel"].add(pk)

                is_entry = name == "main"
                has_entry = has_entry or is_entry
                file_parallel.update(stats["parallel"])
                funcs.append({
                    "symbol": name,
                    "path": rel_path,
                    "start_line": start_ln,
                    "end_line": end_ln,
                    "sha256": sha256_hex,
                    "loops": stats["loops"],
                    "args": args,
                    "parallel": sorted(stats["parallel"]),
                    "is_entry": is_entry,
                    "parser_adapter": "clang-ast",
                })
                calls_by_func[name] = sorted(stats["calls"] - {name})

    _visit_top(ast_doc.get("inner"))
    return funcs, calls_by_func, has_entry, sorted(file_parallel)


def _extract_compile_flags_for_file(file_path, compile_db_info):
    """Extract safe preprocessor/standard flags (-I, -D, -std=, -fopenmp) for Clang syntax-only AST parsing."""
    flags = []
    if not compile_db_info:
        return flags
    fpath = Path(file_path).resolve()
    raw_units = compile_db_info.get("units_full") or []
    for entry in raw_units:
        ef = entry.get("file")
        if not ef:
            continue
        base = Path(entry.get("directory") or ".").resolve()
        resolved = Path(ef) if Path(ef).is_absolute() else (base / ef)
        if resolved.resolve() == fpath or resolved.name == fpath.name:
            tokens = entry.get("tokens") or []
            skip_next = False
            for tok in tokens[1:]:
                if skip_next:
                    flags.append(tok)
                    skip_next = False
                    continue
                if tok in ("-I", "-isystem", "-D"):
                    flags.append(tok)
                    skip_next = True
                elif tok.startswith(("-I", "-D", "-std=", "-fopenmp", "--cuda-")):
                    flags.append(tok)
            break
    return flags


def _scan_clang_ast(file_path, rel_path, text, sha256_hex, lang, compile_db_info=None):
    """Invoke real `clang` / `clang++` (`-Xclang -ast-dump=json -fsyntax-only`) if installed; return (result_tuple, None) or (None, reason)."""
    clang_bin = shutil.which("clang++" if lang in ("cpp", "cuda") else "clang") or shutil.which("clang")
    if not clang_bin:
        return None, "clang executable not found on PATH"
    argv = [clang_bin, "-Xclang", "-ast-dump=json", "-fsyntax-only", "-Wno-everything"]
    if lang == "cuda":
        argv.extend(["-x", "cuda", "--cuda-host-only"])
    elif lang == "cpp":
        argv.extend(["-x", "c++"])
    argv.extend(_extract_compile_flags_for_file(file_path, compile_db_info))
    argv.append(str(Path(file_path).resolve()))
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"clang execution failed: {exc}"
    stdout = (proc.stdout or "").strip()
    if not stdout.startswith("{"):
        err_hint = (proc.stderr or "").strip().splitlines()[:2]
        return None, f"clang did not produce JSON AST (rc={proc.returncode}): {' '.join(err_hint)}"
    try:
        ast_doc = json.loads(stdout)
        parsed = parse_clang_ast_json(ast_doc, rel_path, text, sha256_hex)
        return parsed, None
    except (ValueError, KeyError) as exc:
        return None, f"clang AST JSON parse error: {exc}"


def parse_compile_commands(compile_db_path):
    """Parse a Clang/CMake compile_commands.json compilation database (Task 08.03)."""
    db_path = Path(compile_db_path).resolve()
    if not db_path.is_file():
        return None
    raw_entries = load_analysis(db_path)
    if not isinstance(raw_entries, list):
        return None
    units = []
    units_full = []
    compilers = set()
    opt_flags = set()
    defines = set()
    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        cmd_tokens = entry.get("arguments") or (entry.get("command", "").split())
        if cmd_tokens:
            compilers.add(Path(cmd_tokens[0]).name)
        for tok in cmd_tokens[1:]:
            if re.match(r"^-O[0-3sfast]+$|^-march=|^-mtune=|^-fopenmp$|^-ffast-math$|^-mavx|^-mfma", tok):
                opt_flags.add(tok)
            elif tok.startswith("-D"):
                defines.add(tok[2:])
        units.append({
            "file": entry.get("file"),
            "directory": entry.get("directory"),
            "compiler": Path(cmd_tokens[0]).name if cmd_tokens else None,
        })
        units_full.append({
            "file": entry.get("file"),
            "directory": entry.get("directory"),
            "tokens": cmd_tokens,
        })
    return {
        "path": str(db_path),
        "translation_unit_count": len(units),
        "compilers": sorted(compilers),
        "optimization_flags": sorted(opt_flags),
        "defines": sorted(defines),
        "units": units[:200],
        "units_full": units_full[:200],
    }


def scan_codebase(workspace, source_root=None, compile_db=None, clang_ast_map=None):
    """Scan source_root (+ optional compile_commands.json & Clang JSON AST) to extract languages, build files, functions, loops, parallel regions, sources, and possible_call edges (Task 08 & P1-2)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    cfg = load_project_config(workspace)
    src_root = Path(source_root).resolve() if source_root else (
        Path(cfg["paths"]["source_root"]).resolve() if cfg else workspace.parent
    )
    if not src_root.is_dir():
        raise FileNotFoundError(f"source_root not found: {src_root}")

    # Auto-discover compile_commands.json if not explicitly supplied
    db_candidates = [compile_db] if compile_db else [
        src_root / "compile_commands.json",
        workspace.parent / "compile_commands.json",
        (Path(cfg["paths"]["build_root"]) / "compile_commands.json") if cfg else None,
    ]
    compile_db_info = None
    for cand in db_candidates:
        if cand and Path(cand).is_file():
            compile_db_info = parse_compile_commands(cand)
            if compile_db_info:
                break

    files, build_files = _iter_source_files(src_root)
    all_funcs = []
    all_calls = {}
    languages = sorted(set(lang for _, _, lang in files))
    entries = []
    parallel_summary = set()
    adapters_used = {}
    fallback_reasons = {}

    for file_path, rel_path, lang in files:
        raw = file_path.read_bytes()
        sha256_hex = hashlib.sha256(raw).hexdigest()
        text, _ = decode_source_bytes(raw)
        if lang == "python":
            funcs, calls_map, has_entry, par = _scan_python_ast(rel_path, text, sha256_hex)
            adapters_used[rel_path] = "python-ast"
        elif lang in ("c", "cpp", "cuda"):
            if clang_ast_map and rel_path in clang_ast_map:
                funcs, calls_map, has_entry, par = parse_clang_ast_json(clang_ast_map[rel_path], rel_path, text, sha256_hex)
                adapters_used[rel_path] = "clang-ast"
            else:
                clang_res, reason = _scan_clang_ast(file_path, rel_path, text, sha256_hex, lang, compile_db_info=compile_db_info)
                if clang_res is not None:
                    funcs, calls_map, has_entry, par = clang_res
                    adapters_used[rel_path] = "clang-ast"
                else:
                    funcs, calls_map, has_entry, par = _scan_generic_source(rel_path, text, sha256_hex, lang)
                    adapters_used[rel_path] = "regex-fallback"
                    fallback_reasons[rel_path] = reason
        else:
            funcs, calls_map, has_entry, par = _scan_generic_source(rel_path, text, sha256_hex, lang)
            adapters_used[rel_path] = f"{lang}-regex-fallback"
        all_funcs.extend(funcs)
        for fn, callees in calls_map.items():
            all_calls.setdefault(fn, []).extend(callees)
        if has_entry:
            entries.append(rel_path)
        parallel_summary.update(par)

    sources = []
    evidence = []
    nodes = []
    edges = []
    func_node_by_symbol = {}

    for fn in all_funcs:
        stem = _slug(f"{Path(fn['path']).stem}-{fn['symbol']}")
        src_id = _slug(f"src-{stem}")
        ev_id = _slug(f"ev-src-{stem}")
        node_id = _slug(f"code-{stem}")
        func_node_by_symbol.setdefault(fn["symbol"], node_id)

        sources.append({
            "id": src_id,
            "path": fn["path"],
            "start_line": fn["start_line"],
            "end_line": fn["end_line"],
            "sha256": fn["sha256"],
            "symbol": fn["symbol"],
        })
        evidence.append({
            "id": ev_id,
            "kind": "source",
            "source_origin": "source_analysis",
            "locator": f"{fn['path']}:{fn['start_line']}-{fn['end_line']}",
            "scope": f"静态扫描函数/子程序 {fn['symbol']}（循环数={fn['loops']}）",
            "source_ref": src_id,
        })
        par_txt = f"；并行特征: {', '.join(fn['parallel'])}" if fn["parallel"] else ""
        nodes.append({
            "id": node_id,
            "kind": "code",
            "label": f"{fn['symbol']}() [{Path(fn['path']).name}]",
            "description": f"位于 {fn['path']}:{fn['start_line']}-{fn['end_line']}，包含 {fn['loops']} 个循环{par_txt}。",
            "status": "observed",
            "probe_status": "source_confirmed",
            "source_origin": "source_analysis",
            "evidence_ids": [ev_id],
            "source_refs": [src_id],
            "extensions": {
                "symbol": fn["symbol"],
                "loops": fn["loops"],
                "parallel_regions": fn["parallel"],
                "is_entry": fn["is_entry"],
            },
        })

    # Add static possible_call edges between discovered symbols
    seen_edges = set()
    for fn in all_funcs:
        caller_id = func_node_by_symbol.get(fn["symbol"])
        fn_stem = Path(fn["path"]).stem
        fn_sym = fn["symbol"]
        caller_ev = _slug(f"ev-src-{_slug(f'{fn_stem}-{fn_sym}')}")
        for callee in sorted(set(all_calls.get(fn["symbol"], []))):
            callee_id = func_node_by_symbol.get(callee)
            if caller_id and callee_id and caller_id != callee_id and (caller_id, callee_id) not in seen_edges:
                seen_edges.add((caller_id, callee_id))
                edges.append({
                    "id": _slug(f"edge-call-{caller_id}-{callee_id}"),
                    "from": caller_id,
                    "to": callee_id,
                    "relation": "possible_call",
                    "status": "observed",
                    "probe_status": "source_confirmed",
                    "source_origin": "source_analysis",
                    "evidence_ids": [caller_ev],
                })

    now_iso = _now_iso()
    data = load_analysis(analysis_path)
    proj_patch = {}
    if compile_db_info:
        proj_patch = {
            "environment": {
                "compile_database": {
                    "compilers": compile_db_info["compilers"],
                    "optimization_flags": compile_db_info["optimization_flags"],
                    "defines": compile_db_info["defines"],
                    "translation_unit_count": compile_db_info["translation_unit_count"],
                }
            }
        }
    adapter_set = sorted(set(adapters_used.values()))
    gaps_patch = []
    if fallback_reasons:
        sample_reason = next(iter(fallback_reasons.values()))
        gaps_patch.append({
            "id": "gap-clang-ast-unavailable",
            "stage": "code_map",
            "probe_status": "unverified",
            "description": f"当前环境未能对 {len(fallback_reasons)} 个 C/C++/CUDA 文件运行 Clang AST（原因：{sample_reason}），已诚实降级为 regex-fallback 扫描。",
            "impact": "复杂模板、宏展开或跨文件重载的静态调用与循环边界精确度低于 Clang AST。",
            "next_action": "安装 LLVM/Clang 并生成 compile_commands.json 后重新执行 scan-code，即可自动启用 clang-ast 适配器。",
        })
    patch = {
        "sources": sources,
        "evidence": evidence,
        "nodes": nodes,
        "edges": edges,
        "gaps": gaps_patch,
        "analysis_status": {
            "code_map": {
                "status": "source_confirmed" if nodes else "not_probed",
                "summary": (
                    f"已静态扫描 {len(files)} 个源文件（语言: {', '.join(languages) or '无'}；适配器: {', '.join(adapter_set) or '无'}），"
                    f"识别 {len(nodes)} 个代码节点与 {len(edges)} 条静态调用边"
                    + (f"；已接入 compile_commands.json ({compile_db_info['translation_unit_count']} 单元)" if compile_db_info else "")
                    + "。"
                ),
                "updated_at": now_iso,
            }
        },
    }
    if proj_patch:
        patch["project"] = proj_patch
    merged = merge_analysis(data, patch, source_root=src_root, update_existing=True)
    errors = validate(merged, src_root)
    if errors:
        raise ValueError("Code scan failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)

    code_dir = Path(cfg["paths"]["code_root"]).resolve() if cfg else (workspace / "code")
    clean_compile_db = {k: v for k, v in compile_db_info.items() if k != "units_full"} if compile_db_info else None
    code_summary = {
        "scanned_at": now_iso,
        "source_root": str(src_root),
        "languages": languages,
        "adapters_used": adapters_used,
        "fallback_reasons": fallback_reasons,
        "build_files": build_files,
        "compile_database": clean_compile_db,
        "entry_files": entries,
        "parallel_features": sorted(parallel_summary),
        "function_count": len(nodes),
        "static_call_edges": len(edges),
    }
    atomic_write_json(code_dir / "code-map.json", code_summary)
    return code_summary


C_PTR_DECL_RE = re.compile(r"\b(double|float|int|long|size_t)\s*\*\s*(?:__restrict__\s+|restrict\s+)?([A-Za-z_][A-Za-z0-9_]*)")
C_VEC_DECL_RE = re.compile(r"std::vector\s*<\s*([A-Za-z0-9_:\s]+)\s*>\s*&?\s*([A-Za-z_][A-Za-z0-9_]*)")
C_STRUCT_RE = re.compile(r"struct\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{([^}]+)\}", re.S)
C_MPI_CALL_RE = re.compile(r"\b(MPI_(?:Send|Recv|Isend|Irecv|Sendrecv|Allreduce|Reduce|Bcast|Gather|Scatter|Alltoall))\s*\(\s*([^,\n]+)")
C_CUDA_MEMCPY_RE = re.compile(r"\b(cudaMemcpy(?:Async)?|hipMemcpy(?:Async)?)\s*\(\s*([^,]+),\s*([^,]+),[^,]+,\s*([A-Za-z0-9_]+)")
FORTRAN_ARRAY_RE = re.compile(r"^\s*(real(?:\s*\([^)]+\))?|double\s+precision|integer(?:\s*\([^)]+\))?)[^!\n]*?(?:dimension\s*\(([^)]+)\)|allocatable)[^!\n]*::\s*([A-Za-z_][A-Za-z0-9_]*)", re.I | re.M)


def _scan_c_like_dataflow(rel_path, text, sha256_hex, code_nodes_by_sym, data_objects, edges, sources, evidence):
    lines = text.splitlines()
    stem = Path(rel_path).stem

    # 1. Detect AoS vs SoA struct layouts
    for m in C_STRUCT_RE.finditer(text):
        sname, body = m.group(1), m.group(2)
        start_ln = text[:m.start()].count("\n") + 1
        end_ln = text[:m.end()].count("\n") + 1
        ptr_fields = len(re.findall(r"\*\s*[A-Za-z_]", body))
        scalar_fields = len(re.findall(r"\b(?:double|float|int)\s+[A-Za-z_]", body))
        layout = "SoA" if ptr_fields >= 2 else ("AoS" if scalar_fields >= 2 else "unknown")
        obj_id = _slug(f"data-{stem}-struct-{sname}")
        src_id = _slug(f"src-df-{stem}-struct-{sname}")
        ev_id = _slug(f"ev-df-{stem}-struct-{sname}")
        sources.append({"id": src_id, "path": rel_path, "start_line": start_ln, "end_line": end_ln, "sha256": sha256_hex, "symbol": f"struct {sname}"})
        evidence.append({"id": ev_id, "kind": "source", "source_origin": "source_analysis", "locator": f"{rel_path}:{start_ln}-{end_ln}", "scope": f"C/C++/CUDA 结构体布局识别 ({layout}): {sname}", "source_ref": src_id})
        data_objects[obj_id] = {
            "id": obj_id, "label": f"结构体 {sname} ({Path(rel_path).name})",
            "meaning": f"在 {rel_path} 中定义的数据结构 `struct {sname}`（内存布局识别为 {layout}）",
            "dtype": f"struct {sname}", "shape": ["N"], "ownership": "host/device struct",
            "memory_layout": layout,
            "theoretical_bytes": None,
            "instrumented_bytes": None, "instrumented_bytes_status": "not_probed",
            "measured_traffic_bytes": None, "measured_traffic_status": "not_probed",
            "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis",
            "evidence_ids": [ev_id], "source_refs": [src_id],
        }

    # 2. Scan functions for pointer/vector arrays, reads/writes, MPI communication & cudaMemcpy
    mpi_targets = {}
    for m in C_MPI_CALL_RE.finditer(text):
        buf = re.sub(r"^[&\(\s*]+", "", m.group(2)).split("[")[0].split(")")[0].strip()
        mpi_targets.setdefault(buf, set()).add(m.group(1))
    gpu_transfers = {}
    for m in C_CUDA_MEMCPY_RE.finditer(text):
        api, dst, src_arg, direction = m.group(1), m.group(2).strip(), m.group(3).strip(), m.group(4).strip()
        for arg in (dst, src_arg):
            clean = re.sub(r"^[&\(\s*]+", "", arg).split("[")[0].strip()
            gpu_transfers.setdefault(clean, set()).add(f"{api}({direction})")

    for idx, line in enumerate(lines, start=1):
        m_fn = C_FUNC_RE.match(line)
        if not m_fn or m_fn.group(1) in ("if", "for", "while", "switch", "catch"):
            continue
        fn_name = m_fn.group(1)
        depth = line.count("{") - line.count("}")
        end_line = idx
        for j in range(idx + 1, len(lines) + 1):
            depth += lines[j - 1].count("{") - lines[j - 1].count("}")
            end_line = j
            if depth <= 0:
                break
        body = "\n".join(lines[idx - 1:end_line])
        code_node_id = code_nodes_by_sym.get(fn_name)
        vars_found = {}
        for dtype, vname in C_PTR_DECL_RE.findall(body):
            vars_found[vname] = f"{dtype}*"
        for dtype, vname in C_VEC_DECL_RE.findall(body):
            vars_found[vname] = f"std::vector<{dtype.strip()}>"

        for vname, dtype in sorted(vars_found.items()):
            obj_id = _slug(f"data-{stem}-{vname}")
            src_id = _slug(f"src-df-{stem}-{fn_name}-{vname}")
            ev_id = _slug(f"ev-df-{stem}-{fn_name}-{vname}")
            sources.append({"id": src_id, "path": rel_path, "start_line": idx, "end_line": end_line, "sha256": sha256_hex, "symbol": f"{fn_name}:{vname}"})
            evidence.append({"id": ev_id, "kind": "source", "source_origin": "source_analysis", "locator": f"{rel_path}:{idx}-{end_line}", "scope": f"C/C++/CUDA 数据流扫描：{fn_name} 中数组/缓冲区 {vname}", "source_ref": src_id})
            has_write = bool(re.search(rf"\b{re.escape(vname)}\s*\[[^\]]+\]\s*(?:[+\-*/]?=)(?!=)", body))
            has_read = bool(re.search(rf"(?:[=(,+\-*/]\s*){re.escape(vname)}\s*\[", body))
            deps = []
            if has_write and has_read:
                deps.append({"kind": "RAW", "from_stage": fn_name, "to_stage": fn_name, "notes": "函数内同时读写该缓冲区"})
            elif has_write:
                deps.append({"kind": "WAW", "from_stage": fn_name, "to_stage": "next_consumer", "notes": "函数写入该缓冲区"})

            comm_str = ", ".join(sorted(mpi_targets.get(vname, set())))
            dev_str = ", ".join(sorted(gpu_transfers.get(vname, set())))
            par_dist = "OpenMP shared" if "#pragma omp" in body else ("GPU device/host" if dev_str else ("MPI distributed" if comm_str else "single process"))

            if obj_id not in data_objects:
                rec = {
                    "id": obj_id, "label": f"缓冲区 {vname} ({Path(rel_path).name})",
                    "meaning": f"在 {rel_path}::{fn_name}() 中使用的数组/缓冲区 `{vname}`",
                    "dtype": dtype, "shape": ["N"], "ownership": par_dist,
                    "memory_layout": "contiguous_1d", "dependencies": deps,
                    "parallel_distribution": par_dist,
                    "theoretical_bytes": None,
                    "instrumented_bytes": None, "instrumented_bytes_status": "not_probed",
                    "measured_traffic_bytes": None, "measured_traffic_status": "not_probed",
                    "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis",
                    "evidence_ids": [ev_id], "source_refs": [src_id],
                }
                if comm_str:
                    rec["comm_pattern"] = comm_str
                if dev_str:
                    rec["device_transfer"] = dev_str
                data_objects[obj_id] = rec
            else:
                if ev_id not in data_objects[obj_id]["evidence_ids"]:
                    data_objects[obj_id]["evidence_ids"].append(ev_id)
                if src_id not in data_objects[obj_id]["source_refs"]:
                    data_objects[obj_id]["source_refs"].append(src_id)
                if comm_str and not data_objects[obj_id].get("comm_pattern"):
                    data_objects[obj_id]["comm_pattern"] = comm_str
                if dev_str and not data_objects[obj_id].get("device_transfer"):
                    data_objects[obj_id]["device_transfer"] = dev_str

            if code_node_id:
                rel = "updates" if (has_write and has_read) else ("writes" if has_write else "reads")
                edges.append({
                    "id": _slug(f"edge-df-{code_node_id}-{rel}-{obj_id}"),
                    "from": code_node_id, "to": obj_id, "relation": rel,
                    "status": "observed", "probe_status": "source_confirmed",
                    "source_origin": "source_analysis", "evidence_ids": [ev_id],
                })
                if comm_str:
                    edges.append({
                        "id": _slug(f"edge-comm-{code_node_id}-{obj_id}"),
                        "from": code_node_id, "to": obj_id, "relation": "communicates",
                        "status": "observed", "probe_status": "source_confirmed",
                        "source_origin": "source_analysis", "evidence_ids": [ev_id],
                    })


def _scan_fortran_dataflow(rel_path, text, sha256_hex, data_objects, sources, evidence):
    stem = Path(rel_path).stem
    for m in FORTRAN_ARRAY_RE.finditer(text):
        dtype, dims, vname = m.group(1).strip(), (m.group(2) or "allocatable").strip(), m.group(3).strip()
        ln = text[:m.start()].count("\n") + 1
        obj_id = _slug(f"data-{stem}-{vname}")
        src_id = _slug(f"src-df-{stem}-{vname}")
        ev_id = _slug(f"ev-df-{stem}-{vname}")
        sources.append({"id": src_id, "path": rel_path, "start_line": ln, "end_line": ln, "sha256": sha256_hex, "symbol": vname})
        evidence.append({"id": ev_id, "kind": "source", "source_origin": "source_analysis", "locator": f"{rel_path}:{ln}-{ln}", "scope": f"Fortran 数组声明扫描: {vname}", "source_ref": src_id})
        if obj_id not in data_objects:
            data_objects[obj_id] = {
                "id": obj_id, "label": f"Fortran 数组 {vname} ({Path(rel_path).name})",
                "meaning": f"在 {rel_path} 中声明的 Fortran 数值数组 `{vname}`",
                "dtype": dtype, "shape": [d.strip() for d in dims.split(",")], "ownership": "fortran module/subroutine",
                "memory_layout": "multidim" if "," in dims else "contiguous_1d",
                "theoretical_bytes": None,
                "instrumented_bytes": None, "instrumented_bytes_status": "not_probed",
                "measured_traffic_bytes": None, "measured_traffic_status": "not_probed",
                "status": "observed", "probe_status": "source_confirmed", "source_origin": "source_analysis",
                "evidence_ids": [ev_id], "source_refs": [src_id],
            }


def scan_dataflow(workspace, source_root=None):
    """Analyze Python, C/C++, CUDA, and Fortran array/field objects, layouts (AoS/SoA), reads/writes/updates, MPI/GPU transfers, and RAW/WAW dependencies (Task 10)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    cfg = load_project_config(workspace)
    src_root = Path(source_root).resolve() if source_root else (
        Path(cfg["paths"]["source_root"]).resolve() if cfg else workspace.parent
    )
    data = load_analysis(analysis_path)
    code_nodes_by_sym = {
        (n.get("extensions") or {}).get("symbol"): n["id"]
        for n in data.get("nodes", [])
        if n.get("kind") == "code" and (n.get("extensions") or {}).get("symbol")
    }

    files, _ = _iter_source_files(src_root)
    data_objects = {}
    edges = []
    sources = []
    evidence = []

    for file_path, rel_path, lang in files:
        raw = file_path.read_bytes()
        sha256_hex = hashlib.sha256(raw).hexdigest()
        text, _ = decode_source_bytes(raw)
        if lang in ("c", "cpp", "cuda"):
            _scan_c_like_dataflow(rel_path, text, sha256_hex, code_nodes_by_sym, data_objects, edges, sources, evidence)
            continue
        if lang == "fortran":
            _scan_fortran_dataflow(rel_path, text, sha256_hex, data_objects, sources, evidence)
            continue
        if lang != "python":
            continue
        tree = ast.parse(text, filename=rel_path)

        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            code_node_id = code_nodes_by_sym.get(node.name)
            reads = set()
            writes = set()
            subscript_vars = set()

            for child in ast.walk(node):
                if isinstance(child, ast.Subscript) and isinstance(child.value, ast.Name):
                    vname = child.value.id
                    subscript_vars.add(vname)
                    if isinstance(child.ctx, ast.Store):
                        writes.add(vname)
                    elif isinstance(child.ctx, ast.Load):
                        reads.add(vname)
                elif isinstance(child, ast.Assign):
                    for tgt in child.targets:
                        if isinstance(tgt, ast.Name) and isinstance(child.value, (ast.List, ast.ListComp, ast.BinOp)):
                            subscript_vars.add(tgt.id)
                            writes.add(tgt.id)

            for vname in sorted(subscript_vars):
                obj_id = _slug(f"data-{Path(rel_path).stem}-{vname}")
                src_id = _slug(f"src-df-{Path(rel_path).stem}-{node.name}-{vname}")
                ev_id = _slug(f"ev-df-{Path(rel_path).stem}-{node.name}-{vname}")
                start = node.lineno
                end = getattr(node, "end_lineno", start) or start
                sources.append({
                    "id": src_id, "path": rel_path, "start_line": start, "end_line": end,
                    "sha256": sha256_hex, "symbol": f"{node.name}:{vname}",
                })
                evidence.append({
                    "id": ev_id, "kind": "source", "source_origin": "source_analysis",
                    "locator": f"{rel_path}:{start}-{end}",
                    "scope": f"静态数据流扫描：{node.name} 中对数组/场对象 {vname} 的读写访问",
                    "source_ref": src_id,
                })
                deps = []
                if vname in reads and vname in writes:
                    deps.append({"kind": "RAW", "from_stage": node.name, "to_stage": node.name, "notes": "同一函数内存在读与写（潜在跨步依赖）"})
                elif vname in writes:
                    deps.append({"kind": "WAW", "from_stage": node.name, "to_stage": "next_consumer", "notes": "函数写入/生成该数据对象"})

                if obj_id not in data_objects:
                    data_objects[obj_id] = {
                        "id": obj_id,
                        "label": f"数组/场对象 {vname} ({Path(rel_path).name})",
                        "meaning": f"在 {rel_path} 中通过下标访问的数组/场变量 `{vname}`（物理含义可结合物理模型补充）",
                        "dtype": "unknown (Python dynamic sequence/array)",
                        "shape": ["N (dynamic)"],
                        "ownership": f"函数 {node.name} 局部或参数引用",
                        "memory_layout": "contiguous_1d",
                        "dependencies": deps,
                        "theoretical_bytes": None,
                        "instrumented_bytes": None,
                        "instrumented_bytes_status": "not_probed",
                        "measured_traffic_bytes": None,
                        "measured_traffic_status": "not_probed",
                        "status": "observed",
                        "probe_status": "source_confirmed",
                        "source_origin": "source_analysis",
                        "evidence_ids": [ev_id],
                        "source_refs": [src_id],
                        "lifetime": f"在 {node.name} 作用域内被使用或返回",
                    }
                else:
                    if ev_id not in data_objects[obj_id]["evidence_ids"]:
                        data_objects[obj_id]["evidence_ids"].append(ev_id)
                    if src_id not in data_objects[obj_id]["source_refs"]:
                        data_objects[obj_id]["source_refs"].append(src_id)

                if code_node_id:
                    rel = "updates" if (vname in reads and vname in writes) else ("writes" if vname in writes else "reads")
                    edges.append({
                        "id": _slug(f"edge-df-{code_node_id}-{rel}-{obj_id}"),
                        "from": code_node_id,
                        "to": obj_id,
                        "relation": rel,
                        "status": "observed",
                        "probe_status": "source_confirmed",
                        "source_origin": "source_analysis",
                        "evidence_ids": [ev_id],
                    })

    now_iso = _now_iso()
    patch = {
        "sources": sources,
        "evidence": evidence,
        "data_objects": list(data_objects.values()),
        "edges": edges,
        "analysis_status": {
            "dataflow": {
                "status": "source_confirmed" if data_objects else "not_probed",
                "summary": f"已静态识别 {len(data_objects)} 个数据对象与 {len(edges)} 条读写边（实际数据流量均保持 null / 未探测）。",
                "updated_at": now_iso,
            }
        },
    }
    merged = merge_analysis(data, patch, source_root=src_root, update_existing=True)
    errors = validate(merged, src_root)
    if errors:
        raise ValueError("Dataflow scan failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)

    df_dir = Path(cfg["paths"]["dataflow_root"]).resolve() if cfg else (workspace / "dataflow")
    summary = {"scanned_at": now_iso, "data_object_count": len(data_objects), "edge_count": len(edges)}
    atomic_write_json(df_dir / "dataflow.json", summary)
    return summary


def record_numerical_model(workspace, payload):
    """Record physical phases, numerical discretization, solvers, iteration hierarchy, and physics<->code mappings (Tasks 07 & 08)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    data = load_analysis(analysis_path)
    cfg = load_project_config(workspace)
    now_iso = _now_iso()

    patch = {
        "evidence": payload.get("evidence", []),
        "nodes": payload.get("nodes", []),
        "edges": payload.get("edges", []),
        "numerical_model": payload.get("numerical_model", {}),
        "analysis_status": {
            "numerical_method": {
                "status": "source_confirmed",
                "summary": payload.get("numerical_model", {}).get("summary") or "已记录物理过程、控制方程、离散方法与迭代层次。",
                "updated_at": now_iso,
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Numerical model failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)

    phys_dir = Path(cfg["paths"]["physical_root"]).resolve() if cfg else (workspace / "physical")
    atomic_write_json(phys_dir / "physical.json", merged.get("numerical_model", {}))
    return analysis_path


_PY_TRACER_WRAPPER = r'''
import json, os, runpy, sys, time
from pathlib import Path

source_root = Path(sys.argv[1]).resolve()
target_script = Path(sys.argv[2]).resolve()
out_json = Path(sys.argv[3]).resolve()
script_args = sys.argv[4:]

calls = {}
edges = {}
timeline = []
stack = []
t_start = time.perf_counter()

def _in_root(filename):
    if not filename:
        return False
    try:
        return Path(filename).resolve().is_relative_to(source_root)
    except Exception:
        return False

def profiler(frame, event, arg):
    if event == "call":
        code = frame.f_code
        fn = code.co_name
        fname = code.co_filename
        if _in_root(fname) and fn != "<module>":
            now = time.perf_counter()
            caller = stack[-1][0] if stack else "<entry>"
            stack.append((fn, fname, now))
            key = f"{caller}->{fn}"
            edges[key] = edges.get(key, 0) + 1
            calls[fn] = calls.get(fn, 0) + 1
    elif event == "return":
        if stack and frame.f_code.co_name == stack[-1][0] and _in_root(frame.f_code.co_filename):
            fn, fname, t0 = stack.pop()
            t1 = time.perf_counter()
            if len(timeline) < 500:
                timeline.append({
                    "symbol": fn,
                    "file": Path(fname).resolve().relative_to(source_root).as_posix(),
                    "start_ms": round((t0 - t_start) * 1000.0, 4),
                    "end_ms": round((t1 - t_start) * 1000.0, 4),
                    "duration_ms": round((t1 - t0) * 1000.0, 4),
                })

sys.argv = [str(target_script)] + script_args
sys.path.insert(0, str(target_script.parent))
sys.setprofile(profiler)
try:
    runpy.run_path(str(target_script), run_name="__main__")
finally:
    sys.setprofile(None)

payload = {
    "total_ms": round((time.perf_counter() - t_start) * 1000.0, 4),
    "call_counts": calls,
    "edge_counts": edges,
    "timeline_events": timeline,
}
out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
'''


def trace_python_execution(workspace, run_id, target_script, source_root=None, script_args=None, version_role="annotated"):
    """Actually execute and trace a Python scientific script to capture dynamic calls, iteration counts, timeline, and static-vs-dynamic diff (Task 09)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    cfg = load_project_config(workspace)
    src_root = Path(source_root).resolve() if source_root else (
        Path(cfg["paths"]["source_root"]).resolve() if cfg else Path(target_script).resolve().parent
    )
    target = Path(target_script).resolve()
    if not target.is_file():
        raise FileNotFoundError(f"Target Python script not found: {target}")

    runs_base = Path(cfg["paths"]["runs_root"]).resolve() if cfg else (workspace / "runs")
    run_dir = runs_base / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    trace_out = run_dir / "execution-trace.json"

    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
        tf.write(_PY_TRACER_WRAPPER)
        wrapper_path = Path(tf.name)

    cmd_args = [sys.executable, str(wrapper_path), str(src_root), str(target), str(trace_out)] + list(script_args or [])
    started_at = _now_iso()
    try:
        proc = subprocess.run(cmd_args, cwd=src_root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    finally:
        wrapper_path.unlink(missing_ok=True)

    run_status = "observed" if proc.returncode == 0 and trace_out.is_file() else "failed"
    raw_trace = load_analysis(trace_out) if trace_out.is_file() else {"call_counts": {}, "edge_counts": {}, "timeline_events": [], "total_ms": 0.0}
    rel_trace = trace_out.relative_to(workspace).as_posix() if trace_out.is_relative_to(workspace) else f"runs/{run_id}/execution-trace.json"

    data = load_analysis(analysis_path)
    code_nodes_by_sym = {
        (n.get("extensions") or {}).get("symbol"): n["id"]
        for n in data.get("nodes", [])
        if n.get("kind") == "code" and (n.get("extensions") or {}).get("symbol")
    }

    ev_id = _slug(f"ev-trace-{run_id}")
    stage_nodes = []
    observed_edges = []
    dynamic_calls = []

    for sym, cnt in sorted(raw_trace.get("call_counts", {}).items()):
        stage_nodes.append({
            "id": _slug(f"stage-{run_id}-{sym}"),
            "kind": "stage",
            "label": f"实际执行阶段: {sym}() (×{cnt})",
            "description": f"运行 {run_id} 实际调用 {sym}() 共 {cnt} 次。",
            "status": "observed",
            "probe_status": "probed",
            "source_origin": "actual_probe",
            "evidence_ids": [ev_id],
            "source_refs": [],
            "extensions": {"symbol": sym, "call_count": cnt, "run_id": run_id},
        })

    for edge_key, cnt in sorted(raw_trace.get("edge_counts", {}).items()):
        caller, callee = edge_key.split("->", 1)
        dynamic_calls.append({"caller": caller, "callee": callee, "count": cnt})
        c_from = code_nodes_by_sym.get(caller)
        c_to = code_nodes_by_sym.get(callee)
        if c_from and c_to and c_from != c_to:
            observed_edges.append({
                "id": _slug(f"edge-obs-{run_id}-{c_from}-{c_to}"),
                "from": c_from,
                "to": c_to,
                "relation": "observed_call",
                "status": "observed",
                "probe_status": "probed",
                "source_origin": "actual_probe",
                "run_id": run_id,
                "evidence_ids": [ev_id],
                "extensions": {"call_count": cnt},
            })

    # Static vs Dynamic call comparison (Task 09.07)
    static_pairs = {
        (e["from"], e["to"]) for e in data.get("edges", []) if e.get("relation") == "possible_call"
    }
    dynamic_pairs = {(e["from"], e["to"]) for e in observed_edges}
    diff_summary = {
        "executed_static_calls": [f"{a} -> {b}" for a, b in sorted(static_pairs & dynamic_pairs)],
        "unexecuted_static_calls": [f"{a} -> {b}" for a, b in sorted(static_pairs - dynamic_pairs)],
        "dynamic_only_calls": [f"{a} -> {b}" for a, b in sorted(dynamic_pairs - static_pairs)],
    }

    exec_trace_obj = {
        "run_id": run_id,
        "entry_command": f"python {target.name} {' '.join(script_args or [])}".strip(),
        "probe_status": "probed" if run_status == "observed" else "probe_failed",
        "dynamic_calls": dynamic_calls,
        "iteration_counts": [{"symbol": sym, "count": cnt} for sym, cnt in sorted(raw_trace.get("call_counts", {}).items())],
        "timeline_events": raw_trace.get("timeline_events", []),
        "parallel_events": [],
        "static_vs_dynamic_diff": diff_summary,
        "evidence_ids": [ev_id],
    }

    patch = {
        "runs": [{
            "id": run_id,
            "status": run_status,
            "source_revision": data["project"].get("source_revision"),
            "command": exec_trace_obj["entry_command"],
            "working_directory": str(src_root),
            "input_hash": None,
            "environment": {"python": sys.version.split()[0]},
            "correctness": "unknown" if run_status == "observed" else "fail",
            "started_at": started_at,
            "version_role": version_role,
            "run_track": "profiling",
            "artifacts": [rel_trace],
        }],
        "evidence": [{
            "id": ev_id,
            "kind": "runtime",
            "source_origin": "actual_probe",
            "locator": rel_trace,
            "scope": f"Python sys.setprofile 动态执行追踪 ({target.name})",
            "run_id": run_id,
            "command": exec_trace_obj["entry_command"],
            "artifact_path": rel_trace,
        }],
        "nodes": stage_nodes,
        "edges": observed_edges,
        "execution_trace": exec_trace_obj,
        "analysis_status": {
            "execution_trace": {
                "status": "probed" if run_status == "observed" else "probe_failed",
                "summary": f"运行 {run_id} 捕获 {len(dynamic_calls)} 条动态调用边与 {len(raw_trace.get('timeline_events', []))} 条时间线事件。",
                "updated_at": _now_iso(),
            }
        },
    }
    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Execution trace failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)
    return exec_trace_obj


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_code = sub.add_parser("scan-code", help="Static code, loop, call, compile_commands.json & parallel scanner (Task 08)")
    p_code.add_argument("--workspace", type=Path, required=True)
    p_code.add_argument("--source-root", type=Path)
    p_code.add_argument("--compile-db", type=Path, help="Optional explicit path to compile_commands.json")

    p_df = sub.add_parser("scan-dataflow", help="Static dataflow & dependency analyzer (Task 10)")
    p_df.add_argument("--workspace", type=Path, required=True)
    p_df.add_argument("--source-root", type=Path)

    p_num = sub.add_parser("record-numerical", help="Record numerical model & physics<->code mappings (Task 07)")
    p_num.add_argument("--workspace", type=Path, required=True)
    p_num.add_argument("--input", type=Path, required=True)

    p_tr = sub.add_parser("trace-python", help="Run real dynamic execution trace on a Python target (Task 09)")
    p_tr.add_argument("--workspace", type=Path, required=True)
    p_tr.add_argument("--run-id", required=True)
    p_tr.add_argument("--script", type=Path, required=True)
    p_tr.add_argument("--source-root", type=Path)
    p_tr.add_argument("--version-role", choices=("native", "annotated", "experimental", "optimized"), default="annotated")
    p_tr.add_argument("--script-arg", action="append", default=[])

    args = parser.parse_args()
    try:
        if args.cmd == "scan-code":
            res = scan_codebase(args.workspace, args.source_root, compile_db=args.compile_db)
            print(f"PASS: scanned {res['function_count']} code nodes, {res['static_call_edges']} static calls")
        elif args.cmd == "scan-dataflow":
            res = scan_dataflow(args.workspace, args.source_root)
            print(f"PASS: scanned {res['data_object_count']} data objects, {res['edge_count']} dataflow edges")
        elif args.cmd == "record-numerical":
            ap = record_numerical_model(args.workspace, load_analysis(args.input))
            print(f"PASS: recorded numerical model -> {ap}")
        elif args.cmd == "trace-python":
            res = trace_python_execution(
                args.workspace, args.run_id, args.script,
                source_root=args.source_root, script_args=args.script_arg,
                version_role=args.version_role,
            )
            print(f"PASS: traced {len(res['dynamic_calls'])} dynamic calls, {len(res['timeline_events'])} timeline events")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Analysis failed: {exc}\n")


if __name__ == "__main__":
    main()
