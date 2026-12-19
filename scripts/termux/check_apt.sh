#!/data/data/com.termux/files/usr/bin/bash
# Verify the signed repository with the same non-root APT used on a phone.
set -euo pipefail
export PREFIX=/data/data/com.termux/files/usr
export PATH="$PREFIX/bin:$PATH"
suite="${1:?APT suite required}"
expected="${2:?expected package version required}"
repository="${3:-file:/apt}"
ctmp=/tmp  # no-tmp: ok — where the caller mounts validate_installed.py inside this container
work="$(mktemp -d "$PREFIX/tmp/thor-apt-proof.XXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/lists/partial" "$work/archives/partial"
# THOR_APT_UNSIGNED=1 verifies an UNSIGNED repo (trusted=yes): the release
# stages unsigned when the signing key is unusable (rc.12: the
# TERMUX_APT_GPG_KEY secret failed `gpg --import`), and the install itself
# is still verified end to end — only the signature check is off.
# Suite "./" is the flat repository published as GitHub Release assets
# (apt-stable / apt-canary): no component, and no by-hash (asset names
# cannot contain slashes). Any other suite is the dists/ layout.
if [ "$suite" = "./" ]; then
  if [ -n "${THOR_APT_UNSIGNED:-}" ]; then
    printf 'deb [trusted=yes] %s ./\n' "$repository" > "$work/sources.list"
    apt_label=UNSIGNED
  else
    printf 'deb [signed-by=/apt/key.asc] %s ./\n' "$repository" > "$work/sources.list"
    apt_label=SIGNED
  fi
elif [ -n "${THOR_APT_UNSIGNED:-}" ]; then
  printf 'deb [trusted=yes by-hash=force] %s %s main\n' "$repository" "$suite" > "$work/sources.list"
  apt_label=UNSIGNED
else
  printf 'deb [signed-by=/apt/key.asc by-hash=force] %s %s main\n' "$repository" "$suite" > "$work/sources.list"
  apt_label=SIGNED
fi
apt_options=(
    -o "Dir::Etc::sourcelist=$work/sources.list"
    -o "Dir::Etc::sourceparts=-"
    -o "Dir::State::lists=$work/lists"
    -o "Dir::Cache::archives=$work/archives"
    -o "DPkg::Options::=--force-not-root"
    -o "DPkg::Options::=--force-script-chrootless"
)
mkdir -p "$work/state"
printf 'user data survives package replacement\n' > "$work/state/sentinel"
export THOR_HOME="$work/state"
if [ -f /previous.deb ]; then
    dpkg --force-not-root --force-script-chrootless --install /previous.deb
    previous="$(dpkg-query -W -f='${Version}' thor-agent)"
    dpkg --compare-versions "$expected" gt "$previous"
fi
apt-get "${apt_options[@]}" update
apt-get "${apt_options[@]}" --yes install thor-agent
actual="$(dpkg-query -W -f='${Version}' thor-agent)"
[ "$actual" = "$expected" ]
[ "$(cat "$work/state/sentinel")" = 'user data survives package replacement' ]
root="$PREFIX/lib/thor-agent"
export LD_LIBRARY_PATH="$root/tools/python$PREFIX/lib:$root/tools/node$PREFIX/lib:$root/tools/ffmpeg$PREFIX/lib:$root/runtime-libs/lib:$PREFIX/lib"
export PYTHONPATH="$root/app"
"$root/venv/bin/python" "$ctmp/validate_installed.py"
printf '%s_APT_INSTALL_OK %s\n' "$apt_label" "$actual"
if [ -f /previous.deb ]; then
    printf '%s_APT_UPGRADE_OK %s -> %s\n' "$apt_label" "$previous" "$actual"
fi
