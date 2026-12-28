---
title: ThorHub — 为 Thor 购买 AI Token
sidebar_label: ThorHub
---

# ThorHub

ThorHub 是位于 **https://llm.thormarket.site** 的 AI Token 商店。
买家的额度记在账户上，在仪表盘创建 API 密钥（`sk-thor-...`），并通过
`https://llm.thormarket.site/v1` 的 OpenAI 兼容 API 使用它。

ThorHub 是**付费商品，不是免费的**。如需免费使用，买家可在安装
Thor 时直接选择免费 provider（例如自己已有密钥的免费 provider）。

## 购买与充值

- 先免费注册或登录，然后在 https://llm.thormarket.site/topup 购买。
  老会员可先用旧 API Key 登录一次，再绑定邮箱或 Google 账户。
- 套餐：1000 万额度 Rp 5,000，2000 万 Rp 9,000，
  5000 万 Rp 21,000，1 亿 Rp 40,000，2 亿 Rp 76,000，
  5 亿 Rp 180,000，10 亿 Rp 340,000（价格可能变动，请以
  门户最新价格为准）。
- 通过 QRIS 支付（任意 QRIS 应用）。付款确认后，额度自动进入账户。
- 额度自充值付款起有效 25 天。再次充值会增加额度并把有效期重置为
  25 天；有效期过后，剩余旧额度作废。
- 可在仪表盘（Integrasi API 标签页）创建最多 5 个 API Key，
  全部共用同一账户额度。

## 在 Thor 中使用 ThorHub 密钥

每位买家通过 Thor 的完整安装流程（`thor setup`）自行配置 Thor。
不会从他人的安装中复制任何默认设置——买家自行选择 provider、
模型和密钥。

将 ThorHub 作为其中一个 provider 使用：

1. 注册或登录，在 https://llm.thormarket.site/topup 购买套餐，
   然后在仪表盘（Integrasi API 标签页）创建自己的
   `sk-thor-...` API 密钥。
2. 在 Thor 中选择内置的 **ThorHub** provider（桌面引导或
   Settings → Providers，或终端中的 `thor setup` / `thor auth add thor`），
   粘贴自己的 ThorHub 密钥。端点已预设为
   `https://llm.thormarket.site/v1`，无需自定义 provider。
3. 在 Thor 会话中使用 `/model` 切换 provider/模型，按自己的
   选择决定。

## 查看余额

登录 https://llm.thormarket.site 并打开仪表盘，
可以看到账户剩余额度和剩余有效期。
在 Thor 中设置好 ThorHub 密钥后，`/topup` 会直接显示剩余额度。

## 不要这样做

- 不要把自己的 `sk-thor-...` 密钥粘贴到 Discord、私信或任何聊天中。
  密钥只应填写在 ThorHub 网页上，或自己 Thor 的 `.env` 文件中。
- 不要索要他人的密钥来代为查询。
