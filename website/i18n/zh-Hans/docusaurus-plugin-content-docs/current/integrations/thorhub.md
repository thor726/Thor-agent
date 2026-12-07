---
title: ThorHub — 为 Thor 购买 AI Token
sidebar_label: ThorHub
---

# ThorHub

ThorHub 是位于 **https://llm.thormarket.site** 的 AI Token 商店。
买家可获得一个带 Token 额度的子 API 密钥（`sk-thor-...`），并通过
`https://llm.thormarket.site/v1` 的 OpenAI 兼容 API 使用它。

ThorHub 是**付费商品，不是免费的**。如需免费使用，买家可在安装
Thor 时直接选择免费 provider（例如自己已有密钥的免费 provider）。

## 购买与充值

- 商店：https://llm.thormarket.site/beli
- 套餐：1000 万 Token Rp 5,000，2000 万 Rp 10,000，
  5000 万 Rp 25,000，1 亿 Rp 48,000，2 亿 Rp 93,000，
  5 亿 Rp 225,000，10 亿 Rp 435,000（价格可能变动，请以
  商店最新价格为准）。
- 通过 QRIS 支付，金额必须精确 = 套餐价格 + 1–999 印尼盾的唯一码。
  完成前请勿关闭页面。
- 新密钥会显示在页面上，并发送到买家邮箱。密钥自签发之日起
  有效 25 天。
- 为已有密钥充值：前往 /beli 页面的 "Top-up Key Saya" 标签页，或
  https://llm.thormarket.site/beli/topup。额度将加到同一密钥上，
  有效期延长 25 天。
- 自动确认付款依赖于管理员手机 + MacroDroid 处于在线状态。
  付款金额低于应付金额时不会自动确认，需要管理员手动确认。

## 在 Thor 中使用 ThorHub 密钥

每位买家通过 Thor 的完整安装流程（`thor setup`）自行配置 Thor。
不会从他人的安装中复制任何默认设置——买家自行选择 provider、
模型和密钥。

将 ThorHub 作为其中一个 provider 使用：

1. 在 https://llm.thormarket.site/beli 购买套餐，并保存自己的
   `sk-thor-...` 密钥。
2. 在 Thor 中添加一个自定义（OpenAI 兼容）provider：
   - `base_url: https://llm.thormarket.site/v1`
   - API 密钥：自己的 ThorHub 密钥。
3. 在 Thor 会话中使用 `/model` 切换 provider/模型，按自己的
   选择决定。

## 查看余额

打开 https://llm.thormarket.site/portal，使用自己的 ThorHub 密钥
登录。可以看到剩余额度（`tokens_remaining`）和密钥剩余有效期。
在 Thor 中设置好 ThorHub 密钥后，`/topup` 会直接显示剩余额度。

## 不要这样做

- 不要把自己的 `sk-thor-...` 密钥粘贴到 Discord、私信或任何聊天中。
  密钥只应填写在 ThorHub 网页上，或自己 Thor 的 `.env` 文件中。
- 不要索要他人的密钥来代为查询。
