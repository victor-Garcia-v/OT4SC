"""Fetch and archive online scientific/hardware/optimization sources with SHA-256 provenance snapshots (Tasks 04.02, 05.09, 12.04)."""
import argparse
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from analysis_io import atomic_write_json, decode_source_bytes, load_analysis, validate_relative_source_path
from idea_pool import extract_ideas_from_document
from merge_analysis import merge_analysis
from project_config import load_project_config
from validate_analysis import validate


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(text):
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]+", "-", text.strip()).strip("-")
    return cleaned if cleaned and cleaned[0].isalpha() else f"web-{cleaned or 'src'}"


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
    timeout=15,
):
    """Fetch a URL (or ingest a local raw snapshot), archive raw bytes + extracted text + SHA-256 metadata, and link into analysis.json."""
    workspace = Path(workspace).resolve()
    analysis_path = workspace / "analysis.json"
    if not analysis_path.is_file():
        raise FileNotFoundError(f"analysis.json not found in workspace: {workspace}")

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"URL must be valid http/https: {url}")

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
    content_type = "text/plain"
    if local_snapshot:
        snap_path = Path(local_snapshot).resolve()
        if not snap_path.is_file():
            raise FileNotFoundError(f"Local snapshot file not found: {snap_path}")
        raw_bytes = snap_path.read_bytes()
        content_type = "text/html" if snap_path.suffix.lower() in (".html", ".htm") else "text/plain"
        http_status = 200
    else:
        try:
            req = Request(url, headers={"User-Agent": "OT4SC-Research-Archiver/2.0"})
            with urlopen(req, timeout=timeout) as resp:
                http_status = getattr(resp, "status", 200)
                content_type = resp.headers.get("Content-Type", "text/plain")
                raw_bytes = resp.read(5_000_000)
        except (URLError, OSError, ValueError) as exc:
            gap = {
                "id": _slug(f"gap-web-{slug}"),
                "stage": target_module,
                "probe_status": "probe_failed",
                "description": f"联网抓取资料失败（{url}）：{exc}",
                "impact": "未能归档该在线资料的原始快照；未补造任何引用内容。",
                "next_action": "检查网络连接或手动保存页面后传入 --local-snapshot 归档。",
            }
            merged = merge_analysis(data, {"gaps": [gap]}, update_existing=True)
            atomic_write_json(analysis_path, merged)
            return {"status": "probe_failed", "error": str(exc), "gap_id": gap["id"]}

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
        "title": doc_title,
        "authors_or_org": authors_or_org,
        "fetched_at": now_iso,
        "http_status": http_status,
        "content_type": content_type,
        "encoding": encoding,
        "sha256": sha256_hex,
        "raw_file": rel_raw,
        "headings": headings,
        "excerpt": extracted[:500].strip(),
    }
    atomic_write_json(snap_dir / "metadata.json", metadata)

    ev_id = _slug(f"ev-web-{slug}-{sha256_hex[:8]}")
    doc_scope = scope or f"联网归档资料：{doc_title}（SHA-256:{sha256_hex[:12]}）"
    patch = {
        "evidence": [{
            "id": ev_id,
            "kind": "document",
            "source_origin": "official_doc",
            "locator": url,
            "scope": doc_scope,
            "url": url,
            "artifact_path": rel_raw,
            "version": f"fetched:{now_iso[:10]}/sha256:{sha256_hex[:12]}",
        }],
    }
    if target_module == "background":
        patch["background"] = {
            "online_research_status": "probed",
            "references": [{
                "id": _slug(f"ref-web-{slug}-{sha256_hex[:6]}"),
                "title": doc_title,
                "authors_or_org": authors_or_org or parsed.netloc,
                "locator": f"{url} (归档: {rel_raw})",
                "scope": doc_scope,
                "source_origin": "official_doc",
                "evidence_ids": [ev_id],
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
        # Attach archived URL into extracted ideas
        if extracted_ideas:
            data2 = load_analysis(analysis_path)
            ext_ids = {i["id"] for i in extracted_ideas}
            for idea in data2.get("optimization_ideas", []):
                if idea["id"] in ext_ids:
                    idea["source_type"] = "literature"
                    if url not in idea.setdefault("source_refs", []):
                        idea["source_refs"].append(url)
                    if ev_id not in idea.setdefault("evidence_ids", []):
                        idea["evidence_ids"].append(ev_id)
            atomic_write_json(analysis_path, data2)

    return {
        "status": "probed",
        "evidence_id": ev_id,
        "sha256": sha256_hex,
        "raw_file": rel_raw,
        "extracted_file": str(extracted_file),
        "ideas_extracted": len(extracted_ideas),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--url", required=True, help="HTTP/HTTPS URL of the paper, manual, or technical doc")
    parser.add_argument("--module", choices=("background", "hardware", "ideas"), default="background")
    parser.add_argument("--title", help="Optional explicit document title")
    parser.add_argument("--author", default="", help="Optional author or organization")
    parser.add_argument("--scope", help="Applicable scope of this reference")
    parser.add_argument("--local-snapshot", type=Path, help="Optional locally saved raw HTML/TXT snapshot for offline archiving")
    parser.add_argument("--extract-ideas", action="store_true", help="Also extract optimization ideas from archived text")
    args = parser.parse_args()
    try:
        res = archive_web_source(
            args.workspace, args.url, target_module=args.module, title=args.title,
            authors_or_org=args.author, scope=args.scope, local_snapshot=args.local_snapshot,
            extract_ideas=args.extract_ideas,
        )
        print(f"PASS: web archive status={res['status']} details={res}")
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Web archive failed: {exc}\n")


if __name__ == "__main__":
    main()
