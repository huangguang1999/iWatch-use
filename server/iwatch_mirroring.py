#!/usr/bin/env python3
"""Experimental mirroring mode: taps the watch through the paired iPhone's Apple Watch Mirroring."""
import argparse
import json
from pathlib import Path
import sys

from backend import IPhoneBackend
from errors import WatchError
from mcp_stdio import call_tool, json_document, object_schema, serve, string_schema
from watch_controller import WatchController

MODE = string_schema("Watch observation; screenshot is a cropped image.", ("tree", "screenshot", "both"))
POST_MODE = string_schema("Default both: return the next screenshot. none invalidates the observation; observe again before another action.", ("none", "tree", "screenshot", "both"))
SCREEN = object_schema({key: {"type": "number", "minimum": 0 if key in ("x", "y") else 1, "maximum": 10000}
                        for key in ("x", "y", "width", "height")}, ("x", "y", "width", "height"))
SCREEN["description"] = "Actual watch display rectangle in iPhone points, excluding watch case and hardware buttons. Read a fresh full-phone screenshot first."
ACTION_CONTEXT = {"observation_id": string_schema("Latest ID from this running iWatch-use MCP process; expires after 120 seconds."), "observe": POST_MODE}
SCHEMAS = {
    "wua_doctor": object_schema({}),
    "wua_ready": object_schema({"recover": {"type": "boolean", "description": "Default true: allow upstream recovery of its owned WDA runtime. False is for diagnostics or explicit no-restart instructions."}}),
    "wua_open_mirroring": object_schema({}),
    "wua_observe": object_schema({"mode": MODE}),
    "wua_calibrate": object_schema({"screen": SCREEN, "screen_confirmed": {"type": "boolean", "enum": [True], "description": "Caller has inspected the fresh screenshot and confirmed this is the live watch display."},
                                    "crown_label": string_schema("Optional exact label of the mirror Crown Button from the phone tree."),
                                    "side_button_label": string_schema("Optional exact label of the mirror side Button from the phone tree."),
                                    "action_button_label": string_schema("Optional exact label of the Ultra mirror Action Button.")}, ("screen", "screen_confirmed")),
    "wua_tap": object_schema({**ACTION_CONTEXT, "x": {"type": "number", "minimum": 0, "maximum": 10000},
                              "y": {"type": "number", "minimum": 0, "maximum": 10000}}, ("observation_id", "x", "y")),
    "wua_swipe": object_schema({**ACTION_CONTEXT, "direction": string_schema("Finger movement; up usually reveals later rows.", ("up", "down", "left", "right"))}, ("observation_id", "direction")),
    "wua_press_button": object_schema({**ACTION_CONTEXT, "name": string_schema("Mirror button; never an iPhone hardware button.", ("crown", "side", "action"))}, ("observation_id", "name")),
}
DESCRIPTIONS = {
    "wua_doctor": "Diagnose dependencies, current iPhone-use configuration and calibration without installing or starting WDA.",
    "wua_ready": "Initialize the paired iPhone channel and check calibrated Watch Mirroring. Only ready=true permits watch actions; phone_ready=true alone is insufficient.",
    "wua_open_mirroring": "Open Settings > Accessibility > Apple Watch Mirroring using actual visible phone controls. Stops with a screenshot if an entry is absent or ambiguous; does not claim the watch is connected.",
    "wua_observe": "Fresh watch screenshot/controls. Before calibration returns the full paired iPhone. Watch nodes come from iPhone accessibility and may omit watch App internals.",
    "wua_calibrate": "Bind the inspected live watch display rectangle and two distinct mirror buttons to this phone, foreground and viewport. Missing mirror buttons are a blocker; do not invent them.",
    "wua_tap": "Tap once in watch-local points. Guard current phone, mirror buttons and layout under the shared iPhone-use lock. No automatic replay.",
    "wua_swipe": "Swipe once inside the calibrated watch display under the shared device lock. No automatic replay or claim of scroll progress.",
    "wua_press_button": "Tap the mirrored watch Crown/side/Action button once. Crown rotation and long press are not supported.",
}
INSTRUCTIONS = (
    "WUA means Watch Use Agent. Use the paired iPhone's Apple Watch Mirroring (Series 6+, excluding SE). "
    "Read " + str(Path(__file__).resolve().parents[1] / "docs/mirroring.md") + ". Verify the intended paired phone, then wua_ready. "
    "For calibration_required inspect the full-phone screenshot, open mirroring with wua_open_mirroring or iPhone-use, and calibrate the actual display rectangle in iPhone points. "
    "Require real visible mirror Crown and side Button nodes; do not treat an Apple Watch settings title as a connected watch. "
    "Use latest observation_id for each watch action. Image pixel-to-point conversion also includes image.point_offset. "
    "Default action output includes the next screenshot; inspect it to plan the next action and verify the final business result. "
    "Action transport success, phone READY and fixture tests do not prove a real watch task complete. "
    "If uncertain, do not replay. On device, foreground or layout changes, observe and recalibrate. "
    "Authentication and device unlock require the user; pause upstream preview and phone calls until their actual completion response. "
    "The first release lacks Crown rotation, long press, text input, watch bundle launch and simulator support."
)
TOOLS = [{"name": name, "description": DESCRIPTIONS[name], "inputSchema": schema,
          "annotations": {"readOnlyHint": name in ("wua_doctor", "wua_observe"), "idempotentHint": name in ("wua_doctor", "wua_observe"), "openWorldHint": False}}
         for name, schema in SCHEMAS.items()]


class MirroringController(WatchController):
    schemas, tools, instructions = SCHEMAS, TOOLS, INSTRUCTIONS

    def on_error(self, error):
        if not isinstance(error, WatchError) or error.data.get("category") == "channel_runtime" or error.data["code"] in ("phone_locked", "pua_unreachable", "not_ready"):
            self.phone_initialized = False
            self.observations.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--call", choices=list(SCHEMAS))
    parser.add_argument("--arguments", default="{}")
    parser.add_argument("--state-dir")
    parser.add_argument("--phone-state-dir")
    parser.add_argument("--iphone-use-root")
    parser.add_argument("--url")
    arguments = parser.parse_args()
    backend = IPhoneBackend(arguments.iphone_use_root, arguments.phone_state_dir, arguments.url)
    try:
        controller = MirroringController(backend, arguments.state_dir)
        if arguments.call:
            result = call_tool(controller, arguments.call, json_document(arguments.arguments))
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
            return 1 if "error" in result or result.get("ready") is False else 0
        serve(controller)
        return 0
    except (WatchError, ValueError) as error:
        result = {"error": error.data if isinstance(error, WatchError) else {"code": "invalid_argument", "message": str(error), "uncertain": False}}
        print(json.dumps(result, ensure_ascii=False), file=sys.stdout if arguments.call else sys.stderr)
        return 1
    finally:
        backend.close()


if __name__ == "__main__":
    sys.exit(main())
