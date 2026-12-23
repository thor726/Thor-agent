---
sidebar_position: 3
title: "Android / Termux"
description: "Install Thor Agent on Android from its signed Termux APT repository"
---

# Thor on Android with Termux

The Termux package runs Thor on **aarch64 (arm64-v8a)** Android devices.
Two APT channels are published as flat repositories on GitHub Releases,
under `https://github.com/thor726/Thor-agent/releases/download/apt-<channel>/`:

| Channel | Contents |
| --- | --- |
| `stable` | Tagged `vMAJOR.MINOR.PATCH` releases that passed the stable release gate |
| `canary` | Prerelease builds from canary tags; versions carry `~canary.<timestamp>` |

The install command below uses `stable`. To follow prereleases, run it
with `--channel main` instead; that selects `apt-canary`. Both channels
are signed with the same key.

The package includes Python, Node.js, npm, uv, ripgrep, ffmpeg, and their runtime libraries.
The first `thor dashboard` downloads pnpm and installs the web UI's JavaScript dependencies.
CI builds the native Python wheels and the TUI before it creates the package.
The device does not compile core dependencies or assemble its base Python
environment during installation. The package uses Python 3.14 with the bionic
interpreter pin; it does not require the same patch version as desktop CPython.
The wheel closure is core plus `acp`, not all desktop extras.

## Install

Use the standard [Termux](https://termux.dev/) application.
The package requires its standard prefix, `/data/data/com.termux/files/usr`.
Other architectures and renamed Termux application packages are not supported.
The wheels target Android API 24 (`android_24_arm64_v8a`).
Do not use a glibc Linux archive on this target.

Install with the same one command as a PC. On Termux it downloads the
signing key, verifies its fingerprint, adds the signed repository, and
installs the package for you:

```bash
curl -fsSL https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.sh | bash
```

Then configure a provider and start the TUI. Setup is a separate step
after install:

```bash
thor setup
thor --tui
```

### Manual fallback

If the script cannot run, the same steps by hand:

1. Install the tools for repository setup:

   ```bash
   pkg install curl gnupg
   ```

2. Download the public key:

   ```bash
   mkdir -p "$PREFIX/etc/apt/keyrings"
   curl -fsSL \
     https://github.com/thor726/Thor-agent/releases/download/apt-stable/key.asc \
     -o "$PREFIX/etc/apt/keyrings/thor-agent.asc"
   ```

3. Verify its primary fingerprint:

   ```bash
   gpg --show-keys --with-fingerprint "$PREFIX/etc/apt/keyrings/thor-agent.asc"
   ```

   The repository key fingerprint is:

   ```text
   4496 9DB1 59D8 3056 5B70 A313 1C5E 92BA 0B3E 5A40
   ```

   If the fingerprint differs, stop. Do not disable signature verification.

4. Add the repository:

   ```bash
   printf '%s\n' \
     "deb [signed-by=$PREFIX/etc/apt/keyrings/thor-agent.asc] https://github.com/thor726/Thor-agent/releases/download/apt-stable/ ./" \
     > "$PREFIX/etc/apt/sources.list.d/thor-agent.list"
   ```

5. Install Thor:

   ```bash
   pkg update
   pkg install thor-agent
   ```

The `thor`, `thor-agent`, and `thor-acp` commands use the packaged runtimes.
They do not require Termux's `python` or `nodejs` packages.

## Files and updates

| Contents | Location |
| --- | --- |
| Package files | `$PREFIX/lib/thor-agent/` |
| Command symlinks | `$PREFIX/bin/thor`, `$PREFIX/bin/thor-agent`, `$PREFIX/bin/thor-acp` |
| Configuration and user data | `~/.thor/`, or the selected `THOR_HOME` |

Update through APT:

```bash
pkg update
pkg upgrade thor-agent
```

`thor update` refuses to modify an APT-owned installation.
It prints the package-manager command instead.
Canary versions contain `~canary.<timestamp>` and sort before the corresponding
stable version. Each channel only lists its own packages; to move between
channels, edit the channel in `thor-agent.list`, then
`pkg update && pkg upgrade thor-agent`.

## Gateway

This APT installation does not use systemd, launchd, or Windows Scheduled Tasks.
Run the gateway in a Termux session:

```bash
thor gateway run
```

For a background process:

```bash
mkdir -p "${THOR_HOME:-$HOME/.thor}/logs"
nohup thor gateway run >> "${THOR_HOME:-$HOME/.thor}/logs/gateway.log" 2>&1 &
```

:::warning Android process limits
Android can suspend or terminate background Termux processes.
Battery optimization exemptions and `termux-wake-lock` can help, but do not guarantee persistent operation.
:::

## Limits

The package does not include the `nemo-relay` exporter. Its vendored build
toolchain does not support this target.

The package does not include Electron, a bundled Chromium, or desktop
computer-use tools. The browser tool launches a system `chromium` when one is on
`PATH` (`pkg install chromium`, where your repository provides it); without one,
browsing is unavailable and the browser tool says so. A local Docker daemon is not part of the Termux environment. Remote
services have their own requirements and connectivity limits.

Phone-native Termux:API microphone and clipboard adapters are not provided by
this package path. The prebuilt CLI/TUI is not proof of local voice or wake-word
support. Optional integrations and third-party plugins can require dependencies
that do not support Android.

Python 3.14 on this target reports `sys.platform == "android"`. A dependency
or skill gated only to `linux` is not automatically available on Android.

## Uninstall

```bash
thor uninstall
```

Same as on a PC: choose **Keep data** to remove only the package (your
configuration, sessions, skills, and memories stay for a later reinstall),
or **Full uninstall** to also remove your Thor home, the apt source, and
the signing key. Non-interactive: `thor uninstall --yes` (keep data) or
`thor uninstall --full --yes` (everything). Preview with
`thor uninstall --dry-run`.

## Troubleshooting

- **Package not found:** verify the repository entry, then run `pkg update`.
- **Signature error:** verify the public key fingerprint. Do not use an unsigned repository or bypass the error.
- **Missing command:** verify that `$PREFIX/bin` is on `PATH`, or reinstall the package.
- **Missing library or TUI bundle:** report `thor --version` and the complete error. The core package must not require a local rebuild.
- **Gateway stops with the screen off:** review Android's battery and background-process limits.

For general diagnostics, run `thor doctor`.
