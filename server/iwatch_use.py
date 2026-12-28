#!/usr/bin/env python3
"""iWatch-use: an MCP server that drives an Apple Watch through its own XCUITest runner. Python 3.9+, no dependencies."""
import argparse
import base64
import contextlib
import difflib
import json
import sys
import time
import uuid

from direct_device import DirectDevice, list_teams, list_watches
from errors import WatchError, reject
import mcp_stdio as mcp

S, O = mcp.string_schema, mcp.object_schema
POINT = {"type": "number", "minimum": 0, "maximum": 1000}
OBSERVE = S("Returned after the action. Default both (image plus controls); one combined call is much faster than a separate observe.", ("none", "tree", "screenshot", "both"))
SELECTOR_FILTERS = ("label", "label_contains", "element_id", "type")
SELECTOR_FIELDS = {
    "label": S("Exact visible label from a fresh node."),
    "label_contains": S("Case-sensitive substring of a node's label."),
    "element_id": S("Exact id from a fresh node."),
    "type": S("Node type from tree, such as Button, Text or Cell."),
    "index": {"type": "integer", "minimum": 0, "maximum": 1000, "description": "0-based match index from ambiguous_target candidates; combine with label, label_contains, element_id or type."},
}
SELECTOR = O(SELECTOR_FIELDS)
SELECTOR["description"] = "Element selector; multiple fields match with AND."
EXPECT = O(SELECTOR_FIELDS)
EXPECT["description"] = "Optional selector that must appear within 3 s after the action, or expect_failed is returned."
REGION = O({
    "x": POINT,
    "y": POINT,
    "width": {"type": "number", "minimum": 1, "maximum": 1000},
    "height": {"type": "number", "minimum": 1, "maximum": 1000},
}, ("x", "y", "width", "height"))
REGION["description"] = "Optional rectangle in watch points confining the swipe path."
TARGET = {**SELECTOR_FIELDS, "x": POINT, "y": POINT, "expect": EXPECT}
STEP_OPS = ("tap", "long_press", "swipe", "back", "crown", "press_button", "type_text", "open_app", "wait", "scroll_find")
STEP_SCHEMAS = {
    "open_app": O({"bundle_id": S("watchOS app bundle ID, e.g. com.apple.NanoSettings."), "expect": EXPECT}, ("bundle_id",)),
    "tap": O(TARGET),
    "long_press": O({**TARGET, "seconds": {"type": "number", "minimum": 0.3, "maximum": 5}}),
    "swipe": O({"direction": S("Finger movement; up reveals later content.", ("up", "down", "left", "right")), "region": REGION, "expect": EXPECT}, ("direction",)),
    "scroll_find": O({"selector": SELECTOR, "direction": S("Swipe direction while searching; default up.", ("up", "down", "left", "right")),
                      "max_swipes": {"type": "integer", "minimum": 0, "maximum": 15, "description": "Maximum swipes, 0-15. Default 8."}}, ("selector",)),
    "wait": O({"selector": SELECTOR, "timeout_seconds": {"type": "number", "minimum": 0, "maximum": 20, "description": "Maximum seconds to wait, 0-20. Default 5."}}, ("selector",)),
    "back": O({"expect": EXPECT}),
    "crown": O({"turns": {"type": "number", "minimum": -10, "maximum": 10, "description": "Crown rotations. Positive moves toward the end of the content; 0.5 is about one screen."}, "expect": EXPECT}, ("turns",)),
    "press_button": O({"name": S("crown press returns to the face or app list; action exists on Ultra only.", ("crown", "action")), "expect": EXPECT}, ("name",)),
    "type_text": O({"text": S("Text, any language."), "replace": {"type": "boolean", "description": "Clear existing text first."},
                    "submit": {"type": "boolean", "description": "Default true: confirm the input sheet."},
                    "verify": {"type": "boolean", "description": "Default false: verify input sheet text before confirming."}, "expect": EXPECT}, ("text",)),
}


def with_observe(schema):
    return O({**schema["properties"], "observe": OBSERVE}, schema["required"])


SCHEMAS = {
    "wua_setup": O({"action": S("devices lists watches and signing teams; configure selects one; start/stop/status manage the runner.", ("devices", "configure", "start", "stop", "status")),
                    "udid": S("configure: exact watch UDID."), "team_id": S("configure: Apple team ID from devices.teams for a physical watch; may be omitted when there is only one."),
                    "bundle_prefix": S("configure: optional reverse-DNS bundle prefix."),
                    "allow_provisioning": {"type": "boolean", "description": "configure: let Xcode register the watch and App IDs in the Apple developer account. Default false; set only after the user agrees."}}, ("action",)),
    "wua_ready": O({}),
    "wua_apps": O({"query": {**S("Optional case-insensitive filter matching app name or bundle_id."), "minLength": 0}}),
    "wua_observe": O({"mode": S("Default both.", ("tree", "screenshot", "both"))}),
    "wua_open_app": with_observe(STEP_SCHEMAS["open_app"]),
    "wua_tap": with_observe(STEP_SCHEMAS["tap"]),
    "wua_long_press": with_observe(STEP_SCHEMAS["long_press"]),
    "wua_swipe": with_observe(STEP_SCHEMAS["swipe"]),
    "wua_scroll_find": with_observe(STEP_SCHEMAS["scroll_find"]),
    "wua_wait": with_observe(STEP_SCHEMAS["wait"]),
    "wua_back": with_observe(STEP_SCHEMAS["back"]),
    "wua_crown": with_observe(STEP_SCHEMAS["crown"]),
    "wua_press_button": with_observe(STEP_SCHEMAS["press_button"]),
    "wua_type_text": with_observe(STEP_SCHEMAS["type_text"]),
    "wua_double_tap_gesture": O({"expect": EXPECT, "observe": OBSERVE}),
    "wua_batch": O({
        "steps": {
            "type": "array",
            "minItems": 1,
            "maxItems": 20,
            "description": "1-20 ordered steps executed on the watch in a single command round-trip.",
            "items": O({"op": S("Step operation.", STEP_OPS), "args": {"type": "object", "description": "Arguments matching wua_<op> without observe."}}, ("op",)),
        },
        "observe": OBSERVE,
    }, ("steps",)),
}
DESCRIPTIONS = {
    "wua_setup": "Select a watch, then build, start, stop or inspect its runner. The first start takes minutes; poll status and relay problem.hint.",
    "wua_ready": "Start or reuse the runner and return a first observation. Only ready=true permits watch actions; while state is building or starting, call it again.",
    "wua_apps": "List installed watch apps or search by name/bundle_id without needing a running runner. Use this first when a bundle ID is unknown.",
    "wua_observe": "Fresh screenshot and/or visible controls. The watch face exposes no controls: use the screenshot and coordinates there.",
    "wua_open_app": "Bring an installed watch app to the front.",
    "wua_tap": "Tap one element by selector (label, label_contains, element_id, type, index) or a point in watch points. Duplicate matches fail with ambiguous_target and candidates.",
    "wua_long_press": "Touch and hold an element by selector or a point in watch points.",
    "wua_swipe": "One swipe without inertia, about half a screen, optionally inside region, on a line that avoids tapping a control and far enough from the edge not to go back. Use wua_back to go back.",
    "wua_scroll_find": "Swipe on the watch until a unique unobstructed element matching selector appears, or report reached_end / max_swipes exhaustion.",
    "wua_wait": "Poll on the watch until an element matching selector appears within timeout_seconds.",
    "wua_back": "Press the navigation back button in any language. Refused when the screen has none.",
    "wua_crown": "Rotate the Digital Crown, e.g. to change a value or zoom. Takes about 6 s inside Apple's API; use wua_swipe for plain scrolling.",
    "wua_press_button": "Press the Digital Crown or the Ultra Action button. The Action button may start a workout or dive.",
    "wua_type_text": "Type into the open input sheet and confirm it. Tap the text field first; set verify=true to check sheet text before confirming.",
    "wua_double_tap_gesture": "Perform the pinch Double Tap hand gesture, which triggers the current screen's primary action. The returned screen can lag; observe once more before judging.",
    "wua_batch": "Execute 1-20 known steps in one watch round-trip, stopping at the first error or 35 s time budget and observing once at the end.",
}
INSTRUCTIONS = (
    "WUA means Watch Use Agent: an XCUITest runner on the watch executes each action. Start with wua_ready; on not_configured use wua_setup devices, then configure. "
    "When an app's bundle ID is unknown, look it up with wua_apps first. Chain known consecutive steps (such as tapping a field then typing, or opening an app then scrolling) with wua_batch to avoid per-step transfer round-trips. "
    "Coordinates are watch points: image pixel times image.pixel_to_point. Prefer selectors (label, label_contains, element_id, type) from fresh nodes; when ambiguous_target is returned, choose index from error.candidates instead of guessing. "
    "After opening an app from the app list or the face, controls are unavailable until wua_open_app names it; use the screenshot meanwhile. foreground=com.apple.Carousel means the face, the app list or an app wua_open_app has not named. "
    "system_prompt=true means watchOS is asking or telling something, such as access to location or a finished timer, on top of every app: nodes are the prompt's own. Ask the user which answer to give, tap it, then continue; wua_open_app is refused until then. "
    "Each action returns the next screenshot; inspect it before continuing. When uncertain=true, or when wua_batch reports completed > 0, never replay completed steps: observe first. "
    "The watch must be worn and unlocked. Never enter its passcode; ask the user. Confirm with the user before payments, calls, messages, emergency features, workouts or deletions. When the user is done with the watch, end the runner with wua_setup(action=stop) to save its battery."
)
# Listed like apps and not marked hidden, but opening one blocks the runner for about 70 s.
NO_INTERFACE = ("com.apple.ShortcutsActions", "com.apple.SystemIntents", "com.apple.VoiceOverTouch", "com.apple.BluetoothUIService")
CALL_LIMIT = 56  # Many MCP clients give up on a call after 60 s and would never see its result.
APPS_AGE = 300  # The user may delete an app meanwhile, but each look at the list costs a second or two.
READONLY = ("wua_observe", "wua_apps", "wua_wait")
TOOLS = [{"name": name, "description": DESCRIPTIONS[name], "inputSchema": schema,
          "annotations": {"readOnlyHint": name in READONLY, "idempotentHint": name in (*READONLY, "wua_ready"), "openWorldHint": False}}
         for name, schema in SCHEMAS.items()]


def has_interface(bundle_id):
    return bundle_id not in NO_INTERFACE and not bundle_id.endswith(".xctrunner")


def check_selector(selector, path="selector"):
    if not any(key in selector for key in SELECTOR_FILTERS):
        reject("invalid_argument", path + " needs label, label_contains, element_id or type.")


def prepare_action(op, arguments):
    command = {key: value for key, value in arguments.items() if key not in ("observe", "mode")}
    command["op"] = op
    if op in ("tap", "long_press"):
        has_xy = "x" in command or "y" in command
        has_sel = any(key in command for key in SELECTOR_FIELDS)
        if has_xy and has_sel:
            reject("invalid_argument", "Give either selector fields or both x and y, not both.")
        if has_xy:
            if ("x" in command) != ("y" in command):
                reject("invalid_argument", "Point target needs both x and y.")
        else:
            check_selector(command, "target")
    if "selector" in command:
        check_selector(command["selector"], "selector")
    if "expect" in command:
        check_selector(command["expect"], "expect")
    return command


class DirectController:
    schemas, tools, instructions = SCHEMAS, TOOLS, INSTRUCTIONS

    def __init__(self, device):
        self.device = device
        self.installed, self.installed_for = set(), None

    def call(self, name, arguments):
        self.device.deadline = time.monotonic() + CALL_LIMIT
        if name == "wua_setup":
            return self.setup(arguments)
        if name == "wua_ready":
            status = self.device.start()
            ready = status["state"] == "ready"
            return {"ready": ready, **status, **({"observation": self.act({"op": "observe"}, "both")} if ready else {})}
        if name == "wua_apps":
            return self.apps(arguments)
        observe = arguments.get("mode" if name == "wua_observe" else "observe", "both")
        if name == "wua_batch":
            prepared = []
            for index, item in enumerate(arguments["steps"]):
                step_op = item["op"]
                step_args = item.get("args", {})
                mcp.validate(step_args, STEP_SCHEMAS[step_op], "arguments.steps[%d].args" % index)
                prepared.append(prepare_action(step_op, step_args))
            return self.act({"op": "batch", "steps": prepared}, observe, timeout=CALL_LIMIT)
        command = prepare_action(name[4:], arguments)
        return self.act(command, observe, timeout=50 if command["op"] == "scroll_find" else 40)

    def apps(self, arguments):
        all_apps = [item for item in self.device.channel().apps() if has_interface(item["bundle_id"])]
        query = arguments.get("query")
        if not query:
            return {"apps": all_apps}
        needle = query.lower()
        matched = [item for item in all_apps if needle in item["name"].lower() or needle in item["bundle_id"].lower()]
        return {"apps": matched} if matched else {"apps": [], "all": all_apps}

    def setup(self, arguments):
        action = arguments["action"]
        if action == "devices":
            watches = list_watches()
            return {"watches": watches, **({"teams": list_teams()} if any(not watch["simulator"] for watch in watches) else {})}
        if action == "configure":
            if "udid" not in arguments:
                reject("invalid_argument", "configure needs udid.")
            return self.device.configure(arguments["udid"], arguments.get("team_id"), arguments.get("bundle_prefix"), arguments.get("allow_provisioning", False))
        return {"start": self.device.start, "stop": self.device.stop, "status": self.device.status}[action]()

    def check_installed(self, command):
        """Activating an app that is not installed hangs the runner for good, so it must never be delivered."""
        wanted = {step["bundle_id"] for step in command.get("steps", [command]) if step["op"] == "open_app"}
        for service in sorted(item for item in wanted if not has_interface(item)):
            reject("app_has_no_interface", service + " is a background service without a screen. Find the right bundle_id with wua_apps.")
        fresh = (self.device._read("session.json").get("id"), time.monotonic() // APPS_AGE)
        if wanted - self.installed or (wanted and self.installed_for != fresh):
            self.installed_for = fresh
            self.installed = {item["bundle_id"] for item in self.device.channel().apps()}
        for missing in sorted(wanted - self.installed):
            reject("app_not_installed", missing + " is not installed on this watch. Find the right bundle_id with wua_apps.",
                   similar=difflib.get_close_matches(missing, sorted(self.installed)))

    def act(self, command, observe, timeout=40):
        with self.device.lock():
            self.check_installed(command)
            result = self.device.send({**command, "observe": observe, "settle": 0 if command["op"] in ("observe", "scroll_find", "batch") else 0.4}, timeout=timeout)
        png = result.pop("png", None)
        if png:
            result["image"] = self.save(base64.b64decode(png))
        error = result.pop("error", None)
        if error:
            if command["op"] == "batch":
                return {**result, "error": {**error, "uncertain": False}}
            # A runner error is certain knowledge; keep the resulting screen so the next step can be planned.
            return {"error": {**error, "uncertain": False, "observation": result}}
        return result

    def save(self, data):
        directory = self.device.images
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / (uuid.uuid4().hex + ".png")
        path.write_bytes(data)
        path.chmod(0o600)
        with contextlib.suppress(OSError):  # Another session may be pruning the same directory.
            for old in sorted(directory.glob("*.png"), key=lambda item: item.stat().st_mtime)[:-100]:
                old.unlink()
        width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        screen = self.device._read("session.json")["screen"]
        return {"path": str(path), "mimeType": "image/png", "width": width, "height": height,
                "pixel_to_point": [round(screen["width"] / width, 4), round(screen["height"] / height, 4)]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--call", choices=list(SCHEMAS))
    parser.add_argument("--arguments", default="{}")
    parser.add_argument("--state-dir")
    arguments = parser.parse_args()
    controller = DirectController(DirectDevice(arguments.state_dir))
    if arguments.call:
        try:
            result = mcp.call_tool(controller, arguments.call, mcp.json_document(arguments.arguments))
        except ValueError as error:
            result = {"error": {"code": "invalid_argument", "message": str(error), "uncertain": False}}
        print(json.dumps(result, ensure_ascii=False))
        return 1 if "error" in result or result.get("ready") is False else 0
    mcp.serve(controller)
    return 0


if __name__ == "__main__":
    sys.exit(main())
