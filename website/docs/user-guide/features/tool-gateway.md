---
title: "Tool Gateway"
description: "Connect each tool to your own direct provider key."
sidebar_label: "Tool Gateway"
sidebar_position: 2
---

# Tool Gateway

Thor Agent's tools — web search, image generation, text-to-speech, and cloud browser automation — run through direct provider keys that you configure yourself. Pick the tool, then pick a provider and enter its key.

| Tool | Direct route |
|---|---|
| Web search & extract | Your own search provider key, or a self-hosted SearxNG (`web.backend: searxng`) |
| Image generation | Your own FAL / Krea key (`thor tools` → Image Generation) |
| Text-to-speech | Your own OpenAI or ElevenLabs key |
| Cloud browser automation | Your own Browser Use / Browserbase key |

Configure each tool at any time with:

```bash
thor tools          # Interactive picker for each tool category
```

Nothing is billed through Thor or ThorHub for tools — ThorHub sells inference tokens only; tool vendors bill you directly.

## Checking what is active

```bash
thor status --full      # Full system status, tools included
```
