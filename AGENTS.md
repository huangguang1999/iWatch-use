# iWatch-use

Read README.md before changing the implementation.

- `server/iwatch_use.py`: tools, schemas and instructions. `server/direct_device.py`: device discovery, build, start, stop and the file mailbox. `server/mcp_stdio.py`: MCP over stdio.
- `runner/`: the XCUITest runner on the watch. `runner/IWatchUse.xcodeproj` is generated from `project.yml` and committed, so that users need no xcodegen. After changing `project.yml` or adding a Swift file, run `xcodegen generate` in `runner/` and commit both.

## Rules

- Never add sockets or HTTP to the runner; watchOS blocks them on hardware (Apple TN3135).
- Keep every action one-shot: a command is marked consumed before it executes and the inbox is cleared at start. A timeout is reported as uncertain, never replayed. Only `observe` is delivered a second time, because an idle watch often misses the first copy.
- Each command costs about 1.5 s of transfer on hardware, so loops and multi-step logic belong in the runner. Give every runner loop a deadline shorter than the Mac's timeout.
- No tool call may take longer than 60 s, because many MCP clients give up then. `wua_ready` returns `building` or `starting` before that.
- Activating an app that is not installed hangs the runner for good, and one without a screen blocks it for about 70 s. `check_installed` must stay in front of every delivery.
- Never send a gesture when another app has replaced the one last reported in front (`foreground_changed`).
- XCTest answers system prompts by itself (swipe, then Cancel or Don't Allow) unless `doesNotHandleUIInterruptions` is set. Create every `XCUIApplication` that receives events through `Commands.application`, and use `target()`, which returns a system prompt when one covers the app.
- A notification banner can come up at any moment and hides the app's controls for about 5 s. Look things up with `search`, not `poll`, so that the lookup is repeated once it has left.
- An Ultra 2 always reports one alert that fills the screen and holds nothing; simulators do not. Only an alert with content counts (`prompt`).
- A command file must outlive its execution, because devicectl reads it back after copying.
- Do not rely on English labels: locate system controls by identifier or position, and remember right-to-left languages and watches without a full keyboard.
- An error message must tell a first-time user what to do next. Add newly seen Xcode failures to `HINTS`.

## Before committing

- `python3 -m unittest discover -s tests` and `python3 scripts/check.py`. The code must run on Python 3.9 without dependencies.
- After changes to `server/` or `runner/`, also `python3 scripts/e2e_direct.py --state-dir <dir>` on a watchOS simulator. Simulator results do not cover the devicectl transport: record hardware results separately in VALIDATION.md.
- The version is in `.codex-plugin/plugin.json`, `server/mcp_stdio.py` and `runner/project.yml`; `scripts/check.py` compares them.
- Keep device configuration, screenshots, UDIDs and team IDs out of the repository.
