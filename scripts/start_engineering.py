"""Launch a scoped retirement-core Codex engineering session from WSL."""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REVIEW_PROFILE = "retirement-review"
ENGINEERING_PROFILE = "retirement-engineer"


def is_native_codex(path: Path) -> bool:
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    with path.open("rb") as executable:
        return executable.read(4) == b"\x7fELF"


def resolve_codex() -> Path:
    command = os.environ.get("RETIREMENT_CODEX_BINARY") or "codex"
    executable = shutil.which(command)
    if executable is None:
        raise ValueError(f"Could not find {command} on the WSL executable path.")
    path = Path(executable).resolve()
    if is_native_codex(path):
        return path

    # The WSL standalone shim reports the active release via --version.
    version = subprocess.run(
        [str(path), "--version"], capture_output=True, text=True, timeout=15, check=False
    )
    match = re.fullmatch(r"codex-cli (\d+\.\d+\.\d+(?:-[\w.-]+)?)", version.stdout.strip())
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    releases = codex_home / "packages" / "standalone" / "releases"
    if version.returncode == 0 and match:
        pattern = f"{match[1]}-{platform.machine()}-*-linux-*/bin/codex"
        targets = {entry.resolve() for entry in releases.glob(pattern) if is_native_codex(entry)}
        if len(targets) == 1:
            return targets.pop()
    raise ValueError(
        "Could not resolve the WSL Codex shim. Set RETIREMENT_CODEX_BINARY to its ELF."
    )


def toml_value(value: object) -> str:
    if isinstance(value, dict):
        return (
            "{ "
            + ", ".join(f"{toml_value(key)} = {toml_value(item)}" for key, item in value.items())
            + " }"
        )
    if isinstance(value, list):
        return "[" + ", ".join(map(toml_value, value)) + "]"
    if isinstance(value, (str, bool, int)):
        return json.dumps(value, ensure_ascii=False)
    raise ValueError("Unsupported value in the Codex configuration.")


def profile_options(root: Path, profile: str, executable: Path) -> list[str]:
    config = tomllib.loads((root / ".codex/config.toml").read_text(encoding="utf-8"))
    configured = config.get("permissions", {})
    definitions = {}
    name = profile
    while name:
        if name in definitions or name not in configured:
            raise ValueError(f"Invalid Codex permission profile inheritance at {name}.")
        definition = configured[name]
        filesystem = definition.get("filesystem", {})
        definition["filesystem"] = {
            key: value
            for key, value in filesystem.items()
            if not ("/.vscode-server/extensions/openai.chatgpt-" in key and key.endswith("/codex"))
        }
        definitions[name] = definition
        name = definition.get("extends")
    definitions[profile]["filesystem"][str(executable)] = "read"

    settings = {
        "default_permissions": profile,
        "permissions": definitions,
        "web_search": config["web_search"],
        "features.apps": config["features"]["apps"],
        "features.plugins": config["features"]["plugins"],
        "shell_environment_policy": config["shell_environment_policy"],
    }
    return [
        item for key, value in settings.items() for item in ("-c", f"{key}={toml_value(value)}")
    ]


def prepare_launch(profile: str, read_only_packet: Path | None = None) -> list[str]:
    if sys.platform != "linux":
        raise ValueError("Start this session from the WSL/Linux repository root.")
    root = Path.cwd()
    executable = resolve_codex()
    options = profile_options(root, profile, executable)
    cwd = ["-C", str(root)]
    if read_only_packet is not None:
        shell = (
            'test -r AGENTS.md && test -r "$1" && test ! -w "$1" && test ! -w "${1%/*}" '
            "&& test ! -w src && test ! -w tests && test ! -w scripts"
        )
        args = [str(read_only_packet)]
    else:
        shell = "test -r AGENTS.md && test -r Makefile && test ! -w Makefile && test -w scripts"
        args = []
    smoke = subprocess.run(
        [
            str(executable),
            "sandbox",
            *options,
            *cwd,
            "--permission-profile",
            profile,
            "--include-managed-config",
            "--",
            "/bin/sh",
            "-ec",
            shell,
            "retirement-shell-check",
            *args,
        ],
        cwd=root,
        timeout=30,
        check=False,
    )
    if smoke.returncode:
        raise ValueError(f"The {profile} shell smoke test exited {smoke.returncode}.")
    return [str(executable), "--no-daemon", "--strict-config", "-a", "never", *options, *cwd]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", nargs="?", help="Owner-approved engineering handoff")
    args = parser.parse_args()
    try:
        command = prepare_launch(ENGINEERING_PROFILE)
        prompt = (
            "Work as the Software Engineer in the scoped retirement-engineer session. "
            "Check the effective permissions and the owner-approved task before editing."
        )
        if args.prompt:
            prompt = f"{prompt}\n\n{args.prompt}"
        return subprocess.call([*command, prompt])
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Engineering session blocked: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
