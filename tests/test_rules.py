"""Properties of runner/Runner/Rules.swift, the decisions made on the watch, tried with random screens.

Each class docstring names the bugs its properties came from; tests/bugs.py puts every one of them back and expects a failure."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from hypothesis import given, settings, strategies as st

from tests import test_server

settings.register_profile("iwatch-use", deadline=None, max_examples=300)
settings.load_profile("iwatch-use")
ROOT = Path(__file__).resolve().parents[1]
CONTROLS = ("Button", "Cell", "Link", "Switch", "Toggle", "Slider", "TextField")
FACE, APP = "com.apple.Carousel", "com.example"


def setUpModule():
    global rules, directory
    directory = tempfile.TemporaryDirectory()
    program = Path(directory.name) / "rules"
    subprocess.run(["swiftc", "-o", str(program), str(ROOT / "runner/Runner/Rules.swift"), str(ROOT / "tests/rules/main.swift")], check=True)
    rules = subprocess.Popen([str(program)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def tearDownModule():
    rules.communicate()
    directory.cleanup()


def ask(question, **values):
    rules.stdin.write(json.dumps({"ask": question, **values}) + "\n")
    rules.stdin.flush()
    return json.loads(rules.stdout.readline())


def element(type="Other", frame=(0, 0, 0, 0), label="", id="", value="", enabled=True, children=()):
    x, y, width, height = frame
    return {"type": type, "label": label, "id": id, "value": value, "enabled": enabled, "frame": [[x, y], [width, height]], "children": list(children)}


def screen(children, size, **more):
    return {"tree": element("Application", (0, 0, *size), children=children), "size": size, **more}


def inside(point, frame, margin=0):
    return frame[0] - margin <= point[0] <= frame[0] + frame[2] + margin and frame[1] - margin <= point[1] <= frame[1] + frame[3] + margin


# 38 mm to Ultra, in points.
sizes = st.tuples(st.integers(136, 220), st.integers(170, 270))
coordinate = st.floats(-300, 500).map(lambda value: round(value, 1))
length = st.floats(0, 300).map(lambda value: round(value, 1))
frames = st.tuples(coordinate, coordinate, length, length)
labels = st.sampled_from(["", "", "通用", "General", "الإعدادات", "7:00", "Row 1", "Row 11", "😀"])
elements = st.recursive(
    st.builds(element, st.sampled_from(CONTROLS + ("Other", "Text", "NavigationBar", "Image")), frames, labels, st.sampled_from(["", "", "a", "b"]), labels, st.booleans()),
    lambda child: st.builds(lambda item, children: {**item, "children": children}, st.builds(element, st.sampled_from(("Other", "Cell", "Button")), frames, labels), st.lists(child, max_size=3)), max_leaves=8)
trees = st.lists(elements, max_size=6)


def rows(size):
    """Full-width list rows with the usual gaps, like Settings, and their texts."""
    def build(top, height, gap, count):
        return [element("Cell", (2, top + i * (height + gap), size[0] - 4, height), "Row %d" % i, children=[element("Text", (10, top + i * (height + gap) + 5, 90, height - 10), "Row %d" % i)]) for i in range(count)]
    return st.builds(build, st.integers(-60, 80), st.integers(30, 70), st.sampled_from([0, 4, 5, 8]), st.integers(0, 7))


def flat(tree):
    return [tree] + [item for child in tree["children"] for item in flat(child)]


def box(item):
    return (*item["frame"][0], *item["frame"][1])


class Swiping(unittest.TestCase):
    """0.2: a sideways drag along a row opened it; 4 pt gaps between rows did not help on hardware. 0.3.1: paged views could not be
    swiped at all; on a small watch a sideways swipe went back. 0.4: the last one was still possible inside a region."""

    @given(st.data(), sizes, st.sampled_from(["up", "down", "left", "right"]), st.booleans())
    def test_swipe(self, data, size, direction, partly):
        shown = data.draw(rows(size) | trees)
        region = data.draw(st.builds(lambda x, y, w, h: {"x": x, "y": y, "width": w, "height": h}, *(st.integers(low, high) for low, high in ((0, 240), (0, 280), (1, 240), (1, 280))))) if partly else None
        answer = ask("swipe", screen=screen(shown, size), direction=direction, region=region)
        area = (region["x"], region["y"], region["width"], region["height"]) if region else (0, 0, *size)
        fits = area[0] + area[2] <= size[0] and area[1] + area[3] <= size[1]
        if "error" in answer:
            self.assertFalse(answer["error"]["action_executed"])
            self.assertEqual(answer["error"]["code"] == "point_outside_screen", not fits)
            self.assertTrue(region or answer["error"]["code"] == "swipe_would_tap")
            return
        start, end = answer["from"], answer["to"]
        self.assertTrue(fits and inside(start, area, 1e-6) and inside(end, area, 1e-6))
        along, sign = {"up": (1, -1), "down": (1, 1), "left": (0, -1), "right": (0, 1)}[direction]
        self.assertGreaterEqual((end[along] - start[along]) * sign, 20)
        self.assertEqual(start[1 - along], end[1 - along])
        if along == 0:
            self.assertGreaterEqual(start[0] if sign > 0 else size[0] - start[0], 44, "starts so near the edge that watchOS goes back")
        for item in flat(element(children=shown)):
            page = item["type"] == "Cell" and box(item)[3] > 0.8 * size[1]
            if item["type"] in CONTROLS and not page:
                near = [inside(point, box(item), 3.999) for point in (start, end)]
                self.assertFalse(all(near), "the whole drag stays on one control")

    @given(sizes, st.sampled_from(["up", "down", "left", "right"]))
    def test_a_page_can_be_turned(self, size, direction):
        page = element("Cell", (0, 0, *size), children=[element("Text", (60, 100, 80, 20), "Page 1")])
        self.assertNotIn("error", ask("swipe", screen=screen([page], size), direction=direction))


class Reading(unittest.TestCase):
    """0.1: SwiftUI showed each row three times, and null or infinite frames broke the answer. 0.4: two parts of one row were kept
    apart when their centers lay on two sides of a multiple of 8 pt."""

    @given(trees, sizes)
    def test_nodes(self, shown, size):
        nodes = ask("nodes", screen=screen(shown, size))["nodes"]
        everything = [item for item in flat(element(children=shown)) if box(item)[2] > 0 and box(item)[3] > 0 and (item["label"] or item["id"] or item["value"])
                      and box(item)[0] < size[0] and box(item)[1] < size[1] and box(item)[0] + box(item)[2] > 0 and box(item)[1] + box(item)[3] > 0]
        # Nothing is lost and nothing is made up: each visible element belongs to exactly one node.
        self.assertEqual(sorted(part for node in nodes for part in node["parts"]), sorted(list(box(item)) for item in everything))
        self.assertEqual({node["node"].get("label", "") for node in nodes}, {item["label"] for item in everything})

    @given(sizes, st.floats(0, 100), st.floats(-3, 3), labels.filter(bool), st.permutations(["Cell", "Button", "Text"]))
    def test_one_row_is_one_node(self, size, top, shift, label, types):
        parts = [element(kind, (2, top + shift * (index == 1), size[0] - 4, 40), label, id="row" if kind == "Button" else "") for index, kind in enumerate(types)]
        nodes = ask("nodes", screen=screen(parts, size))["nodes"]
        self.assertEqual([node["node"].get("id") for node in nodes], ["row"])
        self.assertNotEqual(nodes[0]["node"]["type"], "Cell")

    @given(st.tuples(*[st.one_of(coordinate, st.sampled_from(["inf", "-inf", "nan", 1e30, -1e30]))] * 2, *[st.one_of(length, st.sampled_from(["inf", 1e30]))] * 2))
    def test_every_frame_can_be_reported(self, frame):
        result = ask("sane", frame=[frame[:2], frame[2:]])["frame"]
        self.assertTrue(all(abs(value) < 1e5 for value in result))
        self.assertTrue(result == list(frame) or result == [0, 0, 0, 0])


class Choosing(unittest.TestCase):
    """0.2: a second element with the same label was tapped without notice. 0.1: taps on rows under the navigation bar were lost."""

    @given(trees, sizes, st.fixed_dictionaries({}, optional={"label": labels.filter(bool), "label_contains": st.sampled_from(["Row", "1", "用"]), "element_id": st.sampled_from("ab"), "type": st.sampled_from(CONTROLS)}).filter(bool),
           st.none() | st.integers(0, 3))
    def test_never_guesses(self, shown, size, target, index):
        nodes = [item["node"] for item in ask("nodes", screen=screen(shown, size))["nodes"]]
        answer = ask("matches", screen=screen(shown, size), target={**target, "index": index})
        fits = [node for node in nodes if node.get("label", "") == target.get("label", node.get("label", "")) and target.get("label_contains", "") in node.get("label", "")
                and target.get("type", node["type"]) == node["type"] and target.get("element_id", node.get("id", node.get("label"))) == node.get("id", node.get("label"))]
        if "error" in answer:
            self.assertEqual((answer["error"]["code"], answer["error"]["action_executed"], index), ("ambiguous_target", False, None))
            offered = answer["error"]["candidates"]
            self.assertGreater(len(offered), 1)
            for place, node in enumerate(offered):  # Every candidate can be chosen by its index.
                self.assertEqual({**ask("matches", screen=screen(shown, size), target={**target, "index": place})["pick"], "index": place}, node)
            return
        found = answer["found"]
        self.assertTrue(all(node in fits for node in found))
        self.assertEqual(bool(found), bool(fits))
        self.assertEqual(answer["pick"], (found[index] if index < len(found) else None) if index is not None else (found or [None])[0])
        for node in fits:  # A match that was left out lies on one that was kept.
            middle = [node["rect"][0] + node["rect"][2] / 2, node["rect"][1] + node["rect"][3] / 2]
            self.assertTrue(node in found or any(inside(middle, other["rect"], 0.2) for other in found))

    @given(sizes, rows((180, 0)), st.sampled_from(["label", "label_contains"]))
    def test_twins_are_never_confused(self, size, shown, key):
        twins = [{**item, "label": "Twin", "children": []} for item in shown]
        answer = ask("matches", screen=screen(twins, size), target={key: "Twin"})
        visible = sum(item["frame"][0][1] < size[1] and item["frame"][0][1] + item["frame"][1][1] > 0 for item in twins)
        self.assertEqual(answer.get("error", {}).get("code"), "ambiguous_target" if visible > 1 else None)

    @given(st.tuples(st.integers(-60, 230), st.integers(-60, 280), st.integers(0, 205), st.integers(0, 110)), sizes, st.none() | st.integers(20, 70))
    @settings(max_examples=1500)
    def test_touches_what_is_visible(self, frame, size, bar):
        shown = [element("NavigationBar", (0, 0, size[0], bar))] if bar else []
        answer = ask("touch", screen=screen(shown, size), frame=[frame[:2], frame[2:]])
        point, bar = answer["point"], bar or 0
        if point:
            self.assertTrue(inside(point, frame, 1e-6) and inside(point, (0, 0, *size), 1e-6))
            self.assertTrue(not bar or point[1] >= bar + 3 or frame[1] >= bar or frame[1] + frame[3] <= bar, "the navigation bar swallows this touch")
        elif frame[2] and frame[3]:  # Refused only when hardly anything shows.
            self.assertTrue(min(frame[1] + frame[3], size[1]) <= bar + 6 or frame[0] >= size[0] or frame[0] + frame[2] <= 0 or frame[1] >= size[1])
        middle = (frame[0] + frame[2] / 2, frame[1] + frame[3] / 2)
        self.assertEqual(answer["centered"], 0 < middle[0] < size[0] and bar < middle[1] < size[1])

    @given(st.integers(-100, 400), sizes, st.integers(0, 70), st.sampled_from(["up", "down", "left", "right"]))
    def test_searching_goes_toward_a_target_that_is_listed(self, middle, size, bar, planned):
        shown = [element("NavigationBar", (0, 0, size[0], bar))] if bar else []
        chosen = ask("touch", screen=screen(shown, size), frame=[[10, middle - 20], [50, 40]], direction=planned)["direction"]
        hidden = "down" if middle <= bar else "up" if middle >= size[1] else None  # The finger pulls it down or up into view.
        self.assertEqual(chosen, hidden if hidden and planned in ("up", "down") else planned)

    @given(st.data(), sizes)
    def test_scrolling_knows_the_end(self, data, size):
        shown, shift = data.draw(rows(size)), data.draw(st.sampled_from([0, 0.4, 3, 20, -57]))
        moved = [{**item, "frame": [[item["frame"][0][0], item["frame"][0][1] + shift], item["frame"][1]]} for item in shown]
        self.assertIs(ask("unmoved", screen=screen(shown, size), before=screen(shown, size))["unmoved"], True)
        visible = [item for item in shown if 0 < item["frame"][0][1] + 5 and item["frame"][0][1] < size[1] - 60]
        if visible and abs(shift) >= 3:
            self.assertIs(ask("unmoved", screen=screen(moved, size), before=screen(shown, size))["unmoved"], False)


class Covered(unittest.TestCase):
    """0.3.0: the Ultra 2's empty alert was taken for a prompt; notification banners were too. 0.3.1: system pages that are no alert
    were not noticed. 0.3.0: no text could be entered on watches without a full keyboard, or in right-to-left languages."""

    @given(trees, sizes, st.booleans())
    def test_what_covers_the_screen(self, shown, size, prompt):
        facts = ask("facts", screen=screen(shown, size, prompt=prompt))
        everything = flat(element(children=shown))
        self.assertEqual(facts["content"], any(item["label"] for item in everything))
        self.assertEqual(facts["covered"], any(item["type"] == "Button" and box(item)[1] + box(item)[3] > size[1] / 2 for item in everything))
        lower = [node for node in ask("nodes", screen=screen(shown, size))["nodes"] if node["frame"][1] + node["frame"][3] >= size[1] / 2]
        self.assertEqual(facts["banner"], prompt and not lower)

    @given(sizes, st.booleans(), st.booleans(), st.sampled_from(["完成", "Done", "تم"]))
    def test_the_input_sheet(self, size, scribble, right_to_left, label):
        width = size[0]
        cancel, confirm = element("Button", (5, 5, 35, 30), "x"), element("Button", (width - 40, 5, 35, 30), label)
        if right_to_left:
            cancel, confirm = ({**cancel, "frame": confirm["frame"]}, {**confirm, "frame": cancel["frame"]})
        keys = [element("Key", (x, y, 18, 25), "k") for x in range(0, width - 20, 20) for y in (120, 150)] + [element("Button", (width - 45, 170, 40, 28), "delete")]
        sheet = [cancel, confirm, element("Other", (0, 100, width, 100), id="TextInputHost") if scribble else element("Keyboard", (0, 100, width, 100), children=keys)]
        facts = ask("facts", screen=screen(sheet, size))
        self.assertTrue(facts["sheet"])
        self.assertEqual(facts["confirm"][right_to_left], [list(box(confirm))])
        self.assertFalse(ask("facts", screen=screen([confirm], size))["sheet"])


moments = st.builds(lambda op, app, prompt: {"op": op, "app": FACE if prompt else app, "prompt": prompt},
                    st.sampled_from(["tap", "long_press", "back", "swipe", "crown", "wait", "scroll_find", "open_app", "press_button", "type_text"]), st.sampled_from([FACE, APP, "com.other"]), st.booleans())


class Surprises(unittest.TestCase):
    """0.3.0: a gesture meant for one app landed on another that had come to the front, or on a system prompt. 0.3.1: opening an app or
    pressing the crown removed a prompt nobody had seen. 0.4: inside a batch both could still happen."""

    @given(st.lists(moments, min_size=2, max_size=8))
    def test_a_gesture_only_reaches_what_was_seen(self, steps):
        surprised = ask("seen", steps=steps)["surprised"]
        for index, now in enumerate(steps[1:], 1):
            before, stopped = steps[index - 1], surprised[index - 1]
            answered = any(step["op"] not in ("wait", "scroll_find", "swipe", "crown") for step in steps[1:index])
            seen_prompt = all(step["prompt"] for step in steps[:index]) and not answered
            if now["prompt"] and not seen_prompt:
                self.assertTrue(stopped, "an unseen prompt would be touched")
            if now["op"] != "open_app" and (index == 1 or before["op"] != "press_button") and now["app"] != before["app"]:
                self.assertTrue(stopped, "another app would be touched")
            if now["app"] == before["app"] and (not now["prompt"] or seen_prompt):
                self.assertFalse(stopped, "nothing changed")


class Agreement(unittest.TestCase):
    """The runner checks nothing that the Mac has checked, so it must understand every command that the Mac lets through."""

    @given(test_server.calls)
    def test_what_the_mac_accepts_the_runner_understands(self, request):
        name, arguments = request
        controller, sent = test_server.iwatch_use.DirectController(None), []
        if name in ("wua_setup", "wua_ready", "wua_apps"):
            return
        with mock.patch.object(controller, "act", side_effect=lambda command, observe: sent.append({**command, "observe": observe}) or {}), mock.patch.object(test_server.direct_device, "run"):
            test_server.mcp_stdio.call_tool(controller, name, arguments)
        command, = sent
        understood = ask("command", folder=json.dumps(command))
        self.assertEqual((understood["op"], understood["steps"], understood["text"], understood["region"]),
                         (command["op"], [step["op"] for step in command.get("steps", [])], command.get("text", ""), "region" in command))
        self.assertEqual(understood["point"], [command.get("x", -1), command.get("y", -1)])
        for key, value in command.items():
            if key in test_server.iwatch_use.SELECTOR_FIELDS:
                self.assertIn("%s='%s'" % (key, value), understood["target"])


class Delivery(unittest.TestCase):
    """0.1: devicectl does not copy atomically, so half a command was read; a command ran again after a restart. 0.4: one that arrived
    late ran after a newer one, and the clock going back would have hidden commands."""

    @settings(max_examples=60)
    @given(st.lists(st.tuples(st.integers(0, 5), st.sampled_from(["whole", "part", "again", "look", "look"])), max_size=25), st.integers(1, 40))
    def test_each_command_runs_once_and_in_order(self, events, cut):
        with tempfile.TemporaryDirectory() as root:
            old = Path(root) / "inbox/old"
            old.mkdir(parents=True)
            (old / "9.json").write_text("{}")
            ask("inbox", folder=root + "/inbox/new")
            self.assertFalse(old.exists())
            waiting, ran = set(), []
            for name, event in events:
                text, file = json.dumps({"op": "tap", "label": "}{ 通用", "index": name}), Path(root) / ("inbox/new/%d.json" % name)
                if event == "part" and name not in waiting:
                    file.write_bytes(text.encode()[:min(cut, len(text.encode()) - 1)])
                elif event in ("whole", "again"):
                    file.write_text(text)
                    waiting.add(name)
                else:
                    expected = min((item for item in waiting if not ran or item > ran[-1]), default=None)
                    got = ask("next")["id"]
                    self.assertEqual(got, None if expected is None else str(expected))
                    if got is not None:
                        ran.append(expected)
            self.assertEqual(ran, sorted(set(ran)))


if __name__ == "__main__":
    unittest.main()
