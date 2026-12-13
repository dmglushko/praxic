"""Optional Tk front end for the source and offline installers."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import shlex
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, font, ttk

BG, PANEL, RAISED = "#101417", "#171d21", "#222c32"
LINE, INK, SOFT = "#334048", "#eff4f7", "#adbec8"
MINT, SELECTED, ERROR = "#61dfc2", "#203e3b", "#ff9d98"
PACKAGES = {
    "full": ("Full runner", "Run experiments, share workflows and schedule jobs."),
    "review": ("Review", "Compare results, check evidence and export reports."),
    "cache": ("Cache", "Reuse commands and test research modules."),
    "resident": ("Resident", "Keep CPU and GPU data in one Python process."),
}
ADDONS = {
    "studio": ("Studio", "Visual workflows, settings and queues"),
    "agents": ("Agent tools", "Optional MCP connections"),
    "dataframe": ("Data frames", "Analyze results with pandas"),
    "verify": ("Evidence verification", "Check BLAKE3 hashes in Review"),
}
ACTIONS = {"install": "Install here", "build-kit": "Build offline kit", "restore": "Use offline kit"}
CONFIRM = {"install": "Install", "build-kit": "Build kit", "restore": "Install offline"}


def _path(raw):
    if not raw.strip() or "\0" in raw or "\n" in raw or "\r" in raw:
        raise ValueError("Choose a directory.")
    return Path(raw).expanduser().absolute()


def _display(command):
    return subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)


def _suggest(action, component):
    root = Path.cwd() if action == "build-kit" else Path.home() / ".local" / "share" / "praxic" / "venvs"
    stem = f"praxic-{component}-kit" if action == "build-kit" else component
    candidate = root / stem
    n = 1
    while os.path.lexists(candidate):
        n += 1
        candidate = root / f"{stem}-{n}"
    return str(candidate)


def _label(parent, value, *, size=14, bold=False, fg=INK, bg=None, **kw):
    return tk.Label(parent, text=value, fg=fg, bg=bg or parent["bg"], anchor="w", justify="left",
                    font=("TkDefaultFont", -size, "bold" if bold else "normal"), bd=0, **kw)


def _button(parent, title, command, *, primary=False):
    return tk.Button(parent, text=title, command=command, bd=0, relief="flat", padx=16, pady=9,
                     bg=MINT if primary else RAISED, activebackground="#9bf1db" if primary else LINE,
                     fg=BG if primary else INK, activeforeground=BG if primary else INK,
                     font=("TkDefaultFont", -14, "bold" if primary else "normal"),
                     highlightbackground=parent["bg"], highlightcolor=INK, highlightthickness=1,
                     disabledforeground=SOFT, cursor="hand2")


def _selector(parent, title, value, variable, changed):
    return tk.Radiobutton(parent, text=title, value=value, variable=variable, command=changed,
                          font=("TkDefaultFont", -14, "bold"), indicatoron=False, padx=14, pady=9,
                          bg=RAISED, activebackground=LINE, selectcolor=SELECTED, fg=INK,
                          activeforeground=INK, disabledforeground=SOFT, relief="flat", bd=0,
                          highlightbackground=parent["bg"], highlightcolor=MINT, highlightthickness=1,
                          cursor="hand2", anchor="w")


class Setup:
    def __init__(self, root, script, supported, *, kit=None, bundled=False):
        self.root, self.script, self.supported = root, Path(script), supported
        self.bundled = bundled
        self.mode = tk.StringVar(root, "restore" if kit else "install")
        self.component = tk.StringVar(root, "full")
        self.extras = {key: tk.BooleanVar(root, key == "studio") for key in ADDONS}
        self.kit = tk.StringVar(root, str(kit or ""))
        self.destination = tk.StringVar(root)
        self.suggested = ""
        self.busy = False
        self.command = None
        self.events = Queue()
        root.title("Praxic Setup")
        root.option_add("*Font", "TkDefaultFont")
        root.tk_setPalette(background=BG, foreground=INK, activeBackground=LINE, activeForeground=INK,
                           selectBackground=SELECTED, selectForeground=INK, highlightColor=MINT)
        root.configure(background=BG)
        root.minsize(818, 600)
        root.geometry("960x676")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", self.back)
        self._header()
        self.footer = tk.Frame(root, bg=PANEL, padx=24, pady=13)
        self.footer.pack(side="bottom", fill="x")
        self.primary = _button(self.footer, "Review setup", self.review, primary=True)
        self.primary.pack(side="right")
        self.secondary = _button(self.footer, "Close", self.back)
        self.secondary.pack(side="right", padx=(8, 10))
        self.info = _label(self.footer, "", fg=SOFT, wraplength=480)
        self.info.pack(side="left", fill="x", expand=True)
        self.body = tk.Frame(root, bg=BG, padx=26, pady=20)
        self.body.pack(fill="both", expand=True)
        self.edit()

    def _header(self):
        bar = tk.Frame(self.root, bg=PANEL, padx=26, pady=16)
        bar.pack(fill="x")
        mark = tk.Canvas(bar, width=28, height=28, bg=PANEL, highlightthickness=0)
        mark.pack(side="left", padx=(0, 10))
        mark.create_rectangle(1, 1, 27, 27, fill=MINT, outline=MINT)
        mark.create_line(5, 19, 11, 11, 17, 15, 23, 7, fill=BG, width=3, joinstyle="round")
        _label(bar, "Praxic", size=20, bold=True).pack(side="left")
        _label(bar, "Setup", size=18, fg=SOFT).pack(side="left", padx=9)
        _label(bar, f"Python {platform.python_version()}    ·    {platform.system()} {platform.machine()}",
               fg=SOFT, size=13).pack(side="right")

    def _clear(self):
        for widget in self.body.winfo_children():
            widget.destroy()
        self.info.configure(text="", fg=SOFT)

    def edit(self):
        self._clear()
        self.command = None
        self.primary.configure(text="Review setup", state="normal", command=self.review)
        self.secondary.configure(text="Close", state="normal", command=self.back)
        modes = tk.Frame(self.body, bg=BG)
        modes.pack(fill="x")
        if self.bundled:
            _label(modes, "Install from an offline kit", size=21, bold=True).pack(side="left")
        else:
            for key, title in ACTIONS.items():
                option = _selector(modes, title, key, self.mode, self.edit)
                if self.mode.get() == key:
                    option.configure(fg=MINT)
                option.pack(side="left", padx=(0, 3))
        middle = tk.Frame(self.body, bg=BG)
        middle.pack(fill="both", expand=True, pady=(18, 12))
        if self.mode.get() == "restore":
            self._kit_panel(middle)
        else:
            self._packages(middle)
        output = "New kit directory" if self.mode.get() == "build-kit" else "Virtual environment"
        self._field(self.body, output, self.destination, parent=True)
        self._changed()

    def _packages(self, middle):
        left = tk.Frame(middle, bg=BG)
        left.pack(side="left", fill="both", expand=True, padx=(0, 24))
        _label(left, "What do you need?", size=20, bold=True).pack(anchor="w", pady=(1, 9))
        self.rows = {}
        for key, (title, help_text) in PACKAGES.items():
            row = tk.Frame(left, bg=PANEL, padx=12, pady=4, highlightthickness=1, highlightbackground=LINE)
            row.pack(fill="both", expand=True, pady=(0, 5))
            block = tk.Frame(row, bg=PANEL)
            block.pack(expand=True, fill="x")
            button = tk.Radiobutton(block, text=title, value=key, variable=self.component, command=self._changed,
                                    bg=PANEL, fg=INK, activebackground=SELECTED, activeforeground=INK,
                                    selectcolor=BG, font=("TkDefaultFont", -15, "bold"), cursor="hand2",
                                    padx=0, pady=0, bd=0, highlightthickness=1, highlightcolor=MINT,
                                    highlightbackground=PANEL)
            button.pack(anchor="w")
            desc = _label(block, help_text, size=13, fg=SOFT)
            desc.pack(anchor="w", padx=(22, 0))
            for widget in (row, block, desc):
                widget.configure(cursor="hand2")
                widget.bind("<Button-1>", lambda _, b=button: b.invoke())
            self.rows[key] = row, button, desc
        right = tk.Frame(middle, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(6, 0))
        _label(right, "Optional features", size=18, bold=True).pack(anchor="w", pady=(3, 10))
        self.checks = {}
        for key, (title, help_text) in ADDONS.items():
            box = tk.Checkbutton(right, text=title, variable=self.extras[key], bg=BG, fg=INK,
                                 activebackground=BG, activeforeground=MINT, selectcolor=RAISED,
                                 highlightthickness=1, highlightbackground=BG, highlightcolor=MINT, bd=0,
                                 disabledforeground="#74818a", font=("TkDefaultFont", -15, "bold"),
                                 cursor="hand2", command=self._note)
            box.pack(anchor="w")
            desc = _label(right, help_text, size=13, fg=SOFT)
            desc.pack(anchor="w", padx=(24, 0), pady=(0, 6))
            self.checks[key] = box, desc
        self.about = _label(right, "", size=13, fg=SOFT, wraplength=300)
        self.about.pack(anchor="w", pady=(4, 0))
        self.package = _label(right, "", size=13, bold=True, fg=MINT, wraplength=304)
        self.package.pack(anchor="w", pady=(8, 0))

    def _kit_panel(self, middle):
        _label(middle, "Restore a verified selection", size=20, bold=True).pack(anchor="w", pady=(6, 8))
        _label(middle, "Choose a trusted folder containing manifest.json and wheelhouse. "
               "The kit determines the package and optional features. Setup checks the Python version, "
               "platform and file hashes before creating an environment.", fg=SOFT, wraplength=700).pack(anchor="w")
        self._field(middle, "Offline kit", self.kit)
        _label(middle, "A checksum cannot identify the publisher. Use a kit from a source you trust.",
               fg="#ffbd79", wraplength=690).pack(anchor="w", pady=15)

    def _field(self, panel, name, variable, *, parent=False):
        _label(panel, name, bold=True).pack(anchor="w", pady=(9, 5))
        row = tk.Frame(panel, bg=BG)
        row.pack(fill="x")

        def browse():
            folder = filedialog.askdirectory(parent=self.root, title="Choose parent folder" if parent else name,
                                             mustexist=True)
            if folder:
                target = Path(folder)
                if parent:
                    target /= Path(variable.get()).name or "praxic"
                variable.set(str(target))
                entry.xview_moveto(1)

        _button(row, "Choose parent…" if parent else "Browse…", browse).pack(side="right", padx=(8, 0))
        shell = tk.Frame(row, bg=PANEL, padx=9, highlightbackground=LINE, highlightthickness=1)
        shell.pack(side="left", fill="x", expand=True)
        entry = tk.Entry(shell, font=("TkFixedFont", -14), relief="flat", bg=PANEL, fg=INK,
                         insertbackground=INK, highlightbackground=LINE, highlightcolor=MINT,
                         highlightthickness=0, textvariable=variable)
        entry.bind("<FocusIn>", lambda _: shell.configure(highlightbackground=MINT))
        entry.bind("<FocusOut>", lambda _: shell.configure(highlightbackground=LINE))
        entry.pack(side="left", fill="x", expand=True, ipady=9)

    def _changed(self):
        component = self.component.get()
        restore = self.mode.get() == "restore"
        if not self.destination.get() or self.destination.get() == self.suggested:
            self.suggested = _suggest(self.mode.get(), "offline" if restore else component)
            self.destination.set(self.suggested)
        if not restore:
            for key, (row, radio, desc) in self.rows.items():
                chosen = component == key
                color = SELECTED if chosen else PANEL
                row.configure(bg=color, highlightbackground=MINT if chosen else LINE)
                radio.master.configure(bg=color)
                radio.configure(bg=color, fg=MINT if chosen else INK, highlightbackground=color)
                desc.configure(bg=color)
            for key, (box, desc) in self.checks.items():
                enabled = key in self.supported[component]
                box.configure(state="normal" if enabled else "disabled")
                desc.configure(fg=SOFT if enabled else "#74818a")
                if not enabled:
                    self.extras[key].set(False)
            self.about.configure(text={
                "full": "Includes Cache, Resident and Review. Studio needs a Linux or WSL desktop.",
                "resident": "Uses the Python standard library. Bring your own GPU library for device arrays.",
                "cache": "Includes module checks and offline catalogs. Requires the blake3 package.",
                "review": "Base Review uses the standard library. Agent tools also include verification.",
            }[component])
        self._note()

    def _note(self):
        offline = self.mode.get() == "restore"
        if not offline:
            component = self.component.get()
            name = "praxic" if component == "full" else "praxic-" + component
            extras = ",".join(key for key, var in self.extras.items() if var.get())
            self.package.configure(text=name + (f"[{extras}]" if extras else ""))
        self.info.configure(fg=SOFT, text="Offline installation. Review the kit before writing files." if offline else
                            "Review first. Downloads begin only after confirmation.")

    def _command(self):
        action = self.mode.get()
        command = [sys.executable, "-I", str(self.script), action]
        destination = _path(self.destination.get())
        if action == "restore":
            kit = _path(self.kit.get())
            raw = (kit / "manifest.json").read_bytes()
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("component"), str):
                raise ValueError("Choose a Praxic offline kit.")
            self.selected = data["component"]
            self.addons = data.get("extras", [])
            command.extend(["--kit", str(kit), "--expect-manifest", hashlib.sha256(raw).hexdigest()])
        else:
            self.selected = self.component.get()
            self.addons = [k for k, v in self.extras.items() if v.get() and k in self.supported[self.selected]]
            command.extend(["--component", self.selected, *("--" + key for key in self.addons)])
        command.extend(["--output" if action == "build-kit" else "--venv", str(destination)])
        return command

    def review(self):
        try:
            self.command = self._command()
        except (OSError, ValueError, RuntimeError) as exc:
            self.info.configure(text=str(exc), fg=ERROR)
            return
        self._clear()
        self.title = _label(self.body, "Checking setup…", bold=True, size=21)
        self.title.pack(anchor="w")
        self.summary = _label(self.body, "", fg=SOFT, wraplength=750)
        self.summary.pack(anchor="w", pady=(5, 14))
        self.log = tk.Text(self.body, bg=PANEL, fg=INK, wrap="word", highlightcolor=MINT, highlightbackground=LINE,
                           font=("TkFixedFont", -13), relief="flat", padx=14, pady=14, spacing3=3, state="disabled",
                           height=8, width=45)
        scroll = ttk.Scrollbar(self.body, command=self.log.yview)
        scroll.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(fill="both", expand=True)
        self.secondary.configure(text="Back")
        self._start(preview=True)

    def _append(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        if int(self.log.index("end-1c").split(".")[0]) > 1200:
            self.log.delete("1.0", "201.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _start(self, *, preview=False):
        if self.busy:
            return
        self.busy = True
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self._append(_display(self.command) + "\n\n")
        self.primary.configure(text="Working…", state="disabled", bg=RAISED)
        self.secondary.configure(state="disabled")
        self.title.configure(text="Checking setup…" if preview else "Building offline kit…" if
                             self.mode.get() == "build-kit" else "Installing Praxic…")
        self.info.configure(text="Keep this window open until the checks finish.", fg=SOFT)
        command = [*self.command, "--dry-run"] if preview else self.command

        def worker():
            try:
                with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      text=True, errors="replace", stdin=subprocess.DEVNULL) as process:
                    for line in process.stdout:
                        self.events.put(line)
                self.events.put(process.returncode)
            except OSError as exc:
                self.events.put(str(exc) + "\n")
                self.events.put(1)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(40, self._drain, preview)

    def _drain(self, preview):
        for _ in range(150):
            try:
                item = self.events.get_nowait()
            except Empty:
                break
            if isinstance(item, str):
                self._append(item)
            else:
                self._done(item, preview)
                return
        self.root.after(40, self._drain, preview)

    def _done(self, code, preview):
        self.busy = False
        self.secondary.configure(state="normal")
        self.primary.configure(bg=MINT, state="normal")
        if code:
            self.title.configure(text="Check the setup details" if preview else "Setup stopped", fg=ERROR)
            self.info.configure(text="Read the last message above, then go back to adjust the selection.", fg=ERROR)
            self.primary.configure(text="Close", command=self.close)
            return
        items = [PACKAGES[self.selected][0], *(ADDONS[x][0] for x in self.addons)]
        self.summary.configure(text="    ·    ".join(items))
        action = self.mode.get()
        if preview:
            self.title.configure(text="Review setup")
            self.info.configure(text="No changes yet. Confirm to start.", fg=MINT)
            self.primary.configure(text=CONFIRM[action], command=self._start)
            return
        target = Path(self.command[-1])
        self.primary.configure(text="Done", command=self.close)
        self.secondary.configure(text="New setup", command=self.edit)
        if action == "build-kit":
            self.title.configure(text="Offline kit ready")
            next_step = [sys.executable, "-I", "install.py", "gui"]
            self.info.configure(text="Copy the entire folder to a compatible machine.", fg=MINT)
            self._append(f"\nOn the other machine, open {target.name} and run\n")
        else:
            self.title.configure(text="Praxic is installed")
            commands = target / ("Scripts" if os.name == "nt" else "bin")
            entry = {"full": "praxic", "review": "praxic-review", "resident": "python",
                     "cache": "praxic-cache"}[self.selected]
            binary = commands / (entry + (".exe" if os.name == "nt" else ""))
            next_step = [str(binary), "--help"]
            if self.selected == "resident":
                next_step = [str(binary), "-c", "from praxic_resident import ResidentGraph, ResidentSession"]
            if "studio" in self.addons:
                next_step = [str(binary), "configure"]
                self.secondary.configure(text="Open Studio", command=lambda: self._launch(next_step))
            self._append("\nTry your installation\n")
            self.info.configure(text="The package and its dependencies passed their checks.", fg=MINT)
        self._append(_display(next_step) + "\n")

    def _launch(self, command):
        try:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as exc:
            self.info.configure(text=str(exc), fg=ERROR)

    def back(self, _event=None):
        if not self.busy:
            if self.command:
                self.edit()
            else:
                self.close()

    def close(self):
        if not self.busy:
            self.root.destroy()


def run(script, supported, *, kit=None, bundled=False):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise ValueError("A graphical desktop is required. Run install.py --help for terminal setup.") from exc
    font.nametofont("TkDefaultFont").configure(size=10)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("TScrollbar", background=LINE, troughcolor=PANEL, arrowcolor=SOFT,
                    bordercolor=BG, lightcolor=LINE, darkcolor=LINE)
    Setup(root, script, supported, kit=kit, bundled=bundled)
    root.mainloop()
