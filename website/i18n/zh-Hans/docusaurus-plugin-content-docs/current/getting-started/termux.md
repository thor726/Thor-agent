---
sidebar_position: 3
title: "Android / Termux"
description: "通过签名 APT 仓库安装适用于 aarch64 Android 的 Thor 预发布软件包"
---

# 在 Android 上使用 Termux

Thor 的 Termux 软件包适用于 aarch64（arm64-v8a）设备，目前处于预发布测试阶段。
它包含 Python、Node.js、npm、uv、ripgrep、FFmpeg 和核心 Python 依赖。
首次运行 `thor dashboard` 时会下载 pnpm，并安装 Web UI 的 JavaScript 依赖。
安装时无需在手机上编译核心依赖或组装 Python 环境。

请使用标准 Termux 应用和前缀 `/data/data/com.termux/files/usr`。
其他架构或更改应用包名的 Termux 版本不受支持。
不要在此平台使用 glibc Linux 压缩包。

## 安装

与 PC 相同的一条命令即可安装。在 Termux 上它会自动下载签名公钥、
校验指纹、添加签名仓库并安装软件包（默认 `stable` 渠道；
预发布渠道加 `--channel main`）：

```bash
curl -fsSL https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.sh | bash
```

然后配置 provider 并启动 TUI。配置是安装之后的独立步骤：

```bash
thor setup
thor --tui
```

### 手动备用方法

如果脚本无法运行，可以手动执行相同的步骤：

1. 安装仓库配置工具：

   ```bash
   pkg install curl gnupg
   ```

2. 下载公钥：

   ```bash
   mkdir -p "$PREFIX/etc/apt/keyrings"
   curl -fsSL \
     https://github.com/thor726/Thor-agent/releases/download/apt-stable/key.asc \
     -o "$PREFIX/etc/apt/keyrings/thor-agent.asc"
   ```

3. 检查主密钥指纹：

   ```bash
   gpg --show-keys --with-fingerprint "$PREFIX/etc/apt/keyrings/thor-agent.asc"
   ```

   预期指纹：

   ```text
   4496 9DB1 59D8 3056 5B70 A313 1C5E 92BA 0B3E 5A40
   ```

   如果不一致，请停止。不要禁用签名验证。

4. 添加 stable 仓库：

   ```bash
   printf '%s\n' \
     "deb [signed-by=$PREFIX/etc/apt/keyrings/thor-agent.asc] https://github.com/thor726/Thor-agent/releases/download/apt-stable/ ./" \
     > "$PREFIX/etc/apt/sources.list.d/thor-agent.list"
   ```

5. 安装：

   ```bash
   pkg update
   pkg install thor-agent
   ```

## 数据、更新和卸载

软件包位于 `$PREFIX/lib/thor-agent/`。
`$PREFIX/bin/` 中的 `thor`、`thor-agent` 和 `thor-acp` 链接使用包内运行时。
它们不依赖 Termux 的 Python 或 Node.js 软件包。
数据位于 `~/.thor/`，或所选 `THOR_HOME`。

```bash
pkg update
pkg upgrade thor-agent
```

`thor update` 拒绝修改 APT 所有的代码，改由包管理器更新。
Canary 版本带有 `~canary.TIMESTAMP`，排序低于对应的正式版本。

卸载：

```bash
thor uninstall
```

与 PC 上相同：选择 **Keep data** 只移除软件包（配置、会话、技能和记忆
保留，以便日后重装），或选择 **Full uninstall** 同时移除 Thor 主目录、
apt 软件源和签名密钥。非交互方式：`thor uninstall --yes`（保留数据）或
`thor uninstall --full --yes`（全部移除）。可用
`thor uninstall --dry-run` 预览。

## Gateway 和限制

使用 `thor gateway run` 在 Termux 会话中运行 gateway。
当前 APT 路径不提供 systemd、launchd 或 Windows 计划任务。
Android 可能挂起或终止后台进程；唤醒锁不保证持续运行。

该包不包含 `nemo-relay` 导出器，也不包含 Electron 桌面应用。
该包不捆绑 Chromium：浏览器工具会启动 `PATH` 上的系统 `chromium`（软件源提供时可运行 `pkg install chromium`）；没有时无法使用浏览功能，浏览器工具会给出提示。
桌面控制、Docker daemon 和音频设备集成不能因核心 CLI 可运行就视为可用。
第三方插件仍可能需要 Android 不支持的依赖。

故障排查时运行 `thor doctor`，并提供 `thor --version` 和完整错误。
缺少包内核心库或 TUI 输出属于软件包问题，不应要求用户重新编译。
