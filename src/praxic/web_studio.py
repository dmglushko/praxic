"""Loopback-only Studio for one trusted project. No Qt or browser on workers."""
import csv
from datetime import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser

from .authoring import WorkflowDraft
from .project_runtime import interpreter

_ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
           "/style.css": ("style.css", "text/css")}


def register(sub):
    p = sub.add_parser("studio", help="Open a trusted local project in a browser")
    p.add_argument("directory", nargs="?", type=Path, default=Path.cwd())
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--python", type=Path, help="Override the project runtime for this session")


class Project:
    def __init__(self, root, python=None):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Choose a project directory")
        self.python = python.absolute() if python else interpreter(self.root) or Path(sys.executable)
        self.lock = threading.Lock()

    def reports(self):
        files = {}
        for pattern in ("*/report.csv", "results/*/report.csv", "runs/*/report.csv",
                        "results/*/branches.csv", "*/branches.csv"):
            for path in self.root.glob(pattern):
                if path.is_file() and path.resolve() == path:
                    files.setdefault(str(path.parent.relative_to(self.root)), path)
        return dict(sorted(files.items(), key=lambda item: item[1].stat().st_mtime_ns, reverse=True))

    def state(self):
        data = {"project": self.root.name, "python": str(self.python), "reports": list(self.reports()),
                "scripts": sorted(p.name for p in (self.root / "experiments").glob("*.py"))}
        if (self.root / "workflow.json").exists():
            try:
                draft = WorkflowDraft.open(self.root)
                data.update(workflow=draft.data, revision=revision(draft))
                data["modules"] = {
                    node: {"description": module.description, "label": module.label,
                           "sources": {port: draft.sources(node, port) for port in module.inputs}}
                    for node, module in draft.modules.items()
                }
            except (ValueError, OSError, RuntimeError) as exc:
                data["warning"] = str(exc)
        return data

    def request(self, action, body):
        if action == "state":
            return self.state()
        if action == "report":
            path = self.reports().get(body.get("name"))
            if not path:
                raise ValueError("Report not found")
            return read_report(path)
        if not self.lock.acquire(blocking=False):
            raise ValueError("Another project action is in progress")
        try:
            draft = WorkflowDraft.open(self.root)
            if revision(draft) != body.get("revision"):
                raise ValueError("Workflow changed. Reload before continuing.")
            if action == "save":
                if not isinstance(body.get("workflow"), dict):
                    raise ValueError("Expected a workflow object")
                draft.data = body["workflow"]
                draft.save()
                return self.state()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            if action == "plan":
                args = ["workflow", "plan", "."]
            elif action == "run":
                args = ["workflow", "run", ".", "--out", f"run-{stamp}", "--summary-only"]
            elif action == "render":
                args = ["cluster", "render", ".", "--out", f"array-{stamp}"]
                for key in ("cpus", "gpus", "mem", "time", "max-concurrent", "max-new-stage-executions"):
                    if body.get(key):
                        args.append(f"--{key}={body[key]}")
            else:
                raise ValueError("Unknown action")
            result = subprocess.run([str(self.python), "-I", "-m", "praxic", *args, "--json"],
                                    cwd=self.root, text=True, capture_output=True)
            if result.returncode:
                raise ValueError(result.stderr or result.stdout or f"Exit {result.returncode}")
            return json.loads(result.stdout)
        finally:
            self.lock.release()


def read_report(path):
    files = {"rows": path}
    marker = path.parent / ".review-publishing"
    if path.name == "branches.csv":
        for key, name in (("cycles", "cycles.csv"), ("checks", "checks.json")):
            sibling = path.with_name(name)
            if sibling.exists():
                files[key] = sibling

    def snapshot():
        if marker.exists():
            raise ValueError("Review publication in progress. Try again shortly.")
        result = []
        for file in files.values():
            if file.resolve() != file or not file.is_file():
                raise ValueError("Expected regular review files inside the project")
            stat = file.stat()
            if stat.st_size > 16_000_000:
                raise ValueError("Report exceeds 16 MB")
            result.append((stat.st_ino, stat.st_mtime_ns, stat.st_size))
        return result

    before = snapshot()
    data = {}
    for key, file in files.items():
        with file.open(newline="") as stream:
            data[key] = json.load(stream) if key == "checks" else list(csv.DictReader(stream))
    if before != snapshot():
        raise ValueError("Review changed while loading. Reload it.")
    return data


def revision(draft):
    return hashlib.sha256(json.dumps(draft.data, ensure_ascii=False).encode()).hexdigest()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data, mime="application/json"):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host or self.path not in _ASSETS:
            return self.reply(404, {})
        name, mime = _ASSETS[self.path]
        self.reply(200, (Path(__file__).parent / "web" / name).read_bytes(), mime)

    def do_POST(self):
        if (self.headers.get("Host") != self.server.host or
                self.headers.get("Origin") != "http://" + self.server.host or
                self.headers.get("X-Praxic") != self.server.token):
            return self.reply(403, {"error": "Open the session link printed by Praxic."})
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 2_000_000:
                raise ValueError("Invalid request size")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("Expected an object")
            result = self.server.project.request(self.path.removeprefix("/api/"), body)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
            return self.reply(400, {"error": str(exc)})
        self.reply(200, result)


def server(project, port=0):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = False
    httpd.project = project
    httpd.host = f"127.0.0.1:{httpd.server_port}"
    httpd.token = secrets.token_urlsafe(32)
    return httpd


def open_browser(url):
    # WSL installations often have no Linux browser or xdg-open.
    if Path("/mnt/wslg").is_dir() and (shell := shutil.which("powershell.exe")):
        try:
            if subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command",
                               f"Start-Process '{url}'"], stdin=subprocess.DEVNULL).returncode == 0:
                return
        except OSError:
            pass
    webbrowser.open(url)


def dispatch(args):
    if not 0 <= args.port <= 65535:
        raise ValueError("Invalid port")
    with server(Project(args.directory, args.python), args.port) as httpd:
        url = f"http://{httpd.host}/#{httpd.token}"
        print(f"Private Studio session {url}\nPress Ctrl+C to stop.", flush=True)
        if not args.no_browser:
            threading.Thread(target=open_browser, args=(url,), daemon=True).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
