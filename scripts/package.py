#!/usr/bin/env python3
"""Generate a self-contained local Codex plugin and source ZIP from pinned source."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import zipfile

PIN = "66385cc35076d18ac8bbbbf3b6794362d0c74ca9"
DIRECTORIES = ("server", "skills", "scripts", "tests", ".codex-plugin", ".agents")
FILES = (".mcp.json", "AGENTS.md", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "VALIDATION.md")


def stage(root):
    dependency = root / "vendor/iphone-use"
    if not (dependency / "server/iphone_use.py").is_file():
        raise SystemExit("Run git submodule update --init --recursive first.")
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=dependency, capture_output=True, text=True, check=True).stdout.strip() if (dependency / ".git").exists() else (dependency / "UPSTREAM_REVISION").read_text().strip()
    if revision != PIN:
        raise SystemExit("Refusing to package an unverified upstream revision.")
    if (dependency / ".git").exists():
        changes = subprocess.run(["git", "status", "--porcelain"], cwd=dependency, capture_output=True, text=True, check=True).stdout.strip()
        if changes:
            raise SystemExit("Refusing to package locally modified upstream source.")
    destination = root / "dist/iwatch-use"
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    ignore = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "node_modules", "dist", ".runtime", "outputs", ".DS_Store", ".env", ".env.*", "*.local.json", "*.mobileprovision", "*.p12", "*.pem")
    for name in DIRECTORIES:
        shutil.copytree(root / name, destination / name, ignore=ignore)
    for name in FILES:
        shutil.copy2(root / name, destination / name)
    shutil.copytree(dependency, destination / "vendor/iphone-use", ignore=ignore)
    (destination / "vendor/iphone-use/UPSTREAM_REVISION").write_text(PIN + "\n")
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-only", action="store_true")
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    destination = stage(root)
    result = {"staged": str(destination)}
    if not arguments.stage_only:
        archive = root / "dist/iwatch-use-0.1.0-source.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for path in sorted(destination.rglob("*")):
                if path.is_file():
                    package.write(path, Path("iwatch-use") / path.relative_to(destination))
        result["archive"] = str(archive)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
