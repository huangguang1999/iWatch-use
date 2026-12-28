import base64
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "scripts")]
import direct_device
import install
import iwatch_use
import mcp_stdio
from direct_device import DeviceChannel, DirectDevice, SimulatorChannel, diagnose, job, list_teams, list_watches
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

    problem = None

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
        self.alive = mock.Mock(return_value=True)
        for name in ("alive", "owns"):
            patcher = mock.patch.object(direct_device, name, side_effect=lambda pid, *state: self.alive())
            patcher.start()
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
        self.assertLess(sent.call_args.kwargs["timeout"], 60)  # Many MCP clients give up then.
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
        with mock.patch.object(direct_device, "run", return_value=(0, "Xcode 27", "")), self.assertRaises(direct_device.WatchError) as caught:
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

    def test_an_idle_watch_gets_a_second_look_but_never_a_second_tap(self):
        deliver = self.watch.push
        for name, arguments, calls, failed in (("wua_ready", {}, 2, False), ("wua_tap", {"label": "a"}, 1, True)):
            with mock.patch.object(direct_device, "runner_hash", return_value=None), \
                 mock.patch.object(self.watch, "push") as push:
                push.side_effect = lambda *paths, push=push: push.call_count > 1 and deliver(*paths)
                result = self.call(name, **arguments)
            self.assertEqual((push.call_count, "error" in result.get("observation", result)), (calls, failed))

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
        watch = [{"udid": "W", "name": "W", "model": "Ultra 2", "simulator": False, "paired": False}]
        teams = [{"team_id": "ABCDE12345", "name": "One"}, {"team_id": "FGHIJ67890", "name": "Two"}]
        with mock.patch.object(direct_device, "list_watches", return_value=watch), mock.patch.object(direct_device, "list_teams") as found, \
                mock.patch.object(self.device, "status", return_value={"state": "stopped"}):
            self.assertEqual(self.call("wua_setup", action="configure", udid="P", team_id="ABCDE12345")["error"]["code"], "watch_not_found")
            self.assertEqual(self.call("wua_setup", action="configure", udid="W", team_id="ABCDE12345")["error"]["code"], "watch_not_paired")
            watch[0]["paired"] = True
            for available in ([], teams):
                found.return_value = available
                error = self.call("wua_setup", action="configure", udid="W")["error"]
                self.assertEqual((error["code"], error["teams"]), ("team_required", available))
            found.return_value = teams[:1]
            self.assertNotIn("error", self.call("wua_setup", action="configure", udid="W", team_id=None))
        self.assertEqual((self.device.config["team_id"], self.device.config["bundle_prefix"]), ("ABCDE12345", "com.abcde12345.iwatch-use"))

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
        self.assertEqual(diagnose("Unable to find a destination\nwatchOS 27.2 is not installed")["code"], "watchos_support_missing")
        self.assertEqual(diagnose("Unlock Apple Watch to Continue\nerror: No profiles for 'a.b' were found")["code"], "signing_failed")
        self.assertIsNone(diagnose("** BUILD SUCCEEDED **"))

    def test_account_changes_are_opt_in(self):
        for allowed in (False, True):
            with tempfile.TemporaryDirectory() as directory, mock.patch("direct_device.subprocess.run") as built, mock.patch("direct_device.os.execvp") as tested, \
                    mock.patch("direct_device.run", return_value=(0, "Xcode 27", "")), mock.patch.dict("os.environ"):
                built.return_value.returncode = 0
                DirectDevice(directory)._write("config.json", {"udid": "P", "simulator": False, "team_id": "ABCDE12345", "bundle_prefix": "a.b", "allow_provisioning": allowed})
                job(directory, "s")
            build, = [call.args[0] for call in built.call_args_list if "build-for-testing" in call.args[0]]
            self.assertEqual("-allowProvisioningUpdates" in build, allowed)
            self.assertEqual("-allowProvisioningUpdates" in tested.call_args.args[1], allowed)
            self.assertIn("IWU_SESSION=s", tested.call_args.args[1])

    def test_background_services_are_hidden_and_refused(self):
        self.watch.installed += [{"name": "Shortcuts", "bundle_id": "com.apple.ShortcutsActions"}, {"name": "Runner", "bundle_id": "local.test.runner.xctrunner"}]
        self.assertEqual(len(self.call("wua_apps")["apps"]), 4)
        for service in ("com.apple.ShortcutsActions", "local.test.runner.xctrunner"):
            self.assertEqual(self.call("wua_open_app", bundle_id=service)["error"]["code"], "app_has_no_interface")
        self.assertEqual(self.watch.commands, [])

    def test_null_means_left_out_and_mistakes_are_named(self):
        self.assertNotIn("error", self.call("wua_tap", label="a", x=None, expect=None, observe=None))
        self.assertEqual({key for key, value in self.watch.commands[-1].items() if value is None}, set())
        for arguments, expected in (({"lable": "a"}, "lable"), ({"label": "a", "observe": "all"}, "screenshot"), ({"x": 5000, "y": 1}, "1000")):
            self.assertIn(expected, self.call("wua_tap", **arguments)["error"]["message"])
        self.assertIn("direction", self.call("wua_swipe")["error"]["message"])

    def test_a_watch_chosen_by_another_process_is_used(self):
        device = DirectDevice(self.device.state.parent)
        self.assertEqual(device.channel().udid, "U")
        self.assertIs(device.channel(), device.channel())
        device._write("config.json", {**device.config, "udid": "OTHER"})
        self.assertEqual(device.channel().udid, "OTHER")

    def test_a_slow_link_cannot_outlast_the_client(self):
        self.watch.reply = None
        started = time.monotonic()
        with mock.patch.object(iwatch_use, "CALL_LIMIT", 4.5):
            self.assertEqual(self.call("wua_tap", label="a")["error"]["code"], "watch_timeout")
        self.assertLess(time.monotonic() - started, 4.5)
        with mock.patch.object(direct_device, "run") as ran:
            self.device.run(["xcrun"], 25)
        self.assertLess(ran.call_args.args[1], 5)

    def test_the_app_list_is_looked_up_again_after_a_while(self):
        self.assertNotIn("error", self.call("wua_open_app", bundle_id="com.example"))
        self.watch.installed = self.watch.installed[:1]
        with mock.patch.object(iwatch_use, "APPS_AGE", 1e-6):
            self.assertEqual(self.call("wua_open_app", bundle_id="com.example")["error"]["code"], "app_not_installed")

    def test_teams_come_from_valid_certificates(self):
        pem = "-----BEGIN CERTIFICATE-----\n%s\n-----END CERTIFICATE-----\n"
        answers = iter([(0, pem % "a" + pem % "b" + pem % "c", ""),
                        (0, "subject=\n    CN=Apple Development: A\n    OU=ABCDE12345\n    O=Example\n", ""),
                        (0, "subject=\n    OU=ABCDE12345\n    O=Example\n", ""),
                        (1, "subject=\n    OU=EXPIRED123\n    O=Old\n", "")])
        self.assertEqual(list_teams(lambda command, timeout: next(answers)), [{"team_id": "ABCDE12345", "name": "Example"}])


class ProcessTests(unittest.TestCase):
    """Real child processes stand in for the build and the runner."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fake = Path(directory.name) / "fake"
        self.device = DirectDevice(Path(directory.name) / "state", FakeWatch({}))
        self.device._write("config.json", {"udid": "U", "simulator": True, "team_id": None, "bundle_prefix": "local.test"})
        real = direct_device.run
        for target, name, value in ((direct_device.sys, "executable", str(self.fake)),
                                    (direct_device, "run", lambda command, timeout=30: (0, "Xcode 27", "") if command[0] == "xcodebuild" else real(command, timeout))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.device.stop)
        warnings.simplefilter("ignore", ResourceWarning)  # The runner is meant to outlive the object that started it.

    def start(self, script, wait=20):
        self.fake.write_text("#!/bin/sh\n" + script)
        self.fake.chmod(0o700)
        return self.device.start(wait)

    def become_ready(self):
        self.device._write("session.json", {**self.device._read("session.json"), "phase": "testing", "ready": True, "screen": SCREEN})

    def test_failed_build_is_reported_at_once_with_its_reason(self):
        for output, code in (("error: No profiles for 'a.b' were found", "signing_failed"), ("error: something new", "start_failed")):
            started = time.monotonic()
            status = self.start('echo "%s"; exit 65' % output)
            self.assertLess(time.monotonic() - started, 10)
            self.assertEqual((status["state"], status["problem"]["code"], status["problem"]["detail"]), ("failed", code, output))

    def test_missing_xcode_is_named_before_anything_starts(self):
        error = "xcode-select: error: tool 'xcodebuild' requires Xcode, but active developer directory '/Library/Developer/CommandLineTools' is a command line tools instance"
        with mock.patch.object(direct_device, "run", return_value=(1, "", error)), self.assertRaises(WatchError) as caught:
            self.device.start()
        self.assertEqual(caught.exception.data["code"], "xcode_missing")
        self.assertEqual(self.device._read("session.json"), {})

    def test_a_lost_pairing_is_named_before_anything_starts(self):
        error = "ERROR: A connection to this device could not be established.\nFailed to authenticate with the device over Bluetooth. The device may no longer be paired with this machine."
        self.device._channel = DeviceChannel("W", "c", lambda command, timeout: (1, "", error))
        with self.assertRaises(WatchError) as caught:
            self.device.start()
        self.assertEqual(caught.exception.data["code"], "pairing_lost")
        self.assertEqual(self.device._read("session.json"), {})

    def test_stop_ends_a_build_and_a_deaf_runner(self):
        self.assertEqual(self.start("sleep 60", wait=0.1)["state"], "building")
        pid = self.device._read("session.json")["pid"]
        self.assertEqual(self.device.stop()["state"], "stopped")
        self.assertFalse(direct_device.alive(pid))
        self.start("trap '' TERM; while true; do sleep 0.1; done", wait=0.3)
        pid = self.device._read("session.json")["pid"]
        self.assertEqual(self.device.stop()["state"], "stopped")
        self.assertFalse(direct_device.alive(pid))

    def test_a_reused_pid_is_neither_trusted_nor_killed(self):
        stranger = subprocess.Popen(["/bin/sh", "-c", "sleep 30; :", str(self.device.state)], start_new_session=True)
        self.addCleanup(stranger.wait)
        self.addCleanup(stranger.kill)
        self.device._write("session.json", {"id": "0123abcd", "pid": stranger.pid, "phase": "testing", "ready": True, "screen": SCREEN, "started": 0})
        self.assertEqual(self.device.status()["state"], "stopped")
        self.device.stop()
        self.assertIsNone(stranger.poll())

    def test_an_updated_runner_replaces_the_running_one(self):
        self.start("sleep 60", wait=0.1)
        self.become_ready()
        before = self.device._read("session.json")
        self.assertEqual(self.device.start(0.1)["session"], before["id"])
        with mock.patch.object(direct_device, "runner_hash", return_value="new"):
            self.device.start(0.1)
        self.assertNotEqual(self.device._read("session.json")["id"], before["id"])
        self.assertFalse(direct_device.alive(before["pid"]))


class ServerTests(unittest.TestCase):
    def test_stdio_conversation(self):
        requests = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, {"method": "notifications/initialized"},
                    {"id": 2, "method": "tools/list"}, {"id": 3, "method": "ping"}, {"id": 4, "method": "nope"},
                    {"id": 5, "method": "tools/call", "params": {"name": "wua_tap", "arguments": {"label": "a"}}},
                    {"id": 6, "method": "tools/call", "params": {"name": "wua_setup", "arguments": {"action": "status", "udid": None}}}]
        text = "".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests) + "not json\n"
        with tempfile.TemporaryDirectory() as directory:
            done = subprocess.run([sys.executable, str(ROOT / "server/iwatch_use.py"), "--state-dir", directory], input=text, capture_output=True, text=True, timeout=60)
        answers = {answer["id"]: answer for answer in map(json.loads, done.stdout.splitlines())}
        self.assertEqual((done.returncode, done.stderr, set(answers)), (0, "", {1, 2, 3, 4, 5, 6, None}))
        self.assertEqual(answers[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({tool["name"] for tool in answers[2]["result"]["tools"]}, set(iwatch_use.SCHEMAS))
        self.assertEqual(answers[4]["error"]["code"], -32601)
        self.assertTrue(answers[5]["result"]["isError"])
        self.assertIn("not_configured", answers[6]["result"]["content"][0]["text"])


class InstallTests(unittest.TestCase):
    def test_someone_elses_registration_and_skill_are_left_alone(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": directory}):
            cli = Path(directory) / "claude"
            cli.write_text("#!/bin/sh\necho \"$@\" >> %s/calls\necho 'Args: /somewhere/else.py'\n" % directory)
            cli.chmod(0o700)
            skill = Path(directory) / "skills/iwatch-use/SKILL.md"
            for remove in (False, True):
                with self.assertRaises(install.Failed):
                    install.claude(str(cli), remove)
            self.assertEqual(set((Path(directory) / "calls").read_text().splitlines()), {"mcp get iwatch_use"})
            self.assertFalse(skill.exists())
            skill.parent.mkdir(parents=True)
            skill.write_text("name: something-else")
            with self.assertRaises(install.Failed):
                install.claude(str(cli), False)
            self.assertEqual(skill.read_text(), "name: something-else")


if __name__ == "__main__":
    unittest.main()
