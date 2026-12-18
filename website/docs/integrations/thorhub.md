---
title: ThorHub — Buy AI Tokens for Thor
---

# ThorHub

ThorHub is an AI token store at **https://llm.thormarket.site**.
Buyers get a sub-API key (`sk-thor-...`) with a token quota, and use it
through the OpenAI-compatible API at `https://llm.thormarket.site/v1`.

ThorHub is **paid merchandise, not free**. For free use, buyers pick a
free provider directly during Thor setup (for example a free provider
they already have a key for).

## Buy and top up

- Store: https://llm.thormarket.site/beli
- Packages: 10 million tokens Rp 5,000, 20 million Rp 10,000,
  50 million Rp 25,000, 100 million Rp 48,000, 200 million Rp 93,000,
  500 million Rp 225,000, 1 billion Rp 435,000 (check the latest prices
  in the store, as prices can change).
- Pay via QRIS with the exact amount = package price + unique code
  Rp 1–999. Do not close the page until it finishes.
- A new key appears on the page and is sent to the buyer's email.
  Keys are valid for 25 days from issuance.
- Top up an existing key: the "Top-up Key Saya" tab on the /beli page, or
  https://llm.thormarket.site/beli/topup. Quota is added to the same key
  and its validity is extended by 25 days.
- Automatic payment confirmation depends on the admin phone +
  MacroDroid being online. A payment below the requested amount is not
  auto-confirmed and needs manual confirmation by the admin.

## Using a ThorHub key in Thor

Each buyer configures their own Thor through Thor's full setup
(`thor setup`). No defaults are copied from anyone else's install —
buyers pick their own provider, model, and key.

To use ThorHub as one provider:

1. Buy a package at https://llm.thormarket.site/beli and save your own
   `sk-thor-...` key.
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

Open https://llm.thormarket.site/portal and log in with your own ThorHub
key. It shows the remaining quota (`tokens_remaining`) and the key's
remaining validity. When a ThorHub key is set in Thor, `/topup` shows
the remaining quota directly.

## Don't

- Don't paste your `sk-thor-...` key in Discord, DMs, or any chat.
  Keys only go on the ThorHub web page or in your own Thor `.env` file.
- Don't ask for someone else's key to have it checked for you.
