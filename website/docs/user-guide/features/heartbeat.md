---
sidebar_position: 17
title: "Session Heartbeats"
description: "/heartbeat retired into /loop: /heartbeat every 10m X is now /loop 10m X --later --forever."
---

# Session Heartbeats (now `/loop`)

`/heartbeat` (alias `/hb`) retired into [`/loop`](./loops.md). Typing it runs nothing and answers:

```
/heartbeat` is now `/loop … --later --forever`.
```

A heartbeat is a loop whose first run waits one interval and that has no run limit:

| Old | New |
|---|---|
| `/heartbeat every 10m Check the deployment` | `/loop 10m Check the deployment --later --forever` |
| `/heartbeat` or `/heartbeat status` | `/loop status` |
| `/heartbeat pause` / `/heartbeat resume` | `/loop pause` / `/loop resume` |
| `/heartbeat clear` | `/loop stop` (or `/loop off`) |

The interval spellings `/heartbeat` accepted (`90s`, `10min`, `1.5h`, `2hours`, `1d`) work in `/loop` too. A fixed-interval `/loop` tick that comes due while a reply is running waits its turn behind that reply, as a heartbeat did.

## Heartbeats you already set

A heartbeat saved before the change keeps firing, uncapped, on its old schedule. `/loop status` shows it as a loop:

```
↻ Loop (active, every 10m, no limit, next in 4m): Check the deployment
```

`/loop pause`, `/loop resume` and `/loop stop` act on it while the session has no `/loop` of its own.

See [Recurring Loops](./loops.md) for everything `/loop` does, and [`thor cron`](./cron) for durable schedules that run outside a conversation.

## Behavior details

A heartbeat gives the **current session** one recurring instruction. Whenever the session is idle and the interval has elapsed, the prompt fires as a normal user turn — same conversation, same context, same prompt cache. Inspired by Prime-Agent's `/heartbeat`. The Thor adaptation keeps the strict message-flow invariants: the heartbeat is injected only between turns (never mid-run), as a plain user-role message.

- **Idle-only.** A heartbeat never interrupts a running turn. If the agent is busy when the tick comes due, it fires at the next idle poll. In the gateway, an idle watched session wakes proactively; no new inbound message is needed.
- **Missed ticks coalesce.** If the session was busy (or the process wasn't running) through several intervals, you get **one** heartbeat turn, not a backlog. The timer re-anchors on every fire.
- **User messages win.** A queued user message always takes priority; the heartbeat waits for the input queue to drain.
- **Owned by the surface that set it.** A heartbeat set from a messaging chat fires from the gateway and replies into that chat even while the same session is open in the TUI / Desktop app; the viewer never claims the tick.
- **Cache-safe.** The injected prompt is an ordinary user message. No system-prompt mutation, no toolset change.
- **Gateway recovery.** Startup restores active heartbeats using the current persisted conversation and thread routing, in the owning profile. Each poll retries recovery after temporary storage failures or adapter downtime; paused and cleared heartbeats and suspended conversations do not restart. No new chat message is required.
- **Persistence and conversation boundaries.** State lives in `SessionDB.state_meta` keyed by `heartbeat:<session_id>` and follows context-compression session rotations. In the messaging gateway, leaving a conversation through reset, switch, or suspension clears its heartbeat; resuming that archived conversation does not resurrect it. Firing requires the owning process (CLI session or gateway) to be running. An already-admitted gateway tick is checked again after session resolution and before agent execution: it may follow a compression child, but cannot carry its old instruction into a reset or switched conversation.
- **Execution accounting.** The gateway reserves a due tick at adapter admission. If that exact attempt ends before entering the agent runner (including cancellation or a routing, authorization, emergency-stop, or preparation rejection), it refunds the tick unless the schedule has since changed. Once the agent runner is entered, the fire remains counted even if execution fails or is interrupted. This count is **not** proof of a successful model response or outbound delivery; abrupt process death can prevent the refund callback.
- **Quiet when there is nothing to say (gateway).** A scheduled heartbeat turn may end with a bare silence marker (`NO_REPLY` / `[SILENT]`): the gateway sends nothing, unlike a human message that returns only a marker (that still gets the visible "try again" notice). While the heartbeat works, no typing indicator, tool-progress, streamed draft or "still working" bubble is posted, and a result it does deliver is routed to the chat/topic without quoting the message that set the heartbeat. Approval prompts and failures stay visible.
- **Don't-invent-work guard.** The injected prompt tells the agent to reply briefly and stop when nothing meaningful changed, so an idle heartbeat doesn't generate busywork.

## Heartbeat vs cron: which one do I want?

They look similar but serve different jobs:

| | A heartbeat (`/loop … --later --forever`) | [`thor cron`](./cron) |
|---|---|---|
| Runs in | **This conversation** — full context, memory of the discussion | A fresh isolated session per tick |
| Survives process restart | State survives (SessionDB); gateway watches resume automatically after restart | Yes — fully durable scheduler |
| How many | One per session | Unlimited jobs |
| Best for | "Keep an eye on X *in this thread* while we work" | Standing jobs, reports, watchdogs, deliveries |

Rule of thumb: if the recurring prompt needs the conversation's context, use a heartbeat loop. If it's a self-contained job, use cron.

## Example

```
/loop 15m Check whether the CI run for PR #1234 finished; summarize the result when it does --later --forever

  ↻ Loop (active, every 15m, no limit, next in 15m): Check whether the CI run for PR #1234 finished; ...

[15 minutes of you working on other things in the same session]

Thor: [Heartbeat — recurring instruction, fires every 15m]
  💻 gh pr checks 1234   (1.2s)
  CI is still running (14/37 checks complete). Nothing to report yet.
```

When the answer stops changing, `/loop stop` it — or let it keep watch.
