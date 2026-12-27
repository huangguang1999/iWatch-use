"""Synthetic fixture checks; these do not validate a real Apple Watch."""
import contextlib
import copy
import fcntl
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from backend import IPhoneBackend
from errors import WatchError
from iwatch_mirroring import MirroringController as WatchController
from mcp_stdio import call_tool, content_result, serve
from watch_image import crop_watch

SCREEN = {"x": 80, "y": 240, "width": 220, "height": 270}
FIXTURE = json.loads((ROOT / "tests/fixtures/mirroring.json").read_text())


class FakeBackend:
    def __init__(self):
        self.observation = copy.deepcopy(FIXTURE)
        self.identity = "fixture-phone-one"
        self.calls = []
        self.locked = False
        self.ready_result = {"ready": True, "state": "ready"}
        self.mutation_error = None
        self.after_mutation = None

    @contextlib.contextmanager
    def transaction(self):
        if self.locked:
            raise AssertionError("Nested transaction")
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def fingerprint(self):
        return self.identity

    def call(self, name, arguments):
        if not self.locked:
            raise AssertionError("Unprotected upstream call")
        self.calls.append((name, copy.deepcopy(arguments)))
        if name == "pua_ready":
            return self.ready_result
        if name == "pua_observe":
            return copy.deepcopy(self.observation)
        if name == "pua_doctor":
            return {"fixture_only": True}
        if self.mutation_error:
            raise self.mutation_error
        if self.after_mutation:
            self.after_mutation(self.observation)
        return {"action_executed": True, "action_complete": True}


def fake_crop(image, screen, viewport, directory):
    return {"path": "/tmp/fixture-watch.png", "width": 440, "height": 540,
            "pixel_to_point": [0.5, 0.5], "point_offset": [0, 0], "mimeType": "image/png"}


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.backend = FakeBackend()
        self.controller = WatchController(self.backend, self.temporary.name, crop=fake_crop)

    def calibrate(self, **arguments):
        result = call_tool(self.controller, "wua_calibrate", {"screen": SCREEN, "screen_confirmed": True, **arguments})
        self.assertNotIn("error", result)
        return result["observation"]["observation_id"]

    def mutations(self):
        return [(name, arguments) for name, arguments in self.backend.calls if name in ("pua_tap", "pua_swipe", "pua_press_button")]

    def reject_action(self, expected, change):
        identifier = self.calibrate()
        change()
        result = call_tool(self.controller, "wua_tap", {"observation_id": identifier, "x": 15, "y": 20})
        self.assertEqual(result["error"]["code"], expected)
        self.assertFalse(result["error"]["action_executed"])
        self.assertEqual(self.mutations(), [])

    def test_phone_ready_does_not_prove_watch_ready(self):
        result = call_tool(self.controller, "wua_ready", {})
        self.assertTrue(result["phone_ready"])
        self.assertFalse(result["ready"])
        self.assertEqual(result["state"], "calibration_required")

    def test_phone_not_ready_prevents_any_action(self):
        self.backend.ready_result = {"ready": False, "state": "recovering"}
        result = call_tool(self.controller, "wua_open_mirroring", {})
        self.assertFalse(result["action_executed"])
        self.assertEqual(self.mutations(), [])
        self.assertFalse(any(name == "pua_launch_app" for name, _ in self.backend.calls))

    def test_local_coordinates_translate_once_and_crop_tree(self):
        identifier = self.calibrate()
        result = call_tool(self.controller, "wua_tap", {"observation_id": identifier, "x": 25.5, "y": 35.25})
        self.assertEqual(self.mutations(), [("pua_tap", {"x": 105.5, "y": 275.25})])
        self.assertFalse(result["verified"])
        nodes = result["observation"]["nodes"]
        self.assertEqual([node["label"] for node in nodes], ["Fixture Watch"])
        self.assertEqual(nodes[0]["rect"], [25, 40, 120, 22])

    def test_crown_and_side_do_not_press_iphone_hardware(self):
        identifier = self.calibrate()
        for name, expected in (("crown", {"x": 332.5, "y": 300.0}), ("side", {"x": 332.5, "y": 390.0})):
            result = call_tool(self.controller, "wua_press_button", {"observation_id": identifier, "name": name})
            self.assertEqual(self.mutations()[-1], ("pua_tap", expected))
            identifier = result["observation"]["observation_id"]

    def test_action_button_requires_calibration(self):
        identifier = self.calibrate()
        result = call_tool(self.controller, "wua_press_button", {"observation_id": identifier, "name": "action"})
        self.assertEqual(result["error"]["code"], "button_not_calibrated")
        self.assertEqual(self.mutations(), [])
        identifier = self.calibrate(action_button_label="Action Button")
        result = call_tool(self.controller, "wua_press_button", {"observation_id": identifier, "name": "action"})
        self.assertNotIn("error", result)
        self.assertEqual(self.mutations(), [("pua_tap", {"x": 52.5, "y": 360.0})])

    def test_swipe_is_restricted_to_display(self):
        identifier = self.calibrate()
        call_tool(self.controller, "wua_swipe", {"observation_id": identifier, "direction": "up", "observe": "none"})
        self.assertEqual(self.mutations(), [("pua_swipe", {"direction": "up", "region": SCREEN, "verify": False})])

    def test_missing_button_same_app_rejects_without_click(self):
        self.reject_action("mirror_button_unavailable", lambda: self.backend.observation["nodes"].pop(0))

    def test_rotation_rejects_without_click(self):
        self.reject_action("mirror_context_changed", lambda: self.backend.observation["viewport"].update(width=852, height=393))

    def test_changed_phone_rejects_without_click(self):
        self.reject_action("device_changed", lambda: setattr(self.backend, "identity", "fixture-phone-two"))

    def test_changed_foreground_rejects_without_click(self):
        self.reject_action("mirror_context_changed", lambda: self.backend.observation.update(app="com.example.other"))

    def test_shifted_button_rejects_without_click(self):
        self.reject_action("mirror_layout_changed", lambda: self.backend.observation["nodes"][0]["rect"].__setitem__(0, 317))

    def test_disconnected_alert_and_overlay_reject_without_click(self):
        for node in ({"type": "StaticText", "label": "Apple Watch Disconnected", "rect": [110, 320, 100, 50]},
                     {"type": "Alert", "label": "Permission", "rect": [90, 250, 210, 240]},
                     {"type": "Sheet", "label": "Share", "rect": [0, 400, 393, 452]}):
            with self.subTest(node=node):
                self.backend.observation = copy.deepcopy(FIXTURE)
                self.reject_action("mirror_blocked", lambda: self.backend.observation["nodes"].append(node))

    def test_mirror_containing_sheet_is_permitted(self):
        self.backend.observation["nodes"].append({"type": "Sheet", "label": "Mirror", "rect": [0, 100, 393, 650]})
        self.calibrate()

    def test_watch_wifi_status_is_not_a_mirror_disconnect(self):
        self.backend.observation["nodes"].append({"type": "StaticText", "label": "未连接", "rect": [100, 320, 100, 50]})
        identifier = self.calibrate()
        result = call_tool(self.controller, "wua_tap", {"observation_id": identifier, "x": 15, "y": 20})
        self.assertNotIn("error", result)
        self.assertEqual(len(self.mutations()), 1)

    def test_readonly_observe_does_not_request_service_recovery(self):
        call_tool(self.controller, "wua_observe", {})
        self.assertEqual(self.backend.calls[0], ("pua_ready", {"recover": False, "screenshot": False}))

    def test_truncated_tree_rejects_without_click(self):
        self.reject_action("mirror_tree_incomplete", lambda: self.backend.observation.update(truncated=True))

    def test_old_id_is_consumed_after_action(self):
        identifier = self.calibrate()
        arguments = {"observation_id": identifier, "x": 10, "y": 10, "observe": "none"}
        self.assertNotIn("error", call_tool(self.controller, "wua_tap", arguments))
        result = call_tool(self.controller, "wua_tap", arguments)
        self.assertEqual(result["error"]["code"], "stale_observation")
        self.assertEqual(len(self.mutations()), 1)

    def test_expired_id_rejects(self):
        identifier = self.calibrate()
        self.controller.observations[identifier]["created_at"] -= 121
        result = call_tool(self.controller, "wua_tap", {"observation_id": identifier, "x": 10, "y": 10})
        self.assertEqual(result["error"]["code"], "stale_observation")
        self.assertEqual(self.mutations(), [])

    def test_failed_guard_invalidates_id(self):
        identifier = self.calibrate()
        self.backend.observation["nodes"][0]["rect"][0] += 2
        arguments = {"observation_id": identifier, "x": 10, "y": 10}
        call_tool(self.controller, "wua_tap", arguments)
        self.backend.observation = copy.deepcopy(FIXTURE)
        self.assertEqual(call_tool(self.controller, "wua_tap", arguments)["error"]["code"], "stale_observation")

    def test_uncertain_action_is_never_replayed(self):
        identifier = self.calibrate()
        self.backend.mutation_error = WatchError("pua_unreachable", "Timeout", uncertain=True)
        arguments = {"observation_id": identifier, "x": 10, "y": 10}
        result = call_tool(self.controller, "wua_tap", arguments)
        self.assertTrue(result["error"]["uncertain"])
        self.backend.mutation_error = None
        call_tool(self.controller, "wua_tap", arguments)
        self.assertEqual(len(self.mutations()), 1)

    def test_post_action_observation_failure_preserves_executed_action(self):
        identifier = self.calibrate()
        self.backend.after_mutation = lambda observation: observation["nodes"].pop(0)
        result = call_tool(self.controller, "wua_tap", {"observation_id": identifier, "x": 10, "y": 10})
        self.assertEqual(result["error"]["code"], "mirror_button_unavailable")
        self.assertTrue(result["error"]["action_executed"])
        self.assertFalse(result["error"]["replay_action"])
        self.assertEqual(len(self.mutations()), 1)

    def test_tap_outside_display_rejects(self):
        identifier = self.calibrate()
        for x, y in ((220, 0), (0, 270), (221, 20)):
            result = call_tool(self.controller, "wua_tap", {"observation_id": identifier, "x": x, "y": y})
            self.assertEqual(result["error"]["code"], "outside_watch_display")
        self.assertEqual(self.mutations(), [])

    def test_unconfirmed_duplicate_or_overlapping_buttons_reject(self):
        result = call_tool(self.controller, "wua_calibrate", {"screen": SCREEN, "screen_confirmed": False})
        self.assertIn("error", result)
        self.backend.observation["nodes"].append(copy.deepcopy(self.backend.observation["nodes"][0]))
        self.assertEqual(call_tool(self.controller, "wua_calibrate", {"screen": SCREEN, "screen_confirmed": True})["error"]["code"], "mirror_button_unavailable")
        self.backend.observation = copy.deepcopy(FIXTURE)
        self.backend.observation["nodes"][0]["rect"] = [100, 250, 35, 40]
        self.assertEqual(call_tool(self.controller, "wua_calibrate", {"screen": SCREEN, "screen_confirmed": True})["error"]["code"], "invalid_calibration")

    def test_invalid_parameters_do_not_reach_device(self):
        for arguments in ({"x": True, "y": 0, "observation_id": "x"},
                          {"x": float("nan"), "y": 0, "observation_id": "x"},
                          {"x": 0, "y": 0, "observation_id": "x", "selector": {}},
                          {"x": 0, "y": 0}, ["x"]):
            with self.subTest(arguments=arguments):
                self.assertEqual(call_tool(self.controller, "wua_tap", arguments)["error"]["code"], "invalid_argument")
        self.assertEqual(self.backend.calls, [])

    def test_calibration_reloads_but_observation_id_does_not(self):
        identifier = self.calibrate()
        second = WatchController(self.backend, self.temporary.name, crop=fake_crop)
        self.assertIsNotNone(second.load_calibration())
        self.assertEqual(call_tool(second, "wua_tap", {"observation_id": identifier, "x": 10, "y": 10})["error"]["code"], "stale_observation")
        self.assertEqual(self.controller.calibration_path.stat().st_mode & 0o777, 0o600)

    def test_corrupt_calibration_is_reported(self):
        self.controller.calibration_path.write_text('{"version":1,"screen":{}}')
        self.assertEqual(call_tool(self.controller, "wua_observe", {})["error"]["code"], "calibration_invalid")

    def test_stdio_catalog_does_not_contact_phone(self):
        input_stream = io.StringIO('\n'.join(json.dumps(request) for request in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "wua_tap", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "unknown"})))
        output_stream = io.StringIO()
        serve(self.controller, input_stream, output_stream)
        responses = [json.loads(line) for line in output_stream.getvalue().splitlines()]
        self.assertEqual([response["id"] for response in responses], [1, 2, 3, 4])
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(len(responses[1]["result"]["tools"]), 8)
        self.assertTrue(responses[2]["result"]["isError"])
        self.assertEqual(responses[3]["error"]["code"], -32601)
        self.assertEqual(self.backend.calls, [])


class SharedLockTests(unittest.TestCase):
    def test_guard_and_action_hold_real_upstream_lock_and_share_session(self):
        with tempfile.TemporaryDirectory() as temporary:
            phone_state = Path(temporary) / "phone"
            phone_state.mkdir()
            (phone_state / "config.json").write_text(json.dumps({"udid": "fixture-device-only", "local_port": 18100}))
            (phone_state / "session.json").write_text(json.dumps({"url": "http://127.0.0.1:18100", "session_id": "fixture-session-id"}))
            backend = IPhoneBackend(state_directory=phone_state)
            backend.load()
            controller = WatchController(backend, Path(temporary) / "watch", crop=fake_crop)
            calls = []

            def operation(name, arguments):
                calls.append(name)
                competitor = subprocess.run([sys.executable, "-c",
                    "import fcntl,sys; handle=open(sys.argv[1],'a');\ntry: fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)\nexcept BlockingIOError: sys.exit(7)",
                    str(phone_state / "operation.lock")], capture_output=True, check=False)
                self.assertEqual(competitor.returncode, 7, "Guard/action must exclude independent iPhone-use processes")
                self.assertEqual(backend.runtime.client.session_id, "fixture-session-id")
                if name == "pua_ready":
                    return {"ready": True}
                if name == "pua_observe":
                    return copy.deepcopy(FIXTURE)
                return {"action_executed": True, "action_complete": True}

            try:
                with patch.object(backend.runtime, "_call", side_effect=operation):
                    calibration = call_tool(controller, "wua_calibrate", {"screen": SCREEN, "screen_confirmed": True})
                    self.assertNotIn("error", calibration)
                    result = call_tool(controller, "wua_tap", {"observation_id": calibration["observation"]["observation_id"], "x": 10, "y": 10})
                    self.assertNotIn("error", result)
                    self.assertEqual(calls.count("pua_tap"), 1)
                    self.assertEqual(json.loads((phone_state / "session.json").read_text())["session_id"], "fixture-session-id")
                    self.assertEqual((phone_state / "session.json").stat().st_mode & 0o777, 0o600)
                    with (phone_state / "operation.lock").open("a") as competing_lock:
                        fcntl.flock(competing_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        result = call_tool(controller, "wua_tap", {"observation_id": result["observation"]["observation_id"], "x": 10, "y": 10})
                        self.assertEqual(result["error"]["code"], "device_busy")
                        self.assertEqual(calls.count("pua_tap"), 1)
            finally:
                backend.close()


def write_pixel_fixture(path, width, height):
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff)
    rows = b"".join(b"\x00" + b"".join(bytes((x % 256, y % 256, 77, 255)) for x in range(width)) for y in range(height))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def png_first_pixel(path):
    """Decode the first 8-bit RGB(A) row to verify the crop origin independently."""
    data = path.read_bytes()
    position, compressed, header = 8, b"", None
    while position < len(data):
        size = struct.unpack(">I", data[position:position + 4])[0]
        kind, payload = data[position + 4:position + 8], data[position + 8:position + 8 + size]
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", payload)
        if kind == b"IDAT":
            compressed += payload
        position += size + 12
    width, height, depth, color, _, _, interlace = header
    if depth != 8 or color not in (2, 6) or interlace != 0:
        raise AssertionError("Unexpected sips PNG encoding")
    channels = 4 if color == 6 else 3
    row = bytearray(zlib.decompress(compressed)[:1 + width * channels])
    filter_type = row.pop(0)
    for index in range(len(row)):
        left = row[index - channels] if index >= channels else 0
        if filter_type in (1, 4):
            row[index] = (row[index] + left) & 255
        elif filter_type == 3:
            row[index] = (row[index] + left // 2) & 255
        elif filter_type not in (0, 2):
            raise AssertionError("Unexpected PNG filter")
    return (width, height), tuple(row[:3])


class CropTests(unittest.TestCase):
    def test_actual_sips_crop_origin_dimensions_and_rounding(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "fixture.png"
            write_pixel_fixture(source, 240, 400)
            screen = {"x": 10.2, "y": 20.2, "width": 50.3, "height": 60.3}
            result = crop_watch({"path": str(source), "width": 240, "height": 400}, screen,
                                {"width": 120, "height": 200}, Path(temporary) / "artifacts")
            actual_dimensions, first_pixel = png_first_pixel(Path(result["path"]))
            self.assertEqual(actual_dimensions, (101, 121))
            self.assertEqual(first_pixel, (20, 40, 77), "sips must crop from the specified upper-left source pixel")
            self.assertEqual([result["width"], result["height"]], list(actual_dimensions))
            self.assertEqual(result["pixel_to_point"], [0.5, 0.5])
            self.assertAlmostEqual(result["point_offset"][0], -0.2)
            self.assertAlmostEqual(result["point_offset"][1], -0.2)
            self.assertEqual(Path(result["path"]).stat().st_mode & 0o777, 0o600)
            content = content_result({"observation": {"image": result}})["content"]
            self.assertEqual(content[1]["type"], "image")
            self.assertEqual(content[1]["mimeType"], "image/png")


if __name__ == "__main__":
    unittest.main()
