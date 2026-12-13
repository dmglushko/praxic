"""Port connections, parameters and selected results for the current graph item."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QWidget

from ._studio_style import ACCENT, BLUE
from ._studio_widgets import Picker, button, divider, layout, symbol, text
from ._workflow_forms import AddFile, ChooseResult, LabelForm, SettingForm, choice, compact, contract_text


def tool(image, title, action):
    control = button("", image=image, role="mini", action=action)
    control.setToolTip(title)
    control.setAccessibleName(title)
    control.setFixedSize(29, 29)
    return control


def field_text(value, role="label"):
    # Long paths and identifiers must fit without forcing the inspector wider.
    label = text(value, role, wrap=True)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setToolTip(value)
    return label


class Inspector(QFrame):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setObjectName("inspector")
        outer = layout(self, gap=0)
        head = layout(horizontal=True, margins=(18, 14, 18, 14), gap=10)
        head.addWidget(text("Inspect", "muted"))
        self.picker = Picker()
        self.picker.setAccessibleName("Inspect workflow, file or module")
        self.picker.activated.connect(lambda _: owner.select(self.picker.currentData()))
        head.addWidget(self.picker, 1)
        outer.addLayout(head)
        outer.addWidget(divider())
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll, 1)
        self.item = None

    def refresh(self):
        name = self.owner.selected
        self.draft = self.owner.draft
        self.data = self.draft.data
        self.controls = {}
        with QSignalBlocker(self.picker):
            self.picker.clear()
            self.picker.addItem("Workflow", "")
            for node in self.draft.modules:
                self.picker.addItem(node, node)
            for key in self.data.get("inputs", {}):
                self.picker.addItem(f"inputs.{key}", f"inputs.{key}")
            self.picker.setCurrentIndex(self.picker.findData(name))
            self.picker.setToolTip(name or "Workflow summary and labels")
        scroll_y = self.scroll.verticalScrollBar().value() if name == self.item else 0
        self.item = name
        page = QWidget()
        self.body = layout(page, margins=(18, 16, 18, 20), gap=8)
        if not name:
            self._overview()
        elif name.startswith("inputs."):
            self._external(name[7:])
        else:
            self._module(name)
        self.body.addStretch(1)
        if old := self.scroll.takeWidget():
            old.deleteLater()
        self.scroll.setWidget(page)
        self.scroll.verticalScrollBar().setValue(scroll_y)

    def _heading(self, title, action=None):
        self.body.addSpacing(8)
        bar = layout(horizontal=True, gap=9)
        bar.addWidget(text(title.upper(), "kicker"))
        bar.addWidget(divider(), 1)
        if action:
            bar.addWidget(action)
        self.body.addLayout(bar)

    def _row(self, label, value, *actions, color="caption"):
        bar = layout(horizontal=True, gap=5)
        words = layout(gap=3)
        words.addWidget(field_text(label))
        if value:
            words.addWidget(field_text(value, color))
        bar.addLayout(words, 1)
        for action in actions:
            bar.addWidget(action)
        self.body.addLayout(bar)

    def _overview(self):
        doc = self.data
        self.body.addWidget(text("Workflow", "section"))
        self.body.addWidget(field_text(self.draft.path.name, "mono"))
        if not self.draft.modules:
            self.body.addWidget(text("Add a module, connect its input files and choose which results to record.",
                                     "muted", wrap=True))
        for section in ("sweeps", "artifacts", "metrics"):
            if doc.get(section):
                self._heading(section)
                for key, value in doc[section].items():
                    self._row(key, "  ·  ".join(map(compact, value)) if section == "sweeps" else value)
        add = tool("plus", "Add label", lambda: LabelForm(self.owner).exec())
        self._heading("Labels", add)
        self.controls["label"] = add
        for key, value in doc.get("labels", {}).items():
            edit = tool("edit", f"Edit {key}", lambda _, k=key: LabelForm(self.owner, k).exec())
            clear = tool("close", f"Remove {key}", lambda _, k=key: self.owner.change("set_label", k, None))
            self._row(key, compact(value), edit, clear)
        if not doc.get("labels"):
            self.body.addWidget(text("Add case names, units or other shared facts to every branch.", "muted", wrap=True))

    def _external(self, name):
        data = self.data["inputs"][name]
        row = layout(horizontal=True, gap=8)
        row.addWidget(symbol("file", BLUE))
        row.addWidget(field_text(name, "section"), 1)
        edit = tool("edit", "Edit file and properties", lambda: AddFile(self.owner, module=False, existing=name).exec())
        row.addWidget(edit)
        self.controls["edit_input"] = edit
        self.body.addLayout(row)
        self.body.addWidget(field_text(data["path"], "mono"))
        self._row("Declared type", data["type"])
        if data.get("contract"):
            self._row("File properties", contract_text(data["contract"]))
        uses = []
        for node, spec in self.data["nodes"].items():
            for port, refs in spec.get("inputs", {}).items():
                if f"inputs.{name}" in (refs if isinstance(refs, list) else [refs]):
                    uses.append(f"{node}.{port}")
        self._heading("Connected to")
        self.body.addWidget(field_text(", ".join(uses) or "No connections", "muted"))
        self._remove("input", name)

    def _remove(self, kind, name):
        self.body.addSpacing(12)
        remove = button(" Remove from workflow", image="trash", role="quiet",
                        action=lambda: self.owner.change("remove_" + kind, name, select=""))
        remove.setToolTip("Remove the reference only. Files stay on disk.")
        self.body.addWidget(remove)
        self.controls["remove"] = remove

    def _module(self, name):
        module = self.draft.modules[name]
        spec = self.data["nodes"][name]
        head = layout(horizontal=True, gap=8)
        head.addWidget(symbol("cache", ACCENT))
        head.addWidget(field_text(module.name, "section"), 1)
        head.addWidget(text("v" + module.version, "caption"))
        self.body.addLayout(head)
        if module.description:
            self.body.addWidget(field_text(module.description, "muted"))
        self.body.addWidget(field_text(f"{module.runtime}  ·  {spec['module']}", "mono"))
        if module.inputs:
            self._heading("Inputs")
            for key, port in module.inputs.items():
                self._port(name, key, port, spec.get("inputs", {}).get(key))
        if module.settings:
            self._heading("Settings")
            for key, setting in module.settings.items():
                values = spec.get("settings", {})
                value = values.get(key, setting.default)
                color = "caption"
                if isinstance(value, dict):
                    axis = value["sweep"]
                    items = self.data["sweeps"][axis]
                    detail = f"{axis}  ·  " + ", ".join(map(compact, items[:5]))
                    if len(items) > 5:
                        detail += f"  +{len(items) - 5} more"
                    color = "emphasis"
                elif key in values:
                    detail = compact(value)
                elif setting.required:
                    detail, color = "Value required", "warning"
                else:
                    detail = "Default  ·  " + (compact(value) if value is not None else "omitted")
                edit = tool("edit", f"Edit {key}", lambda _, k=key: SettingForm(self.owner, name, k).exec())
                self.controls["setting", key] = edit
                self._row(key, detail, edit, color=color)
        for section, fields in (("artifacts", module.outputs), ("metrics", module.metrics)):
            if not fields:
                continue
            self._heading("Record " + section)
            for key, field in fields.items():
                ref = f"{name}.{key}"
                add = tool("plus", f"Record {key}", lambda _, s=section, r=ref: ChooseResult(self.owner, s, r).exec())
                self.controls["record", ref] = add
                detail = field.type if section == "artifacts" else "  ·  ".join(filter(None, (field.unit, field.direction)))
                if section == "artifacts" and field.contract:
                    detail += "  ·  " + contract_text(field.contract)
                self._row(key, detail, add)
                for alias, selected in self.data.get(section, {}).items():
                    if selected != ref:
                        continue
                    drop = tool("close", f"Stop recording {alias}",
                                lambda _, s=section, a=alias: self.owner.change("select", s, a, None))
                    self.controls["drop", alias] = drop
                    row = layout(horizontal=True, gap=7)
                    row.addWidget(symbol("save", ACCENT, 16))
                    row.addWidget(field_text(alias, "emphasis"), 1)
                    row.addWidget(drop)
                    self.body.addLayout(row)
        if module.resources:
            self._heading("Requested resources")
            self.body.addWidget(field_text("  ·  ".join(f"{k}  {v}" for k, v in module.resources.items()), "caption"))
        if module.python_lock:
            self._heading("Python versions")
            self.body.addWidget(field_text(", ".join(f"{k} {v}" for k, v in module.python_lock.items()), "mono"))
        self._remove("node", name)

    def _port(self, name, key, port, bound):
        caption = "  ·  ".join(filter(None, (port.type, "multiple" if port.multiple else "",
                                            "optional" if port.optional else "")))
        row = layout(horizontal=True, gap=5)
        row.addWidget(field_text(key), 2)
        row.addWidget(field_text(caption, "caption"), 3)
        self.body.addLayout(row)
        if port.contract:
            self.body.addWidget(field_text(contract_text(port.contract), "caption"))
        if port.multiple and bound:
            for i, ref in enumerate(bound if isinstance(bound, list) else [bound]):
                drop = tool("close", f"Disconnect {ref} from {key}",
                            lambda _, source=ref: self.owner.change("disconnect", name, key, source))
                self.controls["disconnect", key, i] = drop
                self._row(ref, "", drop)
        sources = self.draft.sources(name, key)
        empty = "Add another source…" if port.multiple and bound else "Disconnected"
        control = choice([(empty, "")] + [(ref, ref) for ref in sources], "" if port.multiple else bound)
        control.setToolTip(port.description or f"Connect a {port.type} source to {name}.{key}")
        control.setAccessibleName(f"Source for {name}.{key}")
        control.activated.connect(lambda _: self._connect(name, key, port, control.currentData()))
        self.body.addWidget(control)
        self.controls["port", key] = control
        if not sources:
            self.body.addWidget(text("Add a compatible file or output to connect this port.", "warning", wrap=True))

    def _connect(self, name, key, port, value):
        if value:
            self.owner.change("connect", name, key, value)
        elif not port.multiple:
            self.owner.change("disconnect", name, key)
