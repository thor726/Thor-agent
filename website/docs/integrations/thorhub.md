---
title: ThorHub — Buy AI Tokens for Thor
---

# ThorHub

ThorHub is an AI token store at **https://llm.thormarket.site**.
Buyers hold a credit quota on their account, create API keys
(`sk-thor-...`) in the dashboard, and use them
through the OpenAI-compatible API at `https://llm.thormarket.site/v1`.

ThorHub is **paid merchandise, not free**. For free use, buyers pick a
free provider directly during Thor setup (for example a free provider
they already have a key for).

## Buy and top up

- Register for free or sign in first, then buy at
  https://llm.thormarket.site/topup. Existing members can sign in once
  with their old API key and link an email or Google account.
- Packages: 10 million credits Rp 5,000, 20 million Rp 9,000,
  50 million Rp 21,000, 100 million Rp 40,000, 200 million Rp 76,000,
  500 million Rp 180,000, 1 billion Rp 340,000 (check the portal for
  the latest prices, as prices can change).
- Pay via QRIS (any QRIS app). Credit is added to your account
  automatically once payment is confirmed.
- Credit is valid for 25 days from a paid top-up. A later top-up adds
  quota and resets validity to 25 days; leftover credit expires once
  validity runs out.
- Create up to 5 API keys from the dashboard (Integrasi API tab); all
  of them share the same account quota.

## Using a ThorHub key in Thor

Each buyer configures their own Thor through Thor's full setup
(`thor setup`). No defaults are copied from anyone else's install —
buyers pick their own provider, model, and key.

To use ThorHub as one provider:

1. Register or sign in, buy a package at
   https://llm.thormarket.site/topup, then create your own
   `sk-thor-...` API key in the dashboard (Integrasi API tab).
2. In Thor, pick the built-in **ThorHub** provider (desktop onboarding
   or Settings → Providers, or `thor setup` / `thor auth add thor` in the
   terminal) and paste your own ThorHub key. The endpoint is preset to
   `https://llm.thormarket.site/v1`; no custom provider is needed.
3. Switch provider/model with `/model` inside a Thor session, per your
   own choice.

## Models

The `/model` picker only offers the models ThorHub actually sells. It
reads ThorHub's live catalog when online and falls back to the bundled
list otherwise. Models ThorHub has delisted — for example
`gemini-4-argon`, delisted in December 2026 — are not offered, even if
they still exist in other providers' catalogs.

Three models ThorHub still sells were removed from the upstream catalog
(`deepseek-v4-flash-0731`, `glm-5.2`, `mimo-v2.5-pro`), so they stay in
Thor's ThorHub picker as long as ThorHub sells them.

Do not type in a model id by hand that the picker does not offer: using
a model outside ThorHub's catalog can be penalised by ThorHub.

## Check your balance

Sign in at https://llm.thormarket.site and open your dashboard. It
shows the remaining account quota and its remaining validity. When a ThorHub key is set in Thor, `/topup` shows
the remaining quota directly.

## Don't

- Don't paste your `sk-thor-...` key in Discord, DMs, or any chat.
  Keys only go on the ThorHub web page or in your own Thor `.env` file.
- Don't ask for someone else's key to have it checked for you.
