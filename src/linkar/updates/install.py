"""Conservative installer detection; never guess a pip target or invoke sudo."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import signal
from urllib.parse import urlsplit

from packaging.requirements import InvalidRequirement, Requirement

from linkar import __version__
import linkar
from .source import SOURCE_URL, UpdateError, tomllib


def command_output(command: list[str], *, timeout: int = 15) -> str:
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError("Installer inspection failed or timed out") from exc
    if result.returncode:
        raise UpdateError("Installer refused inspection; installation was not changed")
    return result.stdout.strip()


@dataclass
class Installation:
    manager: str
    prefix: Path
    python: Path
    version: str
    revision: str | None = None
    executable: str | None = None
    extras: tuple[str, ...] = ()
    include_dependencies: bool = False
    reason: str | None = None
    base_python: str | None = None

    def install_command(self, revision: str) -> list[str]:
        if self.reason or self.manager not in {"pipx", "uv"} or not self.executable:
            raise UpdateError(self.reason or "This installation requires manual updates")
        extras = "[" + ",".join(self.extras) + "]" if self.extras else ""
        spec = f"linkar{extras} @ git+{SOURCE_URL}@{revision}"
        if self.manager == "pipx":
            args = [self.executable, "install", "--force"]
            if self.include_dependencies:
                args.append("--include-deps")
            return [*args, spec]
        return [self.executable, "tool", "install", "--force", "--reinstall",
                "--python", self.base_python or str(self.python), spec]

    def confirm_target(self) -> None:
        if self.manager == "pipx":
            directory = command_output([self.executable, "environment", "--value", "PIPX_LOCAL_VENVS"])
        elif self.manager == "uv":
            directory = command_output([self.executable, "tool", "dir"])
        else:
            raise UpdateError(self.reason or "Unsupported installation")
        if not directory or (Path(directory) / "linkar").resolve() != self.prefix.resolve():
            raise UpdateError("Selected installer would update a different Linkar installation")


def detect_installation() -> Installation:
    prefix = Path(sys.prefix).absolute()
    python = Path(sys.executable).absolute()
    result = Installation("manual", prefix, python, __version__)
    try:
        distribution = metadata.distribution("linkar")
        direct = json.loads(distribution.read_text("direct_url.json") or "{}")
        if not isinstance(direct, dict):
            raise UpdateError("Invalid installation origin metadata")
        result.revision = direct.get("vcs_info", {}).get("commit_id")
        if direct.get("dir_info", {}).get("editable"):
            result.reason = "Editable checkout: update Git and its environment explicitly; local changes are never reset"
            return result
        origin = direct.get("url")
        if origin and not direct.get("vcs_info"):
            result.reason = "Local/archive installation source requires explicit maintenance with its original installer"
            return result
        if origin and direct.get("vcs_info"):
            actual, expected = urlsplit(origin), urlsplit(SOURCE_URL)
            same_github = (actual.hostname == expected.hostname == "github.com"
                           and actual.scheme in {"https", "ssh"}
                           and actual.path.rstrip("/").removesuffix(".git").lower()
                           == expected.path.rstrip("/").removesuffix(".git").lower())
            if not same_github and origin.rstrip("/") != SOURCE_URL.rstrip("/"):
                result.reason = "This Linkar was installed from a different source; maintain that source explicitly"
                return result
        if distribution.version != __version__:
            result.reason = "Loaded Linkar code differs from installed metadata; remove PYTHONPATH overrides before updating"
            return result
        if Path(distribution.locate_file("linkar/__init__.py")).resolve() != Path(linkar.__file__).resolve():
            result.reason = "Loaded Linkar comes from a different source tree; remove PYTHONPATH overrides before updating"
            return result
        if hasattr(os, "geteuid") and prefix.stat().st_uid != os.geteuid():
            result.reason = "This environment is owned by another user; ask its maintainer to update it"
            return result
        pipx_receipt, uv_receipt = prefix / "pipx_metadata.json", prefix / "uv-receipt.toml"
        if pipx_receipt.is_file() and uv_receipt.is_file():
            raise UpdateError("Ambiguous installer receipts")
        if pipx_receipt.is_file():
            receipt = json.loads(pipx_receipt.read_text())
            package = receipt["main_package"]
            if not isinstance(package, dict):
                raise UpdateError("Invalid pipx package receipt")
            pip_args = package.get("pip_args", [])
            # pipx 1.4 adds this exact flag to its own receipt for install --force.
            # It is also our supported update command; treating it as custom
            # would make every successful update disable the next one.
            standard_pip_args = isinstance(pip_args, list) and pip_args in ([], ["--force-reinstall"])
            if (package.get("package") != "linkar" or package.get("suffix")
                    or not standard_pip_args or receipt.get("injected_packages")
                    or package.get("include_apps") is False):
                raise UpdateError("Custom pipx suffix, pip arguments or injected packages require manual maintenance")
            spec = package.get("package_or_url", "linkar")
            try:
                extras = tuple(sorted(Requirement(spec).extras))
            except InvalidRequirement:
                if "#" in spec:
                    raise UpdateError("Legacy URL fragments require manual maintenance") from None
                extras = ()
            result.manager, result.executable = "pipx", shutil.which("pipx")
            result.extras = extras
            result.include_dependencies = bool(package.get("include_dependencies"))
        elif uv_receipt.is_file():
            with uv_receipt.open("rb") as handle:
                tool = tomllib.load(handle)["tool"]
            requirements = tool.get("requirements", [])
            if (len(requirements) != 1 or not isinstance(requirements[0], dict)
                    or requirements[0].get("name") != "linkar"
                    or any(value for key, value in tool.items()
                           if key not in {"requirements", "entrypoints", "python"})):
                raise UpdateError("Custom uv tool requirements/options require manual maintenance")
            result.manager, result.executable = "uv", shutil.which("uv")
            extras = requirements[0].get("extras", [])
            if not isinstance(extras, list) or any(not isinstance(item, str) for item in extras):
                raise UpdateError("Invalid uv extras receipt")
            result.extras = tuple(sorted(extras))
            result.base_python = str(Path(getattr(sys, "_base_executable", sys.executable)).resolve())
            if Path(result.base_python).is_relative_to(prefix.resolve()):
                raise UpdateError("Cannot preserve the uv tool's base Python safely")
        else:
            result.reason = "Pixi, plain pip and source installs are managed outside this updater; use their original installer"
            return result
        if not all(isinstance(item, str) and item.replace("-", "").replace("_", "").isalnum()
                   for item in result.extras):
            raise UpdateError("Invalid recorded installation extras")
        if not result.executable:
            raise UpdateError(f"{result.manager} is unavailable on PATH")
        result.confirm_target()
    except (metadata.PackageNotFoundError, OSError, ValueError, KeyError, TypeError, UpdateError) as exc:
        result.reason = str(exc) if isinstance(exc, UpdateError) else "Installation metadata cannot be verified; use the original installer"
    return result


def apply_installation(installation: Installation, candidate: dict) -> None:
    # Recheck the target immediately before a mutating installer operation.
    installation.confirm_target()
    try:
        process = subprocess.Popen(installation.install_command(candidate["revision"]),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            returncode = process.wait(timeout=600)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=15)
            raise UpdateError("Installer interrupted; inspect the environment before retrying") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError("Installer interrupted; inspect the environment before retrying") from exc
    if returncode:
        raise UpdateError("Installer failed; inspect the environment before retrying")
    # Ignore inherited source overrides and verify the actual updated environment.
    script = ("import json,importlib.metadata as m;d=m.distribution('linkar');"
              "print(json.dumps({'version':d.version,'direct':json.loads(d.read_text('direct_url.json') or '{}')}))")
    try:
        value = json.loads(command_output([str(installation.python), "-I", "-c", script]))
        commit = value["direct"].get("vcs_info", {}).get("commit_id")
        if value["version"] != candidate["version"] or commit != candidate["revision"]:
            raise UpdateError("Installed version/commit differs from the qualified target")
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError("Updated installation could not be verified") from exc
