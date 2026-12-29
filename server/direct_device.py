#!/usr/bin/env python3
"""Watch discovery, building and starting the runner, and commands to it."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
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
AGAIN = 4  # Seconds without a sign of the command after which its file is delivered again.
BUILT = "iWatch-use: the runner is built"
LOCKED = "The watch is locked, so apps cannot be opened. Ask the user to unlock it; it locks by itself when taken off unless Wrist Detection is off."
XCODE = "Direct mode needs the full Xcode, not only the Command Line Tools. Install it from the App Store, open it once, then run: sudo xcode-select -s /Applications/Xcode.app"
HINTS = (
    (r"Unlock .* to Continue|device is locked|passcode protected", "watch_locked", "Wear the watch and unlock it; the runner waits for this."),
    (r"Developer Mode (is )?(disabled|not enabled)", "developer_mode_off", "On the watch enable Settings > Privacy & Security > Developer Mode, then restart it."),
    (r"Timed out while enabling automation mode|not authorized for performing UI testing", "automation_not_allowed", "watchOS showed a passcode prompt to allow UI automation and nobody answered within about a minute, even though the watch is unlocked. Ask the user to watch the screen and enter it themselves, then start again."),
    (r"may no longer be paired with this machine", "pairing_lost", "This Mac's pairing with the watch is no longer valid. Pair it again: open Device Hub from Xcode, click +, choose Pair Nearby Device and confirm on the watch."),
    (r"cannot be registered to your development team|Failed Registering Bundle Identifier", "bundle_id_taken", "Another team already owns this bundle ID. Configure again with a bundle_prefix of your own, such as com.yourname.iwatch-use."),
    (r"No profiles for|requires a (development team|provisioning profile)|No Accounts?( for Team|:)|No signing certificate|no devices from which to generate|doesn.t include the currently selected device", "signing_failed", "No local signing profile fits. Sign in to Xcode with this team; if the user agrees to register the watch and App IDs in the developer account, configure again with allow_provisioning=true."),
    (r"errSecInternalComponent|User interaction is not allowed", "keychain_locked", "macOS refused access to the signing key. Unlock the login keychain, allow codesign when asked, then start again."),
    (r"not been explicitly trusted|Developer App Certificate is not trusted", "developer_not_trusted", "On the watch or its iPhone open Settings > General > VPN & Device Management, trust this developer, then start again."),
    (r"agreed to the Xcode license", "xcode_license", "Run: sudo xcodebuild -license accept"),
    (r"runFirstLaunch|required plugin failed to load", "xcode_first_launch", "Xcode is not fully set up. Run: sudo xcodebuild -runFirstLaunch"),
    (r"requires Xcode, but active developer directory|unable to find utility|invalid active developer path", "xcode_missing", XCODE),
    (r"connection to this device could not be established|Failed to establish communication with the test runner|Timed out while attempting to establish tunnel|Unable to find a destination|Timed out waiting for all destinations", "watch_unreachable", "Keep the watch unlocked, near the Mac and on the same Wi-Fi; VPN/TUN proxies can block the tunnel."),
    (r"watchOS [\d.]+ (is not installed|must be installed)", "watchos_support_missing", "This Xcode has no watchOS support yet. Run: xcodebuild -downloadPlatform watchOS (several GB), then start again."),
)


def run(command, timeout=30):
    """Never outlasts run.until, when the current tool call must have answered, whatever the link does."""
    timeout = max(1, min(timeout, run.until - time.monotonic()))
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", timeout=timeout, check=False)
        return done.returncode, done.stdout, done.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after %.0f s" % timeout
    except OSError as error:
        return 127, "", str(error)


run.until = float("inf")


def devicectl(*command, timeout=20):
    """What devicectl reports as JSON, or None, and its words about a failure."""
    with tempfile.NamedTemporaryFile(suffix=".json") as report:
        code, out, err = run(["xcrun", "devicectl", *command, "--timeout", str(timeout), "-q", "--json-output", report.name], timeout + 5)
        try:
            return (json.loads(Path(report.name).read_text())["result"] if code == 0 else None), err or out or "exit %d" % code
        except (OSError, ValueError, KeyError, TypeError):
            return None, err or "unreadable report"


def diagnose(text):
    """The latest known problem wins: a long log can hold an early one the user has already solved."""
    found = [(match.start(), code, hint) for pattern, code, hint in HINTS for match in re.finditer(pattern, text, re.I)]
    return dict(zip(("code", "hint"), max(found, key=lambda item: item[0])[1:])) if found else None


def fail(code, message, said):
    problem = diagnose(said)
    reject(problem["code"] if problem else code, problem["hint"] if problem else message + said.strip()[-300:])


def list_watches():
    report, said = devicectl("list", "devices", timeout=15)
    if report is None:
        fail("device_list_failed", "devicectl could not list devices: ", said)
    result = []
    for device in report.get("devices", []):
        hardware, info, link = (device.get(key) or {} for key in ("hardwareProperties", "deviceProperties", "connectionProperties"))
        if hardware.get("platform") == "watchOS" and hardware.get("udid"):
            result.append({"udid": hardware["udid"], "name": info.get("name"), "model": hardware.get("marketingName") or hardware.get("productType"),
                           "os": info.get("osVersionNumber"), "simulator": hardware.get("reality") == "simulated",
                           "developer_mode": info.get("developerModeStatus"), "paired": link.get("pairingState") == "paired",
                           "state": info.get("bootState")})
    return result


def list_teams():
    """Development teams that have a valid signing certificate in the login keychain."""
    teams = {}
    pem = run(["security", "find-certificate", "-a", "-c", "Apple Development", "-p"], 15)[1]
    for certificate in re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, re.S):
        with tempfile.NamedTemporaryFile("w", suffix=".pem") as stream:
            stream.write(certificate + "\n")
            stream.flush()
            code, subject, _ = run(["openssl", "x509", "-in", stream.name, "-noout", "-checkend", "0", "-subject", "-nameopt", "sep_multiline,utf8"], 10)
        fields = dict(re.findall(r"^\s*(OU|O)\s*=\s*(.+?)\s*$", subject, re.M))
        if code == 0 and re.fullmatch(r"[A-Z0-9]{10}", fields.get("OU", "")):
            teams[fields["OU"]] = fields.get("O")
    return [{"team_id": key, "name": name} for key, name in sorted(teams.items())]


def alive(pid):
    with contextlib.suppress(OSError, TypeError):
        os.waitpid(pid, os.WNOHANG)  # Our own ended child would otherwise still answer kill(0).
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError):
        return False


def owns(pid, session):
    """True when pid is the live job of this session. macOS reuses PIDs, so a number from before a reboot proves nothing."""
    return bool(session) and alive(pid) and session in run(["ps", "-ww", "-o", "command=", "-p", str(pid)], 10)[1]


def error_lines(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = list(dict.fromkeys(line[line.lower().index("error:"):] for line in lines if "error:" in line.lower()))
    return "\n".join(line[:300] for line in (errors or lines)[-3:])


def messages(lines):
    """What the runner printed among everything xcodebuild writes. A damaged line is no message."""
    for line in lines:
        if line.startswith(b"IWU {"):
            with contextlib.suppress(ValueError):
                yield json.loads(line[4:])


def number():
    """A name for a command file, later in the alphabet than every earlier one. This clock never goes back while the Mac is on and is
    the same for all processes; time.monotonic starts from zero in each process on Python 3.9."""
    return "%020d" % time.clock_gettime_ns(time.CLOCK_UPTIME_RAW)


def runner_hash():
    digest = hashlib.sha256()
    for path in sorted(RUNNER.rglob("*")):
        if path.is_file() and not path.name.startswith(".") and "xcuserdata" not in path.parts:
            digest.update(str(path.relative_to(RUNNER)).encode() + path.read_bytes())
    return digest.hexdigest()


class DirectDevice:
    """All state is in files, because several assistants may use the watch in turn. Whether the runner is ready is never
    stored: it follows from the session, its process and its log."""

    def __init__(self, state_dir=None):
        base = Path(state_dir or os.environ.get("IWATCH_USE_STATE_DIR") or Path.home() / ".local/share/iwatch-use").expanduser().resolve()
        self.state = base / "direct"
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state.chmod(0o700)
        self.images, self.log = self.state / "images", self.state / "runner.log"

    def _read(self, name):
        try:
            return json.loads((self.state / name).read_text())
        except (OSError, ValueError):
            return {}

    def _write(self, name, value):
        with tempfile.NamedTemporaryFile("w", dir=str(self.state), delete=False) as stream:
            json.dump(value, stream)
        os.replace(stream.name, str(self.state / name))

    @property
    def config(self):
        return self._read("config.json") or reject("not_configured", "No watch is chosen yet. Call wua_setup(action=devices), then wua_setup(action=configure).")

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
        if not watch["simulator"]:
            if not watch["paired"]:
                reject("watch_not_paired", "Xcode knows this watch but is not paired with it. Pair it in Device Hub first.")
            if not team_id:
                teams = list_teams()
                if len(teams) != 1:
                    reject("team_required", "A physical watch needs team_id, the user's 10-character Apple development team."
                           + (" Ask which one to use." if teams else " No development certificate was found: sign in under Xcode > Settings > Accounts first."), teams=teams)
                team_id = teams[0]["team_id"]
            if not re.fullmatch(r"[A-Z0-9]{10}", team_id):
                reject("invalid_argument", "team_id must be the 10-character team identifier, such as ABCDE12345.")
        prefix = bundle_prefix or ("local.iwatch-use" if watch["simulator"] else "com.%s.iwatch-use" % team_id.lower())
        if not re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", prefix):
            reject("invalid_argument", "bundle_prefix must be a reverse-DNS identifier.")
        with self.lock():
            self._stop()
            self._write("config.json", {"udid": udid, "name": watch["name"], "model": watch["model"], "simulator": watch["simulator"], "team_id": team_id, "bundle_prefix": prefix, "allow_provisioning": bool(allow_provisioning)})
        return self.status()

    def locked(self):
        """Whether the watch is locked, and what is wrong with the link when it cannot be asked."""
        config = self.config
        if config["simulator"]:
            return False, None
        report, said = devicectl("device", "info", "lockState", "--device", config["udid"])
        return bool(report and report.get("passcodeRequired")), None if report else diagnose(said)

    def apps(self):
        config = self.config
        if config["simulator"]:
            run(["xcrun", "simctl", "bootstatus", config["udid"], "-b"], 50)
        report, said = devicectl("device", "info", "apps", "--include-all-apps", "--device", config["udid"])
        found = {entry["bundleIdentifier"]: str(entry.get("name") or entry["bundleIdentifier"]) for entry in (report or {}).get("apps", []) if entry.get("bundleIdentifier")}
        if report is None:
            fail("apps_unavailable", "devicectl could not list apps: ", said)
        if not found:  # Seen on hardware while the wireless link drops: success, but no apps at all.
            reject("apps_unavailable", "The watch reported no apps, so its connection probably dropped. Try again.")
        return sorted(({"name": name, "bundle_id": key} for key, name in found.items()), key=lambda item: (item["name"].lower(), item["bundle_id"]))

    def ready(self, session):
        """What the runner said about itself once it was up. It comes before any answer, so this reads little of a long log."""
        with contextlib.suppress(OSError), open(self.log, "rb") as log:
            return next((item for item in messages(log) if item.get("session") == session["id"]), None)

    def status(self):
        config, session = self._read("config.json"), self._read("session.json")
        result = {"state": "stopped", "device": {key: config.get(key) for key in ("name", "model", "udid", "simulator")} if config else None}
        if not config:
            return {**result, "state": "not_configured"}
        if not session:
            return result
        running = owns(session["pid"], session["id"])  # Before reading the log, or the last lines of a job ending right now would be missed.
        ready = self.ready(session)
        if ready:
            return {**result, "state": "ready", "session": session["id"], "screen": ready["screen"]} if running else result
        text = self.log.read_text(errors="replace")[-200000:] if self.log.is_file() else ""
        problem = diagnose(text)
        if not running:
            unknown = {"code": "start_failed", "hint": "The start failed for a reason iWatch-use does not know. Explain detail to the user; the log has everything."}
            return {**result, "state": "failed", "problem": {**(problem or unknown), "detail": error_lines(text)}, "log": str(self.log)}
        return {**result, "state": "starting" if BUILT in text else "building", "elapsed_s": int(time.time() - session["started"]), "log": str(self.log), **({"problem": problem} if problem else {})}

    def start(self, wait=40):
        """Builds when needed and reports progress in time; call again until the state is ready."""
        deadline = time.monotonic() + wait
        with self.lock():
            self.config
            if self._read("session.json").get("runner") != runner_hash():
                self._stop()  # iWatch-use was updated while the previous runner kept going.
            if self.status()["state"] in ("stopped", "failed"):
                code, out, err = run(["xcodebuild", "-version"])
                if code:
                    problem = diagnose(err or out) or {"code": "xcode_missing", "hint": XCODE}
                    reject(problem["code"], problem["hint"])
                locked, problem = self.locked()
                if locked:
                    reject("watch_locked", LOCKED)
                if problem and problem["code"] == "pairing_lost":  # Other link problems may pass while the watch wakes up.
                    reject(problem["code"], problem["hint"])
                identifier = uuid.uuid4().hex
                with open(self.log, "wb"):
                    pass
                with open(self.log, "ab") as log:
                    child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(self.state.parent), identifier],
                                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
                self._write("session.json", {"id": identifier, "pid": child.pid, "started": time.time(), "runner": runner_hash()})
        while True:
            current = self.status()
            if current["state"] in ("ready", "failed", "stopped") or time.monotonic() > deadline:
                return current
            time.sleep(0.2)

    def stop(self):
        with self.lock():
            self._stop()
        return self.status()

    def _stop(self):
        session = self._read("session.json")
        pid, running = session.get("pid"), bool(session) and owns(session["pid"], session["id"])
        ready = running and self.ready(session)
        if ready:
            with contextlib.suppress(WatchError):
                self.send({"op": "quit"}, timeout=8)
        for patience, last_resort in ((5 if ready else 0, signal.SIGTERM), (5, signal.SIGKILL), (2, None)) if running else ():
            deadline = time.monotonic() + patience
            while alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            if not alive(pid) or last_resort is None:
                break
            with contextlib.suppress(OSError):
                os.killpg(pid, last_resort)
        shutil.rmtree(self.state / "build/dd/Logs", ignore_errors=True)  # Xcode keeps every screenshot of the session there, twice.
        with contextlib.suppress(FileNotFoundError):
            (self.state / "session.json").unlink()

    def push(self, local, inbox, session):
        """Hands a command file to the watch without waiting for it. Returns the process that carries it, if any."""
        config = self.config
        if config["simulator"]:  # Its files are ordinary ones on this Mac.
            with contextlib.suppress(OSError):
                shutil.copyfile(local, Path(inbox) / "partial")
                os.replace(Path(inbox) / "partial", Path(inbox) / local.name)
            return None
        return subprocess.Popen(["xcrun", "devicectl", "device", "copy", "to", "--device", config["udid"], "--domain-type", "appDataContainer",
                                 "--domain-identifier", config["bundle_prefix"] + ".runner.xctrunner", "--source", str(local),
                                 "--destination", "Documents/inbox/%s/%s" % (session, local.name), "--timeout", "20", "-q"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def send(self, command, timeout=60):
        """The runner carries out a file name at most once and never after a later one, so delivering a file again is harmless:
        an idle watch often misses the first copy, and some copies hang. A missing result stays uncertain."""
        session = self._read("session.json")
        ready = self.ready(session) if session and owns(session["pid"], session["id"]) else None
        if not ready:
            reject("not_ready", "The watch runner is not running; call wua_ready.")
        identifier = number()
        until = min(time.monotonic() + timeout, run.until - 4)  # Leaves time for the lock check below.
        received, copies, pushed, heard = False, [], 0, b""
        with tempfile.TemporaryDirectory(dir=str(self.state)) as directory, open(self.log, "rb") as log:
            local = Path(directory) / (identifier + ".json")
            local.write_text(json.dumps(command))
            log.seek(0, os.SEEK_END)
            try:
                while time.monotonic() < until:
                    failed = copies and copies[-1] and copies[-1].poll()
                    if not received and time.monotonic() - pushed > (0.5 if failed else AGAIN):
                        copies.append(self.push(local, ready["inbox"], session["id"]))
                        pushed = time.monotonic()
                    *lines, heard = (heard + log.read()).split(b"\n")
                    for message in messages(lines):
                        if message.get("id") == identifier:
                            if "received" not in message:
                                return message
                            received = True
                    if not lines:
                        if not alive(session["pid"]):
                            raise WatchError("runner_exited", "The watch runner ended during this command, often because the connection stalled. Call wua_ready to start it again, then observe.", uncertain=True, replay_action=False)
                        time.sleep(0.004)
            finally:
                for copy in filter(None, copies):
                    copy.kill()
                    copy.wait()
        if self.locked()[0]:
            raise WatchError("watch_locked", LOCKED, uncertain=True, replay_action=False)
        if not received:
            raise WatchError("delivery_uncertain", "The command could not be confirmed as delivered. Observe before choosing another action.", uncertain=True, replay_action=False)
        raise WatchError("watch_timeout", "The watch did not answer in time; it may be locked or off the wrist, or the app being opened is stuck. Wait about 30 s and observe before acting again; if that times out too, restart with wua_setup stop, then start.", uncertain=True, replay_action=False)


def job(state_parent, identifier):
    """Detached: build when needed, then become the long-running test process."""
    device = DirectDevice(state_parent)
    config, build = device.config, device.state / "build"
    base = ["-project", str(build / "IWatchUse.xcodeproj"), "-scheme", "IWatchUseRunner", "-destination", "id=" + config["udid"], "-derivedDataPath", str(build / "dd"), "IWU_BUNDLE_PREFIX=" + config["bundle_prefix"]]
    base += ["CODE_SIGN_IDENTITY=-"] if config["simulator"] else ["DEVELOPMENT_TEAM=" + config["team_id"], *(["-allowProvisioningUpdates"] if config.get("allow_provisioning") else [])]
    if config["simulator"]:
        subprocess.run(["xcrun", "simctl", "bootstatus", config["udid"], "-b"], stdin=subprocess.DEVNULL, check=False)
    stamp = build / "stamp"
    wanted = hashlib.sha256((json.dumps(config, sort_keys=True) + runner_hash() + run(["xcodebuild", "-version"])[1]).encode()).hexdigest()
    if not (stamp.is_file() and stamp.read_text() == wanted):
        shutil.rmtree(build, ignore_errors=True)
        shutil.copytree(RUNNER, build, ignore=shutil.ignore_patterns("xcuserdata", ".DS_Store"))
        done = subprocess.run(["xcodebuild", "build-for-testing", *base, "-quiet"], stdin=subprocess.DEVNULL, check=False)
        if done.returncode:
            sys.exit(done.returncode)
        stamp.write_text(wanted)
    print(BUILT, flush=True)
    shutil.rmtree(build / "dd/Logs", ignore_errors=True)  # A session that ended by itself has left them.
    if not config["simulator"]:
        # Opening an app lights the display and brings the watch back onto Wi-Fi; xcodebuild cannot do that itself.
        any(devicectl("device", "process", "launch", "--device", config["udid"], name, timeout=40)[0] for name in (config["bundle_prefix"], "com.apple.NanoSettings"))
    os.environ["TEST_RUNNER_IWU_SESSION"] = identifier
    # The session is named on the command line so that owns() can recognize this process.
    os.execvp("xcodebuild", ["xcodebuild", "test-without-building", *base, "IWU_SESSION=" + identifier, "-collect-test-diagnostics", "never", "-only-testing:IWatchUseRunner/RunnerTests/testServe"])


if __name__ == "__main__":
    job(*sys.argv[1:3])
