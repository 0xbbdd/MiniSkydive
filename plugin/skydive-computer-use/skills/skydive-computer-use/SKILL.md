---
name: skydive-computer-use
description: Operate the local macOS desktop via the Skydive Computer Use MCP server — capture live screenshots, click/type/scroll/drag with exact pixel coordinates, sketch smooth curves/shapes on canvases, launch apps/URLs, or delegate autonomous visual tasks to a running Skydive-Agent daemon.
---

# Skydive Computer Use

Use the `skydive-computer-use` MCP server to see and operate the local macOS desktop reliably from Antigravity, Codex, Claude Code, or any MCP-compatible agent harness.

## Available MCP Tools

- **`computer_screenshot`**: Capture the current macOS display as JPEG and inspect its exact pixel dimensions (`W x H`). Always call this first before clicking or typing into an unfamiliar screen state.
- **`computer_action`**: Execute one or more desktop commands using exact pixel coordinates matching the latest screenshot (`0, 0` = top-left; `W, H` = bottom-right). Returns a fresh post-action screenshot by default (`return_screenshot: true`).
  - Pointer: `move X Y`, `click X Y [left|right|middle]`, `double_click X Y`, `right_click X Y`, `drag X1 Y1 X2 Y2`, `mouse_down X Y`, `mouse_up X Y`, `scroll X Y DX DY`
  - Screen Overlay (zero-mouse-hijack transparent HUD ink, labels & subtitles): `pen X1 Y1 X2 Y2 ... [color=...] [width=N] [ttl=MS]`, `marker X1 Y1 X2 Y2 ... [color=...] [width=N] [ttl=MS]`, `label X Y "text" [color=...]`, `caption "subtitle" [ttl=MS]`, `clear`
  - Drawing (continuous spline curves on open canvases/whiteboards): `stroke X1 Y1 X2 Y2 ...`, `circle CX CY R [SEGMENTS]`, `ellipse CX CY RX RY [ANGLE]`
  - Keyboard: `type "text"`, `press KEY`, `hotkey KEY+KEY`
  - System / Timing: `open_app "App Name"`, `open_url "https://..."`, `wait MS`
- **`computer_open`**: Convenience wrapper to open a macOS app (`app`) or URL (`url`) directly.
- **`computer_delegate`**: Check health of a running `Skydive-Agent` daemon (`http://127.0.0.1:8790`) or delegate a multi-step natural-language desktop goal to it.

## Operating Procedure

1. **Observe first**: Call `computer_screenshot` and read the reported resolution `W x H`.
2. **Ground every coordinate**: Pick exact pixel coordinates `(X, Y)` directly from the latest screenshot — never guess coordinates from memory.
3. **Prefer direct launch**: Use `computer_open` (or `open_app` / `open_url`) instead of `cmd+space` Spotlight or clicking the browser address bar.
4. **One UI step at a time**: For standard desktop navigation/forms, emit 1 action per `computer_action` call and inspect the returned updated screenshot before proceeding.
5. **Stream drawings together**: When sketching on an active canvas/whiteboard, you may send multiple `circle`, `ellipse`, and `stroke` lines in a single `computer_action` call for smooth rendering.
6. **Confirm destructive actions**: Before deleting files, sending external messages/emails, submitting payments, or executing irreversible clicks, ask the user for explicit confirmation.

## macOS Permissions

The host running `skydive-agent-mcp` requires macOS **Screen Recording** (for `computer_screenshot`) and **Accessibility** (for `computer_action`) under *System Settings → Privacy & Security*.
