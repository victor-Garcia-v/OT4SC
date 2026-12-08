"""Configurable web research channels (by site name or URL) and SHA-256 web source archiver with strict live_http vs local_snapshot provenance (Tasks 04.02, 05.09, 12.04, P1-3)."""
import argparse
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import re
import sys
import time
from urllib.error import URLError
from urllib.parse import quote_plus, urlparse
from urllib.request import Request, urlopen

from analysis_io import atomic_write_json, decode_source_bytes, load_analysis, validate_relative_source_path
from idea_pool import extract_ideas_from_document
from merge_analysis import merge_analysis
from project_config import (
    DEFAULT_RESEARCH_CHANNELS,
    find_project_config,
    load_project_config,
    save_project_config,
)
from validate_analysis import validate

KNOWN_SITE_DIRECTORY = {
    "arxiv": {
        "name": "arXiv",
        "url": "https://arxiv.org",
        "search_url_template": "https://arxiv.org/search/?query={query}&searchtype=all",
        "category": "paper",
        "aliases": ("arxiv", "arxiv.org", "预印本"),
    },
    "github": {
        "name": "GitHub",
        "url": "https://github.com",
        "search_url_template": "https://github.com/search?q={query}",
        "category": "code",
        "aliases": ("github", "github.com"),
    },
    "wikipedia": {
        "name": "Wikipedia",
        "url": "https://en.wikipedia.org",
        "search_url_template": "https://en.wikipedia.org/w/index.php?search={query}",
        "category": "background",
        "aliases": ("wikipedia", "wiki", "维基百科", "en.wikipedia.org", "zh.wikipedia.org"),
    },
    "google-scholar": {
        "name": "Google Scholar",
        "url": "https://scholar.google.com",
        "search_url_template": "https://scholar.google.com/scholar?q={query}",
        "category": "paper",
        "aliases": ("google scholar", "谷歌学术", "scholar.google.com"),
    },
    "semantic-scholar": {
        "name": "Semantic Scholar",
        "url": "https://www.semanticscholar.org",
        "search_url_template": "https://www.semanticscholar.org/search?q={query}",
        "category": "paper",
        "aliases": ("semantic scholar", "semanticscholar", "semanticscholar.org"),
    },
    "ieee-xplore": {
        "name": "IEEE Xplore",
        "url": "https://ieeexplore.ieee.org",
        "search_url_template": "https://ieeexplore.ieee.org/search/searchresult.jsp?queryText={query}",
        "category": "paper",
        "aliases": ("ieee", "ieee xplore", "ieeexplore", "ieeexplore.ieee.org"),
    },
    "acm-dl": {
        "name": "ACM Digital Library",
        "url": "https://dl.acm.org",
        "search_url_template": "https://dl.acm.org/action/doSearch?AllField={query}",
        "category": "paper",
        "aliases": ("acm", "acm dl", "acm digital library", "dl.acm.org"),
    },
    "sciencedirect": {
        "name": "ScienceDirect",
        "url": "https://www.sciencedirect.com",
        "search_url_template": "https://www.sciencedirect.com/search?qs={query}",
        "category": "paper",
        "aliases": ("sciencedirect", "elsevier", "sciencedirect.com"),
    },
    "springer": {
        "name": "SpringerLink",
        "url": "https://link.springer.com",
        "search_url_template": "https://link.springer.com/search?query={query}",
        "category": "paper",
        "aliases": ("springer", "springerlink", "link.springer.com"),
    },
    "nvidia-docs": {
        "name": "NVIDIA Docs",
        "url": "https://docs.nvidia.com",
        "search_url_template": "https://docs.nvidia.com/search/index.html?q={query}",
        "category": "hardware",
        "aliases": ("nvidia", "nvidia docs", "cuda docs", "docs.nvidia.com"),
    },
    "intel-dev": {
        "name": "Intel Developer",
        "url": "https://www.intel.com/content/www/us/en/developer",
        "search_url_template": "https://www.intel.com/content/www/us/en/search.html?ws=text#q={query}",
        "category": "hardware",
        "aliases": ("intel", "intel developer", "intel docs", "oneapi"),
    },
    "amd-rocm": {
        "name": "AMD ROCm Docs",
        "url": "https://rocm.docs.amd.com",
        "search_url_template": "https://rocm.docs.amd.com/en/latest/search.html?q={query}",
        "category": "hardware",
        "aliases": ("amd", "rocm", "amd rocm", "rocm docs", "rocm.docs.amd.com"),
    },
    "arm-dev": {
        "name": "Arm Developer",
        "url": "https://developer.arm.com",
        "search_url_template": "https://developer.arm.com/search#q={query}",
        "category": "hardware",
        "aliases": ("arm", "arm developer", "developer.arm.com"),
    },
    "openlb": {
        "name": "OpenLB",
        "url": "https://www.openlb.net",
        "search_url_template": "https://www.openlb.net/?s={query}",
        "category": "code",
        "aliases": ("openlb", "openlb.net"),
    },
    "lammps": {
        "name": "LAMMPS Docs",
        "url": "https://docs.lammps.org",
        "search_url_template": "https://docs.lammps.org/search.html?q={query}",
        "category": "code",
        "aliases": ("lammps", "lammps docs", "docs.lammps.org"),
    },
    "openfoam": {
        "name": "OpenFOAM",
        "url": "https://www.openfoam.com",
        "search_url_template": "https://www.openfoam.com/documentation/guides/latest/doc/index.html",
        "category": "code",
        "aliases": ("openfoam", "openfoam.com", "openfoam.org"),
    },
    "netlib": {
        "name": "Netlib / LAPACK",
        "url": "https://www.netlib.org",
        "search_url_template": "https://www.netlib.org/search.html",
        "category": "code",
        "aliases": ("netlib", "lapack", "blas", "netlib.org"),
    },
    "cnki": {
        "name": "中国知网 (CNKI)",
        "url": "https://www.cnki.net",
        "search_url_template": "https://kns.cnki.net/kns8s/search?kw={query}",
        "category": "paper",
        "aliases": ("cnki", "知网", "中国知网", "cnki.net"),
    },
    "cppreference": {
        "name": "cppreference",
        "url": "https://en.cppreference.com",
        "search_url_template": "https://en.cppreference.com/mwiki/index.php?search={query}",
        "category": "code",
        "aliases": ("cppreference", "cppreference.com"),
    },
}

VALID_CHANNEL_CATEGORIES = ("paper", "background", "hardware", "code", "general")
DOMAIN_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/.*)?$")


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"web-{cleaned or 'src'}"


def resolve_site_input(site_or_url, explicit_name=None, explicit_url=None, category=None, search_template=None, notes=""):
    """Resolve user-supplied site name OR URL into a normalized researchChannel object."""
    raw = (site_or_url or "").strip()
    if not raw and not explicit_url and not explicit_name:
        raise ValueError("Please provide a website name or URL")

    # 1. Explicit URL or URL-like input
    candidate_url = (explicit_url or "").strip()
    if not candidate_url and raw:
        if raw.lower().startswith(("http://", "https://")):
            candidate_url = raw
        elif DOMAIN_RE.match(raw) and " " not in raw:
            candidate_url = f"https://{raw}"

    # Check known directory by alias or host
    lookup_key = raw.lower()
    matched_known = None
    for key, entry in KNOWN_SITE_DIRECTORY.items():
        if lookup_key == key or lookup_key in entry["aliases"]:
            matched_known = (key, entry)
            break
    if not matched_known and candidate_url:
        host = urlparse(candidate_url).netloc.lower().removeprefix("www.")
        for key, entry in KNOWN_SITE_DIRECTORY.items():
            entry_host = urlparse(entry["url"]).netloc.lower().removeprefix("www.")
            if host == entry_host or host in entry["aliases"]:
                matched_known = (key, entry)
                break

    if candidate_url:
        parsed = urlparse(candidate_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid website URL: {candidate_url}")
        norm_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
        if matched_known:
            key, entry = matched_known
            ch_name = explicit_name or entry["name"]
            ch_cat = category if category in VALID_CHANNEL_CATEGORIES else entry["category"]
            ch_tpl = search_template or entry.get("search_url_template")
            resolution = "known_directory"
            ch_id = _slug(f"ch-{key}" if norm_url.rstrip("/") == entry["url"].rstrip("/") else f"ch-{parsed.netloc}-{Path(parsed.path).stem or 'site'}")[:48]
        else:
            ch_name = explicit_name or parsed.netloc
            ch_cat = category if category in VALID_CHANNEL_CATEGORIES else "general"
            ch_tpl = search_template or f"{norm_url}/?s={{query}}"
            resolution = "direct_url"
            ch_id = _slug(f"ch-{parsed.netloc}-{Path(parsed.path).stem or 'site'}")[:48]
        return {
            "id": ch_id,
            "name": ch_name,
            "url": norm_url,
            "search_url_template": ch_tpl,
            "category": ch_cat,
            "enabled": True,
            "added_by": "user",
            "resolution": resolution,
            "notes": notes or f"用户设置的网址渠道（{norm_url}）",
        }

    # 2. Pure website name input
    if matched_known:
        key, entry = matched_known
        return {
            "id": _slug(f"ch-{key}"),
            "name": explicit_name or entry["name"],
            "url": entry["url"],
            "search_url_template": search_template or entry.get("search_url_template"),
            "category": category if category in VALID_CHANNEL_CATEGORIES else entry["category"],
            "enabled": True,
            "added_by": "user",
            "resolution": "known_directory",
            "notes": notes or f"用户按网站名称匹配目录：{entry['name']} ({entry['url']})",
        }

    # Custom user-specified website name (not in built-in directory) -> still accepted!
    name_val = explicit_name or raw
    digest8 = hashlib.sha256(name_val.encode("utf-8")).hexdigest()[:8]
    ch_id = _slug(f"ch-user-{digest8}")
    return {
        "id": ch_id,
        "name": name_val,
        "url": None,
        "search_url_template": search_template or None,
        "category": category if category in VALID_CHANNEL_CATEGORIES else "general",
        "enabled": True,
        "added_by": "user",
        "resolution": "custom_name_only",
        "notes": notes or f"用户自定义的网站名称渠道：{name_val}（联网调研时优先按该网站名定向检索）",
    }


def _persist_channels(workspace, channels):
    """Sync configured research channels to analysis.json (background.search_channels), project.config.json, and background/sources/channels.json."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if analysis_path.is_file():
        data = load_analysis(analysis_path)
        merged = merge_analysis(data, {"background": {"search_channels": channels}}, update_existing=True)
        errors = validate(merged)
        if errors:
            raise ValueError("Research channel update failed validation:\n" + "\n".join(errors))
        atomic_write_json(analysis_path, merged)

    cfg_path = find_project_config(workspace)
    if cfg_path and cfg_path.is_file():
        cfg = load_project_config(cfg_path)
        cfg["research_channels"] = channels
        save_project_config(cfg, cfg_path)
        bg_root = Path(cfg["paths"]["background_root"]).resolve()
    else:
        bg_root = workspace / "background"

    sources_dir = bg_root / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sources_dir / "channels.json", {"updated_at": _now_iso(), "channels": channels})
    return channels


def list_research_channels(workspace):
    """Return active configured research channels (analysis.json > project.config.json > built-in defaults)."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if analysis_path.is_file():
        data = load_analysis(analysis_path)
        bg_ch = (data.get("background") or {}).get("search_channels")
        if isinstance(bg_ch, list) and bg_ch:
            return bg_ch
    cfg = load_project_config(workspace)
    if cfg and isinstance(cfg.get("research_channels"), list) and cfg["research_channels"]:
        return cfg["research_channels"]
    return [dict(ch) for ch in DEFAULT_RESEARCH_CHANNELS]


def add_research_channel(workspace, site_or_url, name=None, url=None, category=None, search_template=None, notes=""):
    """Add or update a user-configured research website channel (by site name or URL)."""
    channel = resolve_site_input(
        site_or_url, explicit_name=name, explicit_url=url,
        category=category, search_template=search_template, notes=notes,
    )
    channels = [dict(c) for c in list_research_channels(workspace)]
    replaced = False
    for idx, existing in enumerate(channels):
        same_id = existing["id"] == channel["id"]
        same_url = channel.get("url") and existing.get("url") and existing["url"].rstrip("/").lower() == channel["url"].rstrip("/").lower()
        same_name = existing["name"].strip().lower() == channel["name"].strip().lower()
        if same_id or same_url or same_name:
            channel["id"] = existing["id"]
            channels[idx] = channel
            replaced = True
            break
    if not replaced:
        channels.append(channel)
    _persist_channels(workspace, channels)
    return channel


def toggle_research_channel(workspace, channel_id, enabled):
    """Enable or disable a configured research channel."""
    channels = [dict(c) for c in list_research_channels(workspace)]
    target = next((c for c in channels if c["id"] == channel_id), None)
    if not target:
        raise ValueError(f"Research channel not found: {channel_id}")
    target["enabled"] = bool(enabled)
    _persist_channels(workspace, channels)
    return target


def remove_research_channel(workspace, channel_id):
    """Remove a configured research channel by ID."""
    channels = [dict(c) for c in list_research_channels(workspace)]
    remaining = [c for c in channels if c["id"] != channel_id]
    if len(remaining) == len(channels):
        raise ValueError(f"Research channel not found: {channel_id}")
    _persist_channels(workspace, remaining)
    return remaining


def build_channel_search_urls(workspace, query):
    """Expand a search query across all enabled channels that define a URL or search template."""
    q = quote_plus(query.strip())
    results = []
    for ch in list_research_channels(workspace):
        if not ch.get("enabled", True):
            continue
        tpl = ch.get("search_url_template")
        search_url = tpl.replace("{query}", q) if tpl else ch.get("url")
        results.append({
            "channel_id": ch["id"],
            "name": ch["name"],
            "category": ch.get("category", "general"),
            "search_url": search_url,
            "resolution": ch.get("resolution", "known_directory"),
        })
    return results


def _match_url_to_channel(url, channels):
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    for ch in channels:
        ch_url = ch.get("url")
        if not ch_url:
            continue
        ch_host = urlparse(ch_url).netloc.lower().removeprefix("www.")
        if host == ch_host or host.endswith(f".{ch_host}"):
            return ch
    return None


class _ReadableTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.headings = []
        self._chunks = []
        self._skip = 0
        self._in_title = False
        self._in_heading = False
        self._cur_heading = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self._skip += 1
        elif t == "title":
            self._in_title = True
        elif t in ("h1", "h2", "h3"):
            self._in_heading = True
            self._cur_heading = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("script", "style", "noscript") and self._skip > 0:
            self._skip -= 1
        elif t == "title":
            self._in_title = False
        elif t in ("h1", "h2", "h3") and self._in_heading:
            self._in_heading = False
            text = " ".join("".join(self._cur_heading).split())
            if text:
                self.headings.append(text)
                self._chunks.append(f"\n## {text}\n")
        elif t in ("p", "li", "br", "tr", "div"):
            self._chunks.append("\n")

    def handle_data(self, data):
        if self._skip > 0:
            return
        if self._in_title:
            self.title += data
        if self._in_heading:
            self._cur_heading.append(data)
        else:
            cleaned = " ".join(data.split())
            if cleaned:
                self._chunks.append(cleaned + " ")

    def extracted_text(self):
        raw = "".join(self._chunks)
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        return "\n".join(lines) + "\n"


def archive_web_source(
    workspace,
    url,
    target_module="background",
    title=None,
    authors_or_org="",
    scope=None,
    local_snapshot=None,
    extract_ideas=False,
    strict_channels=False,
    timeout=15,
):
    """Fetch a live HTTP/HTTPS URL (or archive an explicit local offline snapshot), recording strict retrieval_mode provenance, matched search channel, HTTP headers, and SHA-256."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"URL must be valid http/https: {url}")

    channels = list_research_channels(workspace)
    enabled_channels = [c for c in channels if c.get("enabled", True)]
    matched_ch = _match_url_to_channel(url, enabled_channels)
    if strict_channels and matched_ch is None:
        raise ValueError(
            f"URL {url} does not match any enabled research channel in workspace; "
            "add it via `web_research.py add-channel --site <name-or-url>` or disable --strict-channels"
        )

    cfg = load_project_config(workspace)
    module_root_map = {
        "background": Path(cfg["paths"]["background_root"]).resolve() if cfg else (workspace / "background"),
        "hardware": Path(cfg["paths"]["hardware_research_root"]).resolve() if cfg else (workspace / "hardware" / "research"),
        "ideas": Path(cfg["paths"]["ideas_root"]).resolve() if cfg else (workspace / "ideas"),
    }
    base_dir = module_root_map.get(target_module, workspace / target_module)
    slug = _slug(f"{parsed.netloc}-{Path(parsed.path).stem or 'index'}")[:48]
    snap_dir = base_dir / "sources" / slug
    snap_dir.mkdir(parents=True, exist_ok=True)

    now_iso = _now_iso()
    data = load_analysis(analysis_path)

    http_status = None
    final_url = url
    content_type = "text/plain"
    response_headers = {}
    elapsed_ms = None

    if local_snapshot:
        snap_path = Path(local_snapshot).resolve()
        if not snap_path.is_file():
            raise FileNotFoundError(f"Local snapshot file not found: {snap_path}")
        raw_bytes = snap_path.read_bytes()
        content_type = "text/html" if snap_path.suffix.lower() in (".html", ".htm") else "text/plain"
        retrieval_mode = "local_snapshot"
        http_status = None  # Never fabricate HTTP 200 for an offline snapshot
    else:
        t0 = time.perf_counter()
        try:
            req = Request(url, headers={"User-Agent": "OT4SC-Research-Archiver/2.1"})
            with urlopen(req, timeout=timeout) as resp:
                http_status = getattr(resp, "status", None)
                if http_status is None and hasattr(resp, "getcode"):
                    http_status = resp.getcode()
                final_url = resp.geturl() if hasattr(resp, "geturl") else url
                content_type = resp.headers.get("Content-Type", "text/plain")
                for hdr in ("Content-Type", "Content-Length", "ETag", "Last-Modified", "Date", "Server"):
                    val = resp.headers.get(hdr)
                    if val:
                        response_headers[hdr.lower()] = val
                raw_bytes = resp.read(5_000_000)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                retrieval_mode = "live_http"
        except (URLError, OSError, ValueError) as exc:
            gap = {
                "id": _slug(f"gap-web-{slug}"),
                "stage": target_module,
                "probe_status": "probe_failed",
                "description": f"真实联网抓取资料失败（{url}）：{exc}",
                "impact": "未能完成真实网络抓取与快照归档；未补造任何引用内容。",
                "next_action": "检查网络连接/代理，或通过 web_research.py add-channel 配置可达站点，或手动保存后显式传入 --local-snapshot（将标注为本地离线快照）。",
            }
            merged = merge_analysis(data, {"gaps": [gap]}, update_existing=True)
            atomic_write_json(analysis_path, merged)
            return {"status": "probe_failed", "retrieval_mode": "probe_failed", "error": str(exc), "gap_id": gap["id"]}

    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    text, encoding = decode_source_bytes(raw_bytes)
    is_html = "html" in content_type.lower() or "<html" in text[:500].lower()

    raw_ext = ".html" if is_html else ".txt"
    raw_file = snap_dir / f"raw{raw_ext}"
    raw_file.write_bytes(raw_bytes)

    if is_html:
        extractor = _ReadableTextExtractor()
        extractor.feed(text)
        extracted = extractor.extracted_text()
        doc_title = title or extractor.title.strip() or parsed.netloc
        headings = extractor.headings[:20]
    else:
        extracted = text
        doc_title = title or parsed.netloc
        headings = [line.lstrip("# ").strip() for line in text.splitlines() if line.strip().startswith("#")][:20]

    extracted_file = snap_dir / "extracted.txt"
    extracted_file.write_text(extracted, encoding="utf-8", newline="\n")

    rel_raw = raw_file.relative_to(workspace).as_posix() if raw_file.is_relative_to(workspace) else f"{target_module}/sources/{slug}/raw{raw_ext}"
    validate_relative_source_path(rel_raw)

    metadata = {
        "url": url,
        "final_url": final_url,
        "retrieval_mode": retrieval_mode,
        "channel_id": matched_ch["id"] if matched_ch else None,
        "channel_name": matched_ch["name"] if matched_ch else None,
        "channel_matched": matched_ch is not None,
        "title": doc_title,
        "authors_or_org": authors_or_org,
        "fetched_at": now_iso,
        "elapsed_ms": elapsed_ms,
        "http_status": http_status,
        "response_headers": response_headers,
        "content_type": content_type,
        "encoding": encoding,
        "size_bytes": len(raw_bytes),
        "sha256": sha256_hex,
        "raw_file": rel_raw,
        "local_snapshot_file": str(Path(local_snapshot).name) if local_snapshot else None,
        "headings": headings,
        "excerpt": extracted[:500].strip(),
    }
    atomic_write_json(snap_dir / "metadata.json", metadata)

    ev_id = _slug(f"ev-web-{slug}-{sha256_hex[:8]}")
    mode_cn = f"真实联网抓取 (HTTP {http_status})" if retrieval_mode == "live_http" else "本地离线快照归档 (非实时联网)"
    ch_label = f"渠道:{matched_ch['name']} · " if matched_ch else ""
    doc_scope = scope or f"{mode_cn} · {ch_label}{doc_title}（SHA-256:{sha256_hex[:12]}）"
    ev_extensions = {
        "retrieval_mode": retrieval_mode,
        "http_status": http_status,
        "final_url": final_url,
        "fetched_at": now_iso,
        "elapsed_ms": elapsed_ms,
        "size_bytes": len(raw_bytes),
        "sha256": sha256_hex,
        "channel_id": matched_ch["id"] if matched_ch else None,
        "channel_name": matched_ch["name"] if matched_ch else None,
    }
    patch = {
        "evidence": [{
            "id": ev_id,
            "kind": "document",
            "source_origin": "official_doc",
            "locator": final_url,
            "scope": doc_scope,
            "url": final_url,
            "artifact_path": rel_raw,
            "version": f"{retrieval_mode}:{now_iso[:10]}/sha256:{sha256_hex[:12]}",
            "extensions": ev_extensions,
        }],
    }
    if target_module == "background":
        prev_status = (data.get("background") or {}).get("online_research_status")
        # Only live HTTP fetches earn online_research_status="probed"; local snapshots record "source_confirmed" without downgrading an existing "probed".
        new_online_status = "probed" if (retrieval_mode == "live_http" or prev_status == "probed") else "source_confirmed"
        patch["background"] = {
            "online_research_status": new_online_status,
            "search_channels": channels,
            "references": [{
                "id": _slug(f"ref-web-{slug}-{sha256_hex[:6]}"),
                "title": doc_title,
                "authors_or_org": authors_or_org or parsed.netloc,
                "locator": f"{final_url} (归档: {rel_raw})",
                "scope": doc_scope,
                "source_origin": "official_doc",
                "evidence_ids": [ev_id],
                "extensions": ev_extensions,
            }],
        }

    merged = merge_analysis(data, patch, update_existing=True)
    errors = validate(merged)
    if errors:
        raise ValueError("Web source archiving failed validation:\n" + "\n".join(errors))
    atomic_write_json(analysis_path, merged)

    extracted_ideas = []
    if extract_ideas:
        extracted_ideas = extract_ideas_from_document(workspace, extracted_file, author=f"web:{parsed.netloc}")
        if extracted_ideas:
            data2 = load_analysis(analysis_path)
            ext_ids = {i["id"] for i in extracted_ideas}
            for idea in data2.get("optimization_ideas", []):
                if idea["id"] in ext_ids:
                    idea["source_type"] = "literature"
                    if final_url not in idea.setdefault("source_refs", []):
                        idea["source_refs"].append(final_url)
                    if ev_id not in idea.setdefault("evidence_ids", []):
                        idea["evidence_ids"].append(ev_id)
            atomic_write_json(analysis_path, data2)

    return {
        "status": "probed" if retrieval_mode == "live_http" else "archived_local_snapshot",
        "retrieval_mode": retrieval_mode,
        "http_status": http_status,
        "final_url": final_url,
        "elapsed_ms": elapsed_ms,
        "channel_id": matched_ch["id"] if matched_ch else None,
        "channel_name": matched_ch["name"] if matched_ch else None,
        "evidence_id": ev_id,
        "sha256": sha256_hex,
        "raw_file": rel_raw,
        "extracted_file": str(extracted_file),
        "ideas_extracted": len(extracted_ideas),
    }


def main():
    # Support both new subcommands (fetch, add-channel, remove-channel, toggle-channel, list-channels, search-urls)
    # and backwards-compatible flat invocation (`web_research.py --workspace ... --url ...`).
    argv = list(sys.argv[1:])
    known_cmds = {"fetch", "add-channel", "remove-channel", "toggle-channel", "list-channels", "search-urls"}
    if argv and argv[0] not in known_cmds and not argv[0].startswith("-h") and argv[0] != "--help":
        argv = ["fetch"] + argv

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_fetch = sub.add_parser("fetch", help="Fetch live URL or archive explicit local snapshot with SHA-256 provenance")
    p_fetch.add_argument("--workspace", type=Path, required=True)
    p_fetch.add_argument("--url", required=True, help="HTTP/HTTPS URL of the paper, manual, or technical doc")
    p_fetch.add_argument("--module", choices=("background", "hardware", "ideas"), default="background")
    p_fetch.add_argument("--title", help="Optional explicit document title")
    p_fetch.add_argument("--author", default="", help="Optional author or organization")
    p_fetch.add_argument("--scope", help="Applicable scope of this reference")
    p_fetch.add_argument("--local-snapshot", type=Path, help="Optional locally saved raw HTML/TXT snapshot (explicitly marked local_snapshot, never live_http)")
    p_fetch.add_argument("--extract-ideas", action="store_true", help="Also extract optimization ideas from archived text")
    p_fetch.add_argument("--strict-channels", action="store_true", help="Refuse URLs that do not match any enabled configured channel")
    p_fetch.add_argument("--timeout", type=int, default=15)

    p_add = sub.add_parser("add-channel", help="Add a user-configured research website by site name or URL")
    p_add.add_argument("--workspace", type=Path, required=True)
    p_add.add_argument("--site", required=True, help="Website name (e.g. 'IEEE Xplore', 'LAMMPS', '知网') or URL (e.g. 'https://www.openlb.net')")
    p_add.add_argument("--name", help="Optional display name override")
    p_add.add_argument("--url", help="Optional explicit URL")
    p_add.add_argument("--category", choices=VALID_CHANNEL_CATEGORIES)
    p_add.add_argument("--search-template", help="Optional search URL template containing {query}")
    p_add.add_argument("--notes", default="")

    p_tog = sub.add_parser("toggle-channel", help="Enable or disable a configured research channel")
    p_tog.add_argument("--workspace", type=Path, required=True)
    p_tog.add_argument("--id", required=True)
    p_tog.add_argument("--enabled", choices=("true", "false"), required=True)

    p_rm = sub.add_parser("remove-channel", help="Remove a configured research channel")
    p_rm.add_argument("--workspace", type=Path, required=True)
    p_rm.add_argument("--id", required=True)

    p_ls = sub.add_parser("list-channels", help="List configured research channels")
    p_ls.add_argument("--workspace", type=Path, required=True)

    p_sq = sub.add_parser("search-urls", help="Expand a query across all enabled channels")
    p_sq.add_argument("--workspace", type=Path, required=True)
    p_sq.add_argument("--query", required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "fetch":
            res = archive_web_source(
                args.workspace, args.url, target_module=args.module, title=args.title,
                authors_or_org=args.author, scope=args.scope, local_snapshot=args.local_snapshot,
                extract_ideas=args.extract_ideas, strict_channels=args.strict_channels, timeout=args.timeout,
            )
            print(f"PASS: web archive status={res['status']} mode={res['retrieval_mode']} http={res.get('http_status')} sha256={res.get('sha256', '')[:12]}")
        elif args.cmd == "add-channel":
            ch = add_research_channel(
                args.workspace, args.site, name=args.name, url=args.url,
                category=args.category, search_template=args.search_template, notes=args.notes,
            )
            print(f"PASS: channel {ch['id']} ({ch['name']} -> {ch.get('url') or 'name-only'}, resolution={ch['resolution']})")
        elif args.cmd == "toggle-channel":
            ch = toggle_research_channel(args.workspace, args.id, args.enabled == "true")
            print(f"PASS: channel {ch['id']} enabled={ch['enabled']}")
        elif args.cmd == "remove-channel":
            rem = remove_research_channel(args.workspace, args.id)
            print(f"PASS: removed {args.id}, remaining={len(rem)}")
        elif args.cmd == "list-channels":
            for ch in list_research_channels(args.workspace):
                state = "ON" if ch.get("enabled", True) else "OFF"
                print(f"[{state}] {ch['id']} | {ch['name']} | {ch.get('category', 'general')} | {ch.get('url') or '(custom site name)'}")
        elif args.cmd == "search-urls":
            for item in build_channel_search_urls(args.workspace, args.query):
                print(f"{item['name']} [{item['category']}]: {item['search_url'] or '(search by site name)'}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Web research failed: {exc}\n")


if __name__ == "__main__":
    main()
