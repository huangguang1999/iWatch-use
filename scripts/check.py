#!/usr/bin/env python3
"""Check metadata, Python 3.9 syntax, the staged plugin and the pinned dependency without touching any device."""
import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from install import NAME, stage

ROOT = Path(__file__).resolve().parents[1]
PIN = "66385cc35076d18ac8bbbbf3b6794362d0c74ca9"


def main():
    for directory in ("server", "scripts", "tests"):
        for path in (ROOT / directory).glob("*.py"):
            ast.parse(path.read_text(), filename=str(path), feature_version=(3, 9))
    version = json.loads((ROOT / ".codex-plugin/plugin.json").read_text())["version"]
    assert '\nVERSION = "%s"\n' % version in (ROOT / "server/mcp_stdio.py").read_text(), "Version mismatch: mcp_stdio.py"
    assert 'MARKETING_VERSION: "%s"' % version in (ROOT / "runner/project.yml").read_text(), "Version mismatch: project.yml"
    marketplace = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    assert marketplace["plugins"][0]["source"]["path"] == "./dist/iwatch-use"
    with tempfile.TemporaryDirectory() as directory:
        plugin = stage(Path(directory) / "iwatch-use")
        assert NAME in json.loads((plugin / ".mcp.json").read_text())["mcpServers"]
        # The staged copy must run on its own: no submodule, no mirroring files.
        subprocess.run([sys.executable, str(plugin / "server/iwatch_use.py"), "--help"], check=True, stdout=subprocess.DEVNULL)
    pinned = subprocess.run(["git", "ls-tree", "HEAD", "vendor/iphone-use"], cwd=str(ROOT), capture_output=True, text=True, check=True).stdout
    assert PIN in pinned, "Unexpected upstream revision: " + pinned
    print("PASS: Python 3.9 syntax, versions, standalone plugin, pinned dependency.")


if __name__ == "__main__":
    main()
