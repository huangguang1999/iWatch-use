#!/usr/bin/env python3
"""Operates the configured watch or simulator at random and compares every screen with what the test app must show by then.

It installs that app afresh and otherwise touches only Settings, without changing any, and the watch face. A run stops at the first
difference; --seed repeats it."""
import argparse
import json
from pathlib import Path
from random import Random
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from direct_device import DirectDevice
from iwatch_use import DirectController
from mcp_stdio import call_tool

SETTINGS, FACE = "com.apple.NanoSettings", "com.apple.Carousel"
LIST = ["count", "input", "echo", "held", *("Row %d" % row for row in range(12)), "pages", "ask", "ask.system", "notify", "slow.idle", "slow.done", "slow", "twin.0", "twin.1", "twins"]


class Wrong(Exception):
    pass


def name(node):
    return node.get("id", node.get("label", "")).replace("fixture.", "")


class Run:
    def __init__(self, state, seed):
        self.device, self.random = DirectDevice(state), Random(seed)
        self.controller, self.times, self.trail, self.screen, self.fronts = DirectController(self.device), {}, [], {}, None
        self.waited = False  # Whether a notification banner has been met.
        self.shown = {"count": 0, "held": 0, "echo": "", "ask": "none", "twins": [0, 0], "slow.done": 0}
        self.next_page = None  # The sideways direction that turns to the next page; the other one in right-to-left languages.

    def need(self, true, what):
        if not true:
            raise Wrong(what)

    # Talking to the watch.
    def call(self, op, **arguments):
        self.trail.append((op, arguments))
        started = time.monotonic()
        result = json.loads(json.dumps(call_tool(self.controller, "wua_" + op, arguments)))
        self.times.setdefault(op, []).append(time.monotonic() - started)
        self.waited = self.waited or "waited_for_notification" in json.dumps(result)
        self.screen = result if "foreground" in result else result.get("error", {}).get("observation", {})
        if self.fronts and self.screen:
            # A recording or a call can take the screen of someone's watch at any time; never go on touching it.
            self.need(self.screen["foreground"] in self.fronts or op == "press_button" or self.screen.get("system_prompt") and "iWatch-use" in json.dumps(self.screen["nodes"]),
                      "something else is in front, so nothing more is sent")
        return result

    def do(self, *steps, refused=None):
        """Carries the steps out one by one or, at random, as one batch. The last one must succeed, or be refused with this code (or one of these)."""
        allowed = refused if isinstance(refused, tuple) else (refused,)
        if self.random.random() < 0.4:
            result = self.call("batch", steps=[{"op": op, "args": arguments} for op, arguments in steps], observe=self.random.choice(("tree", "both")))
            self.need(result.get("completed") == len(steps) - ("error" in result), "the batch stopped early")
            result = {**(result["steps"] or [{}])[-1], **result}
        else:
            for op, arguments in steps:
                result = self.call(op, **arguments)
                self.need("error" not in result or op == steps[-1][0], "a step failed")
        error = result.get("error", {})
        self.need(error.get("code") in allowed, "expected %s, not %s" % (refused or "success", error))
        self.need(not error or error["action_executed"] is (error["code"] == "expect_failed" or error.get("swipes", 0) > 0), "action_executed is wrong")
        self.agree()
        return result

    # What must be true of every screen.
    def nodes(self):
        return {name(node): node for node in self.screen.get("nodes", [])}

    def places(self):
        return [LIST.index(key) for key in self.nodes() if key in LIST]

    def agree(self):
        right = {"count": "Count %d" % self.shown["count"], "held": "Held %d" % self.shown["held"], "echo": "echo:" + self.shown["echo"], "ask": "Ask " + self.shown["ask"],
                 "twins": "Twins %d:%d" % tuple(self.shown["twins"]), "slow.done": "Slow Ready %d" % self.shown["slow.done"]}
        for key, node in self.nodes().items():
            self.need(key not in right or node["label"] == right[key], "%s should read %s" % (key, right.get(key)))

    def reach(self, key):
        places = self.places() or [0]
        selector = {"label": key} if key.startswith("Row") else {"element_id": "fixture." + key}
        found = self.do(("scroll_find", {"selector": selector, "direction": "down" if LIST.index(key) <= min(places) else "up", "max_swipes": 15}))
        self.need(name(found["found"]) == key, "found something else")
        return found["found"]

    def visible(self, *keys):
        self.need(set(keys) <= set(self.nodes()), "%s should be visible" % ", ".join(keys))

    # What a person might do. Each of these starts and ends in the list of the test app.
    def tap(self):
        """0.1: a button that also takes a long press swallowed taps."""
        x, y, width, height = self.reach("count")["rect"]
        ways = {"element_id": "fixture.count"}, {"label": "Count %d" % self.shown["count"]}, {"label_contains": "Count", "type": "Button"}, {"x": x + width / 2, "y": y + height / 2}
        self.shown["count"] += 1
        way = self.random.choice(ways)
        if self.random.random() < 0.3:
            self.do(("tap", {**way, "expect": {"label": "never"}}), refused="expect_failed")
        else:
            self.do(("tap", {**way, "expect": {"label": "Count %d" % self.shown["count"]}}))
        self.visible("count")

    def hold(self):
        self.reach("held")
        self.shown["held"] += 1
        self.do(("long_press", {"element_id": "fixture.held", "seconds": self.random.choice((0.7, 1))}))
        self.visible("held")

    def write(self):
        self.reach("input")
        text, replace = self.random.choice(("hello 手表 😀", "second", "-ok", "مرحبا", "42")), len(self.shown["echo"]) > 12 or self.random.random() < 0.5
        self.shown["echo"] = text if replace else self.shown["echo"] + text
        self.do(("tap", {"element_id": "fixture.input"}), ("type_text", {"text": text, "replace": replace, "verify": self.random.random() < 0.5}))
        self.reach("echo")

    def ask(self):
        self.reach("ask")
        choice = self.random.choice(("Keep", "Change"))
        self.do(("tap", {"element_id": "fixture.ask"}), ("wait", {"selector": {"label": choice}}))
        self.do(("tap", {"element_id": "fixture.ask"}), refused="element_not_found")
        self.shown["ask"] = choice.lower()
        self.do(("tap", {"label": choice}), ("wait", {"selector": {"label": "Ask " + choice.lower()}}))

    def slow(self):
        self.reach("slow")
        self.shown["slow.done"] += 1
        self.do(("tap", {"label_contains": "Slow", "type": "Button"}), ("wait", {"selector": {"label": "Slow Ready %d" % self.shown["slow.done"]}}))

    def twins(self):
        self.reach("twins")
        index = self.random.randrange(2)
        error = self.do(("tap", {"label": "Twin"}), refused="ambiguous_target")["error"]
        self.need([node["index"] for node in error["candidates"]] == [0, 1], "both twins should be offered")
        self.shown["twins"][index] += 1
        self.do(("tap", {"label": "Twin", "index": index}))
        self.visible("twins")

    def pages(self):
        """0.3.1: pages could not be turned, or the swipe went back."""
        self.reach("pages")
        page = 1
        self.do(("tap", {"element_id": "fixture.pages"}), ("wait", {"selector": {"label": "Page 1"}}))
        for direction in ["left", "right"][::self.random.choice((1, -1))] + self.random.choices(["left", "right"], k=2):
            self.do(("swipe", {"direction": direction}))
            now = next((number for number in (1, 2, 3) if "Page %d" % number in self.nodes()), None)
            if self.next_page is None and now == 2:
                self.next_page = direction
            page = min(page + 1, 3) if direction == self.next_page else max(page - 1, 1)
            self.need(now == page, "page %d should be shown" % page)
        self.do(("back", {}))
        self.visible("pages")

    def scroll(self):
        """0.1: a swipe flung the list past whole rows. 0.2 and 0.4: some swipes were taps."""
        width, height = (self.device.status()["screen"][side] for side in ("width", "height"))
        for direction in self.random.choices(("up", "down", "left", "right"), k=5):
            before, arguments = self.places(), {"direction": direction}
            if self.random.random() < 0.5:
                x, y = self.random.uniform(0, width - 30), self.random.uniform(0, height - 30)
                arguments["region"] = {"x": x, "y": y, "width": self.random.uniform(20, width - x), "height": self.random.uniform(20, height - y)}
            self.do(("swipe", arguments), refused=(None, "swipe_would_tap", "invalid_argument"))
            after = self.places()
            self.need(before and after, "the list should still be there")
            moved = after[0] - before[0]
            self.need({"up": moved >= 0, "down": moved <= 0}.get(direction, moved == 0), "the list moved the wrong way")
            self.need(after[0] <= before[-1] + 1 and before[0] <= after[-1] + 1, "rows were skipped")

    def turn(self):
        before, turns = self.places(), self.random.choice((-0.5, 0.5))
        self.do(("crown", {"turns": turns}))
        self.need((self.places()[0] - before[0]) * turns >= 0, "the crown turned the wrong way")

    def mistakes(self):
        size, before = self.device.status()["screen"], self.places()
        for op, arguments, code in ((("tap", {"label": "no such label"}, "element_not_found"), ("long_press", {"x": 999, "y": 5}, "point_outside_screen"), ("back", {}, "no_back_button"),
                                     ("swipe", {"direction": "up", "region": {"x": 0, "y": 0, "width": size["width"] + 10, "height": 100}}, "point_outside_screen"),
                                     ("wait", {"selector": {"label": "never"}, "timeout_seconds": 0.5}, "wait_timeout"), ("type_text", {"text": "a"}, "input_sheet_missing"),
                                     ("scroll_find", {"selector": {"label": "never"}, "max_swipes": 0}, "element_not_found"))):
            if self.random.random() < 0.5:
                self.do((op, arguments), refused=code)
        self.need(self.call("open_app", bundle_id="com.example.not-installed")["error"]["code"] == "app_not_installed", "this app is not installed")
        self.call("observe", mode="tree")
        self.need(self.places() == before, "nothing should have moved")

    def end(self):
        self.reach("slow")
        error = self.do(("scroll_find", {"selector": {"label": "never"}, "max_swipes": 15}), refused="element_not_found")
        self.need(error["error"]["reached_end"], "this is the end of the list")

    def elsewhere(self):
        """0.2: a sideways swipe opened a row. 0.3.0: steps failed while a notification banner came or left."""
        self.reach("notify")
        self.waited = False
        self.do(("tap", {"element_id": "fixture.notify"}), ("open_app", {"bundle_id": SETTINGS}))
        until = time.monotonic() + 20
        while "BackButton" in self.nodes():
            self.do(("back", {}))
        while not self.waited and time.monotonic() < until:
            time.sleep(self.random.random())
            for steps, there in (([("scroll_find", {"selector": {"element_id": "GENERAL_ID"}}), ("tap", {"element_id": "GENERAL_ID"})], "ABOUT_ID"), ([("swipe", {"direction": self.random.choice(("left", "right"))})], "ABOUT_ID"), ([("back", {})], "GENERAL_ID")):
                self.do(*steps, refused=(None, "swipe_would_tap") if steps[0][0] == "swipe" else None)
                self.visible(there)
        self.need(self.waited, "no notification banner was met")
        self.back_in_app()

    def leave(self):
        self.call("press_button", name="crown")
        self.need(self.screen["foreground"] == FACE, "the crown should leave the app")
        self.back_in_app()

    def back_in_app(self):
        self.do(("open_app", {"bundle_id": self.app}))
        self.need(self.places(), "the list should be there")

    # Once each.
    def begin(self):
        while not self.call("ready").get("ready"):
            self.need(self.device.status()["state"] in ("building", "starting"), "the runner did not start: %s" % self.device.status())
        config = self.device.config
        self.app, self.simulator = config["bundle_prefix"], config["udid"] if config["simulator"] else None
        product = next(self.device.state.glob("build/dd/Build/Products/*/IWatchUseHost.app"))
        tool = ["xcrun", "simctl"] if self.simulator else ["xcrun", "devicectl", "device"]
        for command in (["uninstall", self.simulator, self.app], ["install", self.simulator, str(product)]) if self.simulator else (["uninstall", "app", "--device", config["udid"], self.app], ["install", "app", "--device", config["udid"], str(product)]):
            subprocess.run([*tool, *command], check=command[0] == "install", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        found = self.call("apps", query="iWatch-use")["apps"]
        self.need([app["bundle_id"] for app in found] == [self.app] and len(self.call("apps", query="no such app")["all"]) > 1, "the app list is wrong")
        self.back_in_app()
        self.fronts = (self.app, SETTINGS)

    def system_prompt(self):
        """0.3.0: XCTest answered prompts by itself. 0.3.1: opening an app removed a prompt nobody had seen."""
        self.reach("ask.system")
        self.do(("tap", {"element_id": "fixture.ask.system"}))
        time.sleep(3)
        self.do(("open_app", {"bundle_id": SETTINGS}), refused="foreground_changed")
        self.need(self.screen.get("system_prompt"), "the prompt should be shown")
        self.do(("tap", {"element_id": "fixture.ask.system"}), refused="element_not_found")
        self.do(("open_app", {"bundle_id": SETTINGS}), refused="system_prompt")
        self.do(("crown", {"turns": 1}))  # "Allow" comes last in every language and may start below the screen.
        self.do(("tap", {"label": [node["label"] for node in self.screen["nodes"] if node["type"] in ("Button", "Cell") and node.get("label")][-1]}))
        self.do(("wait", {"selector": {"label": "System allowed"}}))

    def action_button(self):
        """0.3.1: a system page that is no alert was not noticed. Not on a real watch, where the button may start a workout or a dive."""
        self.fronts = None
        result, cancel = self.call("press_button", name="action"), "carousel.actionButtonMiniBuddy.button.cancel"
        if result.get("error", {}).get("code") != "unsupported_button" and cancel in self.nodes():
            self.need(self.screen.get("system_prompt"), "this page covers the app")
            self.do(("tap", {"element_id": "fixture.count"}), refused="element_not_found")
            self.do(("tap", {"element_id": cancel}))
            self.need(self.screen["foreground"] == self.app, "the app should be back")

    def memory(self):
        """0.3.0: every look kept 55 KB."""
        def used():
            lines = subprocess.run(["ps", "-axo", "rss=,command="], stdout=subprocess.PIPE, text=True, check=True).stdout.splitlines()
            return sum(int(line.split()[0]) for line in lines if self.simulator in line and "IWatchUseRunner-Runner.app/" in line)
        before = used()
        for _ in range(300):
            self.call("observe")
        self.need(before and used() - before < 8000, "the runner grew from %d to %d KB" % (before, used()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir")
    parser.add_argument("--seed", type=int, default=int(time.time()))
    parser.add_argument("--rounds", type=int, default=13, help="13 does everything once")
    arguments = parser.parse_args()
    run = Run(arguments.state_dir, arguments.seed)
    try:
        run.begin()
        run.system_prompt()
        actions = [run.tap, run.hold, run.write, run.ask, run.slow, run.twins, run.pages, run.scroll, run.mistakes, run.end, run.elsewhere, run.leave, run.turn]
        rounds = actions + run.random.choices(actions[:9], k=max(arguments.rounds - len(actions), 0))
        run.random.shuffle(rounds)
        for action in rounds + [run.action_button, run.memory] * bool(run.simulator):
            started = time.monotonic()
            action()
            print("%-14s %5.1f s" % (action.__name__, time.monotonic() - started), flush=True)
    except Wrong as problem:
        print("FAILED with --seed %d: %s\nLast calls: %s\nScreen: %s" % (arguments.seed, problem, json.dumps(run.trail[-4:], ensure_ascii=False), json.dumps(run.screen, ensure_ascii=False)[:4000]))
        return 1
    print("passed; seconds (median/max): " + ", ".join("%s %.2f/%.2f" % (op, sorted(values)[len(values) // 2], max(values)) for op, values in run.times.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
