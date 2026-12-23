"""What pyontrust needs and how it is installed (pyontrust.deps). No network: pip is replaced."""
from __future__ import annotations

import json

from pyontrust import deps


def test_the_report_names_every_package_and_program():
    data = deps.report()
    modules = {p["module"] for p in data["packages"]}
    assert {"flask", "numpy", "cv2", "pandas", "can", "flask_sock", "skimage"} <= modules
    assert all(p["kind"] in ("standard", "hardware", "manual") and p["used_by"] for p in data["packages"])
    assert all(p["pip"] or p["hint"] for p in data["packages"])          # each one can be had, or says how
    assert {p["program"] for p in data["programs"]} >= {"adb", "ffmpeg"}
    json.dumps(data)                                                      # the gateway serves it as it is


def test_only_what_is_missing_and_wanted_is_installed(monkeypatch, tmp_path):
    there = {"flask", "numpy", "pip"}
    asked = []
    monkeypatch.setattr(deps, "is_installed", lambda module: module in there)
    monkeypatch.setattr(deps, "_STAMP", tmp_path / "failed.json")

    def pip(requirements, say):
        asked.append(list(requirements))
        for package in deps.PACKAGES:
            if package.pip in requirements and package.module != "cv2":   # one that cannot be had
                there.add(package.module)
        return "opencv" not in " ".join(requirements)

    monkeypatch.setattr(deps, "_pip", pip)
    said = []
    result = deps.ensure(say=said.append)
    assert "pandas" in result["installed"] and result["failed"] == ["cv2"]
    assert not any("pylink" in " ".join(call) or "ultralytics" in " ".join(call) for call in asked)   # not unasked
    assert len(asked[0]) > 1 and ["opencv-python-headless>=4.10"] in asked    # together first, then one by one
    assert any("could not install cv2" in line for line in said)

    asked.clear()
    again = deps.ensure(say=said.append)                                  # a failure is not tried at every start
    assert asked == [] and again["failed"] == ["cv2"]
    assert deps.ensure(say=said.append, force=True)["failed"] == ["cv2"] and asked


def test_what_is_installed_is_kept_at_its_version():
    pins = deps._installed_pins().splitlines()
    assert pins and all("==" in line for line in pins)
    assert any(line.lower().startswith("pytest==") for line in pins)


def test_a_broken_check_does_not_stop_the_start(monkeypatch):
    def broken(kinds=()):
        raise OSError("no disk")

    monkeypatch.setattr(deps, "missing", broken)
    assert deps.ensure(say=lambda line: None) == {"installed": [], "failed": []}
