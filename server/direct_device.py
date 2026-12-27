#!/usr/bin/env python3
"""Watch discovery, runner build/start and the file mailbox used by direct mode."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from errors import WatchError, reject

RUNNER = Path(__file__).resolve().parents[1] / "runner"
LOCKED = "The watch is locked, so apps cannot be opened. Ask the user to unlock it; it locks by itself when taken off unless Wrist Detection is off."
HINTS = (
    (r"Unlock .* to Continue|device is locked|passcode protected", "watch_locked", "Wear the watch and unlock it; the runner waits for this."),
    (r"Developer Mode (is )?(disabled|not enabled)", "developer_mode_off", "On the watch enable Settings > Privacy & Security > Developer Mode, then restart it."),
    (r"Timed out while enabling automation mode|not authorized for performing UI testing", "automation_not_allowed", "watchOS showed a passcode prompt to allow UI automation and nobody answered within about a minute, even though the watch is unlocked. Ask the user to watch the screen and enter it themselves, then start again."),
    (r"No profiles for|requires a development team|No Account for Team|No signing certificate", "signing_failed", "No local signing profile fits. Sign in to Xcode with this team; if the user agrees to register the watch and App IDs in the developer account, configure again with allow_provisioning=true."),
    (r"connection to this device could not be established|Failed to establish communication with the test runner|Timed out while attempting to establish tunnel|Unable to find a destination|Timed out waiting for all destinations", "watch_unreachable", "Keep the watch unlocked, near the Mac and on the same Wi-Fi; VPN/TUN proxies can block the tunnel."),
)


def run(command, timeout=30):
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, check=False)
        return done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after %ss" % timeout
    except OSError as error:
        return 127, "", str(error)


def list_watches(runner=run):
    code, out, err = runner(["xcrun", "devicectl", "list", "devices", "--timeout", "15", "--json-output", "-"], 30)
    try:
        devices = json.loads(out)["result"]["devices"]
    except (ValueError, KeyError, TypeError):
        reject("device_list_failed", "devicectl could not list devices: " + (err.strip()[-300:] or "exit %d" % code))
    result = []
    for device in devices:
        hardware, info, link = (device.get(key) or {} for key in ("hardwareProperties", "deviceProperties", "connectionProperties"))
        if hardware.get("platform") == "watchOS" and hardware.get("udid"):
            result.append({"udid": hardware["udid"], "name": info.get("name"), "model": hardware.get("marketingName"),
                           "os": info.get("osVersionNumber"), "simulator": hardware.get("reality") == "simulated",
                           "developer_mode": info.get("developerModeStatus"), "paired": link.get("pairingState") == "paired",
                           "state": info.get("bootState")})
    return result


class SimulatorChannel:
    """The simulator's container is a local directory; each start may move it."""

    def __init__(self, udid, container, runner=run):
        self.udid, self.container, self.root, self.runner = udid, container, None, runner

    def _path(self, remote):
        if self.root is None or not self.root.is_dir():
            code, out, _ = self.runner(["xcrun", "simctl", "get_app_container", self.udid, self.container, "data"])
            if code != 0:
                return None
            self.root = Path(out.strip())
        return self.root / remote

    def push(self, local, remote):
        path = self._path(remote)
        if path is None or not path.parent.is_dir():
            return False
        partial = path.with_suffix(".partial")
        shutil.copyfile(local, partial)
        partial.replace(path)
        return True

    def pull(self, remote, local):
        path = self._path(remote)
        if path is None or not path.is_file():
            self.root = None if path is None else self.root
            return False
        shutil.copyfile(path, local)
        return True

    def reset(self):
        self.root = None

    def locked(self):
        return False

    def apps(self):
        code, out, err = self.runner(["xcrun", "simctl", "listapps", self.udid], 30)
        if code != 0 and "Shutdown" in err:
            self.runner(["xcrun", "simctl", "bootstatus", self.udid, "-b"], 60)
            code, out, err = self.runner(["xcrun", "simctl", "listapps", self.udid], 30)
        if code != 0 or not out.strip():
            reject("apps_unavailable", "simctl could not list apps: " + (err.strip()[-300:] or "exit %d" % code))
        try:
            raw = plistlib.loads(out.encode())
        except Exception:
            # simctl listapps emits an OpenStep ASCII plist; convert to XML1 via plutil for plistlib.
            converted = subprocess.run(["plutil", "-convert", "xml1", "-o", "-", "-"], input=out.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=False)
            if converted.returncode != 0:
                reject("apps_unavailable", "simctl returned an unreadable app list.")
            try:
                raw = plistlib.loads(converted.stdout)
            except Exception:
                reject("apps_unavailable", "simctl returned an unreadable app list.")
        if not isinstance(raw, dict):
            reject("apps_unavailable", "simctl returned an invalid app list.")
        items = []
        for key, entry in raw.items():
            if isinstance(entry, dict):
                bundle_id = entry.get("CFBundleIdentifier") or key
                if isinstance(bundle_id, str) and bundle_id:
                    name = entry.get("CFBundleDisplayName") or entry.get("CFBundleName") or bundle_id
                    items.append({"name": str(name), "bundle_id": bundle_id})
        return sorted(items, key=lambda item: (item["name"].lower(), item["bundle_id"]))


class DeviceChannel:
    """Physical watch: files travel over Apple's CoreDevice tunnel."""

    def __init__(self, udid, container, runner=run):
        self.udid, self.container, self.runner = udid, container, runner

    def _copy(self, direction, source, destination):
        code, _, _ = self.runner(["xcrun", "devicectl", "device", "copy", direction, "--device", self.udid,
                                  "--domain-type", "appDataContainer", "--domain-identifier", self.container,
                                  "--source", str(source), "--destination", str(destination), "--timeout", "20", "-q"], 25)
        return code == 0

    def push(self, local, remote):
        return self._copy("to", local, remote)

    def pull(self, remote, local):
        return self._copy("from", remote, local)

    def reset(self):
        pass

    def locked(self):
        with tempfile.NamedTemporaryFile(suffix=".json") as report:
            self.runner(["xcrun", "devicectl", "device", "info", "lockState", "--device", self.udid, "--timeout", "20", "-q", "--json-output", report.name], 25)
            try:
                return json.loads(Path(report.name).read_text())["result"]["passcodeRequired"] is True
            except (OSError, ValueError, KeyError, TypeError):
                return False

    def apps(self):
        with tempfile.NamedTemporaryFile(suffix=".json") as report:
            code, _, err = self.runner(["xcrun", "devicectl", "device", "info", "apps", "--include-all-apps",
                                        "--device", self.udid, "--timeout", "20", "-q", "--json-output", report.name], 25)
            if code != 0:
                reject("apps_unavailable", "devicectl could not list apps: " + (err.strip()[-300:] or "exit %d" % code))
            try:
                raw = json.loads(Path(report.name).read_text())["result"]["apps"]
            except (OSError, ValueError, KeyError, TypeError):
                reject("apps_unavailable", "devicectl returned an unreadable app list.")
        if not isinstance(raw, list):
            reject("apps_unavailable", "devicectl returned an invalid app list.")
        items = []
        for entry in raw:
            if isinstance(entry, dict) and isinstance(entry.get("bundleIdentifier"), str) and entry["bundleIdentifier"]:
                bundle_id = entry["bundleIdentifier"]
                items.append({"name": str(entry.get("name") or bundle_id), "bundle_id": bundle_id})
        if not items:  # Seen on hardware while the wireless link drops: success, but no apps at all.
            reject("apps_unavailable", "The watch reported no apps, so its connection probably dropped. Try again.")
        return sorted(items, key=lambda item: (item["name"].lower(), item["bundle_id"]))

    def wake(self, bundle_ids):
        """Opening an app lights the display and brings the watch back onto Wi-Fi; xcodebuild cannot do that itself."""
        return any(self.runner(["xcrun", "devicectl", "device", "process", "launch", "--device", self.udid, "--timeout", "40", "-q", name], 45)[0] == 0 for name in bundle_ids)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def diagnose(text):
    for pattern, code, hint in HINTS:
        if re.search(pattern, text, re.I):
            return {"code": code, "hint": hint}
    return None


class DirectDevice:
    def __init__(self, state_dir=None, channel=None):
        base = Path(state_dir or os.environ.get("IWATCH_USE_STATE_DIR") or Path.home() / ".local/share/iwatch-use").expanduser().resolve()
        self.state = base / "direct"
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state.chmod(0o700)
        self.images = self.state / "images"
        self.log = self.state / "runner.log"
        self._channel = channel

    def _read(self, name):
        try:
            return json.loads((self.state / name).read_text())
        except (OSError, ValueError):
            return {}

    def _write(self, name, value):
        with tempfile.NamedTemporaryFile("w", dir=str(self.state), delete=False) as stream:
            json.dump(value, stream, ensure_ascii=False)
        os.replace(stream.name, str(self.state / name))

    @property
    def config(self):
        return self._read("config.json")

    @contextlib.contextmanager
    def lock(self, timeout=5):
        """One command at a time across processes: interleaved taps would be unsafe."""
        with open(self.state / "operation.lock", "w") as stream:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        reject("watch_busy", "Another iWatch-use call is using the watch; retry after it finishes.")
                    time.sleep(0.05)
            yield

    def configure(self, udid, team_id=None, bundle_prefix=None, allow_provisioning=False):
        watch = next((item for item in list_watches() if item["udid"] == udid), None)
        if watch is None:
            reject("watch_not_found", "This UDID is not a watch known to Xcode. Pair it in Device Hub first.")
        if not watch["simulator"] and not re.fullmatch(r"[A-Z0-9]{10}", team_id or ""):
            reject("team_required", "A physical watch needs team_id, your 10-character Apple development team.")
        prefix = bundle_prefix or ("local.iwatch-use" if watch["simulator"] else "com.%s.iwatch-use" % team_id.lower())
        if not re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", prefix):
            reject("invalid_argument", "bundle_prefix must be a reverse-DNS identifier.")
        if self.status()["state"] in ("building", "starting", "ready"):
            self.stop()
        self._write("config.json", {"udid": udid, "name": watch["name"], "model": watch["model"], "simulator": watch["simulator"], "team_id": team_id, "bundle_prefix": prefix, "allow_provisioning": bool(allow_provisioning)})
        self._channel = None
        return self.status()

    def channel(self):
        if self._channel is None:
            config = self.config
            if not config:
                reject("not_configured", "Choose a watch with wua_setup(action=configure).")
            kind = SimulatorChannel if config["simulator"] else DeviceChannel
            self._channel = kind(config["udid"], config["bundle_prefix"] + ".runner.xctrunner")
        return self._channel

    def _pull_json(self, remote):
        with tempfile.TemporaryDirectory(dir=str(self.state)) as directory:
            local = Path(directory) / "file.json"
            if not self.channel().pull(remote, local):
                return None
            try:
                return json.loads(local.read_text())
            except (OSError, ValueError):
                return None

    def status(self):
        config, session = self.config, self._read("session.json")
        result = {"state": "stopped", "device": {key: config.get(key) for key in ("name", "model", "udid", "simulator")} if config else None}
        if not config:
            return {**result, "state": "not_configured"}
        if not session:
            return result
        log = self.log.read_text(errors="replace")[-200000:] if self.log.is_file() else ""
        problem = diagnose(log)
        if not alive(session.get("pid")):
            failed = not session.get("ready")
            return {**result, "state": "failed" if failed else "stopped", **({"problem": problem or {"code": "runner_exited", "hint": "Read the log."}, "log": str(self.log)} if failed else {})}
        if not session.get("ready"):
            ready = self._pull_json("Documents/ready.json") if session.get("phase") == "testing" else None
            if ready and ready.get("session") == session["id"]:
                session = {**self._read("session.json"), "ready": True, "screen": ready["screen"]}
                self._write("session.json", session)
        if session.get("ready"):
            return {**result, "state": "ready", "session": session["id"], "screen": session["screen"]}
        state = "building" if session.get("phase") == "building" else "starting"
        return {**result, "state": state, "elapsed_s": int(time.time() - session["started"]), "log": str(self.log), **({"problem": problem} if problem else {})}

    def start(self, wait=90):
        with self.lock():
            current = self.status()
            if current["state"] == "not_configured":
                reject("not_configured", "Choose a watch with wua_setup(action=configure).")
            if current["state"] in ("stopped", "failed"):
                if self.channel().locked():
                    reject("watch_locked", LOCKED)
                identifier = uuid.uuid4().hex
                with open(self.log, "w") as log:
                    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(self.state.parent), identifier],
                                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
                self._write("session.json", {"id": identifier, "pid": child.pid, "phase": "building", "started": time.time()})
                self.channel().reset()
        deadline = time.monotonic() + wait
        while True:
            current = self.status()
            if current["state"] in ("ready", "failed", "stopped") or time.monotonic() > deadline:
                return current
            time.sleep(0.5)

    def stop(self):
        session = self._read("session.json")
        pid = session.get("pid")
        if alive(pid):
            if session.get("ready"):
                with contextlib.suppress(WatchError):
                    self.send({"op": "quit"}, timeout=8)
            for _ in range(20):
                if not alive(pid):
                    break
                time.sleep(0.25)
            else:
                with contextlib.suppress(OSError):
                    os.killpg(pid, signal.SIGTERM)
        with contextlib.suppress(FileNotFoundError):
            (self.state / "session.json").unlink()
        return self.status()

    def send(self, command, timeout=45):
        """Send once. After delivery, a missing result is uncertain and is never replayed."""
        session = self._read("session.json")
        if not session.get("ready") or not alive(session.get("pid")):
            reject("not_ready", "The watch runner is not running; call wua_ready.")
        if any(step["op"] == "open_app" for step in command.get("steps", [command])) and self.channel().locked():
            reject("watch_locked", LOCKED)
        identifier = "%015d-%s" % (time.time_ns() // 1000000, uuid.uuid4().hex[:6])
        with tempfile.TemporaryDirectory(dir=str(self.state)) as directory:
            local = Path(directory) / "command.json"
            local.write_text(json.dumps(command, ensure_ascii=False))
            if not self.channel().push(local, "Documents/in/%s.json" % identifier):
                raise WatchError("delivery_uncertain", "The command could not be confirmed as delivered. Observe before choosing another action.", uncertain=True, replay_action=False)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self._pull_json("Documents/out/%s.json" % identifier)
            if result is not None:
                return result
            if not alive(session["pid"]):
                raise WatchError("runner_exited", "The watch runner ended during this command. Restart it, then observe.", uncertain=True, replay_action=False)
            time.sleep(0.01 if self.config.get("simulator") else 0.1)
        if self.channel().locked():
            raise WatchError("watch_locked", LOCKED, uncertain=True, replay_action=False)
        raise WatchError("watch_timeout", "The watch did not answer in time; it may be locked or off the wrist. Observe before acting again; if that times out too, restart with wua_setup stop, then start.", uncertain=True, replay_action=False)


def source_hash(config):
    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode())
    for path in sorted(RUNNER.rglob("*")):
        if path.is_file() and not path.name.startswith("."):
            digest.update(str(path.relative_to(RUNNER)).encode() + path.read_bytes())
    digest.update(run(["xcodebuild", "-version"])[1].encode())
    return digest.hexdigest()


def job(state_parent, identifier):
    """Detached: build when needed, then become the long-running test process."""
    device = DirectDevice(state_parent)
    config, build = device.config, device.state / "build"
    if not shutil.which("xcodegen"):
        sys.exit("xcodegen is missing: brew install xcodegen")
    project = build / "IWatchUse.xcodeproj"
    base = ["-project", str(project), "-scheme", "IWatchUseRunner", "-destination", "id=" + config["udid"], "-derivedDataPath", str(build / "dd"), "IWU_BUNDLE_PREFIX=" + config["bundle_prefix"]]
    base += ["CODE_SIGN_IDENTITY=-"] if config["simulator"] else ["DEVELOPMENT_TEAM=" + config["team_id"], *(["-allowProvisioningUpdates"] if config.get("allow_provisioning") else [])]
    if config["simulator"]:
        subprocess.run(["xcrun", "simctl", "bootstatus", config["udid"], "-b"], stdin=subprocess.DEVNULL, check=False)
    stamp, wanted = build / "stamp", source_hash(config)
    if not (stamp.is_file() and stamp.read_text() == wanted):
        shutil.rmtree(build, ignore_errors=True)
        shutil.copytree(RUNNER, build)
        subprocess.run(["xcodegen", "generate", "-q"], cwd=str(build), stdin=subprocess.DEVNULL, check=True)
        subprocess.run(["xcodebuild", "build-for-testing", *base, "-quiet"], stdin=subprocess.DEVNULL, check=True)
        stamp.write_text(wanted)
    device._write("session.json", {**device._read("session.json"), "phase": "testing"})
    if not config["simulator"]:
        device.channel().wake([config["bundle_prefix"], "com.apple.NanoSettings"])
    os.environ["TEST_RUNNER_IWU_SESSION"] = identifier
    os.environ["TEST_RUNNER_IWU_TTL"] = "14400"
    os.execvp("xcodebuild", ["xcodebuild", "test-without-building", *base, "-collect-test-diagnostics", "never", "-only-testing:IWatchUseRunner/RunnerTests/testServe"])


if __name__ == "__main__":
    job(*sys.argv[1:3])
