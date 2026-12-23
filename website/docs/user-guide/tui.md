---
sidebar_position: 2
title: "Terminal"
description: "Thor's one terminal interface — the Thor Agent banner with the hammer, on every platform."
---

# Terminal

Thor has **one** terminal interface: the Thor Agent banner with the hammer,
the same on Linux, macOS, Windows, and Android (Termux). There is no second
terminal to pick.

```bash
thor setup   # once: choose a provider (any provider, including custom)
thor         # start chatting
```

Resume where you left off:

```bash
thor -c                    # most recent session
thor --resume latest       # same
thor --resume <session-id> # a specific session
```

Old commands still work: `thor --tui`, `THOR_TUI=1`, and
`display.interface: tui` in config are accepted for compatibility and open
this same terminal.

The status indicator style is `display.tui_status_indicator` in config
(legacy key name, same terminal).

See the [CLI Interface](cli.md) guide for commands, keybindings, and
personalities, and `thor desktop` for the desktop app.
