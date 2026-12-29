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
SERVER = ROOT / "server/iwatch_use.py"
NAME = "iwatch_use"
CLIENTS = {"claude": ("Claude Code", ("--scope", "user")), "codex": ("Codex", ())}


class Failed(Exception):
    pass


def python():
    """Prefer the system Python: a virtual environment or a Homebrew upgrade would break the registration later."""
    system = "/usr/bin/python3"
    return system if run(system, "-c", "import sys; sys.exit(sys.version_info < (3, 9))").returncode == 0 else sys.executable


def run(*command):
    # From the home directory, so a project-level MCP configuration cannot shadow the user's own.
    return subprocess.run(command, cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)


def must(*command):
    result = run(*command)
    if result.returncode:
        raise Failed("%s\n%s" % (" ".join(command), (result.stderr or result.stdout).strip()))


def skill_folder(client):
    """Where this client looks for the user's own skills."""
    home = (os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude") if client == "claude" else "~/.agents"
    return Path(home).expanduser() / "skills/iwatch-use"


def change(client, cli, remove):
    scope, skill = CLIENTS[client][1], skill_folder(client)
    existing, manifest = run(cli, "mcp", "get", NAME), skill / "SKILL.md"
    if existing.returncode == 0 and "server/iwatch_use.py" not in existing.stdout:
        raise Failed("there is already an unrelated MCP server named %s; it was left unchanged." % NAME)
    if skill.exists() and not (manifest.is_file() and "name: iwatch-use" in manifest.read_text()):
        raise Failed("%s holds something else; it was left unchanged." % skill)
    if client == "codex":  # Until 0.3 this was a plugin. Removing one that is not there does nothing.
        run(cli, "plugin", "remove", "iwatch-use@iwatch-use-local")
        run(cli, "plugin", "marketplace", "remove", "iwatch-use-local")
    if existing.returncode == 0:
        must(cli, "mcp", "remove", *scope, NAME)
    shutil.rmtree(skill, ignore_errors=True)
    if not remove:
        must(cli, "mcp", "add", *scope, NAME, "--", python(), str(SERVER))
        shutil.copytree(ROOT / "skills/iwatch-use", skill)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", choices=CLIENTS, help="default: every client found on this Mac")
    parser.add_argument("--uninstall", action="store_true", help="remove the registration and skill")
    arguments = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("iWatch-use needs a Mac with Xcode.")
    wanted = [arguments.client] if arguments.client else list(CLIENTS)
    found = {client: shutil.which(client) for client in wanted if shutil.which(client)}
    if not found:
        server = {"mcpServers": {NAME: {"command": python(), "args": [str(SERVER)]}}}
        raise SystemExit("No %s CLI found. Add this to your MCP client:\n%s" % (" or ".join(CLIENTS[client][0] for client in wanted), json.dumps(server, indent=2)))
    failed = 0
    for client, cli in found.items():
        try:
            change(client, cli, arguments.uninstall)
            print("%s: %s." % (CLIENTS[client][0], "removed" if arguments.uninstall else "installed"))
        except (Failed, OSError) as error:
            failed += 1
            print("%s: failed: %s" % (CLIENTS[client][0], error), file=sys.stderr)
    if arguments.uninstall:
        print("Two apps may remain on the watch: iWatch-use and IWatchUseRunner-Runner. Settings and screenshots remain in ~/.local/share/iwatch-use.")
    elif failed < len(found):
        if run("xcodebuild", "-version").returncode:
            print("Next, install the full Xcode from the App Store and open it once; iWatch-use needs it to reach the watch.")
        print("Keep this folder: %s\nOpen a new chat, then ask it to set up your Apple Watch with iWatch-use." % ROOT)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
