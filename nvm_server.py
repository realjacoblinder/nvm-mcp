#!/usr/bin/env python3
"""
nvm_server.py — NVM MCP Server for Antigravity

Exposes NVM as a set of MCP tools so Antigravity agents can:
  - List and install Node.js versions
  - Switch the active version for the session
  - Run node / npm / npx through any installed version

Because NVM is a shell function (not a binary), every command sources
~/.nvm/nvm.sh via bash before running. No PATH modification is needed.
"""

import asyncio
import os
import subprocess
from pathlib import Path

import mcp.server.stdio
import mcp.types as types
from mcp.server.lowlevel import Server
from mcp.server.models import InitializationOptions
from mcp.server.lowlevel import NotificationOptions

# ── NVM location ──────────────────────────────────────────────────────────────
NVM_DIR = os.environ.get("NVM_DIR", str(Path.home() / ".nvm"))
NVM_SCRIPT = os.path.join(NVM_DIR, "nvm.sh")

# ── Session state: persists across tool calls within one agent session ─────────
_active_version: str | None = None  # set by nvm_use; used by node/npm/npx

# ── Shell helper ──────────────────────────────────────────────────────────────

def _shell(cmd: str, cwd: str | None = None, timeout: int = 120) -> dict:
    """Source nvm.sh then run cmd in bash. Returns returncode/stdout/stderr."""
    full = f'. "{NVM_SCRIPT}" && {cmd}'
    try:
        r = subprocess.run(
            full,
            shell=True,
            executable="/bin/bash",
            capture_output=True,
            text=True,
            cwd=cwd or None,
            timeout=timeout,
            env={**os.environ, "NVM_DIR": NVM_DIR, "HOME": str(Path.home())},
        )
        return {"rc": r.returncode, "out": r.stdout.strip(), "err": r.stderr.strip()}
    except subprocess.TimeoutExpired:
        return {"rc": -1, "out": "", "err": f"Timed out after {timeout}s"}
    except Exception as exc:
        return {"rc": -1, "out": "", "err": str(exc)}


def _version_prefix(version: str | None) -> str:
    """Return 'nvm use <v> --silent && ' if a version is requested."""
    v = version or _active_version
    if v:
        return f'nvm use "{v}" --silent && '
    return ""


def _ok(text: str) -> list[types.TextContent]:
    return [types.TextContent(type="text", text=text)]


def _nvm_missing() -> list[types.TextContent]:
    return _ok(
        f"ERROR: nvm.sh not found at {NVM_SCRIPT}.\n"
        "Make sure NVM is installed (https://github.com/nvm-sh/nvm) or set "
        "the NVM_DIR environment variable in your mcp_config.json."
    )


# ── Server definition ─────────────────────────────────────────────────────────
server = Server("nvm-manager")

TOOLS = [
    types.Tool(
        name="nvm_list",
        description=(
            "List all locally installed Node.js versions. "
            "Shows the currently active version and any aliases."
        ),
        inputSchema={"type": "object", "properties": {}},
    ),
    types.Tool(
        name="nvm_list_remote",
        description=(
            "List Node.js versions available to download and install. "
            "Use filter='lts' for LTS-only, a major version like '22' to narrow results, "
            "or leave empty for all available versions (long list)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "filter": {
                    "type": "string",
                    "description": (
                        "Optional: 'lts', a major version number like '20' or '22', "
                        "or a named LTS like 'lts/iron'. Leave empty for all versions."
                    ),
                }
            },
        },
    ),
    types.Tool(
        name="nvm_install",
        description=(
            "Install a Node.js version using NVM. "
            "Accepts exact versions ('18.20.0'), major shortcuts ('20'), "
            "'lts' for the latest LTS, or named LTS aliases ('lts/iron')."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "version": {
                    "type": "string",
                    "description": "Version spec to install, e.g. '22', 'lts', '20.11.0', 'lts/iron'.",
                }
            },
            "required": ["version"],
        },
    ),
    types.Tool(
        name="nvm_use",
        description=(
            "Switch the active Node.js version for this session. "
            "All subsequent node/npm/npx calls will use this version "
            "unless a per-call override is provided."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "version": {
                    "type": "string",
                    "description": "Version to activate: '22', '20.11.0', 'lts', 'default', 'system', etc.",
                }
            },
            "required": ["version"],
        },
    ),
    types.Tool(
        name="nvm_current",
        description="Show which Node.js version is currently active in this session.",
        inputSchema={"type": "object", "properties": {}},
    ),
    types.Tool(
        name="nvm_alias",
        description=(
            "Create or update an NVM alias. "
            "Most commonly used to update the 'default' alias so new shells "
            "and agent sessions start on the right version."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "alias": {
                    "type": "string",
                    "description": "Alias name, e.g. 'default'.",
                },
                "version": {
                    "type": "string",
                    "description": "Version to point the alias at, e.g. '22'.",
                },
            },
            "required": ["alias", "version"],
        },
    ),
    types.Tool(
        name="node_run",
        description=(
            "Run the `node` binary with the session-active (or a specified) NVM version. "
            "Use this for running scripts, checking the version, etc."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "args": {
                    "type": "string",
                    "description": "Arguments for node, e.g. '--version' or 'index.js --port 3000'.",
                },
                "version": {
                    "type": "string",
                    "description": "Override version for this call only (optional).",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory (optional).",
                },
            },
            "required": ["args"],
        },
    ),
    types.Tool(
        name="npm_run",
        description=(
            "Run the `npm` binary with the session-active (or a specified) NVM version. "
            "Use for install, ci, run, publish, etc."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "args": {
                    "type": "string",
                    "description": "Arguments for npm, e.g. 'install', 'run build', 'install express --save'.",
                },
                "version": {
                    "type": "string",
                    "description": "Override version for this call only (optional).",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory (optional).",
                },
            },
            "required": ["args"],
        },
    ),
    types.Tool(
        name="npx_run",
        description=(
            "Run the `npx` binary with the session-active (or a specified) NVM version. "
            "Use to execute package binaries without a global install."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "args": {
                    "type": "string",
                    "description": "Arguments for npx, e.g. 'create-react-app my-app' or 'ts-node script.ts'.",
                },
                "version": {
                    "type": "string",
                    "description": "Override version for this call only (optional).",
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory (optional).",
                },
            },
            "required": ["args"],
        },
    ),
]


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return TOOLS


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    global _active_version

    if not Path(NVM_SCRIPT).exists():
        return _nvm_missing()

    # ── nvm_list ──────────────────────────────────────────────────────────────
    if name == "nvm_list":
        r = _shell("nvm ls")
        if r["rc"] != 0:
            return _ok(f"Error:\n{r['err']}")
        return _ok(r["out"] or "(no versions installed)")

    # ── nvm_list_remote ───────────────────────────────────────────────────────
    elif name == "nvm_list_remote":
        f = (arguments.get("filter") or "").strip()
        cmd = f"nvm ls-remote {f}" if f else "nvm ls-remote"
        r = _shell(cmd, timeout=90)
        if r["rc"] != 0:
            return _ok(f"Error fetching remote versions:\n{r['err']}")
        lines = r["out"].splitlines()
        if len(lines) > 80:
            lines = ["(truncated — showing latest 80 lines)", "..."] + lines[-80:]
        return _ok("\n".join(lines))

    # ── nvm_install ───────────────────────────────────────────────────────────
    elif name == "nvm_install":
        version = arguments["version"].strip()
        r = _shell(f"nvm install {version}", timeout=300)
        combined = "\n".join(x for x in [r["out"], r["err"]] if x)
        if r["rc"] != 0:
            return _ok(f"Installation failed (exit {r['rc']}):\n{combined}")
        return _ok(f"Installation succeeded:\n{combined}")

    # ── nvm_use ───────────────────────────────────────────────────────────────
    elif name == "nvm_use":
        version = arguments["version"].strip()
        # Verify it actually works and report the resolved version
        r = _shell(f'nvm use "{version}" && node --version && npm --version')
        combined = "\n".join(x for x in [r["out"], r["err"]] if x)
        if r["rc"] != 0:
            return _ok(
                f"Could not switch to '{version}':\n{combined}\n\n"
                "Tip: run nvm_install first if this version isn't installed."
            )
        _active_version = version
        return _ok(
            f"Active version set to: {version}\n"
            f"node / npm versions:\n{combined}"
        )

    # ── nvm_current ───────────────────────────────────────────────────────────
    elif name == "nvm_current":
        if _active_version:
            r = _shell(
                f'nvm use "{_active_version}" --silent && node --version && npm --version'
            )
            return _ok(
                f"Session version: {_active_version}\n"
                f"Resolved:\n{r['out']}"
            )
        r = _shell("nvm current && node --version && npm --version")
        return _ok(
            f"No version set in this session (using NVM default):\n{r['out']}"
        )

    # ── nvm_alias ─────────────────────────────────────────────────────────────
    elif name == "nvm_alias":
        alias = arguments["alias"].strip()
        version = arguments["version"].strip()
        r = _shell(f'nvm alias "{alias}" "{version}"')
        combined = "\n".join(x for x in [r["out"], r["err"]] if x)
        if r["rc"] != 0:
            return _ok(f"Could not set alias '{alias}' → '{version}':\n{combined}")
        return _ok(f"Alias set: {alias} → {version}\n{combined}")

    # ── node_run / npm_run / npx_run ──────────────────────────────────────────
    elif name in ("node_run", "npm_run", "npx_run"):
        binary = {"node_run": "node", "npm_run": "npm", "npx_run": "npx"}[name]
        args = arguments["args"]
        version = (arguments.get("version") or "").strip() or None
        cwd = (arguments.get("cwd") or "").strip() or None

        cmd = f"{_version_prefix(version)}{binary} {args}"
        r = _shell(cmd, cwd=cwd)

        parts = []
        if r["out"]:
            parts.append(r["out"])
        if r["err"]:
            parts.append(f"[stderr]\n{r['err']}")
        if r["rc"] != 0:
            parts.insert(0, f"Exit code: {r['rc']}")

        return _ok("\n".join(parts) if parts else "(no output)")

    else:
        return _ok(f"Unknown tool: {name}")


# ── Entry point ───────────────────────────────────────────────────────────────
async def main() -> None:
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            InitializationOptions(
                server_name="nvm-manager",
                server_version="1.0.0",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(),
                    experimental_capabilities={},
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
