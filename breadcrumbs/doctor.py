"""Read-only capability report for troubleshooting.

Every field is a measured fact about this machine, never a guess about why
something is missing. The report is meant to be pasted into an issue, so it
must not carry pairing tokens, page titles, URLs, project paths, process
command lines or stored session content.
"""

from __future__ import annotations

import http.client
import json
import re
import os
import platform
import shutil
import socket
import sys
from pathlib import Path
from typing import Any

from .config import Settings, data_dir

SCHEMA_VERSION = 1

# The bridge listens on localhost only; a diagnostic must never wait on it.
PROBE_TIMEOUT_SECONDS = 0.5

CAPTURE_SUPPORTED = "supported"
CAPTURE_UNSUPPORTED = "unsupported-platform"
CAPTURE_DISABLED = "disabled-in-settings"
CAPTURE_MISSING_TOOL = "missing-helper"

EXTENSION_CONNECTED = "connected"
EXTENSION_DISCONNECTED = "disconnected"
EXTENSION_NOT_INSTALLED = "not-installed"
EXTENSION_STALE = "stale-build"


def capture_backend(settings: Settings) -> dict[str, str]:
    """Which native capture backend this machine can actually run.

    Mirrors the selection in activity.create_source / native_source, but
    reports the reason instead of returning a source object.
    """
    if settings.activity_source == "off":
        return {"status": CAPTURE_DISABLED, "backend": "none", "detail": "tracking is off in settings"}
    system = platform.system()
    if system == "Windows":
        return {"status": CAPTURE_SUPPORTED, "backend": "windows", "detail": "Win32 foreground window"}
    if os.environ.get("XDG_SESSION_TYPE") == "wayland" or os.environ.get("WAYLAND_DISPLAY"):
        return {
            "status": CAPTURE_UNSUPPORTED,
            "backend": "none",
            "detail": "Wayland session; compositor capture is not implemented",
        }
    if system == "Linux" and os.environ.get("DISPLAY"):
        if shutil.which("xprop"):
            return {"status": CAPTURE_SUPPORTED, "backend": "x11", "detail": "X11 foreground window via xprop"}
        return {
            "status": CAPTURE_MISSING_TOOL,
            "backend": "none",
            "detail": "X11 session without xprop; install x11-utils",
        }
    if system == "Darwin":
        return {
            "status": CAPTURE_UNSUPPORTED,
            "backend": "none",
            "detail": "macOS foreground capture is not implemented",
        }
    return {"status": CAPTURE_UNSUPPORTED, "backend": "none", "detail": f"{system or 'unknown OS'} has no backend"}


def bridge_reachable(port: int) -> bool:
    """Whether something is listening on the bridge port.

    A connect attempt only: no token is sent and no state is read.
    """
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=PROBE_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


def _manifest_version(path: Path) -> str | None:
    try:
        value = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = value.get("version")
    return str(version) if version else None


def _pairing(settings: Settings) -> tuple[int, str | None]:
    port = settings.browser_bridge_port
    if type(port) is not int or not 1 <= port <= 65535:
        port = 5643
    try:
        pair = json.loads((data_dir(create=False) / "browser-bridge.json").read_text(encoding="utf-8"))
        if isinstance(pair, dict) and re.fullmatch(r"[a-f0-9]{64}", str(pair.get("token", ""))):
            actual = pair.get("port", port)
            if type(actual) is int and 1 <= actual <= 65535 and isinstance(pair["token"], str):
                return actual, pair["token"]
    except (ValueError, OSError):
        pass
    return port, None


def _diagnostics(port: int, token: str) -> tuple[bool, list[str]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=PROBE_TIMEOUT_SECONDS)
    try:
        conn.request("GET", "/v1/diagnostics", headers={"Authorization": f"Bearer {token}"})
        response = conn.getresponse()
        if response.status == 200:
            data = json.loads(response.read(4096))
            if isinstance(data, dict) and data.get("connected") is True:
                versions = data.get("versions")
                if isinstance(versions, list):
                    return True, [v for v in versions if isinstance(v, str)
                                  and re.fullmatch(r"[0-9]{1,5}(?:[.][0-9]{1,5}){0,3}", v)]
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return False, []


def extension_state(settings: Settings) -> dict[str, Any]:
    port, token = _pairing(settings)
    return _extension_state(port, token)


def _extension_state(port: int, token: str | None) -> dict[str, Any]:
    bundled = _manifest_version(Path(__file__).parent / "assets" / "browser-extension")
    paired = token is not None
    connected, versions = _diagnostics(port, token) if token else (False, [])
    report: dict[str, Any] = {
        "paired": paired,
        "bundled_version": bundled,
        "connected": connected,
        "versions": versions,
    }
    if not paired:
        report["status"] = EXTENSION_NOT_INSTALLED
        report["detail"] = "no pairing file; run 'breadcrumbs browser setup'"
    elif not connected:
        report["status"] = EXTENSION_DISCONNECTED
        report["detail"] = "no live extension connection could be verified"
    elif bundled and any(version != bundled for version in versions):
        report["status"] = EXTENSION_STALE
        report["detail"] = "a connected extension differs from the bundled version"
    else:
        report["status"] = EXTENSION_CONNECTED
        report["detail"] = "an extension is connected to the bridge"
    return report


def build_report(settings: Settings | None = None, *, bridge_port: int | None = None) -> dict[str, Any]:
    settings = settings or Settings.load()
    capture = capture_backend(settings)
    port, token = _pairing(settings)
    if bridge_port is None:
        bridge_port = port
    extension = _extension_state(bridge_port, token if bridge_port == port else None)
    from .updater import current_version

    return {
        "schema_version": SCHEMA_VERSION,
        "breadcrumbs_version": current_version(),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "os": f"{platform.system()} {platform.release()}".strip(),
        "data_dir_exists": data_dir(create=False).is_dir(),
        "capture": capture,
        "bridge": {
            "port": bridge_port,
            "reachable": bridge_reachable(bridge_port),
        },
        "extension": extension,
        "hints": _hints(capture, extension),
    }


def _hints(capture: dict[str, str], extension: dict[str, Any]) -> list[str]:
    hints: list[str] = []
    if capture["status"] == CAPTURE_DISABLED:
        hints.append("Activity capture is off. Turn it on in Settings if you want context recorded.")
    elif capture["status"] == CAPTURE_MISSING_TOOL:
        hints.append("X11 capture needs xprop. Install x11-utils, then run doctor again.")
    elif capture["status"] == CAPTURE_UNSUPPORTED:
        hints.append("Native capture is not available on this platform; the paired extension still supplies page context.")
    if extension["status"] == EXTENSION_NOT_INSTALLED:
        hints.append("Run 'breadcrumbs browser setup' and load the printed folder in Chrome or Edge.")
    elif extension["status"] == EXTENSION_DISCONNECTED:
        hints.append("Open the extension popup, check the address and token, then Pair and Start.")
    return hints


def format_report(report: dict[str, Any]) -> str:
    """Human-readable form of the same data, still safe to paste."""
    lines = [
        f"Breadcrumbs {report['breadcrumbs_version']} on {report['os']} (Python {report['python']})",
        f"Data directory: {'present' if report['data_dir_exists'] else 'missing'}",
        "",
        f"Capture: {report['capture']['status']} ({report['capture']['backend']}) - {report['capture']['detail']}",
        f"Bridge: port {report['bridge']['port']}, {'listening' if report['bridge']['reachable'] else 'not listening'}",
        f"Extension: {report['extension']['status']} - {report['extension']['detail']}",
    ]
    if report["extension"].get("bundled_version"):
        lines.append(f"  Bundled extension version: {report['extension']['bundled_version']}")
    if report["extension"]["versions"]:
        lines.append("  Connected versions: " + ", ".join(report["extension"]["versions"]))
    if report["hints"]:
        lines.append("")
        lines.append("Next steps:")
        lines.extend(f"  - {hint}" for hint in report["hints"])
    return "\n".join(lines)
