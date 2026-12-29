# iWatch-use

Read README.md before changing the implementation.

- `server/iwatch_use.py`: tools, schemas and instructions. `server/direct_device.py`: device discovery, build, start, stop and delivery of commands. `server/mcp_stdio.py`: MCP over stdio, and the version.
- `runner/Runner/Rules.swift`: every decision that needs no watch; it must compile with Foundation and CoreGraphics alone. `Watch.swift`: XCUITest. `RunnerTests.swift`: the loop. `runner/Host`: the test app. Files put into these folders belong to the Xcode project without further steps.
- `tests/`: properties, checked with random input. `tests/bugs.py` puts every old bug back and expects a property to fail. `tests/proofs/`: proofs with Z3 and a TLA+ model of the protocol. `tests/e2e.py` operates a watch at random.

## Rules

- Never add sockets or HTTP to the runner; watchOS blocks them on hardware (Apple TN3135).
- A command travels as a file in `Documents/inbox/<session>/`, and its answer as an `IWU` line on standard output, which xcodebuild relays into `runner.log`.
- File names only grow, and the runner carries out a name at most once and never after a later one. So a file may be delivered again, and one that arrives late does nothing. The Mac still never repeats a command under a new name: a timeout is reported as uncertain.
- Whether the runner is ready is never stored; it follows from the session, its process and its log.
- Loops and multi-step logic belong in the runner. Every loop there ends at `deadline`, and `tests/proofs/prove.py` adds up that the runner stops before the Mac does, and the Mac before the 60 s after which many MCP clients give up. `wua_ready` returns `building` or `starting` before that.
- Activating an app that is not installed hangs the runner for good, and one without a screen blocks it for about 70 s. `check_installed` must stay in front of every delivery.
- The system takes one event at a time and animations run on after it: every look waits for `still`, every gesture for `turning`, and a gesture that can last longer than 3 s asks `reserve()` first.
- Never send a gesture when something has taken the screen that the caller has not seen (`foreground_changed`). Take every look before a gesture through `expected()`.
- XCTest answers system prompts by itself (swipe, then Cancel or Don't Allow) unless `doesNotHandleUIInterruptions` is set. Create every `XCUIApplication` through `Watch.application`.
- A notification banner can come up at any moment and hides the app's controls for about 5 s. `settled()` waits until it has left.
- An Ultra 2 always reports one alert that fills the screen and holds nothing; simulators do not. Only an alert with content counts.
- Do not rely on English labels: locate system controls by identifier or position, and remember right-to-left languages and watches without a full keyboard.
- An error message must tell a first-time user what to do next. Add newly seen Xcode failures to `HINTS`.

## Before committing

- `pip install hypothesis z3-solver`, then `python3 -m unittest`, `python3 tests/bugs.py` and `python3 tests/proofs/prove.py`. The server must run on Python 3.9 without dependencies.
- After fixing a bug, add it to `tests/bugs.py` together with a property that fails without the fix.
- After changes to `server/` or `runner/`, also `python3 tests/e2e.py --state-dir <dir>` on a watchOS simulator, configured with `server/iwatch_use.py --state-dir <dir> --call wua_setup`. Simulator results do not cover delivery through devicectl: record hardware results separately in VALIDATION.md.
- Keep device configuration, screenshots, UDIDs and team IDs out of the repository.
