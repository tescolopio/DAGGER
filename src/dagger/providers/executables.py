"""Resolve subscription CLI executables without changing the parent environment."""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

_NODE_CLIS = frozenset({"claude", "codex", "copilot", "gemini"})


def _is_gemini_cli(path: str) -> bool:
    """Identify the npm CLI without executing an unrelated namesake program."""
    try:
        target = Path(path).resolve(strict=True)
        if not target.is_file() or not os.access(target, os.X_OK):
            return False
        for directory in target.parents:
            package_file = directory / "package.json"
            if not package_file.is_file():
                continue
            package = json.loads(package_file.read_text(encoding="utf-8"))
            if not isinstance(package, dict) or package.get("name") != "@google/gemini-cli":
                return False
            binaries = package.get("bin")
            entry = binaries.get("gemini") if isinstance(binaries, dict) else binaries
            return isinstance(entry, str) and (directory / entry).resolve() == target
    except (OSError, ValueError, TypeError):
        return False
    return False


def resolve_cli_executable(provider: str) -> str | None:
    """Resolve an explicitly configured executable, PATH, or an existing NVM installation."""
    override = os.environ.get(f"DAGGER_{provider.upper()}_EXECUTABLE")
    if override is not None:
        path = Path(override).expanduser()
        valid = path.is_absolute() and path.is_file() and os.access(path, os.X_OK)
        if valid and (provider != "gemini" or _is_gemini_cli(str(path))):
            return str(path)
        return None

    if provider == "gemini":
        for directory in os.get_exec_path():
            candidate = os.path.abspath(os.path.join(directory, provider))
            if _is_gemini_cli(candidate):
                return candidate
    else:
        found = shutil.which(provider)
        if found:
            return found
    if provider not in _NODE_CLIS:
        return None

    nvm_dir = Path(os.environ.get("NVM_DIR") or Path.home() / ".nvm").expanduser()
    candidates: list[Path] = []
    if nvm_bin := os.environ.get("NVM_BIN"):
        nvm_bin_path = Path(nvm_bin).expanduser()
        if nvm_bin_path.is_absolute():
            candidates.append(nvm_bin_path)
    if nvm_dir.is_absolute():
        candidates.append(nvm_dir / "current" / "bin")
        versions = nvm_dir / "versions" / "node"
        if versions.is_dir():
            version_dirs = [
                path for path in versions.iterdir()
                if path.is_dir() and re.fullmatch(r"v\d+\.\d+\.\d+", path.name)
            ]
            version_dirs.sort(
                key=lambda path: tuple(int(part) for part in path.name[1:].split(".")),
                reverse=True,
            )
            candidates.extend(path / "bin" for path in version_dirs)
    for directory in candidates:
        binary = directory / provider
        if binary.is_file() and os.access(binary, os.X_OK) and (
            provider != "gemini" or _is_gemini_cli(str(binary))
        ):
            return str(binary)
    return None


def add_executable_directory(env: dict[str, str], executable: str) -> None:
    """Let env-based interpreter shebangs find the executable's colocated runtime."""
    path = Path(executable)
    if path.is_absolute():
        env["PATH"] = str(path.parent) + os.pathsep + env.get("PATH", os.defpath)
