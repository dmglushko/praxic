"""Offscreen declaration dialogs against real example manifests."""

import json
import os
import shutil
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow

from praxic._module_forms import EntryForm, IdentityForm, ResourcesForm
from praxic._studio_style import apply_style
from praxic.module_draft import ModuleDraft

EXAMPLES = Path(__file__).resolve().parents[1] / "examples/modules"


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication(["praxic-studio"])
    apply_style(app)
    return app


class Owner(QMainWindow):
    def apply_manifest(self, data):
        previous = self.draft.data
        assert data is not previous and data["outputs"] is not previous["outputs"]
        self.draft.replace(data)
        try:
            self.draft.validate()
        except ValueError:
            self.draft.replace(previous)
            raise


@pytest.fixture
def owner(app, tmp_path):
    window = Owner()
    window.draft = ModuleDraft.open(shutil.copytree(EXAMPLES / "smooth", tmp_path / "smooth"))
    window.draft.data["x-source"] = {"tags": ["test"]}
    before = window.draft.path.read_bytes()
    yield window
    assert window.draft.path.read_bytes() == before
    assert window.draft.data["x-source"] == {"tags": ["test"]}
    window.close()
    window.deleteLater()
    app.processEvents()


def submit(form, error=None):
    form.show()
    QApplication.processEvents()
    form.submit.click()
    QApplication.processEvents()
    if error is None:
        assert form.result() == form.DialogCode.Accepted, form.problem.text()
    else:
        assert form.isVisible() and form.problem.isVisible()
        assert error in form.problem.text()


def unchanged(window):
    data = window.draft.data
    before = json.dumps(data)
    submit(IdentityForm(window))
    submit(ResourcesForm(window))
    for section in ("inputs", "outputs", "settings", "metrics"):
        for key in data.get(section, {}):
            submit(EntryForm(window, section, key))
    assert json.dumps(window.draft.data) == before


@pytest.mark.parametrize("example", ["smooth", "score"])
def test_example_noop(app, example):
    window = Owner()
    window.draft = ModuleDraft.open(EXAMPLES / example)
    unchanged(window)
    assert not window.draft.dirty
    window.close()


def test_sparse_and_explicit_defaults(owner):
    data = owner.draft.data
    del data["runtime"]
    data.update(category=None, description="first\r\nsecond", requires=[], python_lock={},
                resources={"cpus": "2", "mem-per-cpu": "2G", "isolate": "node"})
    data["inputs"].update(short="file", explicit={"type": "file", "optional": False,
                                               "contract": {"shape": [], "unit": "s"}})
    data["settings"].update(required={"type": "float", "min": None, "choices": [1, 2.5]},
                            nullable={"type": "bool", "default": None},
                            flag={"type": "bool", "default": True},
                            empty={"type": "str", "default": "", "choices": ["", "a\nb", '"hello"']},
                            count={"type": "int", "default": 1.0, "choices": [1.0, 3]})
    data["metrics"] = {"loss": {}, "accuracy": {"direction": None, "unit": ""}}
    unchanged(owner)


def test_identity_and_browse(owner, monkeypatch):
    draft = owner.draft
    script = draft.root / "other.py"
    script.write_text("raise AssertionError('must never run')\n")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(script), ""))
    form = IdentityForm(owner)
    form.browse.click()
    assert form.entry.text() == "other.py"
    form.version.setText("bad version")
    submit(form, "version")
    assert draft.data["entry"] == "smooth.py"
    form.version.setText("2.0")
    form.name.setText("new-name")
    form.category.clear()
    form.description.setPlainText("New description")
    submit(form)
    assert draft.data["entry"] == "other.py" and draft.data["name"] == "new-name"
    assert draft.data["description"] == "New description" and "category" not in draft.data


def test_ports(owner):
    form = EntryForm(owner, "inputs", "signal")
    form.name.setText("window")
    form.optional.setChecked(True)
    form.multiple.setChecked(True)
    form.kind.setEditText("array/observations")
    form.properties["shape"].setText("4, invalid")
    submit(form, "Shape")
    form.properties["shape"].setText("4, ?, 0")
    submit(form, "positive")
    form.properties["shape"].setText("4, ?, 3")
    form.properties["unit"].setText("m/s")
    form.properties["frame"].setText("lab")
    form.properties["dtype"].setText("float64")
    submit(form, "already used")
    assert "optional" not in owner.draft.data["inputs"]["signal"]
    form.name.setText("samples")
    submit(form)
    port = owner.draft.validate().inputs["samples"]
    assert port.optional and port.multiple and port.type == "array/observations"
    assert port.contract == {"shape": [4, None, 3], "unit": "m/s", "dtype": "float64", "frame": "lab"}
    output = EntryForm(owner, "outputs")
    output.name.setText("smoothed")
    submit(output, "already exists")
    output.name.setText("summary")
    output.properties["shape"].setText("[]")
    submit(output, "extension")
    output.ext.setText(".json")
    submit(output)
    assert owner.draft.data["outputs"]["summary"] == {"type": "file", "ext": ".json", "contract": {"shape": []}}


def test_settings(owner):
    form = EntryForm(owner, "settings", "window")
    form.name.setText("width")
    form.default.setText("4")
    form.minimum.setText("7")
    submit(form, "between 7 and 51")
    form.minimum.setText("1")
    form.choices.setPlainText("3\n5")
    submit(form, "one of")
    form.default.setText("3")
    submit(form)
    assert list(owner.draft.data["settings"]) == ["width", "method"]
    assert owner.draft.data["settings"]["width"]["choices"] == [3, 5]
    flag = EntryForm(owner, "settings")
    flag.name.setText("enabled")
    flag.kind.setCurrentIndex(flag.kind.findData("bool"))
    flag.mode.setCurrentIndex(flag.mode.findData("value"))
    flag.boolean.setCurrentIndex(1)
    submit(flag)
    assert owner.draft.data["settings"]["enabled"]["default"] is True
    for mode in ("omit", "required"):
        form = EntryForm(owner, "settings", "enabled")
        form.mode.setCurrentIndex(form.mode.findData(mode))
        submit(form)
        spec = owner.draft.data["settings"]["enabled"]
        assert ("default" in spec) == (mode == "omit") and spec.get("default") is None


def test_metric_and_cancel(owner):
    form = EntryForm(owner, "metrics")
    form.name.setText("error")
    form.show()
    QTest.keyClick(form, Qt.Key.Key_Escape)
    assert "metrics" not in owner.draft.data
    form.label.setText("Mean error")
    form.direction.setCurrentIndex(form.direction.findData("minimize"))
    form.unit.setText("s")
    submit(form)
    assert owner.draft.data["metrics"] == {"error": {"label": "Mean error", "unit": "s", "direction": "minimize"}}


def test_resources(owner):
    owner.draft.data["resources"].update({"isolate": "node", "mem-per-cpu": "2G"})
    form = ResourcesForm(owner)
    form.requires.setPlainText("numpy>=2\nPython 3")
    form.python_lock.setPlainText("numpy>=2")
    submit(form, "package==version")
    form.python_lock.setPlainText("numpy==2\nnumpy==3")
    submit(form, "Duplicate")
    form.python_lock.setPlainText("NumPy==2.1.0\nnumpy==3")
    submit(form, "duplicate")
    form.python_lock.setPlainText("NumPy==2.1.0")
    form.code.setPlainText("missing.py")
    submit(form, "missing.py")
    form.code.clear()
    form.cpus.setText("0")
    submit(form, "positive")
    form.cpus.setText("4")
    form.gpus.setText("1")
    form.mem.clear()
    form.time.setText("00:99:00")
    submit(form, "time")
    form.time.setText("02:30:00")
    submit(form)
    data = owner.draft.data
    assert data["resources"] == {"cpus": 4, "gpus": 1, "time": "02:30:00", "mem-per-cpu": "2G", "isolate": "node"}
    assert "code" not in data and data["requires"] == ["numpy>=2", "Python 3"]
    assert data["python_lock"] == {"NumPy": "2.1.0"}


def test_large_fields_and_short_window(owner, app):
    large = "z" * 50000
    owner.draft.data["metrics"] = {large: {"label": large, "description": large}}
    form = EntryForm(owner, "metrics", large)
    form.resize(460, 310)
    form.show()
    app.processEvents()
    assert form.height() == 310 and form.scroll.verticalScrollBar().maximum() > 0
    assert form.scroll.horizontalScrollBar().maximum() == 0
    assert form.name.text() == large and form.label.text() == large
    form.description.setFocus()
    QTest.keyClick(form.description, Qt.Key.Key_Tab)
    assert not form.description.hasFocus()
    form.name.clear()
    submit(form, "metric name")
    assert form.scroll.verticalScrollBar().value() > 0
    form.name.setText(large)
    submit(form)
    assert owner.draft.data["metrics"][large] == {"label": large, "description": large}


def test_long_validation_message_preserves_viewport(owner, app):
    form = IdentityForm(owner)
    form.resize(450, 320)
    form.name.setText("z" * 50000)
    submit(form, "name")
    app.processEvents()
    assert form.scroll.horizontalScrollBar().maximum() == 0
    assert form.scroll.verticalScrollBar().value() > 0
    form.name.setText("valid")
    submit(form)
