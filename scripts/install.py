#!/usr/bin/env python3
"""Register iWatch-use with Claude Code and/or Codex, or remove it again. This never touches the watch."""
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


class Failed(Exception):
    pass


def stage(destination):
    """Copy only what the Codex plugin needs; its .mcp.json is generated so the repository root has no broken one."""
    shutil.rmtree(destination, ignore_errors=True)
    for name in PLUGIN_FILES:
        source, target = ROOT / name, destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store", "xcuserdata"))
        else:
            shutil.copy2(source, target)
    server = {"type": "stdio", "command": "python3", "args": ["${PLUGIN_ROOT}/server/iwatch_use.py"], "cwd": "${PLUGIN_ROOT}"}
    (destination / ".mcp.json").write_text(json.dumps({"mcpServers": {NAME: server}}, indent=2) + "\n")
    return destination


def python():
    """Prefer the system Python: a virtual environment or a Homebrew upgrade would break the registration later."""
    system = "/usr/bin/python3"
    probe = subprocess.run([system, "-c", "import sys; sys.exit(sys.version_info < (3, 9))"], stdin=subprocess.DEVNULL, capture_output=True, check=False)
    return system if probe.returncode == 0 else sys.executable


def run(*command):
    # From the home directory, so a project-level MCP configuration cannot shadow the user's own.
    return subprocess.run(command, cwd=str(Path.home()), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)


def must(*command):
    result = run(*command)
    if result.returncode:
        raise Failed("%s\n%s" % (" ".join(command), (result.stderr or result.stdout).strip()))
    return result.stdout


def unregister(cli, *scope):
    existing = run(cli, "mcp", "get", NAME)
    if existing.returncode == 0:
        if "server/iwatch_use.py" not in existing.stdout:
            raise Failed("there is already an unrelated MCP server named %s; it was left unchanged." % NAME)
        must(cli, "mcp", "remove", *scope, NAME)


def register(cli, server, *scope):
    unregister(cli, *scope)
    must(cli, "mcp", "add", *scope, NAME, "--", python(), str(server))


def claude_skill():
    skill = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser() / "skills/iwatch-use"
    manifest = skill / "SKILL.md"
    if skill.exists() and not (manifest.is_file() and "name: iwatch-use" in manifest.read_text()):
        raise Failed("%s holds something else; it was left unchanged." % skill)
    return skill


def claude(cli, remove):
    skill = claude_skill()
    if remove:
        unregister(cli, "--scope", "user")
    else:
        register(cli, ROOT / "server/iwatch_use.py", "--scope", "user")
    shutil.rmtree(skill, ignore_errors=True)
    if not remove:
        shutil.copytree(ROOT / "skills/iwatch-use", skill)


def codex(cli, remove):
    if remove:
        unregister(cli)
        must(cli, "plugin", "remove", PLUGIN)
        marketplace = run(cli, "plugin", "marketplace", "remove", PLUGIN.split("@")[1])
        if marketplace.returncode and "not configured" not in marketplace.stderr:
            raise Failed(marketplace.stderr.strip())
        return
    stage(ROOT / "dist/iwatch-use")
    must(cli, "plugin", "marketplace", "add", str(ROOT), "--json")
    installed = json.loads(must(cli, "plugin", "add", PLUGIN, "--json"))
    register(cli, Path(installed["installedPath"]).resolve(strict=True) / "server/iwatch_use.py")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=("claude", "codex"), help="default: every client found on this Mac")
    parser.add_argument("--uninstall", action="store_true", help="remove the registration, skill and plugin")
    arguments = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("iWatch-use needs a Mac with Xcode.")
    clients = {"claude": ("Claude Code", claude), "codex": ("Codex", codex)}
    found = {key: shutil.which(key) for key in clients if arguments.client in (None, key) and shutil.which(key)}
    if not found:
        server = {NAME: {"command": python(), "args": [str(ROOT / "server/iwatch_use.py")]}}
        raise SystemExit("No %s CLI found. Add this to your MCP client:\n%s" % (" or ".join(clients[key][0] for key in clients if arguments.client in (None, key)), json.dumps({"mcpServers": server}, indent=2)))
    failed = False
    for key, cli in found.items():
        name, change = clients[key]
        try:
            change(cli, arguments.uninstall)
            print("%s: %s." % (name, "removed" if arguments.uninstall else "installed"))
        except (Failed, OSError, ValueError, KeyError) as error:
            failed = True
            print("%s: failed: %s" % (name, error), file=sys.stderr)
    if arguments.uninstall:
        print("Two apps may remain on the watch: iWatch-use and IWatchUseRunner-Runner. Settings and screenshots remain in ~/.local/share/iwatch-use.")
    elif not failed or len(found) > 1:
        xcode = run("xcodebuild", "-version")
        if xcode.returncode:
            print("Next, install the full Xcode from the App Store and open it once; iWatch-use needs it to reach the watch.")
        print("Keep this folder: %s\nOpen a new chat, then ask it to set up your Apple Watch with iWatch-use." % ROOT)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
