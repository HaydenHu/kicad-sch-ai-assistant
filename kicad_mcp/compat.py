"""KiCad version compatibility layer for the KiCad MCP server.

The KiCad IPC API gained schematic-editor support in KiCad 11. KiCad 10.99 is
the 11.0 preview and includes the ``kicad-cli api-server`` headless mode plus
the schematic RPCs (PlaceSymbolFromLibrary, CreateItems, GetSchematicNetlist,
etc.). KiCad 10.x has no ``api-server`` subcommand at all, so the schematic
MCP cannot work there.

This module answers one question for the rest of the server: *can the
schematic MCP be enabled on this machine?*  It never tries to generate
schematics by parsing/writing files -- that path is intentionally absent.

Public API
----------
``detect() -> KiCadEnv``
    Probe every installed KiCad, return the best usable environment.
``KiCadEnv.mcp_enabled``
    True only when a KiCad with schematic IPC support was found.
``KiCadEnv.disabled_reason``
    Human-readable reason when MCP is disabled (i.e. only KiCad 10 found).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Dict, List, Optional


# KiCad 11 (and its 10.99 preview) is the first release with schematic IPC.
MIN_SCHEMATIC_IPC_MAJOR = 11
# 10.99 is the 11.0 preview: "10.99.x" must be treated as major 11.
PREVIEW_VERSION = (10, 99)


@dataclass
class KiCadInstall:
    """One discovered KiCad installation."""

    root: str
    cli: str
    version_text: str = ""
    version: tuple = (0, 0, 0)          # (major, minor, patch)
    api_server: bool = False            # `kicad-cli api-server` supported
    schematic_ipc: bool = False         # version >= 11 / 10.99

    @property
    def mcp_supported(self) -> bool:
        return self.api_server and self.schematic_ipc


@dataclass
class KiCadEnv:
    """Result of compatibility detection."""

    installs: List[KiCadInstall] = field(default_factory=list)
    selected: Optional[KiCadInstall] = None
    disabled_reason: str = ""

    @property
    def mcp_enabled(self) -> bool:
        return self.selected is not None and self.selected.mcp_supported

    def summary(self) -> Dict:
        return {
            "mcp_enabled": self.mcp_enabled,
            "disabled_reason": self.disabled_reason,
            "selected": (
                {
                    "root": self.selected.root,
                    "cli": self.selected.cli,
                    "version": self.selected.version_text,
                    "api_server": self.selected.api_server,
                    "schematic_ipc": self.selected.schematic_ipc,
                }
                if self.selected
                else None
            ),
            "installs": [
                {
                    "root": i.root,
                    "version": i.version_text,
                    "api_server": i.api_server,
                    "schematic_ipc": i.schematic_ipc,
                    "mcp_supported": i.mcp_supported,
                }
                for i in self.installs
            ],
        }


_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


def parse_version(text: str) -> tuple:
    m = _VERSION_RE.search(text or "")
    if not m:
        return (0, 0, 0)
    major, minor = int(m.group(1)), int(m.group(2))
    patch = int(m.group(3)) if m.group(3) else 0
    # 10.99.x is the 11.0 preview -> normalise to (11, 0, patch)
    if (major, minor) == PREVIEW_VERSION:
        return (MIN_SCHEMATIC_IPC_MAJOR, 0, patch)
    return (major, minor, patch)


def _candidate_cli_paths() -> List[str]:
    """Return likely kicad-cli paths across platforms, best (newest) first."""
    paths: List[str] = []
    env = os.environ.get("KICAD_CLI")
    if env:
        paths.append(env)

    # Windows: KiCad installs under Program Files (and the D: drive setup here).
    for drive in ("C", "D", "E"):
        base = f"{drive}:/Program Files/KiCad"
        if os.path.isdir(base):
            for entry in sorted(os.listdir(base), reverse=True):
                cli = os.path.join(base, entry, "bin", "kicad-cli.exe")
                if os.path.isfile(cli):
                    paths.append(cli)
    if os.name == "nt":
        found = shutil.which("kicad-cli.exe") or shutil.which("kicad-cli")
    else:
        found = shutil.which("kicad-cli")
    if found:
        paths.append(found)

    # macOS
    for p in (
        "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
        "/Applications/KiCad/KiCad 11.app/Contents/MacOS/kicad-cli",
    ):
        if os.path.isfile(p):
            paths.append(p)

    seen, out = set(), []
    for p in paths:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen and os.path.isfile(p):
            seen.add(key)
            out.append(p)
    return out


def _no_window_kwargs() -> dict:
    """kwargs that keep console child processes from flashing a CMD window."""
    kw: dict = {}
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        kw["creationflags"] = flags
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        kw["startupinfo"] = si
    return kw


def _run(cli: str, args: List[str], timeout: float = 15.0) -> str:
    try:
        proc = subprocess.run(
            [cli] + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            **_no_window_kwargs(),
        )
        return (proc.stdout or "") + (proc.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return ""


def _probe(cli: str) -> KiCadInstall:
    root = os.path.dirname(os.path.dirname(cli))
    # A cold 10.99 binary can take a moment; retry the cheap version query.
    ver_text: list[str] = []
    for _ in range(3):
        ver_text = _run(cli, ["version"], timeout=15.0).strip().splitlines()
        if ver_text:
            break
    version_text = ver_text[0] if ver_text else ""
    version = parse_version(version_text)
    # 10.99 `version` is "10.99.0-..."; ensure we captured it.
    # The version command is cheap and reliable. KiCad 11+ (incl. 10.99)
    # always ships the `api-server` subcommand; KiCad 10 does not, so a
    # version-based check is both faster and more stable than spawning
    # `api-server --help` (which can be slow on a cold start).
    version_ge_11 = version >= (MIN_SCHEMATIC_IPC_MAJOR, 0, 0)
    if version_ge_11:
        api_server = True
    else:
        help_text = _run(cli, ["api-server", "--help"], timeout=15.0)
        api_server = "api-server" in help_text.lower() and "--socket" in help_text
    return KiCadInstall(
        root=root,
        cli=cli,
        version_text=version_text or "unknown",
        version=version,
        api_server=api_server,
        schematic_ipc=version >= (MIN_SCHEMATIC_IPC_MAJOR, 0, 0),
    )


def detect() -> KiCadEnv:
    """Detect all KiCad installs and pick the best schematic-capable one."""
    env = KiCadEnv()
    for cli in _candidate_cli_paths():
        env.installs.append(_probe(cli))

    usable = [i for i in env.installs if i.mcp_supported]
    if usable:
        # Prefer the highest version.
        env.selected = max(usable, key=lambda i: i.version)
    elif env.installs:
        best = max(env.installs, key=lambda i: i.version)
        if best.version < (MIN_SCHEMATIC_IPC_MAJOR, 0, 0):
            env.disabled_reason = (
                f"KiCad {best.version_text} detected, but schematic IPC API requires "
                f"KiCad 11 (or 10.99 preview). KiCad 10 has no 'kicad-cli api-server'. "
                f"Please install KiCad 10.99/11 to use the schematic MCP."
            )
        else:
            env.disabled_reason = (
                f"KiCad {best.version_text} has schematic IPC by version, but "
                f"'kicad-cli api-server' was not found/usable."
            )
    else:
        env.disabled_reason = (
            "No KiCad installation found. Set KICAD_CLI to your kicad-cli executable."
        )
    return env


if __name__ == "__main__":
    import json

    print(json.dumps(detect().summary(), indent=2, ensure_ascii=False))
