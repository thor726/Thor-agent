---
sidebar_position: 2
title: "Installation"
description: "Install Thor Agent with desktop bundles, source installers, Docker, Nix, or the Termux APT package"
---

<head>
  <title>Install Thor Agent: Official Guide | Thor Labs</title>
  <meta property="og:title" content="Install Thor Agent: Official Guide | Thor Labs" />
</head>

# Installation

Get Thor Agent up and running in under two minutes!

:::tip Platform Support
For the full platform support matrix (which OSes, distribution methods, and
platform-gated features are supported), see **[Platform Support](./platform-support.md)**.
:::

## Quick Install
### Command-line install (recommended)
For a command-line only install without Thor Desktop, run:

#### Linux / macOS / WSL2
```bash
curl -fsSL https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.sh | bash
```

> The one-liner script is fetched from `main`, but it installs the latest stable release by default — including the ThorHub billing integration, where `/topup` shows your ThorHub balance.
>
> Already installed? Update to the latest version with `thor update`.

#### Windows (native)

Run in powershell:
```powershell
iex "& { $(irm https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.ps1) }"
```

If you want to install & run Thor Desktop after a command-line only install, simply run
```bash
thor desktop
```

### Desktop packages on macOS or Windows (alternative)

Desktop packages are not available for direct download yet. The Windows
`.appinstaller` and macOS DMG/ZIP bundles are still being prepared for
official hosting, so there is no download link on this page for now.

Until those links are published here, use the installer script above — it is
the supported path today:

- **Windows:** run the PowerShell one-liner in [Quick Install](#quick-install),
  then run `thor desktop` if you want the desktop app.
- **macOS (Apple Silicon):** run the Linux / macOS / WSL2 one-liner in
  [Quick Install](#quick-install), then run `thor desktop` if you want the
  desktop app.

When the official bundles are hosted, this section will link the Windows
`.appinstaller` (MSIX, opened with Windows App Installer) and the macOS
DMG/ZIP directly. Only download Thor Desktop from links published here or on
the [official domains](./official-domains.md) page.

Bundled packages contain the agent, Python, supported dependencies, and prebuilt
interfaces. First launch does not build that base runtime. Provider access and
optional integrations can still require network access.

A `Thor-Setup` bootstrap installer is different: it downloads a source
installation and builds the desktop app. See [Thor Desktop](../user-guide/desktop.md).

There is no separate remote-only Desktop download. To use Desktop with a Thor
backend on another machine, install one of the packages above and connect it
from **Settings → Gateways**; see
[Connecting to a remote backend](../user-guide/desktop.md#connecting-to-a-remote-backend).

:::note
The macOS installer is **Apple Silicon only**. macOS on x86 (Intel) processors is [not a supported platform](./platform-support.md#unsupported).
:::

### Android / Termux

On aarch64 Android (Termux), use the same one command as a PC:

```bash
curl -fsSL https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.sh | bash
```

It downloads the signing key, verifies its fingerprint, adds the signed
repository, and installs the package for you. The manual signed-repository
setup in the [Termux guide](./termux.md) is only a fallback.

### What the source installer does

The scripts clone the source, bootstrap uv, and delegate dependency preparation
to PM. PM provides pinned Python, Node.js, npm, pnpm, ripgrep, and FFmpeg. The source
installation selects the `all` Python extra, not every optional extra.
PM also installs the browser and computer-use tools by default: a pinned
Chromium (Chrome for Testing) that Thor launches for local browsing, and
`cua-driver` (the computer-use driver, on macOS, Windows and glibc Linux). If a
download fails, the install still completes and prints the command to retry.
The browser driver behind `browser_exec` (browser-harness, the engine of the
Browser Use CLI) is a regular Python dependency, so every install, the Desktop
app included, already has it. Where PM has no Chromium build (Android/Termux,
musl Linux), Thor uses a system `chromium` on `PATH` instead.
Other optional tools use their feature-specific installation paths.

A new install lands on the latest stable release, the channel `thor update`
follows from then on (see [Updating](./updating.md)). To install the tip of
`main` instead, run `curl -fsSL https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.sh | bash -s -- --channel main`
on POSIX, or `iex "& { $(irm https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.ps1) } -Channel main"`
on Windows, or set `THOR_INSTALL_CHANNEL=main` before either one-liner. The
short Windows form `iex (irm ...)` cannot take `-Channel`.

To leave the browser tools out, pass `--skip-browser` on POSIX or `-SkipBrowser`
on Windows; for the computer-use driver, `--skip-computer-use` /
`-SkipComputerUse`. Thor remembers these choices: later installs and
`thor update` do not add them back. Run `thor pm install chromium` or
`thor pm install cua-driver` to install them and undo the choice.

The scripts create a launcher and prepare the data directory. Interactive runs
also invoke setup and gateway configuration. `--non-interactive` on POSIX, or
`-NonInteractive` on Windows, skips stages that need input. The optional
`--include-desktop` / `-IncludeDesktop` stage builds the desktop from source.

On a terminal the scripts show one status line per step and write the output
of git, uv and the builds to `logs/install.log` under the Thor data
directory; a failed step prints its last lines and the log path. CI (`CI` or
`GITHUB_ACTIONS` set), redirected output, `--verbose` / `-Verbose` or
`THOR_INSTALL_VERBOSE=1` stream everything instead.

#### Install layout

| Method | Code | CLI entry point | Default user data |
|---|---|---|---|
| POSIX source script | `~/.thor/thor-agent/` | `~/.local/bin/thor` wrapper | `~/.thor/` |
| Windows source script | `%LOCALAPPDATA%\thor\thor-agent\` | `%LOCALAPPDATA%\thor\bin\` | `%LOCALAPPDATA%\thor\` |
| Desktop bundle | Inside the installed app package | Packaged launchers; Windows execution aliases | Platform default Thor data directory |
| Docker | `/opt/thor/` | Image entrypoint and `thor` shim | Mounted `/opt/data/` |
| Termux APT | `$PREFIX/lib/thor-agent/` | Symlinks in `$PREFIX/bin/` | `~/.thor/` |

`THOR_HOME` selects user data. The POSIX script's `--dir` selects its source
checkout independently. Windows provides `-ThorHome` and `-InstallDir`.
Running the POSIX script as root does not select an automatic FHS layout:
it uses root's home unless you provide an explicit source path.

PM's tool store and per-install Python generations have separate lifetimes.
See [Package management](../reference/package-management.md) for their locations.
Do not remove the data root to repair an application installation.

### After Installation

Reload your shell and start chatting:

```bash
source ~/.bashrc   # or: source ~/.zshrc
thor             # Start chatting!
```

To reconfigure individual settings later, use the dedicated commands:

```bash
thor model          # Choose your LLM provider and model
thor tools          # Configure which tools are enabled
thor gateway setup  # Set up messaging platforms
thor config set     # Set individual config values
thor config get     # Inspect individual config values
thor setup          # Or run the full setup wizard to configure everything at once
```

:::tip Fastest path: ThorHub or a direct provider
Run `thor setup` and pick a provider yourself — for example [ThorHub](../integrations/thorhub.md) (register or sign in, buy a token package at https://llm.thormarket.site/topup, create an API key in the dashboard, and paste it into the built-in ThorHub provider) or any direct provider (Gemini, Groq, OpenAI, Anthropic, OpenRouter) with your own API key. ThorHub is one optional provider; you choose your own defaults.
:::

:::tip Already running Thor on another machine?
You don't need to rebuild your setup from scratch. Restore a full backup with `thor import` (see [Exporting Thor to another machine](../reference/faq.md#exporting-thor-to-another-machine)), or bring over a single agent with `thor profile import` (see [Moving a single profile to another machine](../reference/faq.md#moving-a-single-profile-to-another-machine)). Note that a profile export excludes credentials by design, so an export alone is not a full backup — [`thor backup` vs `thor profile export`](../reference/faq.md#thor-backup-vs-thor-profile-export) explains which to use.
:::

---

## Prerequisites

For the POSIX source script, provide Git, curl, tar, and SHA-256 utilities.
Windows can bootstrap its pinned Git for Windows archive when Git is absent.
The script always downloads its verified uv pin; a uv already on your PATH is never used.

Current first-party installations run on **Python 3.14**. The broader
`>=3.11,<3.15` range in `pyproject.toml` lets older Python installations
run the updater before PM switches them to 3.14; it does not promise current
runtime support on 3.11–3.13. PM selects the managed tool versions from
`pm/lock.json`; it does not adopt arbitrary system Node versions as the
installed runtime.

Source builds can require a native compiler and platform development libraries.
Building Electron from source adds Node native-module requirements. These
build prerequisites do not apply to installing a complete desktop package.
Linux Chromium also requires system libraries supplied by the distribution.

On glibc Linux, the managed Node.js links `libatomic.so.1`, which minimal
Debian, Ubuntu and RHEL-family images do not ship. When the library is
missing, the installer and `thor update` install the distro package
(`libatomic1` on apt and zypper, `libatomic` on dnf/yum and apk, `gcc-libs`
on pacman). They run the package manager directly as root, or as
`sudo -n` otherwise. An interactive run asks for your sudo password once,
before installing dependencies. `--non-interactive` runs never prompt. If
the install cannot run, the error names the exact command for the package
manager it found.

:::tip Nix users
Nix is **no longer an explicitly supported install path** (best-effort only). If you already use Nix (on NixOS, macOS, or Linux), there's a dedicated setup path with a Nix flake, declarative NixOS module, and optional container mode. See the **[Nix & NixOS Setup](./nix-setup.md)** guide.
:::

---

## Manual / Developer Installation

For a source checkout, start with the
[PM developer workflow](../reference/package-management.md#developer-workflow).
It covers activation, daily commands, dependency refresh, and current bootstrap limits.
Development Setup covers the separate test environment and checks.

---

## Non-Sudo / System Service User Installs

Run the source installer as the intended service user. Its home, tool store,
configuration, and launcher must belong to that user.

1. As an administrator, install the source-build prerequisites and any Linux
   libraries Chromium needs (only if the service will browse locally).
2. As the service user, run the regular installer:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.sh | bash
   ```

3. Add the actual launcher directory to the service user's shell environment:

   ```bash
   export PATH="$HOME/.local/bin:$PATH"
   ```

4. Run `thor doctor` from that account. Use the installed wrapper, not a
   hardcoded `venv/bin/thor` path.
5. For a Linux user service that must survive logout, enable lingering as an administrator:

   ```bash
   sudo loginctl enable-linger SERVICE_USER
   ```

The current source installer does not run Playwright's `--with-deps` step.
Apart from Node.js's `libatomic` (see Prerequisites), it does not install
system packages. PM manages tool binaries; the administrator supplies system
libraries. A service user without sudo gets the exact `libatomic` command to
ask an administrator to run. See
[Browser automation](../user-guide/features/browser.md) and
[Messaging Gateway](../user-guide/messaging/index.md).

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| `thor: command not found` | Reload your shell (`source ~/.bashrc`) or check PATH |
| `API key not set` | Run `thor model` to configure your provider, or `thor config set OPENROUTER_API_KEY your_key` |
| Missing config after update | Run `thor config check` then `thor config migrate` |

For more diagnostics, run `thor doctor` — it will tell you exactly what's missing and how to fix it.

### Symlinked home directories and external storage

Thor supports a symlinked `THOR_HOME` and symlinked home subdirectories,
including `hooks`, `skills`, `sessions`, and `logs`. During home initialization,
existing directory links are preserved, and permissions on linked directories
(and descendants such as `logs/curator`) are left to their owner.

If a link target is missing, inaccessible, or not a directory, initialization
stops with a storage error naming the path and link target. Thor does **not**
replace the link or create its missing target: doing so could write data onto
the local disk while an external or NAS volume is unmounted. Check the reported
link, restore the mount or correct its target, and verify access permissions
before retrying. For a deliberately new dotfiles target, create it yourself only
after confirming the intended storage is available.

`thor doctor` reports these failures as storage problems, not invalid YAML.
Keep your existing `config.yaml`; running `thor setup` is not the repair for an
unavailable directory. This is a directory-availability check, not a mount monitor:
an existing directory cannot establish that the intended volume is mounted.

## Install method auto-detection

The update owner depends on the running installation, not only its data home.
Source checkouts use the managed Git update path. Desktop bundles, Docker,
Nix, and Termux packages retain their package owner's update mechanism.
`thor doctor` reports installation provenance. See
[Updating & Uninstalling](./updating.md) before changing package-owned files.
