#!/usr/bin/env python3
"""Check package metadata, Python syntax and the pinned dependency without device actions."""
import ast
import json
from pathlib import Path
import subprocess
import sys

PIN = "66385cc35076d18ac8bbbbf3b6794362d0c74ca9"


def main():
    root = Path(__file__).resolve().parents[1]
    for directory in ("server", "scripts", "tests"):
        for path in (root / directory).glob("*.py"):
            ast.parse(path.read_text(), filename=str(path), feature_version=(3, 9))
    metadata = json.loads((root / ".codex-plugin/plugin.json").read_text())
    assert metadata["name"] == "iwatch-use" and metadata["version"] == "0.1.0"
    assert (root / metadata["skills"] / "iwatch-use/SKILL.md").is_file()
    manifest = json.loads((root / ".mcp.json").read_text())
    assert manifest["mcpServers"]["iwatch_use"]["args"] == ["${PLUGIN_ROOT}/server/iwatch_use.py"]
    dependency = root / "vendor/iphone-use"
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=dependency, capture_output=True, text=True, check=True).stdout.strip() if (dependency / ".git").exists() else (dependency / "UPSTREAM_REVISION").read_text().strip()
    assert revision == PIN, "Unexpected upstream revision: " + revision
    assert (dependency / "LICENSE").is_file()
    result = subprocess.run([sys.executable, str(root / "scripts/install.py"), "--dry-run"], capture_output=True, text=True, check=True)
    installation = json.loads(result.stdout)
    assert installation["commands"][2][-2] == "iwatch-use@iwatch-use-local"
    assert installation["registration_template"][-1] == "<installedPath>/server/iwatch_use.py"
    marketplace = json.loads((root / ".agents/plugins/marketplace.json").read_text())
    assert marketplace["plugins"][0]["source"]["path"] == "./dist/iwatch-use"
    print("PASS: Python 3.9 syntax, plugin/MCP metadata, pinned MIT dependency, installer dry-run.")


if __name__ == "__main__":
    main()
