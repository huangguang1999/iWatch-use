"""Crop the watch display; expose exact pixel-to-point rounding offsets."""
import math
import os
from pathlib import Path
import subprocess
import uuid

from errors import reject

SIPS = "/usr/bin/sips"


def crop_watch(image, screen, viewport, directory):
    source = Path(image.get("path", ""))
    width, height = image.get("width"), image.get("height")
    if not source.is_file() or not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        reject("screenshot_unavailable", "iPhone-use did not supply a readable screenshot and dimensions.")
    if not os.access(SIPS, os.X_OK):
        reject("crop_unavailable", "Watch screenshot cropping requires macOS sips.")
    scale_x, scale_y = viewport["width"] / width, viewport["height"] / height
    left = max(0, math.floor(screen["x"] / scale_x))
    top = max(0, math.floor(screen["y"] / scale_y))
    right = min(width, math.ceil((screen["x"] + screen["width"]) / scale_x))
    bottom = min(height, math.ceil((screen["y"] + screen["height"]) / scale_y))
    crop_width, crop_height = right - left, bottom - top
    if crop_width <= 0 or crop_height <= 0:
        reject("invalid_crop", "The watch region does not intersect the screenshot.")
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    destination = directory / (uuid.uuid4().hex + ".png")
    try:
        completed = subprocess.run(
            [SIPS, "--cropToHeightWidth", str(crop_height), str(crop_width),
             "--cropOffset", str(top), str(left), "-s", "format", "png",
             str(source), "--out", str(destination)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=10, check=False)
        if completed.returncode != 0 or not destination.is_file():
            reject("screenshot_crop_failed", "sips did not produce a watch screenshot.")
        destination.chmod(0o600)
    except (OSError, subprocess.SubprocessError):
        destination.unlink(missing_ok=True)
        reject("screenshot_crop_failed", "Watch screenshot cropping failed; inspect the full phone image.")
    for old in sorted(directory.glob("*.png"), key=lambda path: path.stat().st_mtime)[:-100]:
        old.unlink(missing_ok=True)
    return {"path": str(destination), "mimeType": "image/png",
            "width": crop_width, "height": crop_height,
            "pixel_to_point": [scale_x, scale_y],
            "point_offset": [left * scale_x - screen["x"], top * scale_y - screen["y"]],
            "coordinate_space": "watch display points"}
