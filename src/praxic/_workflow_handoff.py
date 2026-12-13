"""Explicit file inventories and verified offline project restoration."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QLineEdit

from ._format import format_bytes
from ._studio_task import perform
from ._studio_widgets import button, layout, text
from ._workflow_forms import ERRORS, FD, Form, choice, count_text
from ._workflow_results import _table, review_file
from .config import read_config
from .project import inspect_project, pack_project, project_inventory, restore_project


class _Handoff(Form):
    def __init__(self, owner, title, action):
        super().__init__(owner, title, action)
        self.resize(820, 605)
        self.table = None
        self.inventory = None
        self.overview = text("", "muted", wrap=True)
        self.body.addWidget(self.overview)
        self.listing = layout()
        self.body.addLayout(self.listing, 1)

    def display(self, index):
        self.inventory = index
        files = index["files"]
        included = [f for f in files if f["included"]]
        size = sum(f["size"] for f in included)
        self.overview.setText(f"{count_text(len(included), 'file')} included  ·  {format_bytes(size)}  ·  "
                              f"{len(files) - len(included)} omitted")
        rows = [(f["path"], f["role"].capitalize(), "Included" if f["included"] else "Digest only",
                 format_bytes(f["size"]), f["sha256"][:12]) for f in files]
        if self.table:
            self.table.deleteLater()
            self.listing.removeWidget(self.table)
        self.table = _table(["Path", "Role", "Contents", "Size", "SHA-256 prefix"], rows, "File inventory", self)
        self.listing.addWidget(self.table, 1)

    def destination(self, title, default, kind):
        self.body.addWidget(text(title, "label"))
        bar = layout(horizontal=True, gap=8)
        self.path = QLineEdit(str(default))
        self.path.setAccessibleName(title)
        bar.addWidget(self.path, 1)

        def browse():
            path, _ = QFileDialog.getSaveFileName(self, title, self.path.text(), kind,
                                                   options=FD | QFileDialog.Option.DontConfirmOverwrite)
            if path:
                self.path.setText(path)

        pick = button("Browse…", action=browse)
        pick.setAutoDefault(False)
        bar.addWidget(pick)
        self.body.addLayout(bar)

    def output(self):
        raw = self.path.text()
        if not raw.strip():
            raise ValueError("Choose a new destination.")
        return Path(raw).expanduser().absolute()


class PackForm(_Handoff):
    def __init__(self, owner):
        super().__init__(owner, "Share workflow", "Create archive")
        self.workflow = owner.draft.path
        self.root = owner.draft.root
        self.protocol_path = review_file(self.workflow)
        self.settings_path = self.root / "praxic.json"
        self.preset = None
        if (self.root / "preset.json").is_file():
            self.preset = self.root / "preset.json"
        elif self.settings_path.is_file():
            try:
                self.preset = read_config(self.settings_path, scope="project")[0].get("preset")
            except ERRORS:
                pass  # An invalid optional settings file must not prevent sharing the code.
        self.body.addWidget(text(
            "The workflow, module code, input names and hashes always travel. Check for private details before sharing.",
            "warning", wrap=True))
        self.options = {}
        row = layout(horizontal=True, gap=12)
        for key, title, path in (("include_inputs", "Raw inputs", self.root if owner.draft.data.get("inputs") else None),
                                 ("protocol", "Review protocol", self.protocol_path),
                                 ("preset", "Preset", self.preset),
                                 ("settings", "Project settings", self.settings_path if self.settings_path.is_file() else None)):
            block = layout(gap=5)
            block.addWidget(text(title, "label"))
            control = choice([("Omit", False), ("Include", True)] if path else [("Unavailable", False)])
            control.setEnabled(path is not None)
            control.setAccessibleName(title)
            control.setToolTip(str(path) if path else "No matching file in this project")
            control.currentIndexChanged.connect(self.refresh)
            self.options[key] = control
            block.addWidget(control)
            row.addLayout(block, 1)
        self.body.addLayout(row)
        self.destination("New archive", self.root.parent / (self.root.name + ".praxic"), "Praxic project (*.praxic)")
        self.refresh()

    def arguments(self):
        return {"include_inputs": self.options["include_inputs"].currentData(),
                "preset": self.preset if self.options["preset"].currentData() else None,
                "settings": self.settings_path if self.options["settings"].currentData() else None,
                "protocol": self.protocol_path if self.options["protocol"].currentData() else None}

    def refresh(self):
        self.inventory = None
        self.problem.hide()
        args = self.arguments()
        try:
            self.display(perform(self, "Checking the declared files…", lambda: project_inventory(self.workflow, **args)))
        except ERRORS as exc:
            if self.table:
                self.table.hide()
            self.overview.setText("Unable to preview these files.")
            self.problem.setText(str(exc))
            self.problem.show()
        self.submit.setEnabled(self.inventory is not None)

    def commit(self):
        if self.inventory is None:
            raise ValueError("Review the project files first.")
        self.owner._saved_workflow()
        args, destination = self.arguments(), self.output()
        perform(self, "Verifying and writing the project…",
                lambda: pack_project(self.workflow, destination, expected=self.inventory, **args))
        self.owner._message(f"Saved {destination.name}  ·  check the archive before sharing.", "ok")


class RestoreForm(_Handoff):
    def __init__(self, owner, archive):
        super().__init__(owner, "Restore workflow", "Restore and open")
        self.archive = Path(archive)
        self.display(perform(owner, "Verifying the project archive…", lambda: inspect_project(self.archive)))
        self.body.addWidget(text(
            "The archive passed its integrity checks. Verify the source and review the code before running it.",
            "warning", wrap=True))
        self.supplied = {}
        self.required = {f["input"]: f["path"] for f in self.inventory["files"] if not f["included"]}
        if self.required:
            self.body.addWidget(text("Supply the omitted files. Each must match its recorded SHA-256.", "muted", wrap=True))
            row = layout(horizontal=True, gap=8)
            self.inputs = choice([(f"{key}    {path}", key) for key, path in self.required.items()])
            self.inputs.setAccessibleName("Omitted input")
            row.addWidget(self.inputs, 1)
            self.source = QLineEdit()
            self.source.setReadOnly(True)
            self.source.setAccessibleName("Selected local file")
            self.source.setPlaceholderText("Choose a matching local file")
            row.addWidget(self.source, 1)
            self.pick = button("Browse…", action=self.supply)
            self.pick.setAutoDefault(False)
            row.addWidget(self.pick)
            self.body.addLayout(row)
            self.inputs.currentIndexChanged.connect(self._selection)
        self.destination("New project directory", self.archive.with_name(self.archive.stem + "-restored"),
                         "Folder name (*)")
        self.submit.setEnabled(not self.required)

    def _selection(self):
        self.source.setText(self.supplied.get(self.inputs.currentData(), ""))

    def supply(self):
        name = self.inputs.currentData()
        file, _ = QFileDialog.getOpenFileName(self, f"Local input for {name}", str(self.archive.parent), options=FD)
        if not file:
            return
        self.supplied[name] = file
        self.inputs.setItemText(self.inputs.currentIndex(), f"Selected   ·   {name}")
        self._selection()
        missing = [k for k in self.required if k not in self.supplied]
        if missing:
            self.inputs.setCurrentIndex(self.inputs.findData(missing[0]))
        self.submit.setEnabled(not missing)

    def commit(self):
        dest = self.output()
        perform(self, "Restoring verified files…",
                lambda: restore_project(self.archive, dest, inputs=self.supplied, expected=self.inventory))
        self.restored = dest
