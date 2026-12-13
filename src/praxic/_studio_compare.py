"""Review a portable settings file against the local machine before importing."""

from __future__ import annotations

from pathlib import Path

from ._studio_widgets import display, text
from ._workflow_forms import Form, count_text
from ._workflow_results import _table
from .config import FIELDS, read_config
from .config_compare import compare_settings


def _shown(key, value):
    shown = display(key, value)
    unit = FIELDS[key].unit
    return f"{shown} {unit}" if unit and value is not None else shown


def _source(key):
    if key.startswith("profile:"):
        return display("profile", key.split(":", 1)[1]) + " profile"
    if key.startswith("machine."):
        return FIELDS[key].title
    return key.capitalize()


def check_revisions(owner):
    for scope, path in owner.paths.items():
        try:
            revision = read_config(path, scope=scope)[1]
        except FileNotFoundError:
            revision = None
        if revision != owner.revisions[scope]:
            raise ValueError(f"{scope.capitalize()} settings changed. Reload and compare the file again.")


class ImportForm(Form):
    def __init__(self, owner, path):
        super().__init__(owner, "Compare project settings", "Use as draft")
        self.resize(850, min(675, max(500, owner.height() - 80)))
        self.path = Path(path)
        if owner.paths["project"].exists() and self.path.samefile(owner.paths["project"]):
            raise ValueError("Choose a different file from the active project configuration.")
        self.data, self.revision = read_config(self.path, scope="project")
        check_revisions(owner)
        self.diff = compare_settings(owner.docs["project"], self.data, machine=owner.docs["machine"], env=owner.env)
        self.keys = list(self.diff["sources"])
        count = len(self.diff["effective"])
        self.body.addWidget(text(self.path.name + "    ·    " + count_text(len(self.diff["declared"]), "explicit change")
                                 + "    ·    " + count_text(count, "effective change"), "label", wrap=True))
        self.body.addWidget(text("Both columns include this machine’s limits and environment settings. "
                                 "Select a row to compare the values written in the two files.", "muted", wrap=True))
        rows = []
        for key in self.keys:
            values = self.diff["effective"].get(key)
            old, new = ((values["before"], values["after"]) if values else (self.diff["unchanged"][key],) * 2)
            rows.append((FIELDS[key].title, _shown(key, old), _shown(key, new),
                         _source(self.diff["sources"][key]["after"])))
        self.table = _table(["Setting", "Current", "After import", "Source after import"], rows,
                            "Changes after local limits", self)
        self.body.addWidget(self.table, 1)
        self.detail = text("", "label", wrap=True)
        self.note = text("", "warning", wrap=True)
        self.body.addWidget(self.detail)
        self.body.addWidget(self.note)
        self.body.addWidget(text("The project file changes only when you save the draft.", "caption", wrap=True))
        if self.keys:
            self.table.selectionModel().currentRowChanged.connect(self._selection)
            limited = [k for k in self.keys if self.diff["limits"].get(k, {}).get("after")]
            row = self.keys.index(limited[0]) if limited else 0
            self.table.setCurrentIndex(self.table.model().index(row, 0))
            self._selection()
        else:
            self.detail.setText("These project settings already match.")
            self.note.hide()
            self.submit.setEnabled(False)

    def _selection(self, *_):
        row = self.table.currentIndex().row()
        if row < 0:
            return
        key = self.keys[row]
        values = self.diff["declared"].get(key)
        if values:
            before, after = ("Inherit" if value is None else _shown(key, value)
                             for value in (values["before"], values["after"]))
            description = f"In project files    {before}  →  {after}"
        else:
            description = "The declaration stays the same."
        self.detail.setText(f"{key}    ·    {description}")
        sources = self.diff["sources"][key]
        bound = self.diff["limits"].get(key, {}).get("after")
        if bound:
            proposed = _shown(key, bound["requested"])
            actual = _shown(key, self.diff["effective"][key]["after"] if key in self.diff["effective"]
                            else self.diff["unchanged"][key])
            self.note.setText(f"Requested {proposed}. {_source(bound['limit'])} limits the effective value to {actual}.")
        else:
            self.note.setText(f"Source    {_source(sources['before'])}  →  {_source(sources['after'])}")
        self.note.setObjectName("warning" if bound else "muted")
        self.note.style().unpolish(self.note)
        self.note.style().polish(self.note)

    def commit(self):
        check_revisions(self.owner)
        if read_config(self.path, scope="project")[1] != self.revision:
            raise ValueError("The proposed settings changed. Close this preview and compare the file again.")
