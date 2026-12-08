"""Controlled local HTTP workbench server (127.0.0.1 only) providing safe write APIs for idea pool, version restore/fork/compare, and live re-rendering (Task 17.20)."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path

from analysis_io import load_analysis
from experiment_runner import decide_experiment
from idea_pool import add_idea, update_idea
from project_config import load_project_config
from render_viewer import render, render_incremental, write_html
from version_manager import compare_versions, fork_version, restore_version
from web_research import (
    add_research_channel,
    list_research_channels,
    remove_research_channel,
    toggle_research_channel,
)


def dispatch_request(workspace, method, path, body=None, source_root=None, report_output=None, api_base=None):
    """Pure request dispatcher shared by HTTP handler and unit tests; returns (status_code, content_type, body_bytes)."""
    workspace = Path(workspace).resolve()
    cfg = load_project_config(workspace)
    resolved_src = Path(source_root).resolve() if source_root else (
        Path(cfg["paths"]["source_root"]).resolve() if cfg and Path(cfg["paths"]["source_root"]).is_dir() else None
    )
    resolved_out = Path(report_output).resolve() if report_output else (workspace / "reports" / "workbench.html")

    def _json_resp(code, payload):
        return code, "application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False).encode("utf-8")

    try:
        if method == "GET":
            if path in ("/", "/index.html"):
                data = load_analysis(workspace / "analysis.json")
                html = render(data, source_root=resolved_src, asset_root=workspace, project_config=cfg, api_base=api_base)
                return 200, "text/html; charset=utf-8", html.encode("utf-8")
            if path == "/api/state":
                return _json_resp(200, {"analysis": load_analysis(workspace / "analysis.json"), "config": cfg})
            if path == "/api/research/channels":
                return _json_resp(200, {"ok": True, "channels": list_research_channels(workspace)})
            return _json_resp(404, {"error": "Not found"})

        if method == "POST":
            payload = body or {}
            if path == "/api/ideas/add":
                idea = add_idea(
                    workspace,
                    payload["title"],
                    payload["hypothesis"],
                    description=payload.get("description", ""),
                    source_type=payload.get("source_type", "user"),
                    author=payload.get("author", "user"),
                    category=payload.get("category", "other"),
                    priority=payload.get("priority", "medium"),
                    status=payload.get("status", "to_research"),
                )
                return _json_resp(200, {"ok": True, "idea": idea})
            if path == "/api/ideas/update":
                idea = update_idea(
                    workspace,
                    payload["id"],
                    status=payload.get("status"),
                    priority=payload.get("priority"),
                    user_decision=payload.get("user_decision"),
                    notes=payload.get("notes"),
                )
                return _json_resp(200, {"ok": True, "idea": idea})
            if path == "/api/versions/compare":
                cmp_res = compare_versions(workspace, payload["ver_a"], payload["ver_b"])
                return _json_resp(200, {"ok": True, "comparison": cmp_res})
            if path == "/api/versions/restore":
                res = restore_version(workspace, payload["version_id"], payload["target_dir"], reason=payload.get("reason", ""))
                return _json_resp(200, {"ok": True, "result": res})
            if path == "/api/versions/fork":
                res = fork_version(
                    workspace, payload["parent_version_id"], payload["new_version_id"],
                    role=payload.get("role", "experimental"), idea_id=payload.get("idea_id"),
                    description=payload.get("description", ""),
                )
                return _json_resp(200, {"ok": True, "result": res})
            if path == "/api/experiments/decide":
                res = decide_experiment(workspace, payload["experiment_id"], payload["decision"], notes=payload.get("notes", ""))
                return _json_resp(200, {"ok": True, "result": res})
            if path == "/api/research/channels/add":
                ch = add_research_channel(
                    workspace,
                    payload.get("site") or payload.get("url") or payload.get("name") or "",
                    name=payload.get("name"),
                    url=payload.get("url"),
                    category=payload.get("category"),
                    search_template=payload.get("search_url_template"),
                    notes=payload.get("notes", ""),
                )
                return _json_resp(200, {"ok": True, "channel": ch, "channels": list_research_channels(workspace)})
            if path == "/api/research/channels/toggle":
                ch = toggle_research_channel(workspace, payload["id"], payload["enabled"])
                return _json_resp(200, {"ok": True, "channel": ch, "channels": list_research_channels(workspace)})
            if path == "/api/research/channels/remove":
                rem = remove_research_channel(workspace, payload["id"])
                return _json_resp(200, {"ok": True, "channels": rem})
            if path == "/api/rerender":
                res = render_incremental(
                    workspace / "analysis.json", resolved_out,
                    source_root=resolved_src, asset_root=workspace,
                    project_config=cfg, changed_modules=payload.get("changed_modules"),
                    overwrite=True,
                )
                return _json_resp(200, {"ok": True, **res})
            return _json_resp(404, {"error": "Unknown API endpoint"})

        return _json_resp(405, {"error": f"Unsupported method: {method}"})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return _json_resp(400, {"error": str(exc)})


def make_handler(workspace, source_root=None, report_output=None):
    workspace = Path(workspace).resolve()

    class WorkbenchHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send(self, code, content_type, body_bytes):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body_bytes)))
            self.end_headers()
            self.wfile.write(body_bytes)

        def do_GET(self):
            api_base = f"http://{self.server.server_address[0]}:{self.server.server_address[1]}"
            code, ctype, raw = dispatch_request(
                workspace, "GET", self.path,
                source_root=source_root, report_output=report_output, api_base=api_base,
            )
            self._send(code, ctype, raw)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw_in = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw_in.decode("utf-8"))
            except ValueError as exc:
                self._send(400, "application/json; charset=utf-8", json.dumps({"error": str(exc)}).encode("utf-8"))
                return
            code, ctype, raw = dispatch_request(
                workspace, "POST", self.path, body=body,
                source_root=source_root, report_output=report_output,
            )
            self._send(code, ctype, raw)

    return WorkbenchHandler


def create_server(workspace, host="127.0.0.1", port=0, source_root=None, report_output=None):
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("Workbench server must bind to loopback (127.0.0.1) for safety")
    return ThreadingHTTPServer((host, port), make_handler(workspace, source_root, report_output))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="Analysis workspace containing analysis.json")
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    srv = create_server(args.workspace, host="127.0.0.1", port=args.port, source_root=args.source_root)
    actual_port = srv.server_address[1]
    print(f"OT4SC Workbench Server listening on http://127.0.0.1:{actual_port}/ (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
