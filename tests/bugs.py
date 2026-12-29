#!/usr/bin/env python3
"""Puts every bug that was ever fixed back into a copy of the code, one at a time, and expects its property to fail.

Bugs that only a watch can show are covered by tests/e2e.py; they are listed at the end."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RULES, DEVICE, TOOLS, MCP, INSTALL = "runner/Runner/Rules.swift", "server/direct_device.py", "server/iwatch_use.py", "server/mcp_stdio.py", "scripts/install.py"
SWIPE, READ, CHOOSE, COVER, SEEN, INBOX = ("test_rules." + name for name in ("Swiping", "Reading", "Choosing", "Covered", "Surprises", "Delivery"))
CALLS, REQUESTS, SESSIONS, INSTALLER = ("test_server." + name for name in ("OneShot", "Requests", "Sessions", "Installer"))
# Fixed in, what went wrong, where, the code now, the code as it was wrong, the property.
BUGS = (
    ("0.1", "a file still being copied was read as a command", RULES, "(try? JSONSerialization.jsonObject(with: data)) is [String: Any]", "data.count >= 0", INBOX),
    ("0.1", "a command was carried out again", RULES, "guard name > last else", "guard true else", INBOX),
    ("0.1", "a command left from an earlier runner was carried out", RULES, "try? FileManager.default.removeItem(at: folder.deletingLastPathComponent())", "", INBOX),
    ("0.1", "each SwiftUI row appeared three times", RULES, "if !e.label.isEmpty, let i", "if e.label.isEmpty, let i", READ),
    ("0.1", "a null or infinite frame broke the answer", RULES, "? f : .zero", "? f : f", READ),
    ("0.1", "a tap on a row under the navigation bar was lost", RULES, "let bar = barBottom", "let bar = 0.0", CHOOSE),
    ("0.1", "scrolling stopped at the first sliver of the target", RULES, "frame.midY > barBottom && frame.midY < size.height", "frame.maxY > 0 && frame.minY < size.height", CHOOSE),
    ("0.1", "a runner left from before counted as ready", DEVICE, 'item.get("session") == session["id"]', '"session" in item', SESSIONS),
    ("0.1", "an answer to another command was taken", DEVICE, 'message.get("id") == identifier', '"id" in message', CALLS),
    ("0.1", "two assistants operated the watch at once", DEVICE, "fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)", "pass", SESSIONS),
    ("0.1", "old screenshots filled the disk", TOOLS, "[:-100]", "[:0]", SESSIONS),
    ("0.2", "a sideways drag along a row opened it", RULES, "if !controls.contains", "if true || !controls.contains", SWIPE),
    ("0.2", "a drag 0.15 pt outside a row opened it", RULES, "insetBy(dx: -4, dy: -4)", "insetBy(dx: 0, dy: 0)", SWIPE),
    ("0.2", "one of two elements with the same label was tapped without notice", RULES, "guard found.count < 2 else", "guard found.count < 99 else", CHOOSE),
    ("0.2", "opening an app that is not installed stopped the runner", TOOLS, "for missing in sorted(wanted - self.installed)", "for missing in ()", CALLS),
    ("0.2", "opening a service without a screen blocked the runner for 70 s", TOOLS, "for service in sorted(item for item in wanted if not has_interface(item))", "for service in ()", CALLS),
    ("0.2", "an app list was empty because the link had dropped", DEVICE, "if not found:", "if False:", SESSIONS),
    ("0.2", "a call lasted longer than the 60 s after which clients give up", TOOLS, "CALL_LIMIT = 56", "CALL_LIMIT = 80", CALLS),
    ("0.2", "commands on the Mac did not know about that limit", DEVICE, "min(timeout, run.until - time.monotonic())", "timeout", CALLS),
    ("0.3.0", "a gesture landed on an app that had come to the front", RULES, "app != nil && app != now.app", "false", SEEN),
    ("0.3.0", "the Ultra 2's empty alert was taken for a prompt", RULES, "\"label != ''\"", "\"label != nil\"", COVER),
    ("0.3.0", "a notification banner was taken for a prompt", RULES, "var banner: Bool { prompt &&", "var banner: Bool { false &&", COVER),
    ("0.3.0", "no text could be entered on watches without a full keyboard", RULES, ' || $0.id == "TextInputHost"', "", COVER),
    ("0.3.0", "text could not be confirmed in right-to-left languages", RULES, "!= rightToLeft", "!= false", COVER),
    ("0.3.0", "a command was lost when an idle watch missed the first copy", DEVICE, "> (0.5 if failed else AGAIN)", "> 1000", CALLS),
    ("0.3.0", "null for an argument left out was refused", MCP, "arguments = without_nulls(arguments)", "pass", REQUESTS),
    ("0.3.0", "a refused argument was not named", MCP, '"%s has unknown fields: %s. Allowed: %s." % (path, ", ".join(unknown), ", ".join(schema["properties"]) or "none")', '"Bad arguments."', REQUESTS),
    ("0.3.0", "a process number used again was trusted and killed", DEVICE, "return bool(session) and alive(pid) and session in", "return alive(pid) or", SESSIONS),
    ("0.3.0", "a failure was explained with a problem already solved", DEVICE, "max(found, key", "min(found, key", SESSIONS),
    ("0.3.0", "a failed build was waited for", DEVICE, "        if not running:\n            unknown", "        if False:\n            unknown", SESSIONS),
    ("0.3.0", "an updated runner did not replace the running one", DEVICE, 'self._read("session.json").get("runner") != runner_hash()', "False", CALLS),
    ("0.3.0", "stopping left a deaf runner behind", DEVICE, "signal.SIGKILL", "signal.SIGTERM", CALLS),
    ("0.3.0", "an expired certificate was offered as a team", DEVICE, "if code == 0 and re.fullmatch", "if re.fullmatch", SESSIONS),
    ("0.3.0", "one of several teams was chosen without asking", DEVICE, "if len(teams) != 1:", "if not teams:", SESSIONS),
    ("0.3.0", "the developer account was changed without consent", DEVICE, '["-allowProvisioningUpdates"] if config.get("allow_provisioning") else []', '["-allowProvisioningUpdates"]', SESSIONS),
    ("0.3.0", "a missing Xcode was found out only after the build", DEVICE, "                if code:\n", "                if False:\n", SESSIONS),
    ("0.3.0", "a lost pairing was blamed on the network", DEVICE, 'if problem and problem["code"] == "pairing_lost"', "if False", SESSIONS),
    ("0.3.0", "someone else's registration was replaced", INSTALL, 'and "server/iwatch_use.py" not in existing.stdout', "and False", INSTALLER),
    ("0.3.0", "someone else's skill was replaced", INSTALL, "if skill.exists() and not", "if False and not", INSTALLER),
    ("0.3.0", "one failing client stopped the other", INSTALL, "except (Failed, OSError) as error", "except OSError as error", INSTALLER),
    ("0.3.1", "pages could not be turned", RULES, ' && !($0.type == "Cell" && $0.frame.height > size.height * 0.8)', "", SWIPE),
    ("0.3.1", "a sideways swipe on a small watch went back", RULES, "0.15 * box.width, 44)", "0.15 * box.width, 0)", SWIPE),
    ("0.3.1", "a system page that is no alert was not noticed", RULES, "shell.all.contains {", "shell.all.prefix(0).contains {", COVER),
    ("0.3.1", "opening an app removed a prompt nobody had seen", RULES, "{ now.prompt && !prompt ||", "{ !leaving && now.prompt && !prompt ||", SEEN),
    ("0.4", "a step of a batch reached a prompt that came up during the batch", RULES, "prompt = prompt && now.prompt && [", "prompt = now.prompt || [", SEEN),
    ("0.4", "a command that arrived late was carried out after a newer one", RULES, "guard name > last else", "guard name != last else", INBOX),
    ("0.4", "commands could be hidden by the clock going back", DEVICE, "time.clock_gettime_ns(time.CLOCK_UPTIME_RAW)", "int(time.time() * 1e9)", SESSIONS),
    ("0.4", "a second assistant's commands were older than the first one's (never released)", DEVICE, "time.clock_gettime_ns(time.CLOCK_UPTIME_RAW)", "time.monotonic_ns()", SESSIONS),
    ("0.4", "two parts of one row were two nodes", RULES, "abs($0.main.frame.midY - e.frame.midY) < 8", "Int($0.main.frame.midY / 8) == Int(e.frame.midY / 8)", READ),
    ("0.4", "a search went away from a target hidden by the title", RULES, 'frame.midY <= barBottom ? "down" : "up"', "planned", CHOOSE),
    ("0.4", "a stopped session left hundreds of megabytes behind (never released)", DEVICE, 'shutil.rmtree(self.state / "build/dd/Logs", ignore_errors=True)', "pass", CALLS),
    ("0.4", "a swipe in a tiny region was a tap", RULES, ">= 20 else", ">= -999 else", SWIPE),
    ("0.4", "half an emoji ended the server", MCP, "print(json.dumps(response, allow_nan=False)", "print(json.dumps(response, allow_nan=False, ensure_ascii=False)", REQUESTS),
    ("0.4", "half an emoji was reported as an action that may have happened", MCP, "value.encode(errors=\"replace\").decode() != value", "False", REQUESTS),
    ("0.4", "bytes that are not UTF-8 ended the server", MCP, "sys.stdin.buffer", "sys.stdin", REQUESTS),
    ("0.4", "deep nesting ended the server", MCP, "    except RecursionError:\n        raise ValueError", "    except ZeroDivisionError:\n        raise ValueError", REQUESTS),
    ("0.4", "a huge number was reported as an action that may have happened", MCP, 'kind in ("integer", "number") and value,', 'kind in ("integer", "number") and float(value),', REQUESTS),
)
# Seen on a watch or a simulator only: XCTest answered prompts itself; taps on buttons that also take a long press were swallowed; a fast
# drag flung the list; screenshots stayed in memory; the back button and other lookups failed while a banner came or left.


def check(bug):
    version, what, name, now, before, tests = bug
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory)
        for part in ("server", "scripts", "skills", "tests", "runner"):
            shutil.copytree(ROOT / part, copy / part, ignore=shutil.ignore_patterns("__pycache__", ".hypothesis"))
        text = (copy / name).read_text()
        if text.count(now) != 1:
            return "STALE  ", version, what, "%d times in %s: %s" % (text.count(now), name, now)
        (copy / name).write_text(text.replace(now, before))
        done = subprocess.run([sys.executable, "-B", "-m", "unittest", "tests." + tests], cwd=copy, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False)
    if "setUpModule" in done.stdout:
        return "BROKEN ", version, what, done.stdout[-1500:]
    return ("MISSED ", version, what, "") if done.returncode == 0 else ("caught ", version, what, "")


def main():
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(check, [bug for bug in BUGS if len(sys.argv) < 2 or sys.argv[1] in bug[1]]))
    for verdict, version, what, detail in results:
        print(verdict, version.ljust(6), what, detail and "\n        " + detail)
    print("%d of %d bugs are caught." % (sum(result[0] == "caught " for result in results), len(results)))
    return any(result[0] != "caught " for result in results)


if __name__ == "__main__":
    sys.exit(main())
