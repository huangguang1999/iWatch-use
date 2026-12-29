"""Properties of the Mac side. `World` plays the Mac, the watch and the bad link between them on one virtual clock, so that the
real server meets every order of delays, losses and repeats. tests/bugs.py puts each old bug back and expects a failure."""
import base64
import contextlib
import heapq
import io
import json
import os
from pathlib import Path
from random import Random
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from hypothesis import given, settings, strategies as st

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "server"), str(ROOT / "scripts")]
import direct_device
import install
import iwatch_use
import mcp_stdio
from direct_device import BUILT, DirectDevice, diagnose
from errors import WatchError

settings.register_profile("iwatch-use", deadline=None, max_examples=150)
settings.load_profile("iwatch-use")
APPS = ["com.example", "com.apple.NanoSettings", "com.apple.ShortcutsActions", "local.test.runner.xctrunner"]


def png(width, height):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)


class World:
    CLOCK_UPTIME_RAW = time.CLOCK_UPTIME_RAW
    DEVNULL, PIPE, TimeoutExpired = subprocess.DEVNULL, subprocess.PIPE, subprocess.TimeoutExpired

    def __init__(self, random, simulator=False):
        self.random, self.now, self.queue, self.serial = random, 5000.0, [], 0
        self.jobs, self.installed, self.locked, self.slow = {}, set(APPS), False, True
        self.sent, self.ran = [], []

    # The clock. Every wait of the server runs through here.
    def monotonic(self):
        return self.now

    def clock_gettime_ns(self, clock):
        self.now += 1e-6
        return int(self.now * 1e9)

    def time(self):
        return self.random.uniform(0, 2e9)  # The user, or a time server, may set the wall clock at any moment.

    def sleep(self, seconds):
        soonest = self.queue[0][0] if self.queue else self.now + 0.5
        self.pass_time(max(seconds, min(soonest - self.now, 0.5)))

    def pass_time(self, seconds):
        end = self.now + seconds
        while self.queue and self.queue[0][0] <= end:
            self.now, _, action = heapq.heappop(self.queue)
            action()
        self.now = end

    def after(self, delay, action):
        self.serial += 1
        heapq.heappush(self.queue, (self.now + delay, self.serial, action))

    # Commands on the Mac.
    def run(self, command, timeout=None, **_):
        words, report = " ".join(map(str, command)), {}
        quick = command[0] in ("ps", "security", "openssl") or not self.slow
        took = 0.01 if quick else self.random.choice([0.1, 0.6, 3, 24, 90])
        self.pass_time(min(took, timeout))
        if took > timeout:
            raise subprocess.TimeoutExpired(command, timeout)
        text = ""
        if command[0] == "ps":
            job = self.jobs.get(int(command[-1]))
            text = "xcodebuild IWU_SESSION=" + job.session if job and job.alive else ""
        elif "lockState" in words:
            report = {"passcodeRequired": self.locked}
        elif "info apps" in words:
            report = {"apps": [{"bundleIdentifier": key, "name": key.rsplit(".")[-1]} for key in sorted(self.installed)]}
        elif "list devices" in words:
            report = {"devices": [{"hardwareProperties": {"platform": "watchOS", "udid": udid, "reality": "physical"}, "connectionProperties": {"pairingState": "paired"}} for udid in ("U", "V")]}
        failed = not quick and self.random.random() < 0.2
        if "--json-output" in command and not failed:
            Path(command[-1]).write_text(json.dumps({"result": report}))
        return types.SimpleNamespace(returncode=int(failed), stdout=text, stderr="")

    def Popen(self, command, **_):
        return Copy(self, command) if "copy" in command else Job(self, command)

    def alive(self, pid):
        return pid in self.jobs and self.jobs[pid].alive

    def killpg(self, pid, number):
        if number == 9 or self.random.random() < 0.5:  # A stuck build ignores the first request.
            self.after(0 if number == 9 else self.random.choice([0, 1, 9]), lambda: setattr(self.jobs[pid], "alive", False))


class Copy:
    """devicectl copying one file: it may be slow, fail before or after the file is there, or be killed too late."""

    def __init__(self, world, command):
        self.returncode = None
        name = Path(command[command.index("--destination") + 1])
        text = Path(command[command.index("--source") + 1]).read_text()
        job = next((job for job in world.jobs.values() if job.session == name.parent.name), None)
        world.sent.append((name.stem, json.loads(text)))
        arrives, delay = world.random.random() < 0.7, world.random.choice([0.3, 0.6, 2, 9, 30, 70])

        def land():
            if arrives and job and (self.returncode is None or world.random.random() < 0.3):
                job.files[name.stem] = json.loads(text)
                world.after(0.03, job.look)
        world.after(delay, land)
        world.after(delay + world.random.choice([0.05, 1, 15]), lambda: self.end(0 if arrives and world.random.random() < 0.8 else 1))

    def end(self, code):
        self.returncode = code if self.returncode is None else self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.end(-9)

    def wait(self):
        return self.returncode


class Job:
    """The build and then the runner, which follows the rule of Inbox in Rules.swift: once each, never after a later one."""

    def __init__(self, world, command):
        self.world, self.session, self.log = world, command[-1], Path(command[-2]) / "direct/runner.log"
        self.pid, self.alive, self.busy, self.last, self.files = 100 + len(world.jobs), True, False, "", {}
        world.jobs[self.pid] = self
        built = world.random.choice([0.2, 5, 100])
        world.after(built, lambda: self.write(BUILT))
        world.after(built + 5, lambda: self.write('IWU {"session":"%s","screen":{"width":205,"height":251},"inbox":"/"}' % self.session))

    def write(self, text):
        noise = self.world.random.choice(["", "", "    t =     3.14s Tap Button\n", "IWU {broken\n", 'IWU {"id":"0","foreground":"someone else\'s"}\n'])
        if self.alive:
            with open(self.log, "a") as log:
                log.write(noise + "\n" + text + "\n")

    def look(self):
        waiting = sorted(name for name in self.files if name > self.last)
        if self.busy or not waiting or not self.alive:
            return
        self.busy, self.last = True, waiting[0]
        command, name = self.files[self.last], self.last
        self.write("IWU " + json.dumps({"id": name, "received": True}))
        self.world.ran.append((name, command))
        self.world.after(self.world.random.choice([0.05, 1, 6, 54]), lambda: self.finish(name, command))

    def finish(self, name, command):
        self.busy = False
        self.write("IWU " + json.dumps({"id": name, "op": command["op"], "foreground": "com.example", "png": base64.b64encode(png(410, 502)).decode()}))
        if command["op"] == "quit" or self.world.random.random() < 0.05:
            self.alive = self.world.random.random() < 0.2
        self.look()


@contextlib.contextmanager
def world(random):
    """The real server over a pretended watch that is configured and has a runner."""
    there = World(random)
    with tempfile.TemporaryDirectory() as directory, mock.patch.object(direct_device, "subprocess", there), mock.patch.object(direct_device, "time", there), \
            mock.patch.object(iwatch_use, "time", there), mock.patch.object(direct_device, "alive", there.alive), mock.patch.object(direct_device.os, "killpg", there.killpg):
        there.controllers = [iwatch_use.DirectController(DirectDevice(directory)) for _ in range(2)]  # Two assistants take turns.
        there.device = there.controllers[0].device
        there.device._write("config.json", {"udid": "U", "name": "W", "model": "Ultra 2", "simulator": False, "team_id": "ABCDE12345", "bundle_prefix": "local.test"})
        yield there
        direct_device.run.until = float("inf")


def call(there, name, /, **arguments):
    return mcp_stdio.call_tool(there.random.choice(there.controllers), name, arguments)


def start(there):
    there.slow = False
    there.device.start()
    while there.device.status()["state"] != "ready":
        there.pass_time(10)
        there.device.start()
    there.slow = True


names = st.sampled_from(["label", "label_contains", "element_id"])
selectors = st.dictionaries(names, st.sampled_from(["通用", "a", "😀"]), min_size=1)
actions = st.one_of(
    st.builds(lambda target: ("tap", target), selectors),
    st.builds(lambda x, y: ("long_press", {"x": x, "y": y}), st.integers(0, 200), st.floats(0, 200)),
    st.builds(lambda text: ("type_text", {"text": text}), st.text(st.characters(exclude_categories=["Cs"]), min_size=1, max_size=20)),
    st.builds(lambda key: ("open_app", {"bundle_id": key}), st.sampled_from(APPS + ["com.example.gone", "com.nope"])),
    st.sampled_from([("back", {}), ("crown", {"turns": -2}), ("press_button", {"name": "crown"}), ("swipe", {"direction": "up"}), ("wait", {"selector": {"type": "Button"}}), ("scroll_find", {"selector": {"label": "x"}})]))
calls = st.one_of(actions.map(lambda action: ("wua_" + action[0], action[1])), st.just(("wua_observe", {})), st.sampled_from([("wua_ready", {}), ("wua_apps", {}), ("wua_double_tap_gesture", {})]),
                  st.lists(actions, min_size=1, max_size=4).map(lambda steps: ("wua_batch", {"steps": [{"op": op, "args": arguments} for op, arguments in steps]})),
                  st.sampled_from([("wua_setup", {"action": action}) for action in ("start", "stop", "status", "devices")] + [("wua_setup", {"action": "configure", "udid": "V", "team_id": "ABCDE12345"})]))


class OneShot(unittest.TestCase):
    """0.1 and 0.2: calls outlasted the 60 s after which clients give up; opening an app that is not installed, or one without a screen,
    stopped the runner. 0.3.0: a tap was lost when an idle watch missed the first copy. 0.4: a late command ran after a newer one, a
    hung copy cost up to 20 s, an app removed within five minutes still stopped the runner, two processes mixed up their sessions."""

    @given(st.randoms(use_true_random=False), st.lists(calls, min_size=1, max_size=6))
    def test_any_calls_over_any_link(self, random, requests):
        with world(random) as there:
            start(there)
            for name, arguments in requests:
                if random.random() < 0.2:
                    there.installed.discard("com.example.gone") if "com.example.gone" in there.installed else there.installed.add("com.example.gone")
                there.locked = random.random() < 0.1
                before, sent, ran = there.now, len(there.sent), len(there.ran)
                result = call(there, name, **arguments)
                self.assertLessEqual(there.now - before, 60, "the client has given up on %s" % name)
                error = result.get("error", {})
                self.assertNotEqual(error.get("code"), "internal_error", error)
                new = [command for _, command in there.sent[sent:]]
                self.assertTrue(all(command == new[0] or command["op"] == "quit" for command in new))
                if error and error.get("action_executed") is False:
                    self.assertEqual([command for command in new if command["op"] != "quit"], [], "refused, yet sent")
                if new and not error and name not in ("wua_setup", "wua_ready"):
                    self.assertEqual([command["op"] for _, command in there.ran[ran:]].count(name[4:]), 1)
                    self.assertEqual(result["foreground"], "com.example", "someone else's answer")
                self.assertTrue(not error or error["code"] not in ("delivery_uncertain", "watch_timeout", "runner_exited") or error["uncertain"])
            there.pass_time(200)
            order = [name for name, _ in there.ran]
            self.assertEqual(order, sorted(set(order)), "a command ran twice or after a later one")
            self.assertEqual(len({name for name, _ in there.sent}), len({json.dumps([name, command]) for name, command in there.sent}))
            for _, command in there.ran:
                for step in command.get("steps", [command]):
                    self.assertFalse(step["op"] == "open_app" and (step["bundle_id"] in APPS[2:] or step["bundle_id"] == "com.nope"), "this stops the runner")

    @given(st.sampled_from(APPS + ["com.nope"]), st.booleans(), st.booleans())
    def test_only_an_installed_app_with_a_screen_is_opened(self, app, in_batch, locked):
        with world(Random(0)) as there:
            start(there)
            there.slow, there.locked, sent = False, locked, len(there.sent)
            step = {"bundle_id": app}
            result = call(there, "wua_batch", steps=[{"op": "back"}, {"op": "open_app", "args": step}]) if in_batch else call(there, "wua_open_app", **step)
        refusal = {"com.nope": "app_not_installed"}.get(app, "app_has_no_interface" if app in APPS[2:] else "watch_locked" if locked else None)
        self.assertEqual(result.get("error", {}).get("code") if refusal else None, refusal)
        self.assertEqual(len(there.sent) > sent, refusal is None)

    @given(st.randoms(use_true_random=False), actions)
    def test_a_tap_survives_a_lost_copy(self, random, action):
        with world(random) as there:
            start(there)
            there.slow, lost = False, []
            real, there.Popen = there.Popen, lambda command, **more: lost.append(1) or types.SimpleNamespace(poll=lambda: 1, kill=int, wait=int) if not lost else real(command, **more)
            with mock.patch.object(random, "random", return_value=0.5), mock.patch.object(random, "choice", side_effect=lambda items: items[0]):
                before, result = there.now, call(there, "wua_" + action[0], **action[1])
            if result.get("error", {}).get("action_executed") is not False:  # An app that is not installed is refused.
                self.assertNotIn("error", result)
                self.assertLess(there.now - before, 3)

    @given(st.randoms(use_true_random=False), st.booleans())
    def test_an_update_or_another_watch_replaces_the_runner(self, random, update):
        with world(random) as there:
            start(there)
            old, logs = there.device._read("session.json"), there.device.state / "build/dd/Logs"
            logs.mkdir(parents=True)
            there.slow = False
            if update:
                with mock.patch.object(direct_device, "runner_hash", return_value="new"):
                    there.device.start(0)
            else:
                there.device.configure("V", "ABCDE12345")
            self.assertFalse(there.alive(old["pid"]) or logs.exists())
            self.assertNotEqual(there.device._read("session.json").get("id"), old["id"])


class Requests(unittest.TestCase):
    """0.2: null for an argument left out was refused, and the message did not name the mistake. 0.4: half an emoji, bytes that are not
    UTF-8 or deep nesting ended the server, and a huge number was reported as an action that may have happened."""

    values = st.recursive(st.none() | st.booleans() | st.integers() | st.just(10 ** 400) | st.floats() | st.text(st.characters()) | st.sampled_from(["up", "tap", "both", "\ud800"]),
                          lambda child: st.lists(child, max_size=3) | st.dictionaries(st.sampled_from([*iwatch_use.SELECTOR_FIELDS, "x", "y", "steps", "op", "args", "selector", "expect", "observe", "\ud800"]), child, max_size=4), max_leaves=8)

    @given(st.lists(st.one_of(
        st.binary(max_size=40), st.integers(1, 200000).map(lambda depth: b'{"a":' + b"[" * depth), st.integers(900, 3000).map(lambda depth: b"[" * depth + b"]" * depth), values.map(lambda value: json.dumps(value).encode()),
        st.builds(lambda method, identifier, parameters: json.dumps({"jsonrpc": "2.0", "id": identifier, "method": method, "params": parameters}).encode(),
                  st.sampled_from(["initialize", "ping", "tools/list", "resources/list", "tools/call", "nope"]), values, values),
        st.builds(lambda name, arguments: json.dumps({"jsonrpc": "2.0", "id": "call", "method": "tools/call", "params": {"name": name, "arguments": arguments}}).encode(),
                  st.sampled_from([name for name in iwatch_use.SCHEMAS if name not in ("wua_setup", "wua_ready", "wua_apps")]), values),
        st.sampled_from([name for name in iwatch_use.SCHEMAS]).flatmap(lambda name: st.integers(100, 960).map(lambda depth: (
            '{"jsonrpc":"2.0","id":"call","method":"tools/call","params":{"name":"%s","arguments":%s1%s}}' % (name, '{"expect":' * depth, "}" * depth)).encode()))), max_size=5))
    def test_nothing_ends_the_server(self, lines):
        lines = [line.replace(b"\n", b"") for line in lines] + [b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}']
        with tempfile.TemporaryDirectory() as directory:
            controller, output = iwatch_use.DirectController(DirectDevice(directory)), io.StringIO()
            with mock.patch.object(controller, "act", side_effect=lambda command, observe: json.dumps(command, ensure_ascii=False).encode() and {"command": command}), mock.patch.object(direct_device, "devicectl", return_value=(None, "")), \
                    contextlib.redirect_stderr(io.StringIO()) as complaints:
                mcp_stdio.serve(controller, [line + b"\n" for line in [*lines, b'{"jsonrpc":"2.0","id":"end","method":"ping"}']], output)
        self.assertEqual(complaints.getvalue(), "")
        self.assertTrue(output.getvalue().isascii())
        answers = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([answer["id"] for answer in answers[-2:]], ["\ud800", "end"])
        for answer in answers:
            text = answer.get("result", {}).get("content", [{}])[0].get("text", "{}")
            self.assertNotIn(json.loads(text).get("error", {}).get("code"), ("internal_error",))

    @given(st.permutations([b"\xff\xfe not UTF-8", b"not json", b'{"jsonrpc":"2.0","method":"notifications/initialized"}', b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}',
                            b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}', b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"wua_setup","arguments":{"action":"status","udid":null}}}',
                            b'{"jsonrpc":"2.0","id":4,"method":"nope"}']))
    @settings(max_examples=5)
    def test_a_conversation(self, lines):
        with tempfile.TemporaryDirectory() as directory:
            done = subprocess.run([sys.executable, "-B", str(ROOT / "server/iwatch_use.py"), "--state-dir", directory], input=b"\n".join(lines) + b"\n", capture_output=True, timeout=60, env={**os.environ, "LC_ALL": "en_US.UTF-8", "PYTHONUTF8": "0"})
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual((done.returncode, done.stderr, sorted(answer["id"] or 0 for answer in answers)), (0, b"", [0, 0, 1, 2, 3, 4]))
        by_id = {answer["id"]: answer for answer in answers}
        self.assertEqual((by_id[1]["result"]["protocolVersion"], by_id[4]["error"]["code"]), ("2025-06-18", -32601))
        self.assertEqual({tool["name"] for tool in by_id[2]["result"]["tools"]}, set(iwatch_use.SCHEMAS))
        self.assertIn("not_configured", by_id[3]["result"]["content"][0]["text"])

    @given(calls, st.lists(st.sampled_from([*iwatch_use.SELECTOR_FIELDS, "x", "y", "expect", "observe", "region", "seconds"]), max_size=4), st.sampled_from([("lable", "a"), ("observe", "all"), ("x", 5000), ("text", ["a"]), ("turns", True)]))
    def test_null_is_left_out_and_mistakes_are_named(self, request, absent, mistake):
        name, arguments = request
        if name in ("wua_setup", "wua_ready", "wua_apps"):
            return
        delivered, controller = [], iwatch_use.DirectController(None)
        with mock.patch.object(controller, "act", side_effect=lambda command, observe: delivered.append((command, observe)) or {}), mock.patch.object(direct_device, "run"):
            for extra in ({}, {key: None for key in absent if key not in arguments}):
                self.assertEqual(mcp_stdio.call_tool(controller, name, {**arguments, **extra}), {})
            self.assertEqual(delivered[0], delivered[1])
            self.assertEqual(delivered[0][1], "both")
            key, value = mistake
            message = mcp_stdio.call_tool(controller, name, {**arguments, key: value})["error"]["message"]
        self.assertEqual(len(delivered), 2)
        self.assertIn(key, message)

    @given(st.sampled_from(["", "a", "通用", "😀"]), st.sampled_from(["\ud800", "\udfff", "\udc00\ud800"]), st.integers(309, 4000), st.sampled_from([1, -1]))
    def test_what_cannot_be_sent_is_refused(self, text, half, digits, sign):
        controller = iwatch_use.DirectController(None)
        with mock.patch.object(controller, "act", side_effect=AssertionError), mock.patch.object(direct_device, "run"):
            for name, arguments in (("wua_tap", {"label": text + half}), ("wua_type_text", {"text": half + text}), ("wua_wait", {"selector": {"element_id": half}}), ("wua_tap", {"x": sign * 10 ** digits, "y": 1}),
                                    ("wua_crown", {"turns": sign * 10 ** digits}), ("wua_scroll_find", {"selector": {"label": "a"}, "max_swipes": sign * 10 ** digits})):
                error = mcp_stdio.call_tool(controller, name, arguments)["error"]
                self.assertEqual((error["code"], error["uncertain"], error["action_executed"]), ("invalid_argument", False, False))

    @given(st.dictionaries(st.sampled_from([*iwatch_use.SELECTOR_FIELDS, "x", "y"]), st.just(1)), st.sampled_from(["tap", "long_press"]), st.booleans())
    def test_a_target_is_a_selector_or_a_point(self, given_fields, op, in_batch):
        arguments = {key: value if key in ("x", "y", "index") else "a" for key, value in given_fields.items()}
        selects, controller = {*arguments} & {*iwatch_use.SELECTOR_FILTERS}, iwatch_use.DirectController(None)
        right = {*arguments} == {"x", "y"} or selects and not {*arguments} & {"x", "y"}
        with mock.patch.object(controller, "act", return_value={}) as act, mock.patch.object(direct_device, "run"):
            result = mcp_stdio.call_tool(controller, "wua_batch", {"steps": [{"op": "back"}, {"op": op, "args": arguments}]}) if in_batch else mcp_stdio.call_tool(controller, "wua_" + op, arguments)
        self.assertEqual(act.called, bool(right))
        self.assertEqual(result.get("error", {}).get("code"), None if right else "invalid_argument")


class Sessions(unittest.TestCase):
    """0.1: a runner left from before counted as ready, and a process number used again was trusted and killed. 0.2: a failed build was
    waited for, or explained with a problem already solved. 0.4: the build and the server overwrote each other's notes."""

    messages = st.lists(st.sampled_from([BUILT, "note: building", "error: something new", "error: No profiles for 'a.b' were found", "Unlock Apple Watch to Continue", 'IWU {"session":"OLD","screen":{}}',
                                         'IWU {"session":"NEW","screen":{"width":1}}', 'IWU {"session":"NEW"', '{"session":"NEW","screen":{}}']), max_size=8)

    @given(messages, st.booleans())
    def test_the_state_follows_from_the_log(self, lines, running):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(direct_device, "owns", return_value=running):
            device = DirectDevice(directory)
            self.assertEqual(device.status()["state"], "not_configured")
            device._write("config.json", {"udid": "U"})
            self.assertEqual(device.status()["state"], "stopped")
            device._write("session.json", {"id": "NEW", "pid": 1, "started": 0})
            device.log.write_text("\n".join(lines) + "\n")
            status = device.status()
        ready = 'IWU {"session":"NEW","screen":{"width":1}}' in lines
        self.assertEqual(status["state"], ("ready" if running else "stopped") if ready else "failed" if not running else "starting" if BUILT in lines else "building")
        known = [line for line in lines if "No profiles" in line or "Unlock" in line]
        if status["state"] == "failed":
            self.assertEqual(status["problem"]["code"], "start_failed" if not known else "watch_locked" if "Unlock" in known[-1] else "signing_failed")
            errors = [line for line in lines if "error:" in line]
            self.assertTrue(all(line in status["problem"]["detail"] for line in errors))

    @given(st.sampled_from([
        ("error: Developer Mode disabled", "developer_mode_off"), ("Unlock Apple Watch to Continue", "watch_locked"), ("xcodebuild: error: Timed out waiting for all destinations matching", "watch_unreachable"),
        ("Unable to find a destination\nwatchOS 27.2 is not installed", "watchos_support_missing"), ("error: No profiles for 'a.b' were found", "signing_failed"), ("Timed out while enabling automation mode.", "automation_not_allowed"),
        ("tool 'xcodebuild' requires Xcode, but active developer directory '/Library/Developer/CommandLineTools' is a command line tools instance", "xcode_missing"),
        ("A connection to this device could not be established.\nThe device may no longer be paired with this machine.", "pairing_lost"), ("errSecInternalComponent", "keychain_locked"), ("** BUILD SUCCEEDED **", None)]),
        st.lists(st.sampled_from(["note: x", "Unlock Apple Watch to Continue", "error: Developer Mode disabled"]), max_size=3), st.text(st.characters(categories=["Zs", "Nd"]), max_size=20))
    def test_the_latest_problem_is_named(self, sample, earlier, noise):
        text, code = sample
        found = diagnose("\n".join([*(earlier if code else []), text, noise]))
        self.assertEqual(found and found["code"], code)

    @given(st.text("0123456789abcdef", min_size=8, max_size=8))
    @settings(max_examples=5)
    def test_a_reused_process_number_is_neither_trusted_nor_killed(self, session):
        stranger = subprocess.Popen(["/bin/sleep", "30"], start_new_session=True)
        try:
            with tempfile.TemporaryDirectory() as directory:
                device = DirectDevice(directory)
                device._write("config.json", {"udid": "U", "simulator": True})
                device._write("session.json", {"id": session, "pid": stranger.pid, "started": 0})
                device.log.write_text('IWU {"session":"%s","screen":{}}\n' % session)
                self.assertEqual(device.status()["state"], "stopped")
                device.stop()
            self.assertIsNone(stranger.poll())
            self.assertTrue(direct_device.owns(stranger.pid, "sleep 30"))
        finally:
            stranger.kill()
            stranger.wait()
        self.assertFalse(direct_device.alive(stranger.pid))

    @given(st.booleans(), st.booleans(), st.sampled_from([None, "runner", "xcode", "config"]))
    @settings(max_examples=12)
    def test_the_build(self, allowed, simulator, changed):
        """Your developer account is only touched when you allowed it, and the runner is built again exactly when something changed."""
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(direct_device.subprocess, "run") as ran, mock.patch.object(direct_device.os, "execvp") as tested, mock.patch.dict(os.environ), \
                mock.patch.object(direct_device, "devicectl", return_value=({}, "")), contextlib.redirect_stdout(io.StringIO()):
            ran.side_effect = lambda command, **_: types.SimpleNamespace(returncode=0, stdout="Xcode 27", stderr="")
            device, config = DirectDevice(directory), {"udid": "P", "simulator": simulator, "team_id": "ABCDE12345", "bundle_prefix": "a.b", "allow_provisioning": allowed}
            device._write("config.json", config)
            builds = lambda: [call.args[0] for call in ran.call_args_list if "build-for-testing" in call.args[0]]
            direct_device.job(directory, "s1")
            self.assertEqual(len(builds()), 1)
            if changed == "config":
                device._write("config.json", {**config, "bundle_prefix": "c.d"})
            if changed == "xcode":
                ran.side_effect = lambda command, **_: types.SimpleNamespace(returncode=0, stdout="Xcode 28", stderr="")
            with mock.patch.object(direct_device, "runner_hash", return_value="new") if changed == "runner" else contextlib.nullcontext():
                direct_device.job(directory, "s2")
            self.assertEqual(len(builds()), 2 if changed else 1)
            self.assertTrue(direct_device.runner_hash() and (device.state / "build/Runner/Rules.swift").is_file())
        for command in builds() + [call.args[1] for call in tested.call_args_list]:
            self.assertEqual("-allowProvisioningUpdates" in command, allowed and not simulator)
        self.assertIn("IWU_SESSION=s2", tested.call_args.args[1])  # owns() looks for it.

    @given(st.sampled_from([
        ("xcodebuild", "xcode-select: error: tool 'xcodebuild' requires Xcode, but active developer directory '/Library/Developer/CommandLineTools' is a command line tools instance", "xcode_missing"),
        ("lockState", "The device may no longer be paired with this machine.", "pairing_lost"), ("lockState", "", "watch_locked")]))
    @settings(max_examples=6)
    def test_what_prevents_a_start_is_named_first(self, case):
        part, said, code = case

        def run(command, timeout=30):
            if "--json-output" in command:
                Path(command[-1]).write_text('{"result":{"passcodeRequired":%s}}' % str(not said).lower())
            return int(bool(said) and part in " ".join(command)), "", said
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(direct_device, "run", side_effect=run), mock.patch.object(direct_device.subprocess, "Popen") as started:
            device = DirectDevice(directory)
            device._write("config.json", {"udid": "U", "simulator": False})
            with self.assertRaises(WatchError) as refused:
                device.start()
        self.assertEqual((refused.exception.data["code"], started.called), (code, False))

    @given(st.none() | st.lists(st.sampled_from(["com.b", "com.a", "x.runner.xctrunner", "com.apple.SystemIntents"]), unique=True), st.sampled_from(["", "A", "com", "zzz"]))
    def test_the_app_list(self, installed, query):
        report = None if installed is None else {"apps": [{"bundleIdentifier": key, "name": "Name of " + key[-1]} for key in installed]}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(direct_device, "devicectl", return_value=(report, "tunnel down")):
            controller = iwatch_use.DirectController(DirectDevice(directory))
            controller.device._write("config.json", {"udid": "U", "simulator": False})
            result = mcp_stdio.call_tool(controller, "wua_apps", {"query": query})
        if not installed:  # A watch without any app does not exist; the link has dropped.
            self.assertEqual(result["error"]["code"], "apps_unavailable")
            return
        usable = sorted(key for key in installed if key in ("com.a", "com.b"))
        found = [key for key in usable if query.lower() in key or query.lower() in ("name of " + key[-1])]
        self.assertEqual([app["bundle_id"] for app in result["apps"]], found)
        self.assertEqual("all" in result, not found)

    @given(st.lists(st.tuples(st.sampled_from(["ABCDE12345", "FGHIJ67890", "short"]), st.booleans()), max_size=5))
    def test_teams_come_from_valid_certificates(self, certificates):
        answers = iter([(0, "".join("-----BEGIN CERTIFICATE-----\n%d\n-----END CERTIFICATE-----\n" % index for index, _ in enumerate(certificates)), "")]
                       + [(0 if valid else 1, "subject=\n    CN=Apple Development: A\n    OU=%s\n    O=Example\n" % team, "") for team, valid in certificates])
        with mock.patch.object(direct_device, "run", side_effect=lambda command, timeout: next(answers)):
            self.assertEqual([team["team_id"] for team in direct_device.list_teams()], sorted({team for team, valid in certificates if valid and len(team) == 10}))

    @given(st.booleans(), st.booleans(), st.sampled_from([None, "ABCDE12345", "bad"]), st.integers(0, 2), st.sampled_from([None, "a.b", "nope", "a b.c"]))
    def test_configuring(self, known, paired, team, available, prefix):
        teams = [{"team_id": "ABCDE12345"}, {"team_id": "FGHIJ67890"}][:available]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(direct_device, "list_teams", return_value=teams), \
                mock.patch.object(direct_device, "list_watches", return_value=[{"udid": "W" if known else "X", "name": "W", "model": "Ultra 2", "simulator": False, "paired": paired}]):
            device = DirectDevice(directory)
            expected = ("watch_not_found" if not known else "watch_not_paired" if not paired else "team_required" if team is None and available != 1
                        else "invalid_argument" if team == "bad" or prefix not in (None, "a.b") else None)
            try:
                device.configure("W", team, prefix)
                self.assertIsNone(expected)
                self.assertEqual((device.config["team_id"], device.config["bundle_prefix"]), ("ABCDE12345", prefix or "com.abcde12345.iwatch-use"))
            except WatchError as error:
                self.assertEqual(error.data["code"], expected)
                self.assertFalse((device.state / "config.json").exists())

    @given(st.integers(1, 1000), st.integers(1, 1000), st.sampled_from([(205, 251), (162, 197)]))
    def test_images_are_private_and_map_to_points(self, width, height, size):
        with tempfile.TemporaryDirectory() as directory:
            controller = iwatch_use.DirectController(DirectDevice(directory))
            with mock.patch.object(controller.device, "ready", return_value={"screen": {"width": size[0], "height": size[1]}}), mock.patch.object(controller.device, "send", return_value={"png": base64.b64encode(png(width, height)).decode()}):
                result = controller.act({"op": "observe"}, "both")
            self.assertEqual(Path(result["image"]["path"]).stat().st_mode & 0o777, 0o600)
            for pixels, points, scale in zip((width, height), size, result["image"]["pixel_to_point"]):
                self.assertAlmostEqual(pixels * scale, points, delta=0.06)
            self.assertEqual([part["type"] for part in mcp_stdio.content_result(result)["content"]], ["text", "image"])
            for index in range(105):
                (controller.device.images / ("%d.png" % index)).touch()
            controller.device.images.joinpath("0.png").touch()
            with mock.patch.object(controller.device, "ready", return_value={"screen": {"width": 1, "height": 1}}):
                self.assertTrue(Path(controller.save(png(1, 1))["path"]).exists())
            self.assertEqual(len(list(controller.device.images.iterdir())), 100)

    @given(st.lists(st.floats(0, 2e9), min_size=2, max_size=6))
    def test_command_numbers_rise_whatever_the_clock_on_the_wall_says(self, times):
        with mock.patch.object(direct_device.time, "time", side_effect=times):
            found = [direct_device.number() for _ in times]
        self.assertEqual(found, sorted(set(found)))

    def test_command_numbers_rise_from_process_to_process(self):
        pythons = [sys.executable, "/usr/bin/python3"] * 2
        found = [subprocess.run([python, "-B", "-c", "import direct_device; print(direct_device.number())"], cwd=ROOT / "server", stdout=subprocess.PIPE, text=True, check=True).stdout for python in pythons]
        self.assertEqual(found, sorted(set(found)))
        self.assertEqual({len(line) for line in found}, {21})

    def test_one_user_at_a_time(self):
        with tempfile.TemporaryDirectory() as directory:
            with DirectDevice(directory).lock(), self.assertRaises(WatchError) as refused:
                with DirectDevice(directory).lock(timeout=0.1):
                    pass
            self.assertEqual(refused.exception.data["code"], "watch_busy")


class Installer(unittest.TestCase):
    """0.2: someone else's registration or skill of the same name was replaced, and one failing client stopped the other."""

    @given(st.sampled_from(["claude", "codex"]), st.lists(st.booleans(), min_size=1, max_size=3), st.sampled_from([None, "ours", "theirs"]), st.sampled_from([None, "ours", "theirs"]))
    @settings(max_examples=40)
    def test_only_our_own_entries_change(self, client, removals, registered, skill):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home, "CLAUDE_CONFIG_DIR": ""}):
            entry = [{"ours": "/x/server/iwatch_use.py", "theirs": "/x/else.py", None: None}[registered]]

            def run(*command):
                if command[1:3] == ("mcp", "add"):
                    self.assertIsNone(entry[0], "adding over an entry fails")
                    entry[0] = command[-1]
                if command[1:3] == ("mcp", "remove"):
                    entry[0] = None
                return types.SimpleNamespace(returncode=int(entry[0] is None) if command[1:3] == ("mcp", "get") else 0, stdout=str(entry[0]), stderr="")
            manifest = install.skill_folder(client) / "SKILL.md"
            if skill:
                manifest.parent.mkdir(parents=True)
                manifest.write_text("name: iwatch-use" if skill == "ours" else "name: something-else")
            with mock.patch.object(install, "run", side_effect=run):
                for remove in removals:
                    if "theirs" in (registered, skill):
                        with self.assertRaises(install.Failed):
                            install.change(client, client, remove)
                        self.assertEqual(entry[0], {"ours": "/x/server/iwatch_use.py", "theirs": "/x/else.py", None: None}[registered])
                        self.assertEqual(manifest.exists() and manifest.read_text()[6:], {"ours": "iwatch-use", "theirs": "something-else", None: False}[skill])
                    else:
                        install.change(client, client, remove)
                        self.assertEqual(entry[0], None if remove else str(ROOT / "server/iwatch_use.py"))
                        self.assertEqual(manifest.exists(), not remove)

    @given(st.sets(st.sampled_from(["claude", "codex"])), st.sets(st.sampled_from(["claude", "codex"])), st.booleans())
    @settings(max_examples=30)
    def test_one_client_does_not_stop_the_other(self, present, broken, remove):
        def change(client, cli, removing):
            if client in broken:
                raise install.Failed("no")
            changed.append((client, removing))
        changed = []
        with mock.patch.object(install, "change", side_effect=change), mock.patch.object(install, "run", return_value=types.SimpleNamespace(returncode=0)), mock.patch.object(install.shutil, "which", side_effect=lambda name: name if name in present else None), \
                mock.patch.object(sys, "argv", ["install.py"] + ["--uninstall"] * remove), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            if present:
                self.assertEqual(install.main(), int(bool(present & broken)))
            else:
                self.assertRaises(SystemExit, install.main)
        self.assertEqual(sorted(changed), [(client, remove) for client in sorted(present - broken)])


if __name__ == "__main__":
    unittest.main()
