import base64
import json
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import direct_device
import iwatch_use
import mcp_stdio
from direct_device import DeviceChannel, DirectDevice, SimulatorChannel, diagnose, job, list_watches
from errors import WatchError

PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 410, 502)
SCREEN = {"width": 205, "height": 251}
DEVICECTL_APPS = {
    "info": {"commandType": "devicectl.device.info.apps", "jsonVersion": 5, "outcome": "success"},
    "result": {"apps": [
        {"appClip": False, "builtByDeveloper": False, "bundleIdentifier": "com.apple.NanoSettings", "bundleVersion": "1.0",
         "containerAccessible": False, "defaultApp": True, "hidden": False, "internalApp": False, "name": "Settings", "removable": False, "version": "1.1"},
        {"appClip": False, "builtByDeveloper": False, "bundleIdentifier": "com.apple.NanoAlarm", "bundleVersion": "1.0",
         "containerAccessible": False, "defaultApp": True, "hidden": False, "internalApp": False, "name": "Alarms", "removable": True, "version": "1.0"},
        {"appClip": False, "builtByDeveloper": True, "bundleIdentifier": "com.example.iwatch-use", "bundleVersion": "1",
         "containerAccessible": True, "defaultApp": False, "hidden": False, "internalApp": False, "name": "iWatch-use", "removable": True, "version": "0.2.0"},
    ]},
}
SIMCTL_APPS_PLIST = """{
    "com.apple.NanoSettings" =     {
        ApplicationType = System;
        CFBundleDisplayName = Settings;
        CFBundleExecutable = NanoSettings;
        CFBundleIdentifier = "com.apple.NanoSettings";
        CFBundleName = NanoSettings;
        IsAppClip = 0;
        IsDeveloperApp = 0;
        IsFirstParty = 1;
        IsHidden = 0;
        SBAppTags =         (
        );
    };
    "local.iwatch-use" =     {
        ApplicationType = User;
        CFBundleDisplayName = "iWatch-use";
        CFBundleExecutable = IWatchUseHost;
        CFBundleIdentifier = "local.iwatch-use";
        CFBundleName = IWatchUseHost;
        IsAppClip = 0;
        IsDeveloperApp = 1;
        IsFirstParty = 0;
        IsHidden = 0;
        SBAppTags =         (
        );
    };
}
"""


class FakeWatch:
    """In-memory mailbox: records every delivered command and answers with `reply`."""

    def __init__(self, reply=None):
        self.reply, self.commands, self.files, self.accept, self.is_locked = reply, [], {}, True, False
        self.installed = [{"name": "Alarms", "bundle_id": "com.apple.NanoAlarm"},
                          {"name": "Example", "bundle_id": "com.example"},
                          {"name": "iWatch-use", "bundle_id": "local.test"},
                          {"name": "Settings", "bundle_id": "com.apple.NanoSettings"}]

    def push(self, local, remote):
        if not self.accept:
            return False
        command = json.loads(Path(local).read_text())
        self.commands.append(command)
        if self.reply is not None:
            self.files[remote.replace("/in/", "/out/")] = {"op": command["op"], "foreground": "com.example", **self.reply}
        return True

    def pull(self, remote, local):
        if remote not in self.files:
            return False
        Path(local).write_text(json.dumps(self.files[remote]))
        return True

    def reset(self):
        pass

    def locked(self):
        return self.is_locked

    def apps(self):
        return list(self.installed)


class DirectTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.watch = FakeWatch({})
        self.device = DirectDevice(directory.name, self.watch)
        self.device._write("config.json", {"udid": "U", "name": "Test", "model": "Ultra 2", "simulator": True, "team_id": None, "bundle_prefix": "local.test"})
        self.device._write("session.json", {"id": "S", "pid": 1, "phase": "testing", "ready": True, "screen": SCREEN, "started": 0})
        patcher = mock.patch.object(direct_device, "alive", return_value=True)
        self.alive = patcher.start()
        self.addCleanup(patcher.stop)
        self.controller = iwatch_use.DirectController(self.device)

    def call(self, name, /, **arguments):
        return mcp_stdio.call_tool(self.controller, name, arguments)

    def test_every_tool_is_described_and_routed(self):
        self.assertEqual(set(iwatch_use.SCHEMAS), set(iwatch_use.DESCRIPTIONS))
        readonly = {tool["name"] for tool in iwatch_use.TOOLS if tool["annotations"]["readOnlyHint"]}
        self.assertEqual(readonly, {"wua_observe", "wua_apps", "wua_wait"})
        samples = {
            "wua_open_app": {"bundle_id": "com.example"},
            "wua_tap": {"label": "x"},
            "wua_long_press": {"x": 1, "y": 2},
            "wua_swipe": {"direction": "up"},
            "wua_scroll_find": {"selector": {"label": "Row 5"}},
            "wua_wait": {"selector": {"element_id": "done"}},
            "wua_crown": {"turns": 1},
            "wua_press_button": {"name": "crown"},
            "wua_type_text": {"text": "手表"},
            "wua_batch": {"steps": [{"op": "tap", "args": {"label": "x"}}]},
        }
        self.assertNotIn("error", self.call("wua_apps"))
        self.assertEqual(self.watch.commands, [])
        runner_tools = set(iwatch_use.SCHEMAS) - {"wua_setup", "wua_ready", "wua_apps"}
        for name in runner_tools:
            self.assertNotIn("error", self.call(name, **samples.get(name, {})), name)
        self.assertEqual(len(self.watch.commands), len(runner_tools))

    def test_image_is_saved_privately_with_point_scale(self):
        self.watch.reply = {"png": base64.b64encode(PNG).decode()}
        result = self.call("wua_observe")
        self.assertNotIn("png", result)
        self.assertEqual(result["image"]["pixel_to_point"], [0.5, 0.5])
        self.assertEqual(Path(result["image"]["path"]).stat().st_mode & 0o777, 0o600)
        self.assertEqual(mcp_stdio.content_result(result)["content"][1]["type"], "image")

    def test_runner_error_is_certain_and_keeps_the_screen_and_details(self):
        self.watch.reply = {
            "nodes": [{"label": "A"}],
            "error": {"code": "ambiguous_target", "message": "m", "action_executed": False,
                      "candidates": [{"index": 0, "type": "Button", "label": "A", "id": None, "rect": [0, 0, 10, 10]}]},
        }
        error = self.call("wua_tap", label="A")["error"]
        self.assertFalse(error["uncertain"])
        self.assertEqual(error["observation"]["nodes"], [{"label": "A"}])
        self.assertEqual(error["candidates"][0]["index"], 0)

    def test_selector_combinations_and_invalid_targets_never_reach_the_watch(self):
        invalid = (
            ("wua_tap", {}),
            ("wua_tap", {"x": 1}),
            ("wua_tap", {"y": 1}),
            ("wua_tap", {"index": 0}),
            ("wua_tap", {"label": "a", "x": 1, "y": 1}),
            ("wua_tap", {"type": "Button", "x": 1, "y": 1}),
            ("wua_tap", {"label": "a", "index": True}),
            ("wua_tap", {"label": "a", "index": -1}),
            ("wua_long_press", {"index": 1}),
            ("wua_wait", {"selector": {}}),
            ("wua_wait", {"selector": {"index": 0}}),
            ("wua_scroll_find", {"selector": {"index": 0}}),
            ("wua_scroll_find", {"selector": {"label": "a"}, "max_swipes": True}),
            ("wua_scroll_find", {"selector": {"label": "a"}, "max_swipes": 16}),
            ("wua_tap", {"label": "a", "expect": {}}),
            ("wua_tap", {"label": "a", "expect": {"index": 0}}),
        )
        for tool_name, arguments in invalid:
            self.assertEqual(self.call(tool_name, **arguments)["error"]["code"], "invalid_argument", (tool_name, arguments))
        self.assertEqual(self.watch.commands, [])

        self.assertNotIn("error", self.call("wua_tap", label="a", element_id="b", type="Button", index=0))
        self.assertEqual(self.watch.commands[-1]["settle"], 0.4)
        self.assertNotIn("error", self.call("wua_tap", label_contains="Count", type="Button", expect={"label": "Count 1"}))
        self.assertEqual(self.watch.commands[-1]["settle"], 0.4)
        self.assertNotIn("error", self.call("wua_swipe", direction="up", region={"x": 10, "y": 20, "width": 100, "height": 120}))
        self.assertEqual(self.watch.commands[-1]["region"]["width"], 100)
        self.assertNotIn("error", self.call("wua_type_text", text="ok", replace=True, verify=True))
        self.assertTrue(self.watch.commands[-1]["verify"])

    def test_batch_rejects_whole_batch_when_any_step_is_invalid(self):
        bad_batches = (
            {"steps": []},
            {"steps": [{"op": "tap", "args": {"label": "ok"}}] * 21},
            {"steps": [{"op": "tap", "args": {"label": "ok"}}, {"op": "tap", "args": {"label": "x", "observe": "none"}}]},
            {"steps": [{"op": "tap", "args": {"label": "ok"}}, {"op": "tap", "args": {"index": 0}}]},
            {"steps": [{"op": "open_app", "args": {"bundle_id": "com.example"}}, {"op": "wait", "args": {"selector": {}}}]},
            {"steps": [{"op": "scroll_find", "args": {"selector": {"label": "x"}, "max_swipes": False}}]},
            {"steps": [{"op": "observe", "args": {}}]},
        )
        for arguments in bad_batches:
            self.assertEqual(self.call("wua_batch", **arguments)["error"]["code"], "invalid_argument", arguments)
        self.assertEqual(self.watch.commands, [])

    def test_batch_sends_single_command_and_reports_partial_stop(self):
        self.watch.reply = {"completed": 3, "steps": [{"op": "open_app", "action_ms": 10}, {"op": "tap", "action_ms": 5}, {"op": "type_text", "action_ms": 20, "submitted": True}]}
        with mock.patch.object(self.device, "send", wraps=self.device.send) as sent:
            result = self.call("wua_batch", steps=[
                {"op": "open_app", "args": {"bundle_id": "local.test"}},
                {"op": "tap", "args": {"element_id": "fixture.input"}},
                {"op": "type_text", "args": {"text": "hi", "verify": True}},
                {"op": "back"},
            ])
        self.assertNotIn("error", result)
        self.assertEqual(len(self.watch.commands), 1)
        self.assertEqual(sent.call_args.kwargs["timeout"], 90)
        self.assertEqual([step["op"] for step in self.watch.commands[0]["steps"]], ["open_app", "tap", "type_text", "back"])
        self.assertEqual(self.watch.commands[0]["settle"], 0)

        self.watch.reply = {
            "completed": 1,
            "steps": [{"op": "tap", "action_ms": 12}],
            "stopped_at": 1,
            "error": {"code": "element_not_found", "message": "missing", "action_executed": False},
            "png": base64.b64encode(PNG).decode(),
        }
        stopped = self.call("wua_batch", steps=[{"op": "tap", "args": {"label": "A"}}, {"op": "tap", "args": {"label": "B"}}])
        self.assertEqual((stopped["completed"], stopped["stopped_at"]), (1, 1))
        self.assertEqual((stopped["error"]["code"], stopped["error"]["action_executed"], stopped["error"]["uncertain"]), ("element_not_found", False, False))
        self.assertIn("image", stopped)
        mcp_payload = mcp_stdio.content_result(stopped)
        self.assertTrue(mcp_payload["isError"])
        self.assertEqual(mcp_payload["content"][1]["type"], "image")

    def test_timeout_is_uncertain_and_sent_once(self):
        self.watch.reply = None
        with self.assertRaises(direct_device.WatchError) as caught:
            self.device.send({"op": "tap"}, timeout=0.05)
        self.assertEqual((caught.exception.data["code"], caught.exception.data["uncertain"]), ("watch_timeout", True))
        self.assertEqual(len(self.watch.commands), 1)

    def test_locked_watch_is_named_for_open_and_batch_open(self):
        self.watch.is_locked = True
        error = self.call("wua_open_app", bundle_id="com.example")["error"]
        self.assertEqual((error["code"], error["uncertain"], self.watch.commands), ("watch_locked", False, []))
        batch_error = self.call("wua_batch", steps=[{"op": "tap", "args": {"label": "x"}}, {"op": "open_app", "args": {"bundle_id": "com.example"}}])["error"]
        self.assertEqual((batch_error["code"], batch_error["action_executed"], self.watch.commands), ("watch_locked", False, []))
        self.assertNotIn("error", self.call("wua_apps", query="settings"))
        self.assertNotIn("error", self.call("wua_observe"))
        self.assertNotIn("error", self.call("wua_batch", steps=[{"op": "tap", "args": {"label": "x"}}]))
        self.watch.reply = None
        with self.assertRaises(direct_device.WatchError) as caught:
            self.device.send({"op": "tap"}, timeout=0.05)
        self.assertEqual((caught.exception.data["code"], caught.exception.data["uncertain"]), ("watch_locked", True))
        self.device._write("session.json", {})
        with self.assertRaises(direct_device.WatchError) as caught:
            self.device.start()
        self.assertEqual(caught.exception.data["code"], "watch_locked")

    def test_unknown_app_is_refused_before_it_can_hang_the_runner(self):
        error = self.call("wua_open_app", bundle_id="com.apple.NanoSetting")["error"]
        self.assertEqual((error["code"], error["uncertain"], error["action_executed"]), ("app_not_installed", False, False))
        self.assertIn("com.apple.NanoSettings", error["similar"])
        batch = self.call("wua_batch", steps=[{"op": "back"}, {"op": "open_app", "args": {"bundle_id": "com.nope"}}])["error"]
        self.assertEqual((batch["code"], self.watch.commands), ("app_not_installed", []))
        self.assertNotIn("error", self.call("wua_open_app", bundle_id="com.apple.NanoSettings"))
        self.watch.apps = mock.Mock(side_effect=AssertionError("a known app needs no second lookup"))
        self.assertNotIn("error", self.call("wua_open_app", bundle_id="com.apple.NanoAlarm"))

    def test_apps_from_both_channels_query_fallback_and_failures(self):
        def devicectl_ok(command, timeout):
            Path(command[-1]).write_text(json.dumps(DEVICECTL_APPS))
            return 0, "", ""

        device_apps = DeviceChannel("W", "c", devicectl_ok).apps()
        self.assertEqual(device_apps, [
            {"name": "Alarms", "bundle_id": "com.apple.NanoAlarm"},
            {"name": "iWatch-use", "bundle_id": "com.example.iwatch-use"},
            {"name": "Settings", "bundle_id": "com.apple.NanoSettings"},
        ])
        sim_apps = SimulatorChannel("S", "c", lambda command, timeout: (0, SIMCTL_APPS_PLIST, "")).apps()
        self.assertEqual(sim_apps, [
            {"name": "iWatch-use", "bundle_id": "local.iwatch-use"},
            {"name": "Settings", "bundle_id": "com.apple.NanoSettings"},
        ])

        self.alive.return_value = False
        self.watch.is_locked = True
        self.assertEqual(self.call("wua_apps", query="NANO"), {"apps": [
            {"name": "Alarms", "bundle_id": "com.apple.NanoAlarm"},
            {"name": "Settings", "bundle_id": "com.apple.NanoSettings"},
        ]})
        missed = self.call("wua_apps", query="设置")
        self.assertEqual(missed["apps"], [])
        self.assertEqual(len(missed["all"]), 4)

        with tempfile.TemporaryDirectory() as empty_dir:
            unconfigured = iwatch_use.DirectController(DirectDevice(empty_dir))
            self.assertEqual(mcp_stdio.call_tool(unconfigured, "wua_apps", {})["error"]["code"], "not_configured")

        with self.assertRaises(WatchError) as dev_fail:
            DeviceChannel("W", "c", lambda command, timeout: (1, "", "tunnel down")).apps()
        self.assertEqual(dev_fail.exception.data["code"], "apps_unavailable")

        def devicectl_empty(command, timeout):
            Path(command[-1]).write_text(json.dumps({**DEVICECTL_APPS, "result": {"apps": []}}))
            return 0, "", ""

        with self.assertRaises(WatchError) as empty:
            DeviceChannel("W", "c", devicectl_empty).apps()
        self.assertEqual(empty.exception.data["code"], "apps_unavailable")
        with self.assertRaises(WatchError) as sim_fail:
            SimulatorChannel("S", "c", lambda command, timeout: (1, "", "bad sim")).apps()
        self.assertEqual(sim_fail.exception.data["code"], "apps_unavailable")
        with self.assertRaises(WatchError) as corrupt_fail:
            SimulatorChannel("S", "c", lambda command, timeout: (0, "not a plist {{{", "")).apps()
        self.assertEqual(corrupt_fail.exception.data["code"], "apps_unavailable")

    def test_validate_array_and_integer(self):
        int_schema = {"type": "integer", "minimum": 0, "maximum": 15}
        mcp_stdio.validate(0, int_schema)
        mcp_stdio.validate(15, int_schema)
        for bad in (True, False, 1.0, 1.5, "2", -1, 16, None):
            with self.assertRaises(WatchError, msg=repr(bad)):
                mcp_stdio.validate(bad, int_schema)

        arr_schema = {"type": "array", "minItems": 1, "maxItems": 2, "items": int_schema}
        mcp_stdio.validate([0, 15], arr_schema)
        for bad in ("not-list", {}, [], [1, 2, 3], [True], [1, 99]):
            with self.assertRaises(WatchError, msg=repr(bad)):
                mcp_stdio.validate(bad, arr_schema)

    def test_device_lock_state_comes_from_devicectl(self):
        for answer, expected in ((True, True), (False, False), (None, False)):
            def runner(command, timeout, answer=answer):
                if answer is not None:
                    Path(command[-1]).write_text(json.dumps({"result": {"passcodeRequired": answer}}))
                return 0, "", ""
            self.assertIs(DeviceChannel("U", "c", runner).locked(), expected)

    def test_failed_delivery_is_uncertain(self):
        self.watch.accept = False
        self.assertTrue(self.call("wua_tap", label="a")["error"]["uncertain"])

    def test_stopped_runner_is_refused_before_delivery(self):
        self.alive.return_value = False
        self.assertEqual(self.call("wua_tap", label="a")["error"]["code"], "not_ready")
        self.assertEqual(self.watch.commands, [])

    def test_concurrent_use_is_refused(self):
        with self.device.lock():
            found = []

            def attempt():
                try:
                    with DirectDevice(self.device.state.parent, self.watch).lock(timeout=0.1):
                        pass
                except direct_device.WatchError as error:
                    found.append(error.data["code"])
            thread = threading.Thread(target=attempt)
            thread.start()
            thread.join()
        self.assertEqual(found, ["watch_busy"])

    def test_ready_requires_the_current_session(self):
        self.device._write("session.json", {"id": "NEW", "pid": 1, "phase": "testing", "started": 0})
        self.watch.files["Documents/ready.json"] = {"session": "OLD", "screen": SCREEN}
        self.assertEqual(self.device.status()["state"], "starting")
        self.watch.files["Documents/ready.json"] = {"session": "NEW", "screen": SCREEN}
        self.assertEqual(self.device.status()["state"], "ready")

    def test_physical_watch_needs_a_team(self):
        devices = {"result": {"devices": [
            {"hardwareProperties": {"platform": "watchOS", "udid": "W", "reality": "physical", "marketingName": "Apple Watch Ultra 2"}, "deviceProperties": {"name": "W"}, "connectionProperties": {"pairingState": "paired"}},
            {"hardwareProperties": {"platform": "iOS", "udid": "P", "reality": "physical"}}]}}
        with mock.patch.object(direct_device, "run", return_value=(0, json.dumps(devices), "")):
            self.assertEqual([item["udid"] for item in list_watches(direct_device.run)], ["W"])
        watch = [{"udid": "W", "name": "W", "model": "Ultra 2", "simulator": False}]
        with mock.patch.object(direct_device, "list_watches", return_value=watch):
            self.assertEqual(self.call("wua_setup", action="configure", udid="W")["error"]["code"], "team_required")
            self.assertEqual(self.call("wua_setup", action="configure", udid="P", team_id="ABCDE12345")["error"]["code"], "watch_not_found")

    def test_device_channel_uses_the_runner_container(self):
        calls = []
        channel = DeviceChannel("W", "p.runner.xctrunner", lambda command, timeout: calls.append(command) or (0, "", ""))
        self.assertTrue(channel.push("/tmp/a", "Documents/in/1.json"))
        self.assertIn("to", calls[0])
        self.assertEqual(calls[0][calls[0].index("--domain-identifier") + 1], "p.runner.xctrunner")

    def test_known_failures_have_hints(self):
        self.assertEqual(diagnose("error: Developer Mode disabled")["code"], "developer_mode_off")
        self.assertEqual(diagnose("Unlock Apple Watch to Continue")["code"], "watch_locked")
        self.assertEqual(diagnose("xcodebuild: error: Timed out waiting for all destinations matching")["code"], "watch_unreachable")
        self.assertIsNone(diagnose("** BUILD SUCCEEDED **"))

    def test_account_changes_are_opt_in(self):
        for allowed in (False, True):
            with tempfile.TemporaryDirectory() as directory, mock.patch("direct_device.subprocess.run") as built, mock.patch("direct_device.os.execvp") as tested, \
                    mock.patch("direct_device.shutil.which", return_value="xcodegen"), mock.patch("direct_device.source_hash", return_value="h"), mock.patch.dict("os.environ"):
                DirectDevice(directory)._write("config.json", {"udid": "P", "simulator": False, "team_id": "ABCDE12345", "bundle_prefix": "a.b", "allow_provisioning": allowed})
                job(directory, "s")
            build, = [call.args[0] for call in built.call_args_list if "build-for-testing" in call.args[0]]
            self.assertEqual("-allowProvisioningUpdates" in build, allowed)
            self.assertEqual("-allowProvisioningUpdates" in tested.call_args.args[1], allowed)


if __name__ == "__main__":
    unittest.main()
