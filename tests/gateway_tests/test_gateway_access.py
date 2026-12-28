"""Who may call the gateway, and that one missing package does not take the other pages with it."""
from __future__ import annotations

import importlib
import json

import pytest

pytest.importorskip("flask")

from pyontrust.gateway import app as gateway  # noqa: E402


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return gateway.create_app(artifacts_root=str(tmp_path / "artifacts"), extra_config={"LOCAL_ONLY": True}).test_client()


SHELL = {"blocks": [{"id": "b1", "type": "shell_cmd", "params": {"command": "echo made > made.txt"}}], "wires": []}


def test_a_page_of_another_site_cannot_run_a_command(client, tmp_path):
    # text/plain: a browser sends this without asking first
    answer = client.post("/flowlab/api/execute", data=json.dumps(SHELL), content_type="text/plain",
                         headers={"Origin": "https://example.com"})
    assert answer.status_code == 403 and "example.com" in answer.get_json()["error"]
    assert not (tmp_path / "made.txt").exists()
    assert "Access-Control-Allow-Origin" not in answer.headers
    assert client.options("/flowlab/api/execute", headers={"Origin": "https://example.com"}).status_code == 403
    assert client.get("/api/health", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}).status_code == 403


def test_its_own_page_can(client, tmp_path, monkeypatch):
    monkeypatch.setenv("PYONTRUST_FLOWLAB_UNSAFE", "1")                     # commands are off unless the lab PC allows them
    answer = client.post("/flowlab/api/execute", json=SHELL, headers={"Origin": "http://localhost"})
    assert answer.status_code == 200 and (tmp_path / "made.txt").exists()


def test_a_foreign_name_for_this_computer_is_refused(client):
    assert client.get("/api/health", headers={"Host": "attacker.example:5200"}).status_code == 403
    for host in ("127.0.0.1:5200", "localhost:5200", "[::1]:5200"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200


def test_origins_that_are_allowed(client, monkeypatch):
    monkeypatch.setenv("PYONTRUST_CORS_ORIGINS", "http://localhost:3000")
    monkeypatch.setenv("PYONTRUST_EMBED_ORIGINS", "http://127.0.0.1:8765 http://localhost:8765")
    answer = client.get("/api/health", headers={"Origin": "http://localhost:3000"})
    assert answer.headers["Access-Control-Allow-Origin"] == "http://localhost:3000"
    assert answer.headers["Content-Security-Policy"] == "frame-ancestors 'self' http://127.0.0.1:8765 http://localhost:8765"


@pytest.mark.parametrize("name", ["../outside", "a/b", "..", ".hidden", "", "x" * 200, "a\\b", 7])
def test_a_diagram_name_is_not_a_path(client, tmp_path, name):
    assert client.post("/flowlab/api/save", json={"name": name, "diagram": {}}).status_code == 400
    assert not list(tmp_path.glob("*.json"))


def test_a_missing_package_leaves_the_other_pages(tmp_path, monkeypatch):
    real = importlib.import_module

    def without_pandas(name, *rest):
        if name.endswith("blueprints.csv_plotter"):
            raise ModuleNotFoundError("No module named 'pandas'", name="pandas")
        return real(name, *rest)

    monkeypatch.setattr(gateway.importlib, "import_module", without_pandas)
    client = gateway.create_app(artifacts_root=str(tmp_path)).test_client()
    # other tools may lack a package of their own on this machine (cv2): the health names each
    assert client.get("/api/health").get_json()["unavailable"]["csv"] == "pandas"
    page = client.get("/csv/")
    assert page.status_code == 503 and b"pip install pandas" in page.data
    assert client.get("/csv/api/anything").get_json()["error"].endswith("'pandas'")
    assert client.get("/hil/api/status").status_code == 200


def test_a_tool_says_which_package_it_lacks(tmp_path):
    """A request that fails for a package that is not installed answers 503 with the name and how to install it."""
    app = gateway.create_app(artifacts_root=str(tmp_path))

    @app.route("/needs-package")
    def needs_package():
        raise ModuleNotFoundError("No module named 'cv2'", name="cv2")

    @app.route("/says-so-itself")
    def says_so_itself():
        raise RuntimeError("OpenCV (cv2) is required. Install with: pip install opencv-python")

    client = app.test_client()
    answer = client.get("/needs-package")
    assert answer.status_code == 503 and answer.get_json()["install"] == "pip install opencv-python-headless"
    answer = client.get("/says-so-itself")
    assert answer.status_code == 503 and "pip install opencv-python" in answer.get_json()["error"]


def test_a_run_is_told_as_it_goes(tmp_path, monkeypatch):
    """The HIL Dashboard draws a run live: its steps are in the status, its samples and steps on the event channels."""
    import pathlib
    import time

    monkeypatch.chdir(pathlib.Path(__file__).resolve().parents[2])           # profiles are found from the repository
    app = gateway.create_app(artifacts_root=str(tmp_path))
    client = app.test_client()
    profile = tmp_path / "quick.json"
    profile.write_text('{"name": "quick", "instruments": {"power_meter": {"type": "simulated", "params": {}}}, '
                       '"actions": [{"type": "run", "name": "idle", "duration_s": 0.4}]}', encoding="utf-8")
    assert client.post("/hil/api/start", json={"profile": str(profile)}).status_code == 200
    for _ in range(100):
        if client.get("/hil/api/status").get_json()["state"] not in ("running", "stopping"):
            break
        time.sleep(0.1)
    status = client.get("/hil/api/status").get_json()
    assert status["state"] == "finished" and status["steps"][0] == {"name": "idle", "status": "done"}
    assert len(client.get("/hil/api/events/power?n=4000").get_json()) > 5
    labels = [event["label"] for event in client.get("/hil/api/events/marker").get_json()]
    assert labels[:2] == ["run_start", "step active"] and "step done" in labels
    run = client.get("/hil/api/history").get_json()[0]
    assert run["artifact"] and run["simulated"] is True
    listed = client.get("/artifacts/api/list").get_json()
    assert listed and listed[0]["simulated"] is True and "avg_current_a" in listed[0]["summary"]
    assert len(client.get(f"/artifacts/api/{listed[0]['run_id']}/trace?points=20").get_json()["current_a"]) <= 40


def test_an_uploaded_spectrum_is_compared_with_the_lamp_that_was_asked_for(tmp_path):
    """The lines found in a slit image are held against the chosen lamp's lines, and the strongest line is the strongest."""
    import base64

    import pytest

    cv2 = pytest.importorskip("cv2")
    import numpy as np

    width = 600
    nm = 380 + 370 * np.arange(width) / (width - 1)
    level = 0.1 + sum(a * np.exp(-0.5 * ((nm - line) / 2.0) ** 2) for line, a in ((589.3, 1.0), (498.3, 0.3)))
    row = (np.clip(level, 0, 1) * 255).astype(np.uint8)
    image = cv2.merge([np.tile(row, (40, 1))] * 3)
    encoded = base64.b64encode(cv2.imencode(".png", image)[1].tobytes()).decode()
    client = gateway.create_app(artifacts_root=str(tmp_path)).test_client()
    answer = client.post("/spec/api/run", json={"mode": "upload", "lamp": "sodium", "image_b64": encoded}).get_json()
    strongest = max(answer["peaks"], key=lambda peak: peak["intensity"])
    assert answer["stats"]["strongest_nm"] == strongest["nm"]
    assert abs(strongest["nm"] - 589.3) < 1.5 and abs(strongest["delta_nm"]) < 1.5      # sodium's D lines, not mercury's


def test_a_stopped_run_does_not_leave_its_step_going(tmp_path, monkeypatch):
    """Stopped by the user: the step that ran is told as stopped, so the dashboard's step bar does not show it active
    for ever."""
    import pathlib
    import time

    monkeypatch.chdir(pathlib.Path(__file__).resolve().parents[2])
    client = gateway.create_app(artifacts_root=str(tmp_path)).test_client()
    profile = tmp_path / "long.json"
    profile.write_text('{"name": "long", "instruments": {"power_meter": {"type": "simulated", "params": {}}}, '
                       '"actions": [{"type": "run", "name": "wait", "duration_s": 20}]}', encoding="utf-8")
    assert client.post("/hil/api/start", json={"profile": str(profile)}).status_code == 200
    for _ in range(100):                                                     # until the step has begun
        if client.get("/hil/api/status").get_json()["steps"]:
            break
        time.sleep(0.05)
    client.post("/hil/api/stop")
    for _ in range(200):
        status = client.get("/hil/api/status").get_json()
        if status["state"] not in ("running", "stopping"):
            break
        time.sleep(0.05)
    assert status["state"] == "stopped" and status["current_step"] is None
    assert status["steps"][0] == {"name": "wait", "status": "stopped"}
    assert "step stopped" in [event["label"] for event in client.get("/hil/api/events/marker").get_json()]


def test_a_fault_of_our_own_is_not_called_a_missing_package(tmp_path):
    app = gateway.create_app(artifacts_root=str(tmp_path))

    @app.route("/own-fault")
    def own_fault():
        raise ImportError("cannot import name 'x' from 'pyontrust.core'", name="pyontrust.core")

    @app.route("/quotes-pip")
    def quotes_pip():
        raise ValueError("the note said: pip install something")

    client = app.test_client()
    for path in ("/own-fault", "/quotes-pip"):
        answer = client.get(path)
        assert answer.status_code == 500 and "Internal error" in answer.get_json()["error"], path
        assert "missing_package" not in answer.get_json(), path


def test_a_trace_is_thinned_whatever_is_in_the_file(tmp_path):
    client = gateway.create_app(artifacts_root=str(tmp_path)).test_client()
    run = tmp_path / "demo_20260101T000000Z"
    run.mkdir()
    (run / "meta.json").write_text('{"test": {"name": "demo"}}', encoding="utf-8")
    (run / "verdict.json").write_text('{"verdict": "FAIL", "results": ["not a dict", {"step": "a", "metric": "m", "verdict": "FAIL"}]}',
                                      encoding="utf-8")
    lines = ["t_s,current_a,voltage_v"] + [f"{i / 1000},{1e-6 if i != 5000 else 1.0},3.0" for i in range(10000)]
    lines[100] = "broken line"
    lines[200] = "0.2,nan,3.0"
    (run / "power_trace.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    listed = client.get("/artifacts/api/list").get_json()
    assert listed[0]["failed"] == ["a: m"]                                   # the entry that is no result is passed over
    answer = client.get(f"/artifacts/api/{listed[0]['run_id']}/trace?points=100").get_json()
    assert 50 <= len(answer["current_a"]) <= 100 and max(answer["current_a"]) == 1.0      # the one peak is kept
    assert answer["t_s"] == sorted(answer["t_s"])
    (run / "power_trace.csv").write_text("t_s,current_a\n", encoding="utf-8")
    assert client.get(f"/artifacts/api/{listed[0]['run_id']}/trace").get_json()["current_a"] == []
    assert client.get("/artifacts/api/no-such-run/trace").status_code == 404


def test_what_the_user_got_wrong_in_spectroscopy_is_said(tmp_path):
    client = gateway.create_app(artifacts_root=str(tmp_path)).test_client()
    assert client.post("/spec/api/run", json={"nm_min": 500, "nm_max": 500}).status_code == 400
    assert client.post("/spec/api/run", json={"n_bins": None}).status_code == 400
    answer = client.post("/spec/api/run", json={"mode": "upload", "image_b64": "not a picture"})
    assert answer.status_code in (400, 503) and answer.get_json()["error"]   # 503 only where OpenCV is not installed
