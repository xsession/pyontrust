"""Static UI contract tests for the gateway's browser surfaces.

These tests intentionally use only the Python standard library.  They catch
broken navigation targets, missing packaged assets, duplicate IDs, and lost
accessibility landmarks without requiring Flask, Selenium, or physical lab
hardware.
"""
from __future__ import annotations

from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_ROOT = REPO_ROOT / "src" / "pyontrust" / "gateway" / "web"

# Single source of truth: the gateway's tool registry (pure Python, no Flask).
import sys  # noqa: E402

sys.path.insert(0, str(REPO_ROOT / "src"))
from pyontrust.gateway import tools as registry  # noqa: E402

PAGES = {"shell": WEB_ROOT / "shell" / "index.html"} | {
    t.id: WEB_ROOT / t.web_dir / "index.html" for t in registry.TOOLS
}

EXPECTED_SHELL_ROUTES = {t.id: t.url for t in registry.TOOLS}


class UiParser(HTMLParser):
    """Collect the small subset of HTML needed by the static contract."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lang: str | None = None
        self.ids: list[str] = []
        self.h1_count = 0
        self.main_count = 0
        self.title_depth = 0
        self.title_text: list[str] = []
        self.assets: list[str] = []
        self.nav_routes: dict[str, str] = {}
        self.active_tools: list[str] = []
        self.iframe_src: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "html":
            self.lang = values.get("lang")
        if values.get("id"):
            self.ids.append(values["id"])
        if tag == "h1":
            self.h1_count += 1
        if tag == "main":
            self.main_count += 1
        if tag == "title":
            self.title_depth += 1
        if tag == "link" and "stylesheet" in values.get("rel", ""):
            self.assets.append(values.get("href", ""))
        if tag == "script" and values.get("src"):
            self.assets.append(values["src"])
        if tag == "a" and values.get("data-tool"):
            tool = values["data-tool"]
            self.nav_routes[tool] = values.get("href", "")
            classes = set(values.get("class", "").split())
            if "active" in classes or values.get("aria-current") == "page":
                self.active_tools.append(tool)
        if tag == "iframe" and values.get("id") == "tool-frame":
            self.iframe_src = values.get("src")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self.title_depth:
            self.title_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.title_depth:
            self.title_text.append(data)


def parse(path: Path) -> UiParser:
    parser = UiParser()
    text = path.read_text(encoding="utf-8")
    if path == PAGES["shell"]:
        text = registry.render_shell(text)   # nav is rendered from the registry
    parser.feed(text)
    return parser


def resolve_asset(url: str) -> Path | None:
    path = urlsplit(url).path
    if path.startswith("/static/shell/"):
        return WEB_ROOT / "shell" / path.removeprefix("/static/shell/")
    parts = path.strip("/").split("/")
    if len(parts) >= 3 and parts[1] == "static":
        return WEB_ROOT / parts[0] / Path(*parts[2:])
    return None


def test_all_primary_pages_exist() -> None:
    missing = [name for name, path in PAGES.items() if not path.is_file()]
    assert not missing, f"Missing primary UI pages: {missing}"


def test_pages_have_single_landmarks_and_unique_ids() -> None:
    failures: list[str] = []
    for name, path in PAGES.items():
        document = parse(path)
        duplicates = [element_id for element_id, count in Counter(document.ids).items() if count > 1]
        if document.lang != "en":
            failures.append(f"{name}: html lang is {document.lang!r}")
        if not "".join(document.title_text).strip():
            failures.append(f"{name}: missing document title")
        if document.h1_count != 1:
            failures.append(f"{name}: expected one h1, got {document.h1_count}")
        if document.main_count != 1:
            failures.append(f"{name}: expected one main, got {document.main_count}")
        if duplicates:
            failures.append(f"{name}: duplicate IDs {duplicates}")
    assert not failures, "\n".join(failures)


def test_all_local_styles_and_scripts_exist() -> None:
    failures: list[str] = []
    for name, path in PAGES.items():
        for url in parse(path).assets:
            if url.startswith(("http://", "https://", "//")):
                failures.append(f"{name}: required remote asset {url}")
                continue
            target = resolve_asset(url)
            if target is not None and not target.is_file():
                failures.append(f"{name}: missing asset {url} -> {target}")
    assert not failures, "\n".join(failures)


def test_every_page_uses_shared_accessibility_foundation() -> None:
    failures = []
    for name, path in PAGES.items():
        assets = set(parse(path).assets)
        if "/static/shell/ui-foundation.css" not in assets:
            failures.append(f"{name}: missing ui-foundation.css")
        if "/static/shell/ui-foundation.js" not in assets:
            failures.append(f"{name}: missing ui-foundation.js")
    assert not failures, "\n".join(failures)


def test_shell_routes_and_default_state_match_content() -> None:
    shell = parse(PAGES["shell"])
    assert shell.nav_routes == EXPECTED_SHELL_ROUTES
    assert shell.active_tools == [registry.DEFAULT_TOOL]
    # The frame has no address of its own: the script gives it the tool that the address names (#hil), so opening
    # the shell on another tool does not first load Diagnostic, which looks at every instrument that is plugged in.
    assert shell.iframe_src is None
    assert "frame.src = target" in (WEB_ROOT / "shell" / "shell.js").read_text(encoding="utf-8")


def test_management_destinations_have_real_interfaces() -> None:
    shell_source = registry.render_shell(PAGES["shell"].read_text(encoding="utf-8"))
    assert 'href="/artifacts/"' in shell_source
    assert 'href="/config/"' in shell_source
    assert "/config/api/profiles" not in shell_source

    artifacts_bp = (REPO_ROOT / "src/pyontrust/gateway/blueprints/artifacts.py").read_text(encoding="utf-8")
    config_bp = (REPO_ROOT / "src/pyontrust/gateway/blueprints/config.py").read_text(encoding="utf-8")
    for source in (artifacts_bp, config_bp):
        assert '@bp.route("/")' in source
        assert 'static_url_path="/static"' in source
        assert 'send_from_directory' in source


def test_hil_dashboard_has_no_required_chart_cdn() -> None:
    source = PAGES["hil"].read_text(encoding="utf-8").lower()
    assert "cdn.plot.ly" not in source
    assert "new tracechart" in source


def test_every_page_takes_the_look_of_a_host() -> None:
    """Framed by embeddyn Lab, every page is drawn with the Lab's tokens: the script marks the root, the sheet hangs on
    that mark alone, so pyontrust on its own keeps its look."""
    for folder in sorted(p.parent.name for p in WEB_ROOT.glob("*/index.html")):
        head = (WEB_ROOT / folder / "index.html").read_text(encoding="utf-8").split("</head>")[0]
        assert "/static/shell/host-theme.js" in head and head.rstrip().endswith("host-theme.js\"></script>"), folder
        assert "/static/shell/host-theme.css" in head, folder
    script = (WEB_ROOT / "shell" / "host-theme.js").read_text(encoding="utf-8")
    assert "embeddyn:theme" in script and "event.source === window.parent" in script
    sheet = (WEB_ROOT / "shell" / "host-theme.css").read_text(encoding="utf-8")
    rules = [line for line in sheet.splitlines() if line.rstrip().endswith("{") and not line.startswith(("@", " *", "/*"))]
    # the one rule without the mark gives fallbacks with no weight, which change nothing a page names itself
    assert rules and all('[data-host="embeddyn"]' in rule or rule.startswith(":where(:root)") for rule in rules)


def test_no_page_measures_before_a_click() -> None:
    """Opening a page must not touch an instrument: a capture or a live feed starts with its button."""
    import re

    waveforms = (WEB_ROOT / "waveforms" / "index.html").read_text(encoding="utf-8")
    start = waveforms[waveforms.index("async function init() {"):waveforms.index('$("run-btn").addEventListener')]
    assert "doCapture(" not in start and "startContinuous(" not in start

    plotter = (WEB_ROOT / "csv" / "app.js").read_text(encoding="utf-8")
    start = re.search(r"async function init\(\) \{.*?\n\}", plotter, re.S).group(0)
    assert "startLiveFeed(" not in start and "live/start" not in start
    assert "Start live</button>" in (WEB_ROOT / "csv" / "index.html").read_text(encoding="utf-8")

    spec = (WEB_ROOT / "spec" / "index.html").read_text(encoding="utf-8")
    assert '<option value="" selected>Choose a source' in spec and "\nrunSpectrum();" not in spec
    thermal = (WEB_ROOT / "thermal" / "js" / "main.js").read_text(encoding="utf-8")
    start = thermal[thermal.index("// ── start ──"):]
    assert "startTracking" not in start and "startMeasurement" not in start, "the live picture is shown, nothing is recorded"


def test_thermal_live_screen_holds_what_is_compared() -> None:
    """The live image, the regions with their readings and the run are one screen; the reports are a tab of their own."""
    import re

    thermal = (WEB_ROOT / "thermal" / "index.html").read_text(encoding="utf-8")
    assert re.findall(r'class="tab-btn[^"]*" type="button" data-tab="(\w+)"', thermal) == ["workspace", "history"]
    live = thermal[thermal.index('id="tab-workspace"'):thermal.index('id="tab-history"')]
    for needed in ("live-img", "regions-table", "cfg-mode", "track-plot"):
        assert f'id="{needed}"' in live, needed
    for action in ("measure-start", "track-start"):
        assert f'data-action="{action}"' in live, action


def test_pages_say_their_state_and_why_a_button_is_off() -> None:
    """A verdict is a word with four or more states; a button that cannot be pressed says what it waits for."""
    hil = (WEB_ROOT / "hil" / "index.html").read_text(encoding="utf-8")
    for word in ("NOT RUN", "RUNNING", "ERROR", "NO VERDICT"):
        assert f"'{word}'" in hil or f">{word}<" in hil, word
    assert "btnStop.title = btnStop.disabled ? 'Nothing is running'" in hil
    bench = (WEB_ROOT / "bench" / "index.html").read_text(encoding="utf-8")
    for reason in ("Load a bench first: there is no instrument to connect", "No instrument is connected", "Load a bench first: there is nothing to save"):
        assert reason in bench
    ifdoc = (WEB_ROOT / "ifdoc" / "index.html").read_text(encoding="utf-8")
    for marking in ("is-changed", "is-unsent", "is-error", 'id="if-mode"'):
        assert marking in ifdoc, marking
    can = (WEB_ROOT / "can" / "index.html").read_text(encoding="utf-8")
    assert 'id="btn-view-pause"' in can and 'id="btn-copy-rows"' in can and "if (!viewPaused)" in can


def test_scope_and_sdr_are_set_where_they_are_seen() -> None:
    """Badges at the plot, a trigger level that is dragged, a demo signal without an instrument; a frequency typed with its unit."""
    scope = (WEB_ROOT / "waveforms" / "index.html").read_text(encoding="utf-8")
    for needed in ('id="scope-badges"', "function demoCapture(", "Demo signal (no instrument)", "near-level", 'event.code !== "Space"'):
        assert needed in scope, needed
    start = scope[scope.index("async function init() {"):scope.index('$("run-btn").addEventListener')]
    assert "demoCapture(" not in start and "doCapture(" not in start, "not even the demo signal is captured before a click"
    sdr = (WEB_ROOT / "sdr" / "index.html").read_text(encoding="utf-8")
    for needed in ("function parseFrequency(", "433.92M, 2.4G, 868000k", "freq_mhz: frequencyMHz()", "'wheel'"):
        assert needed in sdr, needed


def test_registry_is_consistent() -> None:
    ids = [t.id for t in registry.TOOLS]
    assert len(ids) == len(set(ids)), "duplicate tool ids"
    assert registry.DEFAULT_TOOL in ids
    assert {t.group for t in registry.TOOLS} <= {g for g, _ in registry.GROUPS}
    icons = [t.icon for t in registry.TOOLS]
    assert len(icons) == len(set(icons)), "two tools share an icon"
    for t in registry.TOOLS:
        module = t.blueprint.split(":")[0].replace(".", "/") + ".py"
        assert (REPO_ROOT / "src" / module).is_file(), f"{t.id}: missing blueprint {module}"


def test_every_page_uses_the_shared_design_system() -> None:
    failures = []
    for name, path in PAGES.items():
        assets = parse(path).assets
        for required in ("/static/shell/tokens.css", "/static/shell/components.css"):
            if required not in assets:
                failures.append(f"{name}: missing {required}")
        if name != "shell" and "/static/shell/shell.css" in assets:
            failures.append(f"{name}: links shell chrome (shell.css) — use tokens/components")
    assert not failures, "\n".join(failures)


def test_design_tokens_defined_once() -> None:
    """Core tokens live only in tokens.css; pages may alias, never redefine."""
    offenders = []
    for path in list(WEB_ROOT.glob("*/*.css")) + list(WEB_ROOT.glob("*/index.html")):
        if path.name in ("tokens.css", "host-theme.css"):          # the second is the look inside a host
            continue
        text = path.read_text(encoding="utf-8")
        for token in ("--bg:", "--fg:", "--accent:", "--border:", "--fg-dim:"):
            if token in text:
                offenders.append(f"{path.relative_to(WEB_ROOT)} redefines {token}")
    assert not offenders, "\n".join(offenders)


def test_tool_pages_mark_their_title_for_embedding() -> None:
    missing = [name for name, path in PAGES.items()
               if name != "shell" and "data-page-title" not in path.read_text(encoding="utf-8")]
    assert not missing, f"pages without data-page-title: {missing}"
