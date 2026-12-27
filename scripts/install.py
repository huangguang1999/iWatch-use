#!/usr/bin/env python3
"""Register iWatch-use with Claude Code and/or Codex. This never touches the watch."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
NAME = "iwatch_use"
PLUGIN = "iwatch-use@iwatch-use-local"
PLUGIN_FILES = ("server/iwatch_use.py", "server/mcp_stdio.py", "server/direct_device.py", "server/errors.py", "runner", "skills",
                "assets/icon.svg", ".codex-plugin", "README.md", "README.en.md", "LICENSE", "THIRD_PARTY_NOTICES.md")


def stage(destination):
    """Copy only what the Codex plugin needs; its .mcp.json is generated so the repository root has no broken one."""
    shutil.rmtree(destination, ignore_errors=True)
    for name in PLUGIN_FILES:
        source, target = ROOT / name, destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
        else:
            shutil.copy2(source, target)
    server = {"type": "stdio", "command": "python3", "args": ["${PLUGIN_ROOT}/server/iwatch_use.py"], "cwd": "${PLUGIN_ROOT}"}
    (destination / ".mcp.json").write_text(json.dumps({"mcpServers": {NAME: server}}, indent=2) + "\n")
    return destination


def run(*command):
    # From the home directory, so a project-level MCP configuration cannot shadow the user's own.
    return subprocess.run(command, cwd=str(Path.home()), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)


def must(*command):
    result = run(*command)
    if result.returncode:
        raise SystemExit("Failed: %s\n%s" % (" ".join(command), (result.stderr or result.stdout).strip()))
    return result.stdout


def register(cli, server, *scope):
    existing = run(cli, "mcp", "get", NAME)
    if existing.returncode == 0:
        if "server/iwatch_use.py" not in existing.stdout:
            raise SystemExit("%s already has an unrelated MCP server named %s; it was left unchanged." % (Path(cli).name, NAME))
        must(cli, "mcp", "remove", *scope, NAME)
    must(cli, "mcp", "add", *scope, NAME, "--", sys.executable, str(server))


def install_claude(cli):
    register(cli, ROOT / "server/iwatch_use.py", "--scope", "user")
    skill = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser() / "skills/iwatch-use"
    if skill.exists() and "name: iwatch-use" not in (skill / "SKILL.md").read_text():
        raise SystemExit("%s holds something else; it was left unchanged." % skill)
    shutil.rmtree(skill, ignore_errors=True)
    shutil.copytree(ROOT / "skills/iwatch-use", skill)


def install_codex(cli):
    stage(ROOT / "dist/iwatch-use")
    must(cli, "plugin", "marketplace", "add", str(ROOT), "--json")
    installed = json.loads(must(cli, "plugin", "add", PLUGIN, "--json"))
    register(cli, Path(installed["installedPath"]).resolve(strict=True) / "server/iwatch_use.py")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=("claude", "codex"), help="default: every client found on this Mac")
    arguments = parser.parse_args()
    clients = {"claude": install_claude, "codex": install_codex}
    found = {name: shutil.which(name) for name in clients if arguments.client in (None, name) and shutil.which(name)}
    if not found:
        server = {NAME: {"command": sys.executable, "args": [str(ROOT / "server/iwatch_use.py")]}}
        raise SystemExit("No Claude Code or Codex CLI found. Add this to your MCP client:\n" + json.dumps({"mcpServers": server}, indent=2))
    for name, cli in found.items():
        clients[name](cli)
        print("Installed for " + name + ".")
    print("Open a new chat, then ask it to set up your Apple Watch with iWatch-use.")


if __name__ == "__main__":
    main()
