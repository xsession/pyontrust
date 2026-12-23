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


def test_its_own_page_can(client, tmp_path):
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
    assert client.get("/api/health").get_json()["unavailable"] == {"csv": "pandas"}
    page = client.get("/csv/")
    assert page.status_code == 503 and b"pip install pandas" in page.data
    assert client.get("/csv/api/anything").get_json()["error"].endswith("'pandas'")
    assert client.get("/hil/api/status").status_code == 200
