"""User-configured Docker argument guard.

``docker_volumes`` / ``docker_extra_args`` / ``docker_env`` /
``docker_forward_env`` are operator config, but they are appended after the
sandbox hardening, so a single entry could silently undo it (privileged
container, host root mount, docker socket, PATH pointing at a writable
mount). This validator is the one point every user surface passes through
before the run command is built. It is a deny-list: ordinary flags
(``--gpus``, ``--add-host``, ``--shm-size``, named volumes, project mounts)
keep working. Operators who deliberately need a denied shape set
``terminal.docker_allow_unsafe_args: true`` and get the verbatim behaviour
back, with a warning.

Threat model, honestly: config belongs to the operator. This protects
against an agent/prompt-injection editing config and against operator
mistakes, not against the operator themselves.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

GUARD_VERSION = 1

_SYSTEM_PATH = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
_WRITABLE_PATH_ROOTS = ("/workspace", "/root", "/home", "/tmp", "/var/tmp")  # no-tmp: ok — container-side PATH roots, not host scratch
_DANGEROUS_CAPS = {"ALL", "SYS_ADMIN", "NET_ADMIN", "SYS_PTRACE", "SETFCAP", "DAC_READ_SEARCH"}
_HOST_NS_FLAGS = ("--pid", "--ipc", "--uts", "--cgroupns")
_LD_VARS = ("LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT")


def sanitize_container_path(value: str) -> str:
    """PATH that cannot be hijacked by a writable mount: system dirs first,
    then absolute non-writable entries; relative and writable-root entries drop."""
    kept: list[str] = []
    for entry in (value or "").split(":"):
        entry = entry.strip()
        if not entry.startswith("/") or entry in _SYSTEM_PATH or entry in kept:
            continue
        if any(entry == root or entry.startswith(root + "/") for root in _WRITABLE_PATH_ROOTS):
            continue
        kept.append(entry)
    return ":".join([*_SYSTEM_PATH, *kept])


def _deny(config_key: str, what: str) -> ValueError:
    return ValueError(
        f"terminal.{config_key} requests {what}, which would break the Docker sandbox. "
        "Remove it, or set terminal.docker_allow_unsafe_args: true to accept the risk explicitly.")


def _sensitive_source(source: str) -> bool:
    """True when a bind-mount source is the host root/home/credential/system tree."""
    raw = (source or "").strip()
    if not raw:
        return True
    # Named volume: no path separators, not relative/home shorthand.
    if "/" not in raw and "\\" not in raw and not raw.startswith((".", "~")) and ":" not in raw:
        return False
    expanded = os.path.expanduser(raw)
    try:
        path = Path(os.path.realpath(expanded))
    except OSError:
        return True
    if path.name in ("docker.sock", "podman.sock"):
        return True
    home = Path(os.path.realpath(os.path.expanduser("~")))
    try:
        from thor_constants import get_thor_home
        thor_home = Path(os.path.realpath(str(get_thor_home())))
    except Exception:
        thor_home = home / ".thor"
    # The tree itself or an ancestor of it exposes everything below.
    for protected in (home, thor_home):
        if path == protected or path in protected.parents:
            return True
    for protected in (home / ".ssh", home / ".aws", home / ".gnupg",
                      Path("/etc"), Path("/root"), Path("/proc"), Path("/sys"),
                      Path("/dev"), Path("/var/lib/docker"), Path("/run")):
        if path == protected or protected in path.parents:
            return True
    return str(path) == os.path.sep


def _check_volume_spec(spec: str, config_key: str) -> None:
    # host:container[:mode]; drive-letter hosts keep their colon.
    parts = spec.split(":")
    source = parts[0]
    if len(parts) > 1 and len(parts[0]) == 1 and parts[0].isalpha():
        source = f"{parts[0]}:{parts[1]}"
    if _sensitive_source(source):
        raise _deny(config_key, f"a bind mount of sensitive host path {source!r}")


def _check_mount_spec(spec: str, config_key: str) -> None:
    fields = {}
    for part in spec.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            fields[k.strip()] = v.strip()
    if fields.get("type", "volume") == "bind":
        source = fields.get("source") or fields.get("src") or ""
        if _sensitive_source(source):
            raise _deny(config_key, f"a bind mount of sensitive host path {source!r}")


def _sanitize_env_pair(pair: str, config_key: str) -> str:
    if "=" not in pair:
        return pair
    name, value = pair.split("=", 1)
    if name == "PATH":
        return f"PATH={sanitize_container_path(value)}"
    if name in _LD_VARS:
        raise _deny(config_key, f"{name} injection into the sandbox")
    return pair


def validate_user_docker_args(*, volumes, extra_args, env, forward_env,
                              run_as_host_user: bool = False):
    """Validate/sanitize user docker surfaces.

    Returns ``(env, forward_env, extra_args)`` sanitized copies. Raises
    ``ValueError`` naming the config key for denied shapes.
    """
    for vol in volumes or []:
        if isinstance(vol, str) and ":" in vol:
            _check_volume_spec(vol.strip(), "docker_volumes")

    clean_env = {}
    for name, value in (env or {}).items():
        if name == "PATH":
            clean_env[name] = sanitize_container_path(str(value))
        elif name in _LD_VARS:
            raise _deny("docker_env", f"{name} injection into the sandbox")
        else:
            clean_env[name] = value
    clean_forward = [n for n in (forward_env or []) if n not in ("PATH", *_LD_VARS)]
    if len(clean_forward) != len(list(forward_env or [])):
        logger.warning("Docker: PATH/LD_* in docker_forward_env dropped (sandbox PATH is fixed)")

    args = [a for a in (extra_args or []) if isinstance(a, str)]
    out: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        flag, eq, inline = arg.partition("=")
        value = inline if eq else (args[i + 1] if i + 1 < len(args) else "")
        consumed = 1 if eq else 2

        def take() -> str:
            nonlocal i
            i += consumed
            return value

        if flag == "--privileged":
            raise _deny("docker_extra_args", "--privileged")
        if flag == "--cap-add" and value.strip().upper() in _DANGEROUS_CAPS:
            raise _deny("docker_extra_args", f"--cap-add {value}")
        if flag == "--security-opt" and (
                "unconfined" in value or "no-new-privileges=false" in value or "label=disable" in value):
            raise _deny("docker_extra_args", f"--security-opt {value}")
        if flag in _HOST_NS_FLAGS and value.strip() == "host":
            raise _deny("docker_extra_args", f"{flag}=host")
        if flag.startswith("--device"):
            raise _deny("docker_extra_args", "--device host device access")
        if flag == "--volumes-from":
            raise _deny("docker_extra_args", "--volumes-from")
        if flag in ("--network", "--net") and value.strip() == "host":
            raise _deny("docker_extra_args", "--network host")
        if flag == "--env-file":
            raise _deny("docker_extra_args", "--env-file host file read")
        if flag in ("-v", "--volume"):
            _check_volume_spec(value, "docker_extra_args")
            out.extend([arg] if eq else [arg, take()])
            continue
        if flag == "--mount":
            _check_mount_spec(value, "docker_extra_args")
            out.extend([arg] if eq else [arg, take()])
            continue
        if flag in ("-e", "--env"):
            pair = _sanitize_env_pair(value, "docker_extra_args")
            out.extend([f"{flag}={pair}"] if eq else [arg, pair])
            if not eq:
                i += 1
            i += 1
            continue
        if flag in ("-u", "--user") and run_as_host_user and value.strip().split(":")[0] in ("0", "root"):
            raise _deny("docker_extra_args", "--user root overriding docker_run_as_host_user")
        # Shorthand clusters carrying v/e/u, e.g. -itv /host:/x or -v/host:/x.
        if arg.startswith("-") and not arg.startswith("--") and len(arg) > 2:
            cluster = arg[1:]
            handled = False
            for pos, ch in enumerate(cluster):
                if ch in "veu":
                    rest = cluster[pos + 1:]
                    val = rest if rest else (args[i + 1] if i + 1 < len(args) else "")
                    if ch == "v":
                        _check_volume_spec(val, "docker_extra_args")
                    elif ch == "e":
                        if _sanitize_env_pair(val, "docker_extra_args") != val:
                            raise _deny("docker_extra_args", "shorthand -e PATH/LD_* (use --env PATH=...)")
                    elif run_as_host_user and val.strip().split(":")[0] in ("0", "root"):
                        raise _deny("docker_extra_args", "--user root overriding docker_run_as_host_user")
                    handled = True
                    break
            out.append(arg)
            i += 1
            if handled and not cluster[-1] in "veu" and False:
                pass
            elif handled and cluster[-1] in "veu" and i < len(args):
                out.append(args[i])
                i += 1
            continue
        out.append(arg)
        i += 1
    return clean_env, clean_forward, out
