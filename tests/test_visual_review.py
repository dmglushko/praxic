"""Offline protocol review export, including evidence and escaping."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from praxic.review import review_protocol
from praxic.visual_review import write_review_html

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "examples" / "quadrature-review.json"
CSV = """case,method,panels,absolute_error,evaluations,unrelated
x4,midpoint,4,0.01,4,private
x4,simpson,4,0.02,5,private
exp,midpoint,8,0.0001,8,private
exp,midpoint,4,0.002,4,private
exp,simpson,4,0.0002,5,private
"""


def export(tmp_path, source, protocol):
    dest = tmp_path / "review.html"
    result = write_review_html(source, protocol, dest)
    html = dest.read_text()
    data = json.loads(html.split('<script type="application/json" id="data">')[1].split("</script>")[0])
    assert data["review"] == result == review_protocol(source, protocol)
    return data


def test_quadrature(tmp_path):
    out = tmp_path / "run"
    subprocess.run([sys.executable, ROOT / "examples" / "quadrature.py", "--out", out], check=True,
                   env={**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache")}, capture_output=True)
    data = export(tmp_path, out, PROTOCOL)
    assert len(data["cases"]) == 2
    for case, pair in zip(data["cases"], data["review"]["pairs"]):
        assert case["direction"] == "improved" and case["delta"] == "-11"
        for role in ("baseline", "candidate"):
            assert len(case[role]) == 4
            selected, = [p for p in case[role] if p["selected"]]
            assert selected["index"] == str(pair[role]["index"])
            assert json.loads(selected["row"])["evaluations"] == pair[role]["cost"]


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "observations.csv"
    path.write_text(CSV)
    return path


def test_csv_unmet_and_exclusions(tmp_path, source):
    doc = json.loads(PROTOCOL.read_text())
    doc["constraints"].append(dict(name="cap", column="panels", op="<=", value=4, on_failure="exclude"))
    data = export(tmp_path, source, doc)
    exp, x4 = data["cases"]
    assert exp["direction"] == x4["direction"] == "unmet"
    assert exp["delta"] is None
    assert [p["index"] for p in exp["baseline"]] == ["3", "2"]
    assert exp["baseline"][1]["excluded"] and exp["baseline"][1]["failures"] == ["cap"]
    assert not any(p["selected"] for p in exp["baseline"])
    assert exp["candidate"][0]["selected"]
    assert "private" not in (tmp_path / "review.html").read_text()


def test_budget_regression(tmp_path, source):
    doc = json.loads(PROTOCOL.read_text())
    del doc["review"]["target"]
    doc["review"]["budget"] = 5
    data = export(tmp_path, source, doc)
    assert data["bound"] == "5"
    assert [c["direction"] for c in data["cases"]] == ["improved", "regressed"]


def test_incomplete_suppresses_every_curve(tmp_path, source):
    source.write_text(CSV.replace("exp,simpson", "exp,other"))
    data = export(tmp_path, source, PROTOCOL)
    assert data["review"]["status"] == "incomplete" and data["review"]["issues"]
    assert data["cases"] == []


def test_untrusted_text(tmp_path, source):
    attack = "</ScRiPt><img src=x onerror=alert(1)><!--&\u2028"
    source.write_text(CSV.replace("exp,", attack + ","))
    doc = json.loads(PROTOCOL.read_text())
    doc["cases"][0]["match"]["case"] = doc["name"] = doc["units"]["cost"] = attack
    data = export(tmp_path, source, doc)
    assert data["review"]["protocol"]["name"] == attack
    assert json.loads(data["cases"][0]["baseline"][0]["row"])["case"] == attack
    html = (tmp_path / "review.html").read_text()
    assert "<img" not in html and html.lower().count("</script>") == 2
    assert "default-src 'none'" in html and "innerHTML" not in html and "fetch(" not in html


def test_exclusive_create_and_invalid_protocol(tmp_path, source):
    dest = tmp_path / "new.html"
    with pytest.raises(ValueError):
        write_review_html(source, {}, dest)
    assert not dest.exists()
    dest.symlink_to(source)
    for existing in (source, dest):
        with pytest.raises(FileExistsError):
            write_review_html(source, PROTOCOL, existing)
    assert source.read_text() == CSV


def test_changed_source_never_mixes_versions(tmp_path, source, monkeypatch):
    original = Path.read_bytes

    def read(path):
        raw = original(path)
        if path == source:
            source.write_text(CSV.replace("0.002", "0.001"))
        return raw

    monkeypatch.setattr(Path, "read_bytes", read)
    dest = tmp_path / "new.html"
    with pytest.raises(ValueError, match="source changed"):
        write_review_html(source, PROTOCOL, dest)
    assert not dest.exists()


def test_dark_shell_and_script_policy(tmp_path, source):
    from base64 import b64encode
    from hashlib import sha256

    export(tmp_path, source, PROTOCOL)
    html = (tmp_path / "review.html").read_text()
    head, body = html.split("</head>")
    assert '<meta name="color-scheme" content="dark">' in head
    assert "color-scheme:only dark" in head and "prefers-color-scheme" not in head
    assert "--paper:#101417" in head and "background:var(--paper)" in head
    script = body.split("<script>")[1].split("</script>")[0]
    digest = b64encode(sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in head
