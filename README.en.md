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

Read the README and scripts/install.py first. Clone the repository somewhere sensible, check for
full Xcode and xcodegen, then run python3 scripts/install.py.

If this chat has no wua_ tools yet, tell me to open a new chat and continue there.
Then follow the iwatch-use skill: list watches with wua_setup, configure mine with my own
development team, wait until wua_ready returns ready=true, and show me a screenshot of the watch.

Developer Mode, pairing, unlocking the watch and entering its passcode are mine to do: give me the
exact steps and wait. Do not change my Apple developer account without my consent.
```

Or do it yourself:

```sh
brew install xcodegen
git clone https://github.com/huangguang1999/iWatch-use.git
cd iWatch-use
python3 scripts/install.py
```

The installer registers with whichever of Claude Code and Codex it finds. For any other MCP client, register `python3 <repo>/server/iwatch_use.py` as a stdio server.

### Prepare the watch

You need a Mac, full Xcode, Python 3.9+ and an Apple development team that can sign for a device. The simulator needs no signing.

1. Put the watch and the Mac on the same Wi-Fi network.
2. On the watch, turn on Settings › Privacy & Security › Developer Mode and restart when asked.
3. On the Mac, open Device Hub from Xcode, click +, choose Pair Nearby Device and follow the watch. This way of pairing needs watchOS 27.
4. Wear the watch, unlocked, while using it.

The first start builds and installs the runner and takes a few minutes. The watch may ask for its passcode: that is watchOS confirming UI automation. Enter it yourself within about a minute; if you miss it, start again.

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

The runner uses XCUITest, Apple's own UI testing framework, so it reads the names and positions of controls rather than only pixels. watchOS does not let apps listen on a network port on real hardware ([TN3135](https://developer.apple.com/documentation/technotes/tn3135-low-level-networking-on-watchos)), so commands and results travel as small files through Xcode's `devicectl`.

There is no third-party server and no telemetry. Screenshots and settings stay in `~/.local/share/iwatch-use/`. Your AI agent does see the watch screenshots, so apply its privacy policy when deciding what to show it.

## Limits

- **Slower than a finger.** On hardware a tap takes about 2–4 s, turning the crown about 8 s, typing a phrase about 12 s. Batching known steps with `wua_batch` helps. Poor Wi-Fi or a lowered wrist makes everything much slower.
- **The watch must be unlocked.** Off the wrist it locks itself; you can still look, but not open apps.
- **The watch face exposes no controls**, only a screenshot with coordinates.
- **Open apps with `wua_open_app`.** Controls are not readable in an app opened from the app list.
- **Payments, calls, messages and emergency features**: the skill tells the agent to ask you first. Only you enter the passcode.

Verified on one real watch so far: Apple Watch Ultra 2, watchOS 27.2.1, Xcode 27.2, with all 34 checks passing. See [VALIDATION.md](VALIDATION.md) (Chinese). The Action button is untested. The runner targets watchOS 10 and later, but other models and versions are untested; reports are welcome.

The repository also contains a [mirroring mode](docs/mirroring.md) that goes through a paired iPhone and installs nothing on the watch. It is an early prototype, was never verified on a real watch, and is not installed by default.

## Troubleshooting

**The watch does not appear in Device Hub.** Check that both are on the same Wi-Fi, then reopen the Developer Mode page on the watch.

**`signing_failed`.** By default only certificates and profiles already on this Mac are used. Pass `allow_provisioning: true` to `wua_setup` to let Xcode register the watch and App IDs in your developer account.

**Using it off the wrist.** Turn off Wrist Detection in the watch's Settings › Passcode. Heart rate, sleep and fall detection stop working and the watch no longer locks itself, so turn it back on afterwards.

**Uninstall.** Stop the runner (`wua_setup` with `stop`), delete the iWatch-use and IWatchUseRunner-Runner apps on the watch, then run `claude mcp remove -s user iwatch_use` or `codex mcp remove iwatch_use`.

## Contributing

```sh
git submodule update --init   # needed by the mirroring tests
python3 -m unittest discover -s tests
python3 scripts/check.py
python3 scripts/e2e_direct.py  # full check on the configured watch or simulator
```

Read [AGENTS.md](AGENTS.md) before changing code.

## License

MIT. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the open-source work used here. Not affiliated with Apple; Apple Watch is a trademark of Apple Inc.
