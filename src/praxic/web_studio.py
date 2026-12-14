"""Loopback-only Studio for one trusted project. No Qt or browser on workers."""
import csv
from datetime import datetime
import hashlib
import importlib
import signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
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


_VIEWS = ("settings", "workspace", "queue", "modules", "study")
_EXPERIMENT_TOOLS = ("imports", "composites", "library", "methods")
for _name in _EXPERIMENT_TOOLS:
    _ASSETS[f"/{_name}.css"] = (f"{_name}.css", "text/css")
for _name in (*_VIEWS, "workflow", "paired", *_EXPERIMENT_TOOLS):
    _ASSETS[f"/{_name}.js"] = (f"{_name}.js", "text/javascript")


def register(sub):
    p = sub.add_parser("studio", help="Open a trusted local project in a browser")
    p.add_argument("directory", nargs="?", type=Path, default=Path.cwd())
    p.add_argument("--view", choices=(*_VIEWS, "experiment", "review", "cluster"))
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--python", type=Path, help="Override the project runtime for this session")


class Project:
    def __init__(self, root, python=None, *, view=None, target="", scope="project",
                 create=False, monitor=False):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Choose a project directory")
        self.python = python.absolute() if python else interpreter(self.root) or Path(sys.executable)
        self.lock = threading.Lock()
        self.process = None
        self.options = dict(view=view, target=target, scope=scope, create=create, monitor=monitor)
        self.workflow = self.root / (target if view == "experiment" and target else "workflow.json")
        self.children = {}

    def local(self, relative):
        path = self.root / relative
        if not path.resolve().is_relative_to(self.root) or path.resolve() != path:
            raise ValueError("Choose a path inside the project without symbolic links")
        return path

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
        data.update(self.options)
        if self.workflow.exists():
            try:
                draft = WorkflowDraft.open(self.workflow)
                data.update(workflow=draft.data, revision=revision(draft))
                from .web_workflow import describe
                data["modules"] = describe(draft)
            except (ValueError, OSError, RuntimeError) as exc:
                data["warning"] = str(exc)
        return data

    def request(self, action, body):
        # A workspace may contain several projects. Keep each tab's selection
        # on the client so opening another tab cannot retarget an active job.
        directory = body.pop("_directory", "")
        filename = body.pop("_workflow", "")
        if filename and (not isinstance(filename, str) or Path(filename).name != filename
                         or not filename.endswith(".json")):
            raise ValueError("Choose a workflow JSON filename")
        if directory or filename:
            root = self.local(directory)
            if root != self.root or filename:
                key = (root, filename)
                if key not in self.children:
                    if filename:
                        path = self.local(root / filename)
                        if not path.is_file():
                            raise ValueError("Workflow not found")
                        WorkflowDraft.open(path)
                    self.children.setdefault(key, Project(root, interpreter(root) or self.python,
                                                        view="experiment" if filename else None,
                                                        target=filename))
                return self.children[key].request(action, body)
        prefix = action.partition("-")[0]
        if prefix in _VIEWS or prefix in _EXPERIMENT_TOOLS:
            return importlib.import_module(f".web_{prefix}", __package__).request(self, action, body)
        if action == "stop":
            process = self.process
            if process and process.poll() is None:
                os_kill(process, signal.SIGTERM)
                threading.Thread(target=force_stop, args=(process,), daemon=True).start()
            return {"stopping": bool(process)}
        if action == "running":
            return {"running": self.process is not None}
        if action.startswith("flow-"):
            from .web_workflow import request
            return request(self, action, body)
        if action == "state":
            return self.state()
        if action == "report":
            path = self.reports().get(body.get("name"))
            if not path:
                raise ValueError("Report not found")
            result = read_report(path)
            report = path.with_name("report.json")
            if report.is_file() and report.resolve() == report:
                raw = report.read_bytes()
                result["sha256"] = hashlib.sha256(raw).hexdigest()
                if b'"comparison"' in raw:
                    try:
                        result["comparison"] = "comparison" in json.loads(raw)
                    except (ValueError, RecursionError):
                        pass
            return result
        if not self.lock.acquire(blocking=False):
            raise ValueError("Another project action is in progress")
        try:
            if not self.workflow.exists() and action == "save" and body.get("revision") is None:
                draft = WorkflowDraft(self.root)
                draft.path = self.workflow
            else:
                draft = WorkflowDraft.open(self.workflow)
            if draft.path.exists() and (draft._revision is None or revision(draft) != body.get("revision")):
                raise ValueError("Workflow changed. Reload before continuing.")
            if action == "save":
                if not isinstance(body.get("workflow"), dict):
                    raise ValueError("Expected a workflow object")
                draft.data = body["workflow"]
                draft.save()
                return self.state()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            if action == "plan":
                from .impact import snapshot_workflow
                snapshot = snapshot_workflow(self.workflow)
                args = ["workflow", "plan", str(self.workflow)]
            elif action == "run":
                out = body.get("out") or f"run-{stamp}"
                if Path(out).name != out or out in ("", ".", ".."):
                    raise ValueError("Choose a new run directory name in this project")
                self.local(out)
                args = ["workflow", "run", str(self.workflow), "--out", out,
                        "--record-impact", "--summary-only"]
                for key in ("cores", "max-new-stage-executions", "expect-settings", "expect-snapshot"):
                    if body.get(key) is not None:
                        args.append(f"--{key}={body[key]}")
                for axis, value in body.get("select", {}).items():
                    args.append(f"--select={axis}={value}")
            elif action == "render":
                args = ["cluster", "render", str(self.workflow), "--out", f"array-{stamp}"]
                for key in ("cpus", "gpus", "mem", "time", "max-concurrent", "max-new-stage-executions"):
                    if body.get(key):
                        args.append(f"--{key}={body[key]}")
            else:
                raise ValueError("Unknown action")
            from .config import _directory_env, load_config
            timeout = load_config(directory=self.root).get("launch.timeout_s") if action == "run" else None
            with subprocess.Popen([str(self.python), "-I", "-m", "praxic", *args, "--json"],
                                  cwd=self.root, text=True, stdin=subprocess.DEVNULL,
                                  env=_directory_env(self.root), start_new_session=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
                self.process = process
                try:
                    stdout, stderr = process.communicate(timeout=timeout or None)
                except subprocess.TimeoutExpired:
                    os_kill(process, signal.SIGKILL)
                    process.communicate()
                    raise ValueError("Workflow time limit reached")
                finally:
                    self.process = None
            if process.returncode:
                raise ValueError(stderr or stdout or f"Stopped (exit {process.returncode})")
            result = json.loads(stdout)
            if action == "plan":
                result["snapshot_id"] = snapshot["id"]
            return result
        finally:
            self.lock.release()


def os_kill(process, sig):
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def force_stop(process):
    try:
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        os_kill(process, signal.SIGKILL)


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
    return hashlib.sha256(draft._revision).hexdigest()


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
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, StopIteration, OverflowError) as exc:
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
    return serve(Project(args.directory, args.python, view=args.view), args.port, args.no_browser)


def serve(project, port, no_browser):
    if not 0 <= port <= 65535:
        raise ValueError("Invalid port")
    with server(project, port) as httpd:
        url = f"http://{httpd.host}/#{httpd.token}"
        print(f"Private Studio session {url}\nPress Ctrl+C to stop.", flush=True)
        if not no_browser:
            threading.Thread(target=open_browser, args=(url,), daemon=True).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
