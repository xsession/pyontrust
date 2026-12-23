"""The guide layer: it is on every page the gateway serves, and its help files name what the pages have."""
import json
import pathlib
import re

import pytest

from pyontrust.gateway.app import BLUEPRINTS, create_app

WEB = pathlib.Path(__file__).resolve().parents[2] / "src" / "pyontrust" / "gateway" / "web"
HELP = WEB / "shell" / "help"
PAGES = sorted(path.stem for path in HELP.glob("*.json"))


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    app = create_app(artifacts_root=str(tmp_path_factory.mktemp("artifacts")))
    app.config["TESTING"] = True
    return app.test_client()


def test_every_tool_page_gets_the_guide_once(client):
    for module, prefix in BLUEPRINTS:
        if not prefix:
            continue
        response = client.get(f"{prefix}/")
        if response.status_code != 200 or response.mimetype != "text/html":
            continue
        body = response.get_data(as_text=True)
        assert body.count("/static/shell/ui-guide.js") == 1, prefix
        assert body.count("/static/shell/ui-guide.css") == 1, prefix
        assert body.index("ui-guide.js") < body.index("</head>"), prefix


def test_the_shell_gets_the_guide_and_its_files_are_served(client):
    assert "/static/shell/ui-guide.js" in client.get("/").get_data(as_text=True)
    assert client.get("/static/shell/ui-guide.js").status_code == 200
    assert client.get("/static/shell/ui-guide.css").status_code == 200
    assert client.get("/static/shell/help/thermal.json").get_json()["page"] == "thermal"


def test_what_is_not_a_page_is_left_alone(client):
    assert b"ui-guide" not in client.get("/api/health").get_data()
    assert b"ui-guide.js" not in client.get("/static/shell/shell.css").get_data()


def test_the_guide_can_be_switched_off(monkeypatch, tmp_path):
    monkeypatch.setenv("PYONTRUST_GUIDE", "0")
    app = create_app(artifacts_root=str(tmp_path))
    assert b"ui-guide" not in app.test_client().get("/").get_data()


@pytest.mark.parametrize("page", PAGES)
def test_a_help_file_is_well_formed_and_short(page):
    info = json.loads((HELP / f"{page}.json").read_text(encoding="utf-8"))
    assert info["page"] == page and info["about"].strip()
    assert (WEB / page / "index.html").is_file()
    for name in ("tabs", "sections"):
        for key, text in info.get(name, {}).items():
            assert isinstance(text, str) and 0 < len(text) <= 170, (name, key)
    for key, field in info.get("fields", {}).items():
        assert 0 < len(field["help"]) <= 190, key
        assert isinstance(field.get("advanced", False), bool), key


@pytest.mark.parametrize("page", PAGES)
def test_most_fields_a_help_file_names_are_on_its_page(page):
    """Pages change; a help text for a field that is gone does no harm, but a file that mostly misses is stale."""
    info = json.loads((HELP / f"{page}.json").read_text(encoding="utf-8"))
    source = "".join(path.read_text(encoding="utf-8", errors="replace") for path in (WEB / page).glob("*") if path.suffix in {".html", ".js"})
    ids = set(re.findall(r"""id=["']([\w-]+)["']""", source)) | set(re.findall(r"""\bid:\s*['"]([\w-]+)['"]""", source))
    named = list(info.get("fields", {}))
    if named:
        found = [key for key in named if key in ids]
        assert len(found) >= 0.7 * len(named), sorted(set(named) - set(found))
