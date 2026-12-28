"""What pyontrust needs beyond itself, what of it is missing, and how it gets installed.

The core imports nothing but the standard library; every tool brings its own packages. A tool whose package is not
there fails only when it is used ("OpenCV (cv2) is required…"), which is late. This module knows every such package:

    python -m pyontrust.deps                 what is there and what is missing, tool by tool
    python -m pyontrust.deps --install       install the missing standard packages into this Python
    python -m pyontrust.deps --install --all the hardware packages as well
    python -m pyontrust.deps --json          the same list for a program

The gateway calls :func:`ensure` when it starts, so the tools work at the first start without a manual step. Set
``PYONTRUST_AUTO_INSTALL=0`` (or give ``--no-install``) to start without it.

Three kinds:

``standard``  on PyPI as a wheel, no vendor software needed: installed at start.
``hardware``  on PyPI, but of use only with a device or a vendor's software: installed with ``--all`` or by name.
``manual``    not installable by pip in a way that can be trusted to work: the hint says what to do.

Installing only adds: every package that is already there is kept at its version (pip gets them as constraints), so a
tool's package cannot upgrade numpy under the program that hosts pyontrust.

It uses the standard library only, so it runs before anything else is installed.
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterable


@dataclass(frozen=True)
class Package:
    module: str                    # the name it is imported under
    pip: str                       # what pip is asked for; "" for what pip cannot install
    kind: str                      # standard | hardware | manual
    used_by: str                   # the tools that need it, in the words of the tool list
    hint: str = ""                 # for manual ones: what to do


PACKAGES: tuple[Package, ...] = (
    # -- without these the gateway does not start
    Package("flask", "flask>=3.1", "standard", "the gateway itself: every page"),
    Package("waitress", "waitress>=3.0", "standard", "the gateway's web server; without it Flask's development server is used"),
    Package("numpy", "numpy>=2.0,<3", "standard", "every measurement and analysis"),
    # -- the tools
    Package("scipy", "scipy>=1.13", "standard", "Waveforms, SDR, vibration and control-loop analysis, FlowLab filters"),
    Package("matplotlib", "matplotlib>=3.9", "standard", "CSV Plotter pictures, reports, colour maps"),
    Package("pandas", "pandas>=2.2", "standard", "CSV Plotter, FlowLab tables, reports"),
    Package("cv2", "opencv-python-headless>=4.10", "standard",
            "Microscopy, 3D Scan, webcams, AOI, thermal tracking, LED and light checks"),
    Package("skimage", "scikit-image>=0.24", "standard", "AOI: comparison of a board with its reference picture"),
    Package("flask_sock", "flask-sock>=0.7", "standard", "live streams over WebSocket (CAN traffic, HIL events)"),
    Package("serial", "pyserial>=3.5", "standard", "serial supplies and meters, the serial ports in Diagnostic"),
    Package("usb", "pyusb>=1.2", "standard", "USB instruments: Seek thermal camera, nRF dongle"),
    Package("can", "python-can>=4.3", "standard", "CAN Bus: PCAN, SocketCAN and other adapters"),
    Package("yaml", "pyyaml>=6.0", "standard", "simulation scenarios"),
    # -- of use only with a device or an agent
    Package("pylink", "pylink-square>=1.2", "hardware", "J-Link debug probes in Diagnostic (needs SEGGER's J-Link software)"),
    Package("harvesters", "harvesters>=1.4", "hardware", "GenICam industrial cameras for AOI (needs the camera vendor's GenTL file)"),
    Package("mcp", "mcp>=1.9.0", "hardware", "the MCP server: pyontrust as a tool of an AI agent"),
    Package("polars", "polars>=1.0", "hardware", "CSV reader: faster loading of very large files"),
    Package("pyarrow", "pyarrow>=16", "hardware", "CSV reader: faster loading of very large files"),
    Package("duckdb", "duckdb>=1.0", "hardware", "CSV reader: queries over files larger than memory"),
    # -- not for pip
    Package("seekcamera", "", "manual", "Seek thermal cameras through the vendor's SDK",
            "Install the Seek Thermal SDK, then: pip install seekcamera-python. Without it the built-in USB driver is used."),
    Package("SoapySDR", "", "manual", "SDR receivers other than HackRF, in Diagnostic",
            "It comes with the system: sudo apt install python3-soapysdr (it is not on PyPI)."),
    Package("ultralytics", "", "manual", "object detection in pictures (YOLO)",
            "pip install ultralytics: it brings PyTorch, about 2 GB, so it is never installed unasked."),
)

# Programs of the system that tools call. They cannot be installed from here; the list says what is not found.
PROGRAMS: tuple[tuple[str, str, str], ...] = (
    ("adb", "Android phones as sensors (Diagnostic, FlowLab)", "sudo apt install adb"),
    ("ffmpeg", "webcam recording", "sudo apt install ffmpeg"),
    ("hackrf_info", "SDR: HackRF One", "sudo apt install hackrf"),
    ("nrfjprog", "Nordic boards: flashing and reset", "Nordic's nRF Command Line Tools, from nordicsemi.com"),
    ("JLinkExe", "J-Link debug probes", "SEGGER's J-Link Software, from segger.com"),
)

def _cache_dir() -> pathlib.Path:
    try:
        return pathlib.Path(os.environ.get("XDG_CACHE_HOME") or pathlib.Path.home() / ".cache") / "pyontrust"
    except (RuntimeError, KeyError):                        # no home folder can be found (a service account)
        import tempfile
        return pathlib.Path(tempfile.gettempdir()) / "pyontrust"


_STAMP = _cache_dir() / "deps-failed.json"
INSTALL_DEADLINE_S = 20 * 60        # one pip call; no network that never answers keeps the program from starting for ever
RETRY_AFTER_S = 6 * 3600           # a failed install (no network) is not tried again at every start


def is_installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def report() -> dict[str, Any]:
    """Every package and program with whether it is there."""
    packages = [{**asdict(p), "installed": is_installed(p.module)} for p in PACKAGES]
    programs = [{"program": name, "used_by": used_by, "hint": hint, "installed": shutil.which(name) is not None}
                for name, used_by, hint in PROGRAMS]
    return {"python": sys.executable, "packages": packages, "programs": programs,
            "missing": [p["module"] for p in packages if not p["installed"]]}


def missing(kinds: Iterable[str] = ("standard",)) -> list[Package]:
    kinds = set(kinds)
    return [p for p in PACKAGES if p.kind in kinds and p.pip and not is_installed(p.module)]


_PEP440 = re.compile(r"(\d+!)?\d+(\.\d+)*((a|b|rc)\d+)?(\.post\d+)?(\.dev\d+)?(\+[A-Za-z0-9]+([.][A-Za-z0-9]+)*)?")


def _installed_pins() -> str:
    """Every distribution that is there, at the version it has: with these as constraints pip only adds. Without them
    a new package may pull a newer numpy under a program that was built for the one that is installed."""
    from importlib import metadata

    pins: dict[str, str] = {}
    for dist in metadata.distributions():                      # in the order of sys.path
        name, version = dist.metadata["Name"] if dist.metadata else None, dist.version
        # Only versions every pip reads (PEP 440): a system package like "0.1.43ubuntu1" would make pip refuse the
        # whole file, and with it every install.
        if name and version and all(c.isalnum() or c in "._-" for c in name) and _PEP440.fullmatch(version):
            # A package may be there twice (the environment's own and the system's): the first is the one imported.
            pins.setdefault(name.lower().replace("_", "-").replace(".", "-"), f"{name}=={version}")
    return "\n".join(sorted(pins.values())) + "\n"


def _pip(requirements: list[str], say: Callable[[str], None]) -> bool:
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".txt", prefix="pyontrust-keep-", delete=False, encoding="utf-8") as kept:
        kept.write(_installed_pins())
    try:
        return _run_pip(requirements, kept.name, say)
    finally:
        try:
            os.unlink(kept.name)
        except OSError:
            pass


def _run_pip(requirements: list[str], constraints: str, say: Callable[[str], None]) -> bool:
    # --only-binary: a package without a wheel for this computer is not compiled for half an hour while the program
    # does not start; it fails, and the tool that needs it says so.
    command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--retries", "1",
               "--timeout", "15", "--only-binary", ":all:", "--constraint", constraints, *requirements]
    say("$ pip install " + " ".join(requirements) + "   (what is installed stays as it is)")
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace")
    except OSError as error:
        say(f"pip could not be run: {error}")
        return False
    import threading
    late = threading.Timer(INSTALL_DEADLINE_S, process.kill)
    late.daemon = True
    late.start()
    try:
        for line in process.stdout or []:
            line = line.rstrip()
            if line and not line.lstrip().startswith(("Requirement already satisfied", "Downloading", "Using cached", "━", "Preparing",
                                                       "Installing build", "Getting requirements")):
                say(line)
        code = process.wait()
    finally:
        late.cancel()
    if code < 0:
        say(f"pip did not finish within {INSTALL_DEADLINE_S // 60} minutes and was ended")
    return code == 0


class _OneAtATime:
    """Two programs that start together (the Lab's bench and a gateway of one's own) must not both write into the same
    site-packages: a lock file, held for the install. Where no lock can be had, the install goes on without one."""

    def __enter__(self) -> "_OneAtATime":
        self.handle = None
        try:
            import fcntl
            folder = _cache_dir()
            folder.mkdir(parents=True, exist_ok=True)
            self.handle = open(folder / "install.lock", "w")       # noqa: SIM115 - held until __exit__
            fcntl.flock(self.handle, fcntl.LOCK_EX)
        except (ImportError, OSError):
            pass
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.handle is not None:
            try:
                self.handle.close()
            except OSError:
                pass


def install(packages: Iterable[Package], say: Callable[[str], None] = print) -> dict[str, list[str]]:
    """Install these into the Python that runs. All at once; if that fails, one by one, so one package that cannot be
    had does not keep the others out. Returns the modules that are there now and those that are still missing."""
    wanted = [p for p in packages if p.pip]
    if not wanted:
        return {"installed": [], "failed": []}
    if getattr(sys, "frozen", False):
        say("This is a packaged program: its Python cannot take packages. They belong into the package itself.")
        return {"installed": [], "failed": [p.module for p in wanted]}
    if not is_installed("pip"):
        say("This Python has no pip, so nothing can be installed: python -m ensurepip, or install the packages yourself.")
        return {"installed": [], "failed": [p.module for p in wanted]}
    with _OneAtATime():
        importlib.invalidate_caches()
        wanted = [p for p in wanted if not is_installed(p.module)]          # another program may have done it meanwhile
        if wanted and not _pip([p.pip for p in wanted], say) and len(wanted) > 1:
            say("Not all of them could be installed together: one by one now.")
            for package in wanted:
                importlib.invalidate_caches()
                if not is_installed(package.module):
                    _pip([package.pip], say)
    importlib.invalidate_caches()
    done = [p.module for p in wanted if is_installed(p.module)]
    return {"installed": done, "failed": [p.module for p in wanted if p.module not in done]}


def _failed_lately(modules: list[str]) -> bool:
    try:
        kept = json.loads(_STAMP.read_text(encoding="utf-8"))
        return (kept.get("python") == sys.executable and sorted(kept.get("failed", [])) == sorted(modules)
                and time.time() - float(kept.get("time", 0)) < RETRY_AFTER_S)
    except (OSError, ValueError, TypeError):
        return False


def ensure(say: Callable[[str], None] = print, kinds: Iterable[str] = ("standard",), force: bool = False) -> dict[str, list[str]]:
    """At the start of the program: install what is missing, tell what could not be. Never raises: a tool without its
    package still says so itself, and the others work."""
    try:
        lacking = missing(kinds)
        if not lacking:
            return {"installed": [], "failed": []}
        names = [p.module for p in lacking]
        if not force and _failed_lately(names):
            say(f"[deps] still missing: {', '.join(names)}. The last try failed less than {RETRY_AFTER_S // 3600} h ago; "
                f"python -m pyontrust.deps --install tries again.")
            return {"installed": [], "failed": names}
        say(f"[deps] installing {len(lacking)} missing package(s) into {sys.executable}: {', '.join(p.pip for p in lacking)}")
        began = time.time()
        result = install(lacking, say=lambda line: say(f"[deps] {line}"))
        if result["installed"]:
            say(f"[deps] installed {', '.join(result['installed'])} in {time.time() - began:.0f} s")
        try:
            if result["failed"]:
                say(f"[deps] could not install {', '.join(result['failed'])}: the tools that need them say so when opened")
                _STAMP.parent.mkdir(parents=True, exist_ok=True)
                _STAMP.write_text(json.dumps({"python": sys.executable, "failed": result["failed"], "time": time.time()}),
                                  encoding="utf-8")
            elif _STAMP.exists():
                _STAMP.unlink()
        except OSError:
            pass
        return result
    except Exception as error:  # noqa: BLE001 - the program starts whatever happens here
        say(f"[deps] the check of the packages failed: {error}")
        return {"installed": [], "failed": []}


def _print(data: dict[str, Any]) -> None:
    print(f"Python: {data['python']}\n")
    for kind, title in (("standard", "Standard (installed at start)"), ("hardware", "For a device or an agent (--all)"),
                        ("manual", "Not for pip")):
        print(title)
        for p in data["packages"]:
            if p["kind"] == kind:
                state = "ok     " if p["installed"] else "MISSING"
                print(f"  {state} {p['module']:<12} {p['used_by']}")
                if not p["installed"]:
                    print(f"          -> {p['hint'] or 'pip install ' + chr(34) + p['pip'] + chr(34)}")
        print()
    print("Programs of the system")
    for p in data["programs"]:
        print(f"  {'ok     ' if p['installed'] else 'MISSING'} {p['program']:<12} {p['used_by']}")
        if not p["installed"]:
            print(f"          -> {p['hint']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pyontrust.deps", description="What pyontrust needs, and its installation")
    parser.add_argument("--install", action="store_true", help="install the missing standard packages into this Python")
    parser.add_argument("--all", action="store_true", help="with --install: the hardware packages as well")
    parser.add_argument("--json", action="store_true", help="print the list as JSON")
    parser.add_argument("packages", nargs="*", help="with --install: only these (by the name they are imported under)")
    args = parser.parse_args(argv)
    if (args.all or args.packages) and not args.install:
        parser.error("--all and package names belong to --install")
    if args.install:
        if args.packages:
            unknown = sorted(set(args.packages) - {p.module for p in PACKAGES})
            if unknown:
                parser.error(f"not known: {', '.join(unknown)}")
            lacking = [p for p in PACKAGES if p.module in args.packages and not is_installed(p.module)]
            manual = [p for p in lacking if not p.pip]
            for package in manual:
                print(f"{package.module}: {package.hint}")
            result = install(lacking)
            result["failed"] += [p.module for p in manual]                      # still missing: the exit code says so
        else:
            result = ensure(kinds=("standard", "hardware") if args.all else ("standard",), force=True)
        if not args.json:
            print()
    data = report()
    print(json.dumps(data, indent=2)) if args.json else _print(data)
    return 1 if args.install and result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
