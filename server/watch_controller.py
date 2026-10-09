"""Apple Watch Mirroring calibration and guarded, one-shot watch actions."""
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time
import uuid

from errors import WatchError, reject
from watch_image import crop_watch

BUTTON_LABELS = {
    "crown": ("Digital Crown", "数码表冠", "數位錶冠", "表冠"),
    "side": ("Side Button", "Side button", "侧边按钮", "側邊按鈕"),
    "action": ("Action Button", "Action button", "操作按钮", "動作按鈕"),
}
DISCONNECTED_TEXT = ("apple watch disconnected", "apple watch not connected", "unable to connect to apple watch",
                     "connecting to apple watch", "apple watch 已断开", "apple watch已断开",
                     "apple watch 已断开连接", "无法连接到 apple watch", "apple watch 已锁定", "watch locked")
CONNECTION_STATUS_TEXT = ("not connected", "unable to connect", "未连接", "无法连接", "正在连接", "已锁定")


def number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def rectangle(value):
    return (isinstance(value, dict) and set(value) == {"x", "y", "width", "height"}
            and all(number(item) for item in value.values())
            and value["x"] >= 0 and value["y"] >= 0 and value["width"] > 0 and value["height"] > 0)


def node_rectangle(node):
    values = node.get("rect")
    if not isinstance(values, list) or len(values) != 4:
        return None
    result = dict(zip(("x", "y", "width", "height"), values))
    return result if rectangle(result) else None


def contains(outer, inner):
    return (outer["x"] <= inner["x"] and outer["y"] <= inner["y"]
            and outer["x"] + outer["width"] >= inner["x"] + inner["width"]
            and outer["y"] + outer["height"] >= inner["y"] + inner["height"])


def intersects(first, second):
    return (first["x"] < second["x"] + second["width"] and second["x"] < first["x"] + first["width"]
            and first["y"] < second["y"] + second["height"] and second["y"] < first["y"] + first["height"])


class WatchController:
    def __init__(self, backend, state_directory=None, crop=crop_watch):
        self.backend = backend
        self.state_directory = Path(state_directory or os.environ.get(
            "IWATCH_USE_STATE_DIR", Path.home() / ".local/share/iwatch-use")).expanduser().resolve()
        if any((ancestor / ".git").exists() for ancestor in (self.state_directory, *self.state_directory.parents)):
            reject("invalid_state_directory", "Watch runtime data must be outside Git repositories.")
        self.state_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_directory.chmod(0o700)
        self.calibration_path = self.state_directory / "calibration.json"
        self.crop = crop
        self.phone_initialized = False
        self.observations = {}

    def load_calibration(self):
        if not self.calibration_path.is_file():
            return None
        try:
            result = json.loads(self.calibration_path.read_text())
            if not isinstance(result, dict) or result.get("version") != 1 or not rectangle(result.get("screen")):
                raise ValueError("Invalid calibration")
            for key in ("app", "device_fingerprint"):
                if not isinstance(result.get(key), str) or not result[key]:
                    raise ValueError("Invalid calibration binding")
            viewport = result["viewport"]
            if not isinstance(viewport, dict) or not all(number(viewport.get(key)) and viewport[key] > 0 for key in ("width", "height")):
                raise ValueError("Invalid calibration viewport")
            if not isinstance(result.get("buttons"), dict) or not {"crown", "side"}.issubset(result["buttons"]):
                raise ValueError("Missing mirror buttons")
            for key, button in result["buttons"].items():
                if key not in BUTTON_LABELS or not isinstance(button, dict) or not isinstance(button.get("label"), str) or not button["label"] or not rectangle(button.get("rect")):
                    raise ValueError("Invalid mirror button")
            return result
        except (OSError, ValueError, KeyError, TypeError):
            reject("calibration_invalid", "Saved calibration is invalid. Observe the phone and calibrate again.")

    def save_calibration(self, calibration):
        descriptor, temporary = tempfile.mkstemp(prefix="calibration-", suffix=".tmp", dir=self.state_directory)
        try:
            with os.fdopen(descriptor, "w") as stream:
                json.dump(calibration, stream, ensure_ascii=False, allow_nan=False)
            os.replace(temporary, self.calibration_path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        self.observations.clear()

    def phone_ready(self, recover=True):
        result = self.backend.call("pua_ready", {"recover": recover, "screenshot": False})
        self.phone_initialized = result.get("ready") is True
        return result

    def phone_observation(self, screenshot=False):
        return self.backend.call("pua_observe", {"mode": "both" if screenshot else "tree", "max_nodes": 500})

    @staticmethod
    def find_button(observation, key, label=None):
        labels = (label,) if label is not None else BUTTON_LABELS[key]
        candidates = [node for node in observation.get("nodes", []) if node.get("type") == "Button"
                      and node.get("label") in labels and node.get("enabled", True) is True
                      and node.get("visible", True) is True and node.get("in_viewport", True) is True
                      and node_rectangle(node)]
        if len(candidates) != 1:
            reject("mirror_button_unavailable", "Need exactly one visible mirror " + key + " button. Inspect fresh phone controls; do not guess its coordinates.", button=key)
        node = candidates[0]
        return {"label": node["label"], "rect": node_rectangle(node)}

    def guard(self, observation, calibration):
        if self.backend.fingerprint() != calibration["device_fingerprint"]:
            reject("device_changed", "The paired iPhone configuration changed. Recalibrate the intended phone.")
        if observation.get("app") != calibration["app"] or observation.get("viewport") != calibration["viewport"]:
            reject("mirror_context_changed", "Phone foreground or viewport changed. Observe and recalibrate.")
        if observation.get("truncated") is not False:
            reject("mirror_tree_incomplete", "Cannot guard a truncated or unproven phone tree.")
        screen = calibration["screen"]
        for node in observation.get("nodes", []):
            text = str(node.get("label", "")).casefold()
            if node.get("visible", True) and node.get("in_viewport", True):
                bounds = node_rectangle(node)
                inside_watch = bounds and contains(screen, bounds)
                connection_message = any(marker in text for marker in DISCONNECTED_TEXT)
                connection_message = connection_message or (not inside_watch and any(marker in text for marker in CONNECTION_STATUS_TEXT))
                if node.get("type") == "Alert" or connection_message:
                    reject("mirror_blocked", "A connection/lock message or native alert is visible. Inspect the phone before acting.")
        controls = {}
        for key, expected in calibration["buttons"].items():
            actual = self.find_button(observation, key, expected["label"])
            if any(abs(actual["rect"][field] - expected["rect"][field]) > 0.5 for field in expected["rect"]):
                reject("mirror_layout_changed", "The mirror buttons moved; the saved watch rectangle is no longer trustworthy.")
            controls[key] = actual
        phone_bounds = {"x": 0, "y": 0, "width": calibration["viewport"]["width"], "height": calibration["viewport"]["height"]}
        if not contains(phone_bounds, screen):
            reject("mirror_layout_changed", "The calibrated watch display lies outside the phone viewport.")
        for node in observation.get("nodes", []):
            bounds = node_rectangle(node)
            if node.get("type") == "Sheet" and bounds and node.get("visible", True) and node.get("in_viewport", True) and intersects(bounds, screen):
                if not contains(bounds, screen) or not all(contains(bounds, button["rect"]) for button in controls.values()):
                    reject("mirror_blocked", "A sheet covers the mirror. Inspect the phone before acting.")
        return controls

    def present(self, observation, calibration, mode):
        self.guard(observation, calibration)
        screen = calibration["screen"]
        identifier = uuid.uuid4().hex[:16]
        binding = hashlib.sha256(json.dumps(calibration, sort_keys=True).encode()).hexdigest()
        self.observations = {identifier: {"binding": binding, "created_at": time.monotonic()}}
        result = {"observation_id": identifier, "coordinate_space": "watch display points",
                  "viewport": {"width": screen["width"], "height": screen["height"], "units": "watch display points"},
                  "screen_in_phone_points": screen, "mirror_controls_visible": True,
                  "watch_connection_independently_verified": False, "observed_at": observation.get("observed_at")}
        if mode in ("tree", "both"):
            nodes = []
            for node in observation.get("nodes", []):
                bounds = node_rectangle(node)
                if bounds and contains(screen, bounds) and node.get("visible", True) and node.get("in_viewport", True):
                    nodes.append({**node, "rect": [bounds["x"] - screen["x"], bounds["y"] - screen["y"], bounds["width"], bounds["height"]]})
            result.update(nodes=nodes, tree_source="iPhone accessibility; watch internals may be absent")
        if mode in ("screenshot", "both"):
            result["image"] = self.crop(observation.get("image", {}), screen, observation["viewport"], self.state_directory / "artifacts")
        return result

    def observe(self, mode="both"):
        calibration = self.load_calibration()
        observation = self.phone_observation(mode != "tree" or calibration is None)
        if calibration is None:
            return {"ready": False, "state": "calibration_required", "phone_observation": observation,
                    "image": observation.get("image"), "coordinate_space": "iPhone points",
                    "next_step": "Inspect the live mirror screenshot, then calibrate its display and mirror buttons."}
        try:
            return self.present(observation, calibration, mode)
        except WatchError as error:
            self.observations.clear()
            error.data["phone_observation"] = observation
            error.data["image"] = observation.get("image")
            raise

    def ready(self, recover=True):
        result = self.phone_ready(recover)
        if not self.phone_initialized:
            self.observations.clear()
            return {"ready": False, "state": "phone_not_ready", "phone": result}
        observation = self.observe("both")
        if observation.get("state") == "calibration_required":
            return {"phone_ready": True, **observation}
        return {"ready": True, "state": "ready", "phone_ready": True, "observation": observation}

    def calibrate(self, screen, screen_confirmed, crown_label=None, side_button_label=None, action_button_label=None):
        if screen_confirmed is not True:
            reject("screen_confirmation_required", "Inspect a fresh screenshot and confirm the live watch display first.")
        observation = self.phone_observation(True)
        viewport = observation["viewport"]
        bounds = {"x": 0, "y": 0, "width": viewport["width"], "height": viewport["height"]}
        if not rectangle(screen) or not contains(bounds, screen):
            reject("invalid_calibration", "Watch display must be a positive rectangle inside the iPhone point viewport.")
        buttons = {"crown": self.find_button(observation, "crown", crown_label),
                   "side": self.find_button(observation, "side", side_button_label)}
        if action_button_label is not None:
            buttons["action"] = self.find_button(observation, "action", action_button_label)
        if len({button["label"] for button in buttons.values()}) != len(buttons):
            reject("invalid_calibration", "Mirror buttons must have distinct labels.")
        for button in buttons.values():
            if not contains(bounds, button["rect"]) or intersects(screen, button["rect"]):
                reject("invalid_calibration", "Mirror buttons must lie outside the display and within the phone viewport.")
        values = list(buttons.values())
        for index, first in enumerate(values):
            if any(intersects(first["rect"], second["rect"]) for second in values[index + 1:]):
                reject("invalid_calibration", "Mirror button rectangles must not overlap.")
        calibration = {"version": 1, "screen": screen, "buttons": buttons, "viewport": viewport,
                       "app": observation["app"], "device_fingerprint": self.backend.fingerprint(),
                       "screen_confirmation": "caller inspected live screenshot"}
        self.guard(observation, calibration)
        self.save_calibration(calibration)
        presented = self.present(observation, calibration, "both")
        return {"ready": True, "state": "ready", "calibration": calibration, "observation": presented}

    def open_mirroring(self):
        self.observations.clear()
        result = self.backend.call("pua_launch_app", {"bundle_id": "com.apple.Preferences", "observe": "tree"})
        observation = result["observation"]
        routes = (("辅助功能", "无障碍", "Accessibility"), ("Apple Watch 镜像", "Apple Watch镜像", "Apple Watch Mirroring"))
        for labels in routes:
            candidates = [node for node in observation.get("nodes", [])
                          if node.get("label") in labels and node.get("type") in ("Cell", "Button")
                          and node.get("visible", True) and node.get("in_viewport", True)]
            # A cell and its nested text/button can represent the same row. Choose only one visible cell.
            cells = [node for node in candidates if node["type"] == "Cell"]
            if len(cells) == 1:
                candidates = cells
            if len(candidates) != 1:
                return {"ready": False, "state": "needs_navigation", "action_executed": True,
                        "phone_observation": self.phone_observation(True),
                        "next_step": "Use iPhone-use or the paired iPhone to open Settings > Accessibility > Apple Watch Mirroring. The expected visible entry was not unique."}
            selected = candidates[0]
            result = self.backend.call("pua_tap", {"selector": {"label": selected["label"], "type": selected["type"]}, "observe": "tree"})
            observation = result["observation"]
        switches = [node for node in observation.get("nodes", []) if node.get("type") == "Switch"
                    and node.get("label") in routes[-1] and str(node.get("value")) == "0"]
        if len(switches) == 1:
            self.backend.call("pua_tap", {"selector": {"label": switches[0]["label"], "type": "Switch"}})
        return {"ready": False, "state": "calibration_required", "action_executed": True,
                "phone_observation": self.phone_observation(True),
                "next_step": "Confirm the watch's live mirrored display, then calibrate; reaching Settings is not READY."}

    def action(self, operation, observation_id, observe="both", **arguments):
        calibration = self.load_calibration()
        if calibration is None:
            reject("calibration_required", "Observe the mirrored phone and calibrate before watch actions.")
        stored = self.observations.get(observation_id)
        binding = hashlib.sha256(json.dumps(calibration, sort_keys=True).encode()).hexdigest()
        if not stored or stored["binding"] != binding or time.monotonic() - stored["created_at"] > 120:
            reject("stale_observation", "Use the latest observation_id from this MCP process. Observe again; do not replay an old action.")
        observation = self.phone_observation(False)
        try:
            buttons = self.guard(observation, calibration)
        except WatchError:
            self.observations.clear()
            raise
        screen = calibration["screen"]
        if operation == "tap":
            x, y = arguments["x"], arguments["y"]
            if not 0 <= x < screen["width"] or not 0 <= y < screen["height"]:
                reject("outside_watch_display", "Tap must lie inside the calibrated watch display.")
            upstream_tool, upstream_arguments = "pua_tap", {"x": screen["x"] + x, "y": screen["y"] + y}
        elif operation == "swipe":
            upstream_tool, upstream_arguments = "pua_swipe", {"direction": arguments["direction"], "region": screen, "verify": False}
        else:
            name = arguments["name"]
            if name not in buttons:
                reject("button_not_calibrated", "That mirror button has not been calibrated.")
            bounds = buttons[name]["rect"]
            upstream_tool, upstream_arguments = "pua_tap", {"x": bounds["x"] + bounds["width"] / 2, "y": bounds["y"] + bounds["height"] / 2}
        self.observations.clear()
        # No retries. The guard and this invocation share the upstream operation lock.
        result = self.backend.call(upstream_tool, upstream_arguments)
        result = {**result, "verified": False, "verification_deferred": True, "target": "Apple Watch mirror"}
        if observe != "none":
            try:
                result["observation"] = self.observe(observe)
            except WatchError as error:
                error.data.update(action_executed=result.get("action_executed", True),
                                  action_complete=result.get("action_complete", True),
                                  action_result=result, replay_action=False)
                raise
        return result

    def call(self, name, arguments):
        with self.backend.transaction():
            if name == "wua_doctor":
                diagnosis = self.backend.call("pua_doctor", {})
                try:
                    fingerprint = self.backend.fingerprint()
                except WatchError as error:
                    if error.data["code"] != "device_unconfigured":
                        raise
                    fingerprint = None
                return {"upstream": diagnosis,
                        "device_fingerprint": fingerprint,
                        "calibrated": self.load_calibration() is not None,
                        "watch_real_device_validated": False}
            if name == "wua_ready":
                return self.ready(**arguments)
            if not self.phone_initialized:
                result = self.phone_ready(recover=name != "wua_observe")
                if not self.phone_initialized:
                    return {"ready": False, "state": "phone_not_ready", "phone": result, "action_executed": False}
            if name == "wua_observe":
                return self.observe(**arguments)
            if name == "wua_calibrate":
                return self.calibrate(**arguments)
            if name == "wua_open_mirroring":
                return self.open_mirroring()
            operation = {"wua_tap": "tap", "wua_swipe": "swipe", "wua_press_button": "press_button"}.get(name)
            if operation is None:
                reject("unknown_tool", "Unknown watch tool.")
            return self.action(operation, **arguments)
