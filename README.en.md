# iWatch-use

[中文](README.md) · **English**

Let AI agents such as Claude Code and Codex operate your own Apple Watch.

![iWatch-use operating Calculator and Timers on a real Apple Watch](assets/demo.gif)

Say what you want done and the agent opens apps, reads the screen, taps, swipes, types and turns the Digital Crown on the watch. Commands go straight to the watch over Wi-Fi: no jailbreak, no Apple Watch Mirroring on the iPhone. It also drives the watchOS simulator, which is handy for testing your own watch app.

For iPhones, use [iPhone-use](https://github.com/zhongerxin/iPhone-use), which inspired this project.

## Install

Paste this into Claude Code or Codex on your Mac:

```text
Install and configure iWatch-use for me: https://github.com/huangguang1999/iWatch-use

Read the README and scripts/install.py first. Clone the repository somewhere it can stay, check for
full Xcode, then run python3 scripts/install.py.

If this chat has no wua_ tools yet, tell me to open a new chat and continue there.
Then follow the iwatch-use skill: list watches with wua_setup, configure mine with my own
development team, wait until wua_ready returns ready=true, and show me a screenshot of the watch.

Developer Mode, pairing, unlocking the watch and entering its passcode are mine to do: give me the
exact steps and wait. Do not change my Apple developer account without my consent.
```

Or do it yourself:

```sh
git clone https://github.com/huangguang1999/iWatch-use.git
cd iWatch-use
python3 scripts/install.py
```

The installer registers with whichever of Claude Code and Codex it finds; keep the folder afterwards. For any other MCP client, register `python3 <repo>/server/iwatch_use.py` as a stdio server.

To update, run `git pull`, run `python3 scripts/install.py` again and open a new chat.

### Prepare the watch

You need a Mac, full Xcode with watchOS support and an Apple development team that can sign for a device. The Python that comes with Xcode is enough and there are no other dependencies. The simulator needs no signing.

1. Put the watch and the Mac on the same Wi-Fi network.
2. On the watch, turn on Settings › Privacy & Security › Developer Mode and restart when asked.
3. On the Mac, open Device Hub from Xcode, click +, choose Pair Nearby Device and follow the watch. This way of pairing needs watchOS 27.
4. Wear the watch, unlocked, while using it.

The first start builds and installs the runner and takes a few minutes. The watch may ask for its passcode: that is watchOS confirming UI automation. Enter it yourself within about a minute; if you miss it, start again.

Once started, the runner keeps going for up to 4 hours and uses some extra battery. Have the agent stop it when you are done (`wua_setup` with `stop`).

## What it can do

| Tool | Purpose |
| --- | --- |
| `wua_setup` | List and choose a watch, start or stop the runner on it |
| `wua_ready` | Confirm the watch can be operated and return a first screenshot |
| `wua_observe` | Read the current screenshot and on-screen controls |
| `wua_apps` · `wua_open_app` | Find and open watch apps |
| `wua_tap` · `wua_long_press` · `wua_swipe` | Touch by control name or coordinates |
| `wua_type_text` | Type text in any language |
| `wua_crown` · `wua_press_button` · `wua_back` | Turn the crown, press the crown or Action button, go back |
| `wua_double_tap_gesture` | Perform the Double Tap gesture |
| `wua_scroll_find` · `wua_wait` | Scroll to a control, wait for a control |
| `wua_batch` | Run up to 20 steps in one command to cut waiting |

Every action returns the new screen, so the agent checks the result before its next step. When several controls share a name it lists them instead of guessing.

## How it works

```text
Claude Code / Codex ──MCP──▶ Python server on the Mac ──Wi-Fi──▶ runner on the watch (XCUITest)
```

The runner uses XCUITest, Apple's own UI testing framework, so it reads the names and positions of controls rather than only pixels. watchOS does not let apps listen on a network port on real hardware ([TN3135](https://developer.apple.com/documentation/technotes/tn3135-low-level-networking-on-watchos)), so commands travel to the watch as small files through Xcode's `devicectl`, and results come back at once through Xcode's test log.

There is no third-party server and no telemetry. Screenshots and settings stay in `~/.local/share/iwatch-use/`. Your AI agent does see the watch screenshots, so apply its privacy policy when deciding what to show it.

## Limits

- **Slower than a finger.** On hardware a tap takes about 3–6 s, turning the crown about 5 s, typing a few characters about 8 s. Batching known steps with `wua_batch` helps. Poor Wi-Fi or a lowered wrist makes everything much slower. If the connection stalls for 20–30 s, the runner ends and the agent has to start it again, which takes about 20 s.
- **The watch must be unlocked.** Off the wrist it locks itself; you can still look, but not open apps.
- **The watch face exposes no controls**, only a screenshot with coordinates.
- **Open apps with `wua_open_app`.** Controls are not readable in an app opened from the app list.
- **No sideways swipes on full-width rows.** The watch would treat them as taps, so they are refused rather than opening something by accident.
- **When another app takes the screen**, it stops tapping and shows the agent the new screen first. System prompts, a ringing timer and an incoming call count too, and wait for your decision. For an ordinary notification it waits until the banner leaves, which adds about 5 s to that step.
- **Payments, calls, messages, emergency features and permission prompts**: the skill tells the agent to ask you first. Only you enter the passcode.

Verified on one real watch so far: Apple Watch Ultra 2, watchOS 27.2.1, Xcode 27.2. In the simulator it was checked on Ultra 2 and the 40 mm SE 3, in Chinese, English and right-to-left Arabic. The Action button was only short-pressed on the real watch, with no function assigned. The runner targets watchOS 10 and later, but other models and versions are untested; reports are welcome. Details are in [VALIDATION.md](VALIDATION.md) (Chinese).

## Troubleshooting

**The watch does not appear in Device Hub.** Check that both are on the same Wi-Fi, then reopen the Developer Mode page on the watch.

**The start fails.** `problem` in the result names the cause and the next step; `detail` holds Xcode's own words. The common ones:

| Code | What to do |
| --- | --- |
| `team_required` | No development certificate was found, or there are several teams to choose from. Sign in under Xcode › Settings › Accounts first |
| `signing_failed` | By default only certificates and profiles already on this Mac are used. If you agree, have the agent configure with `allow_provisioning: true`; Xcode then registers the watch and App IDs in your developer account |
| `bundle_id_taken` | Choose your own `bundle_prefix`, such as `com.yourname.iwatch-use` |
| `watchos_support_missing` | Run `xcodebuild -downloadPlatform watchOS`, a download of several GB |
| `watch_unreachable` | Unlock the watch and keep it near the Mac on the same Wi-Fi; turn off a VPN or proxy and try again |
| `pairing_lost` | This Mac's pairing with the watch is no longer valid; pair it again in Device Hub |
| `automation_not_allowed` | Nobody answered the passcode prompt on the watch; start again |

**Using it off the wrist.** Turn off Wrist Detection in the watch's Settings › Passcode. Heart rate, sleep and fall detection stop working and the watch no longer locks itself, so turn it back on afterwards.

**Uninstall.** Stop the runner (`wua_setup` with `stop`), delete the iWatch-use and IWatchUseRunner-Runner apps on the watch, then run `python3 scripts/install.py --uninstall`.

## Contributing

```sh
pip install hypothesis z3-solver
python3 -m unittest             # check every rule with random input
python3 tests/bugs.py           # put every fixed bug back and expect it to be found
python3 tests/proofs/prove.py   # prove the rules for swipes, touches, order and time limits
python3 tests/e2e.py            # operate the test app at random on the configured watch or simulator
```

Read [AGENTS.md](AGENTS.md) before changing code. An early prototype that went through Apple Watch Mirroring on the iPhone was never verified on a real watch; it is kept on the [`mirroring-prototype`](https://github.com/huangguang1999/iWatch-use/tree/mirroring-prototype) branch.

## License

MIT. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the open-source work used here. Not affiliated with Apple; Apple Watch is a trademark of Apple Inc.
