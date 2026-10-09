#!/usr/bin/env python3
"""Install the local Codex plugin and MCP, without installing phone software."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if not (root / "vendor/iphone-use/server/iphone_use.py").is_file():
        raise SystemExit("Run git submodule update --init --recursive first.")
    codex = shutil.which("codex") or "codex"
    plan = [[sys.executable, str(root / "scripts/package.py"), "--stage-only"],
            [codex, "plugin", "marketplace", "add", str(root), "--json"],
            [codex, "plugin", "add", "iwatch-use@iwatch-use-local", "--json"]]
    registration = [codex, "mcp", "add", "iwatch_use", "--", sys.executable, "<installedPath>/server/iwatch_use.py"]
    if arguments.dry_run:
        print(json.dumps({"commands": plan, "registration_template": registration,
                          "changes": "installs iwatch-use skills/plugin and registers iwatch_use; no device install"}, ensure_ascii=False))
        return
    if not shutil.which("codex"):
        raise SystemExit("Codex CLI is missing; use .mcp.json in another MCP client.")
    existing = subprocess.run(["codex", "mcp", "get", "iwatch_use", "--json"], capture_output=True, text=True, check=False)
    if existing.returncode == 0:
        transport = json.loads(existing.stdout).get("transport", {})
        registered = transport.get("args", [])
        parts = Path(registered[0]).parts if len(registered) == 1 and isinstance(registered[0], str) else ()
        owned_cache = any(parts[index:index + 3] == ("cache", "iwatch-use-local", "iwatch-use") for index in range(len(parts) - 2))
        if registered != [str(root / "server/iwatch_use.py")] and not (owned_cache and parts[-2:] == ("server", "iwatch_use.py")):
            raise SystemExit("An unrelated iwatch_use registration exists; preserved it. Choose another name manually.")
    subprocess.run(plan[0], check=True)
    subprocess.run(plan[1], check=True)
    installed = subprocess.run(plan[2], capture_output=True, text=True, check=True)
    result = json.loads(installed.stdout)
    if result.get("pluginId") != "iwatch-use@iwatch-use-local":
        raise SystemExit("Unexpected plugin installation result; MCP registration was not changed.")
    server = Path(result["installedPath"]).resolve(strict=True) / "server/iwatch_use.py"
    if not server.is_file():
        raise SystemExit("Installed MCP entrypoint is missing.")
    subprocess.run([*registration[:-1], str(server)], check=True)
    print("Installed iwatch-use. Reconnect/new chat to load wua_ tools and the iwatch-use skill.")


if __name__ == "__main__":
    main()
