# iWatch-use

- Read README.md before changing the implementation.
- Main server: `server/iwatch_use.py` with `server/direct_device.py` on the Mac and `runner/` on the watch. Experimental mirroring server: `server/iwatch_mirroring.py`, see docs/mirroring.md. Shared MCP code: `server/mcp_stdio.py`.

## Direct mode

- Never add sockets or HTTP to the runner; watchOS blocks them on hardware (Apple TN3135).
- Keep every action one-shot: a command is marked consumed before it executes and the inbox is cleared at start. A timeout is reported as uncertain, never replayed.
- Each command costs about 1.5 s of transfer on hardware, so loops and multi-step logic belong in the runner. Give every runner loop a deadline shorter than the Mac's timeout.
- Activating an app that is not installed hangs the runner for good. `check_installed` must stay in front of every delivery.
- A command file must outlive its execution, because devicectl reads it back after copying.

## Mirroring mode

- Keep upstream iPhone-use pinned in vendor/iphone-use and do not modify it.
- All phone operations, including the context check before a watch action, must hold the upstream operation.lock and reuse its session cache.
- Never map a watch crown or side button to an iPhone hardware button.

## Before committing

- `python3 -m unittest discover -s tests` and `python3 scripts/check.py`.
- After changes to direct mode, also `python3 scripts/e2e_direct.py --state-dir <dir>` on a watchOS simulator. Simulator results do not cover the devicectl transport: record hardware results separately in VALIDATION.md.
- Keep device configuration, calibration, screenshots, UDIDs and team IDs out of the repository.
