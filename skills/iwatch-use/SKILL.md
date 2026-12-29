---
name: iwatch-use
description: 直接操作用户自己的 Apple Watch 真机或 watchOS 模拟器：读屏、打开 App、点击、滑动、输入文字、转表冠。用户提到手表、Apple Watch、watchOS，或要测试手表 App 时使用。Operate the user's own Apple Watch or a watchOS simulator with the wua_ tools of the iwatch_use MCP server.
---

# iWatch-use

Reply in the user's language. All tools come from the `iwatch_use` MCP server and start with `wua_`.

## First-time setup

`wua_ready` returns `not_configured` until a watch is chosen.

1. `wua_setup(action="devices")` lists watches and the signing teams found on this Mac. If the watch is missing, ask the user to: put watch and Mac on the same Wi-Fi; turn on Settings › Privacy & Security › Developer Mode on the watch and restart it; open Device Hub from Xcode on the Mac, click +, choose Pair Nearby Device (watchOS 27) and confirm on the watch.
2. `wua_setup(action="configure", udid=..., team_id=...)`. `team_id` may be omitted when there is one team; ask which to use when there are several. A simulator needs no team. Confirm which watch is theirs when several are listed.
3. Tell the user to wear and unlock the watch, and that it may ask for its passcode during the start. Then call `wua_ready`. The first start takes minutes: while the state is `building` or `starting`, call `wua_ready` again and relay `problem.hint`. On `failed`, follow `problem.hint` and explain `problem.detail` before starting again.

Set `allow_provisioning` only after the user agrees that Xcode may register the watch and App IDs in their developer account.

## Operating

1. `wua_ready`, then `wua_open_app` by bundle ID. Look unknown IDs up with `wua_apps`; app names there can be English even when the watch is not.
2. Act on selectors copied from the returned nodes: `label`, `label_contains`, `element_id`, `type`. On `ambiguous_target` choose `index` from `candidates`; never guess.
3. The watch face, and apps opened from the app list, expose no nodes. Use the screenshot there: image pixel × `pixel_to_point` = watch point. `wua_open_app` makes an app readable.
4. Put steps you already know in one `wua_batch`; each separate call on a physical watch costs about 1.5 s of transfer. After a stop, continue from `stopped_at` and never repeat completed steps. Use `expect` or `wua_wait` when a step must reach a certain screen.
5. Go back with `wua_back`. Find off-screen rows with `wua_scroll_find` and scroll with `wua_swipe`; keep `wua_crown` for values and zoom.
6. For text, tap the field, then `wua_type_text`.
7. Check the last screenshot before telling the user the task is done. When they are finished with the watch, call `wua_setup(action="stop")` to save its battery.

## When something goes wrong

- `uncertain: true`: the action may have happened. Observe first, never replay.
- `watch_locked`: ask the user to wear and unlock the watch.
- `system_prompt: true`: watchOS is asking or telling something, such as location access, an account sign-in, a finished timer or an incoming call. It covers every app until answered, and the nodes are the prompt's own. Tell the user what it says, tap the answer they choose (use `wua_scroll_find` if it is off screen), then continue. `wua_open_app` is refused meanwhile, and pressing the crown can dismiss the prompt, so do neither instead of asking.
- `waited_for_notification: true`: a notification banner covered the top of the screen; the watch waited until it left. Nothing to do.
- `foreground_changed`: another app or a system prompt took the screen and nothing was sent. Look at the screenshot and ask the user before dismissing anything; `wua_open_app` returns to the previous app.
- An orange microphone at the top of the screenshot means the watch is recording. Leave the recording app alone unless the user asks, and tell them if the microphone disappears.
- `swipe_would_tap`: the row fills the line, and watchOS would open it. Do not retry sideways; tap the row or scroll instead.
- `automation_not_allowed`: the watch showed a passcode prompt that nobody answered. Ask the user to watch for it, then start again.
- `watch_timeout`: wait about 30 s and observe. If that times out too, `wua_setup` with `stop`, then `wua_ready`.
- `signing_failed`: explain what is missing; see `allow_provisioning` above.

## Boundaries

Never enter or ask for the watch passcode. Ask the user before payments, calls, messages, emergency features, workouts, deletions and permission prompts. The Action button may start a workout or a dive.
