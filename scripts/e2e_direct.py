#!/usr/bin/env python3
"""End-to-end check of direct mode over MCP stdio against the configured watch.

It only touches the bundled fixture app, Settings (read-only) and the watch face.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


class Interrupted(Exception):
    pass


class Client:
    def __init__(self, state_dir):
        command = [sys.executable, str(ROOT / "server/iwatch_use.py")] + (["--state-dir", state_dir] if state_dir else [])
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.sequence, self.times, self.expected_apps = 0, [], ()

    def request(self, method, **params):
        self.sequence += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.sequence, "method": method, "params": params}, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())["result"]

    def call(self, name, /, **arguments):
        started = time.monotonic()
        result = self.request("tools/call", name=name, arguments=arguments)
        self.times.append((name, time.monotonic() - started))
        data = json.loads(result["content"][0]["text"])
        # A recording or workout app can take the screen back at any time; never keep gesturing at it.
        screen = data if "foreground" in data else data.get("error", {}).get("observation", {})
        front = screen.get("foreground")
        ours = screen.get("system_prompt") and "iWatch-use" in json.dumps(screen.get("nodes"))
        if self.expected_apps and front and front not in self.expected_apps and name != "wua_press_button" and not ours:
            raise Interrupted("%s returned with %s in front; stopped so nothing else is sent to it." % (name, front))
        return data


def find(result, **wanted):
    nodes = result.get("nodes") or result.get("error", {}).get("observation", {}).get("nodes") or []
    return next((node for node in nodes if all(node.get(key) == value for key, value in wanted.items())), None)


def rows(result):
    return [node["label"] for node in result.get("nodes", []) if node.get("label", "").startswith("Row ")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir")
    client = Client(parser.parse_args().state_dir)
    failures = []

    def check(name, passed, detail=""):
        print(("PASS " if passed else "FAIL ") + name + ("" if passed else "  " + str(detail)[:6000]), flush=True)
        if not passed:
            failures.append(name)

    try:
        assert client.request("initialize", protocolVersion="2025-11-25")["serverInfo"]["name"] == "iwatch-use"
        assert "wua_crown" in [tool["name"] for tool in client.request("tools/list")["tools"]]
        ready = client.call("wua_ready")
        while ready.get("state") in ("building", "starting"):
            time.sleep(5)
            ready = client.call("wua_ready")
        check("ready", ready.get("ready"), ready)
        if failures:
            return 1
        state = Path(ready["observation"]["image"]["path"]).parents[1]
        config = json.loads((state / "config.json").read_text())
        prefix = config["bundle_prefix"]
        # Xcode installs only the runner; the fixture app stays in the build products, and the watch may hold an older one.
        product = next(state.glob("build/dd/Build/Products/*/IWatchUseHost.app"))
        command = ["simctl", "install", config["udid"]] if config["simulator"] else ["devicectl", "device", "install", "app", "--device", config["udid"]]
        subprocess.run(["xcrun", *command, str(product)], check=True, stdout=subprocess.DEVNULL)

        # An earlier run may have left the list scrolled; every position below assumes the top.
        client.call("wua_open_app", bundle_id=prefix, observe="none")
        client.call("wua_crown", turns=-5, observe="none")
        result = client.call("wua_open_app", bundle_id=prefix)
        start = find(result, id="fixture.count")
        check("open app", result.get("foreground") == prefix and start, result)
        if failures:
            return 1
        client.expected_apps = (prefix, "com.apple.NanoSettings")
        count = int(start["label"].split()[1])
        result = client.call("wua_tap", element_id="fixture.count")
        check("tap element", find(result, label="Count %d" % (count + 1)), result)
        x, y, width, height = start["rect"]
        result = client.call("wua_tap", x=x + width / 2, y=y + height / 2)
        check("tap point", find(result, label="Count %d" % (count + 2)), result)
        client.call("wua_tap", element_id="fixture.input", observe="none")
        result = client.call("wua_type_text", text="hello 手表 😀", replace=True)
        check("type Chinese and emoji", find(result, label="echo:hello 手表 😀"), result)
        client.call("wua_tap", element_id="fixture.input", observe="none")
        result = client.call("wua_type_text", text="second", replace=True)
        check("replace text", find(result, label="echo:second"), result)

        result = client.call("wua_swipe", direction="up")
        held = find(result, id="fixture.held")
        check("swipe reveals next controls", held, result)
        if held:
            result = client.call("wua_long_press", element_id="fixture.held", seconds=1)
            check("long press", find(result, label="Held %d" % (int(held["label"].split()[1]) + 1)), result)

        result = client.call("wua_crown", turns=1)
        moved = rows(result)
        check("crown moves toward end", moved and "Row 0" not in moved, result)
        result = client.call("wua_crown", turns=-2)
        check("crown moves back", "Row 0" in rows(result) or find(result, id="fixture.count"), result)
        result = client.call("wua_swipe", direction="up")
        check("swipe up", rows(result) and rows(result) != moved and not find(result, id="fixture.count"), result)
        client.call("wua_crown", turns=-3, observe="none")

        result = client.call("wua_tap", label="no such label")
        check("missing element is refused without input", result.get("error", {}).get("code") == "element_not_found" and result["error"]["action_executed"] is False, result)
        result = client.call("wua_tap", x=999, y=5)
        check("off-screen point is refused", result.get("error", {}).get("code") == "point_outside_screen", result)

        result = client.call("wua_open_app", bundle_id="com.example.not-installed")
        check("app that is not installed is refused without hanging", result.get("error", {}).get("code") == "app_not_installed" and "error" not in client.call("wua_observe", mode="tree"), result)

        result = client.call("wua_open_app", bundle_id="com.apple.NanoSettings")
        while find(result, id="BackButton"):
            result = client.call("wua_back")
        check("system app controls", result.get("foreground") == "com.apple.NanoSettings" and len(result.get("nodes", [])) >= 3, result)
        for _ in range(4):
            if find(result, id="GENERAL_ID"):
                break
            result = client.call("wua_swipe", direction="up")
        inside = client.call("wua_tap", element_id="GENERAL_ID")
        sideways = client.call("wua_swipe", direction="left")
        check("sideways swipe does not tap a row", find(sideways, id="ABOUT_ID"), sideways)
        # Scrolled rows sit right next to the lines a swipe may take.
        scrolled = [(client.call("wua_crown", turns=0.25, observe="none"), client.call("wua_swipe", direction=direction))[1] for direction in ("left", "left", "right")]
        title = (find(sideways, type="NavigationBar") or {}).get("id")
        # Full-width rows on a small watch can leave no safe line; refusing is then the right answer.
        stayed = [find(result, id=title, type="NavigationBar") and result.get("error", {}).get("code") in (None, "swipe_would_tap") for result in scrolled]
        check("sideways swipe on a scrolled list does not tap a row", title and all(stayed), scrolled)
        back = client.call("wua_back")
        check("open Settings > General and go back", find(inside, id="ABOUT_ID") and find(back, id="GENERAL_ID"), {"inside": inside, "back": back})
        result = client.call("wua_press_button", name="crown")
        check("crown press leaves app", result.get("foreground") == "com.apple.Carousel", result)

        apps = client.call("wua_apps", query="iWatch-use")
        host_app = next((item for item in apps.get("apps", []) if item["name"] == "iWatch-use"), None)
        missed_apps = client.call("wua_apps", query="no-such-watch-app-xyz")
        opened = client.call("wua_open_app", bundle_id=host_app["bundle_id"]) if host_app else {}
        check("apps finds fixture app and opens it",
              host_app and host_app["bundle_id"] == prefix and missed_apps.get("apps") == [] and len(missed_apps.get("all", [])) >= 2
              and opened.get("foreground") == prefix and find(opened, id="fixture.count"),
              {"apps": apps, "missed": missed_apps, "opened": opened})

        client.call("wua_tap", element_id="fixture.input", observe="none")
        verified_replace = client.call("wua_type_text", text="ver", replace=True, verify=True)
        client.call("wua_tap", element_id="fixture.input", observe="none")
        verified_append = client.call("wua_type_text", text="-ok", replace=False, verify=True)
        check("type_text verify replace and append",
              verified_replace.get("submitted") is True and find(verified_replace, label="echo:ver")
              and verified_append.get("submitted") is True and find(verified_append, label="echo:ver-ok"),
              {"replace": verified_replace, "append": verified_append})

        sw, sh = ready["screen"]["width"], ready["screen"]["height"]
        bad_region = client.call("wua_swipe", direction="up", region={"x": 0, "y": 0, "width": sw + 10, "height": sh})
        region_swipe = client.call("wua_swipe", direction="up", region={"x": 10, "y": 40, "width": sw - 20, "height": sh - 50})
        check("region swipe and bounds check",
              bad_region.get("error", {}).get("code") == "point_outside_screen"
              and (find(region_swipe, id="fixture.held") or rows(region_swipe)),
              {"bad": bad_region, "swipe": region_swipe})

        zero_miss = client.call("wua_scroll_find", selector={"element_id": "fixture.slow"}, max_swipes=0)
        visible_row = (rows(region_swipe) or ["Held"])[0]
        zero_hit = client.call("wua_scroll_find", selector={"label_contains": visible_row}, max_swipes=0)
        check("scroll_find zero swipes",
              zero_miss.get("error", {}).get("code") == "element_not_found"
              and zero_miss["error"].get("swipes") == 0 and zero_miss["error"].get("reached_end") is False
              and zero_miss["error"].get("action_executed") is False
              and zero_hit.get("swipes") == 0 and zero_hit.get("found"),
              {"miss": zero_miss, "hit": zero_hit})

        found_slow = client.call("wua_scroll_find", selector={"element_id": "fixture.slow"}, direction="up", max_swipes=12)
        check("scroll_find finds target",
              found_slow.get("found", {}).get("id") == "fixture.slow" and found_slow.get("swipes", 0) >= 1,
              found_slow)

        wait_fail = client.call("wua_wait", selector={"label": "NeverAppears"}, timeout_seconds=0.5)
        check("wait timeout",
              wait_fail.get("error", {}).get("code") == "wait_timeout" and wait_fail["error"].get("action_executed") is False,
              wait_fail)

        client.call("wua_tap", element_id="fixture.slow", observe="none")
        waited = client.call("wua_wait", selector={"element_id": "fixture.slow.done"}, timeout_seconds=5)
        slow_label = waited.get("found", {}).get("label", "")
        check("wait finds delayed element",
              slow_label.startswith("Slow Ready "),
              waited)

        slow_num = int(slow_label.split()[-1]) if slow_label.startswith("Slow Ready ") else 0
        tapped_slow = client.call("wua_tap", label_contains="Slow", type="Button",
                                  expect={"label": "Slow Ready %d" % (slow_num + 1)})
        check("label_contains and type", "error" not in tapped_slow, tapped_slow)
        check("expect success",
              tapped_slow.get("expect_met") is True and find(tapped_slow, label="Slow Ready %d" % (slow_num + 1)),
              tapped_slow)

        at_end = client.call("wua_scroll_find", selector={"label": "NoSuchRowEver"}, direction="up", max_swipes=8)
        check("scroll_find detects reached_end",
              at_end.get("error", {}).get("code") == "element_not_found"
              and at_end["error"].get("reached_end") is True and at_end["error"].get("swipes", 0) >= 1,
              at_end)

        twins_node = find(at_end, id="fixture.twins")
        twin_a, twin_b = (int(part) for part in twins_node["label"].split()[1].split(":")) if twins_node else (0, 0)
        ambiguous = client.call("wua_tap", label="Twin")
        amb_err = ambiguous.get("error", {})
        check("duplicate label refused without tapping",
              amb_err.get("code") == "ambiguous_target" and amb_err.get("action_executed") is False
              and [c.get("index") for c in amb_err.get("candidates", [])] == [0, 1]
              and find(ambiguous, label="Twins %d:%d" % (twin_a, twin_b)),
              ambiguous)

        picked = client.call("wua_tap", label="Twin", index=1)
        check("index selects second twin",
              find(picked, label="Twins %d:%d" % (twin_a, twin_b + 1)),
              picked)

        expect_fail = client.call("wua_tap", label="Twin", index=0, expect={"label": "ImpossibleExpectation"})
        check("expect failure keeps observation",
              expect_fail.get("error", {}).get("code") == "expect_failed"
              and expect_fail["error"].get("action_executed") is True
              and find(expect_fail, label="Twins %d:%d" % (twin_a + 1, twin_b + 1)),
              expect_fail)

        client.call("wua_scroll_find", selector={"element_id": "fixture.ask"}, direction="down")
        asked = client.call("wua_tap", element_id="fixture.ask")
        covered = client.call("wua_tap", element_id="fixture.ask")
        answers = [client.call("wua_batch", steps=[{"op": "tap", "args": {"label": "Change"}}, {"op": "wait", "args": {"selector": {"label": "Ask change"}}}]),
                   client.call("wua_batch", steps=[{"op": "tap", "args": {"element_id": "fixture.ask"}}, {"op": "tap", "args": {"label": "Keep"}}, {"op": "wait", "args": {"selector": {"label": "Ask keep"}}}])]
        check("alert covers the app and takes the chosen answer",
              find(asked, label="Change") and covered.get("error", {}).get("action_executed") is False and not any("error" in answer for answer in answers),
              [asked, covered, answers])

        client.call("wua_scroll_find", selector={"element_id": "fixture.pages"}, direction="down")
        client.call("wua_tap", element_id="fixture.pages")
        turned = [client.call("wua_swipe", direction=direction) for direction in ("left", "right")]
        pages = [next((page for page in (1, 2, 3) if find(result, label="Page %d" % page)), None) for result in turned]
        returned = client.call("wua_back")
        # Right-to-left languages turn pages the other way round.
        check("sideways swipe turns a page and does not go back", pages in ([2, 1], [1, 2]) and find(returned, id="fixture.pages"), [turned, returned])

        client.call("wua_scroll_find", selector={"element_id": "fixture.ask.system"})
        client.call("wua_tap", element_id="fixture.ask.system")
        time.sleep(3)
        unseen = client.call("wua_open_app", bundle_id="com.apple.NanoSettings")
        prompt = unseen.get("error", {}).get("observation", {})
        if prompt.get("system_prompt"):  # watchOS asks only once per installation; afterwards the earlier answer comes back at once.
            behind = client.call("wua_tap", element_id="fixture.ask.system")
            leaving = client.call("wua_open_app", bundle_id="com.apple.NanoSettings")
            shown = client.call("wua_crown", turns=1)  # "Allow" comes last in every language and may start below the screen.
            answer = next((node["label"] for node in reversed(shown.get("nodes", [])) if node["type"] in ("Button", "Cell") and node.get("label")), "no answer visible")
            client.call("wua_tap", label=answer)
            check("system prompt is readable and left to the caller", [step.get("error", {}).get("code") for step in (unseen, behind, leaving)] == ["foreground_changed", "element_not_found", "system_prompt"]
                  and leaving["error"]["observation"].get("system_prompt"), [unseen, behind, leaving])
        else:
            client.call("wua_open_app", bundle_id=prefix)
        settled = client.call("wua_wait", selector={"label": "System allowed"}, timeout_seconds=3)
        allowed = "error" not in settled
        check("system prompt is answered", allowed or find(settled, label="System denied"), settled)

        if allowed:
            client.call("wua_scroll_find", selector={"element_id": "fixture.notify"})
            client.call("wua_tap", element_id="fixture.notify", observe="none")
            steps = [client.call("wua_open_app", bundle_id="com.apple.NanoSettings")]
            until = time.monotonic() + 20
            while time.monotonic() < until and "error" not in steps[-1] and not any(step.get("waited_for_notification") for step in steps):
                steps.append(client.call("wua_back") if find(steps[-1], id="ABOUT_ID") else client.call("wua_tap", element_id="GENERAL_ID"))
            check("notification banner is waited out", steps[-1].get("waited_for_notification") and "error" not in steps[-1] and not steps[-1].get("system_prompt")
                  and find(steps[-1], id="ABOUT_ID" if len(steps) % 2 == 0 else "GENERAL_ID"), steps[-2:])
            settled = client.call("wua_open_app", bundle_id=prefix)
        else:
            print("SKIP notification banner is waited out  (notifications were not allowed for the test app)")

        top = settled
        for _ in range(4):
            if find(top, id="fixture.count"):
                break
            top = client.call("wua_crown", turns=-4)
        top_count = find(top, id="fixture.count")
        c0 = int(top_count["label"].split()[1]) if top_count else 0

        batch_ok = client.call("wua_batch", steps=[
            {"op": "tap", "args": {"element_id": "fixture.count"}},
            {"op": "tap", "args": {"element_id": "fixture.input"}},
            {"op": "type_text", "args": {"text": "batchOK", "replace": True, "verify": True}},
            {"op": "wait", "args": {"selector": {"label": "echo:batchOK"}, "timeout_seconds": 3}},
        ])
        check("batch all steps succeed",
              "error" not in batch_ok and batch_ok.get("completed") == 4 and len(batch_ok.get("steps", [])) == 4
              and find(batch_ok, label="Count %d" % (c0 + 1)) and find(batch_ok, label="echo:batchOK"),
              batch_ok)

        batch_mid = client.call("wua_batch", steps=[
            {"op": "tap", "args": {"element_id": "fixture.count"}},
            {"op": "tap", "args": {"label": "DoesNotExistAnywhere"}},
            {"op": "tap", "args": {"element_id": "fixture.count"}},
        ])
        check("batch stops at error after partial progress",
              batch_mid.get("completed") == 1 and batch_mid.get("stopped_at") == 1
              and len(batch_mid.get("steps", [])) == 1
              and batch_mid.get("error", {}).get("code") == "element_not_found"
              and batch_mid["error"].get("action_executed") is False
              and find(batch_mid, label="Count %d" % (c0 + 2)),
              batch_mid)

        client.expected_apps = ()
        if config["simulator"]:  # On someone's watch the Action button may start a workout or a dive.
            page = client.call("wua_press_button", name="action")
            cancel = find(page, id="carousel.actionButtonMiniBuddy.button.cancel")
            if cancel:  # Shown until a function is chosen. It is not an alert, and the app below still counts as in front.
                behind = client.call("wua_tap", element_id="fixture.count")
                closed = client.call("wua_tap", element_id=cancel["id"])
                check("system page that is no alert covers the app", page.get("system_prompt") and behind.get("error", {}).get("code") == "element_not_found"
                      and closed.get("foreground") == prefix and not closed.get("system_prompt"), [page, behind, closed])
            else:
                print("SKIP system page that is no alert covers the app  (no Action button, or it already has a function)")
        client.call("wua_press_button", name="crown", observe="none")
        for _ in range(5):
            client.call("wua_observe")
    except Interrupted as error:
        check("not interrupted", False, error)
    finally:
        client.process.stdin.close()
        client.process.wait(10)
    summary = {}
    for name, seconds in client.times[1:]:
        summary.setdefault(name, []).append(seconds)
    print("seconds (median/max): " + ", ".join("%s %.2f/%.2f" % (name, sorted(values)[len(values) // 2], max(values)) for name, values in summary.items()))
    print("FAILED: " + ", ".join(failures) if failures else "ALL PASSED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
