#!/usr/bin/env python3
"""Check Python 3.9 syntax, versions, the staged plugin and the bundled Xcode project without touching any device."""
import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from install import NAME, stage

ROOT = Path(__file__).resolve().parents[1]


def main():
    for directory in ("server", "scripts", "tests"):
        for path in (ROOT / directory).glob("*.py"):
            ast.parse(path.read_text(), filename=str(path), feature_version=(3, 9))
    version = json.loads((ROOT / ".codex-plugin/plugin.json").read_text())["version"]
    project = (ROOT / "runner/IWatchUse.xcodeproj/project.pbxproj").read_text()
    assert '\nVERSION = "%s"\n' % version in (ROOT / "server/mcp_stdio.py").read_text(), "Version mismatch: mcp_stdio.py"
    assert 'MARKETING_VERSION: "%s"' % version in (ROOT / "runner/project.yml").read_text(), "Version mismatch: project.yml"
    stale = [path.name for path in (ROOT / "runner").glob("*/*.swift") if "/* %s in Sources */" % path.name not in project]
    assert "MARKETING_VERSION = %s;" % version in project and not stale, "Run `xcodegen generate` in runner/: the bundled project is out of date. %s" % stale
    marketplace = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    assert marketplace["plugins"][0]["source"]["path"] == "./dist/iwatch-use"
    with tempfile.TemporaryDirectory() as directory:
        plugin = stage(Path(directory) / "iwatch-use")
        assert NAME in json.loads((plugin / ".mcp.json").read_text())["mcpServers"]
        assert (plugin / "runner/IWatchUse.xcodeproj/project.pbxproj").is_file()
        subprocess.run([sys.executable, str(plugin / "server/iwatch_use.py"), "--help"], check=True, stdout=subprocess.DEVNULL)
    print("PASS: Python 3.9 syntax, versions, Xcode project, standalone plugin.")


if __name__ == "__main__":
    main()
