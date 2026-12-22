from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from rich.console import Console

try:
    import rich_click as click
except ImportError:
    import click

from linkar import __version__
from linkar.cli_support.common import handle_linkar_errors, help_for_param
from linkar.core import inspect_runtime, load_project, load_template, resolve_project_assets, run_template
from linkar.errors import (
    AssetResolutionError,
    ProjectValidationError,
    TemplateValidationError,
)
from linkar.ui import CliUI, THEME


ROOT = Path(__file__).resolve().parents[1]
ANSI_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def run_cli(
    *args: str,
    cwd: Path,
    env_extra: dict[str, str | None] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    env.setdefault("LINKAR_HOME", str(cwd / ".linkar-home-test"))
    # Most subprocess assertions describe plain CLI semantics. Do not inherit
    # the CI runner's terminal/color configuration into those child processes;
    # callers testing styled output can opt in explicitly through env_extra.
    env.update({"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "80", "TERMINAL_WIDTH": "80"})
    env.pop("FORCE_COLOR", None)
    env.pop("PY_COLORS", None)
    if env_extra:
        for key, value in env_extra.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    return subprocess.run(
        [sys.executable, "-m", "linkar.cli", *args],
        cwd=cwd,
        env=env,
        text=True,
        input=input_text,
        capture_output=True,
        check=False,
    )


def run_git(*args: str, cwd: Path) -> None:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def run_help_cli(*args: str, expect_color: bool = False, **kwargs) -> subprocess.CompletedProcess[str]:
    """Assert help semantics independently of terminal style escape sequences."""
    color = os.environ.get("FORCE_COLOR") == "1"
    environment = {"TERM": "xterm-256color", "FORCE_COLOR": "1" if color else "0",
                   "NO_COLOR": None if color else "1", **kwargs.pop("env_extra", {})}
    completed = run_cli(*args, env_extra=environment, **kwargs)
    if expect_color:
        assert ANSI_CONTROL.search(completed.stdout), "Forced-color help must exercise styled output"
    completed.stdout = ANSI_CONTROL.sub("", completed.stdout)
    completed.stderr = ANSI_CONTROL.sub("", completed.stderr)
    return completed


@pytest.fixture(params=[False, True], ids=["plain", "color"])
def help_environment(request, monkeypatch):
    # Rich-click also reads TERMINAL_WIDTH. A stable width keeps semantic text
    # assertions independent of the runner's inherited terminal dimensions.
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("TERMINAL_WIDTH", "80")
    monkeypatch.setenv("TERM", "xterm-256color")
    if request.param:
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setenv("FORCE_COLOR", "1")
    else:
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.delenv("FORCE_COLOR", raising=False)
    return request.param


def load_project_run_meta(project_dir: Path, index: int = -1) -> dict[str, object]:
    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    meta_path = project_dir / project["templates"][index]["meta"]
    return json.loads(meta_path.read_text())


def skip_if_known_pixi_runtime_panic(completed: subprocess.CompletedProcess[str]) -> None:
    if completed.returncode == 0:
        return
    match = re.search(r"See (.+/\.linkar/runtime\.json)", completed.stderr)
    if not match:
        return
    runtime_path = Path(match.group(1))
    if not runtime_path.exists():
        return
    runtime = json.loads(runtime_path.read_text())
    stderr = runtime.get("stderr", "")
    if "Attempted to create a NULL object" in stderr or "the operation was cancelled" in stderr:
        pytest.skip("pixi runtime panicked in this macOS sandbox environment")


def test_handle_linkar_errors_reports_filesystem_errors_without_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    @handle_linkar_errors
    def command(*, ui: CliUI) -> None:
        raise PermissionError("operation not permitted")

    with pytest.raises(click.exceptions.Exit) as exc_info:
        command()

    assert exc_info.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Filesystem error" in captured.err
    assert "operation not permitted" in captured.err
    assert "render output directories are empty or absent" in captured.err
    assert "Traceback" not in captured.err


def create_git_repo(path: Path) -> str:
    run_git("init", cwd=path)
    run_git("config", "user.email", "test@example.com", cwd=path)
    run_git("config", "user.name", "Test User", cwd=path)
    run_git("add", ".", cwd=path)
    run_git("commit", "-m", "initial", cwd=path)
    return path.resolve().as_uri()


def make_template(
    root: Path,
    template_id: str,
    params: str,
    body: str,
    *,
    version: str | None = None,
    description: str | None = None,
    outputs: str | None = None,
    cleanup: str | None = None,
    entry_name: str = "run.sh",
    run_mode: str = "direct",
) -> Path:
    template_dir = root / template_id
    template_dir.mkdir(parents=True)
    header = [f"id: {template_id}"]
    if version is not None:
        header.append(f"version: {version}")
    if description is not None:
        header.append(f"description: {description}")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            header
            + [
                "params:",
                params,
                "outputs:",
                outputs or "  results_dir: {}",
                *(["cleanup:", cleanup] if cleanup is not None else []),
                "run:",
                f"  entry: {entry_name}",
                f"  mode: {run_mode}",
                "",
            ]
        )
    )
    run_script = template_dir / entry_name
    run_script.parent.mkdir(parents=True, exist_ok=True)
    run_script.write_text(body)
    run_script.chmod(0o755)
    return template_dir


def make_binding(root: Path, template_id: str, rules: str, function_name: str | None = None, function_body: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "linkar_pack.yaml").write_text(
        "\n".join(
            [
                "templates:",
                f"  {template_id}:",
                "    params:",
                rules,
                "",
            ]
        )
    )
    if function_name is not None and function_body is not None:
        functions_dir = root / "functions"
        functions_dir.mkdir(exist_ok=True)
        (functions_dir / f"{function_name}.py").write_text(function_body)
    return root


def test_project_init(tmp_path: Path) -> None:
    target = tmp_path / "demo"
    completed = run_cli("project", "init", str(target), "--id", "project_001", cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr

    data = yaml.safe_load((target / "project.yaml").read_text())
    assert data["id"] == "project_001"
    assert data["linkar"] == {"schema_version": 1, "created_with": __version__}
    assert data["active_pack"] is None
    assert data["packs"] == []
    assert data["templates"] == []


def test_completion_bash_prints_completion_script(tmp_path: Path) -> None:
    completed = run_cli("completion", "bash", cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert "_LINKAR_COMPLETE" in completed.stdout
    assert "complete -o nosort -F" in completed.stdout
    assert "linkar" in completed.stdout


def test_completion_zsh_prints_completion_script(tmp_path: Path) -> None:
    completed = run_cli("completion", "zsh", cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert "_LINKAR_COMPLETE" in completed.stdout
    assert "#compdef linkar" in completed.stdout
    assert "compdef" in completed.stdout


def test_completion_fish_prints_completion_script(tmp_path: Path) -> None:
    completed = run_cli("completion", "fish", cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert "_LINKAR_COMPLETE" in completed.stdout
    assert "complete --no-files --command linkar" in completed.stdout
    assert "string collect" in completed.stdout
    assert "for completion in $response" not in completed.stdout


def test_completion_fish_script_completes_without_executing_records(tmp_path: Path) -> None:
    if shutil.which("fish") is None:
        pytest.skip("fish is not installed")

    completion_script = tmp_path / "linkar.fish"
    generated = run_cli("completion", "fish", cwd=tmp_path)
    assert generated.returncode == 0, generated.stderr
    completion_script.write_text(generated.stdout, encoding="utf-8")

    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    shim = shim_dir / "linkar"
    shim.write_text(
        "#!/bin/sh\n"
        'if [ "$_LINKAR_COMPLETE" = "fish_complete" ]; then\n'
        "  printf '%s\\n' 'plain' '--project-id' 'project_id desc\\nwith detail' 'plain' '--help' '_'\n"
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{shim_dir}{os.pathsep}{env['PATH']}"
    completed = subprocess.run(
        [
            "fish",
            "-c",
            (
                'function commandline; if test "$argv[1]" = "-cp"; '
                'echo "linkar run demo --p"; else; echo "--p"; end; end; '
                f"source {completion_script}; _linkar_completion"
            ),
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "command not found" not in completed.stderr.lower()
    assert "--project-id\tproject_id desc with detail" in completed.stdout
    assert "--help" in completed.stdout


def test_completion_install_bash_writes_user_completion_file(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path / "home")}
    completed = run_cli("completion", "install", "bash", "--yes", cwd=tmp_path, env_extra=env)
    assert completed.returncode == 0, completed.stderr
    target = Path(completed.stdout.strip())
    assert target == (tmp_path / "home" / ".local" / "share" / "bash-completion" / "completions" / "linkar")
    assert target.read_text() == "$(linkar completion bash)\n"


def test_completion_install_zsh_writes_user_completion_file(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path / "home")}
    completed = run_cli("completion", "install", "zsh", "--yes", cwd=tmp_path, env_extra=env)
    assert completed.returncode == 0, completed.stderr
    target = Path(completed.stdout.strip())
    assert target == (tmp_path / "home" / ".zsh" / "completions" / "_linkar")
    assert target.read_text() == "$(linkar completion zsh)\n"


def test_completion_install_fish_writes_user_completion_file(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path / "home")}
    completed = run_cli("completion", "install", "fish", "--yes", cwd=tmp_path, env_extra=env)
    assert completed.returncode == 0, completed.stderr
    target = Path(completed.stdout.strip())
    assert target == (tmp_path / "home" / ".config" / "fish" / "completions" / "linkar.fish")
    assert target.read_text() == "linkar completion fish | source\n"


def test_completion_install_bash_rc_file_appends_eval_line(tmp_path: Path) -> None:
    rc_file = tmp_path / ".bashrc"
    rc_file.write_text("# existing\n", encoding="utf-8")
    completed = run_cli(
        "completion",
        "install",
        "bash",
        "--yes",
        "--rc-file",
        str(rc_file),
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == str(rc_file)
    assert rc_file.read_text(encoding="utf-8") == '# existing\neval "$(linkar completion bash)"\n'


def test_completion_install_bash_rc_file_is_idempotent(tmp_path: Path) -> None:
    rc_file = tmp_path / ".bashrc"
    rc_file.write_text('eval "$(linkar completion bash)"\n', encoding="utf-8")
    completed = run_cli(
        "completion",
        "install",
        "bash",
        "--yes",
        "--rc-file",
        str(rc_file),
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    assert rc_file.read_text(encoding="utf-8") == 'eval "$(linkar completion bash)"\n'


def test_completion_install_fish_rc_file_appends_source_line(tmp_path: Path) -> None:
    rc_file = tmp_path / "config.fish"
    rc_file.write_text("# existing\n", encoding="utf-8")
    completed = run_cli(
        "completion",
        "install",
        "fish",
        "--yes",
        "--rc-file",
        str(rc_file),
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == str(rc_file)
    assert rc_file.read_text(encoding="utf-8") == "# existing\nlinkar completion fish | source\n"


def test_project_init_with_name_creates_directory(tmp_path: Path) -> None:
    completed = run_cli("project", "init", "--name", "PROJECT1", cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr

    project_dir = tmp_path / "PROJECT1"
    assert project_dir.is_dir()
    data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert data["id"] == "PROJECT1"
    assert data["active_pack"] is None
    assert data["packs"] == []
    assert data["templates"] == []


def test_project_init_uses_global_author_defaults(tmp_path: Path) -> None:
    env = {"LINKAR_HOME": str(tmp_path / "home")}
    configured = run_cli(
        "config",
        "author",
        "set",
        "--name",
        "Casey Kuo",
        "--email",
        "casey@example.org",
        "--organization",
        "IZKF",
        cwd=tmp_path,
        env_extra=env,
    )
    assert configured.returncode == 0, configured.stderr

    completed = run_cli("project", "init", "--name", "study", cwd=tmp_path, env_extra=env)
    assert completed.returncode == 0, completed.stderr

    data = yaml.safe_load((tmp_path / "study" / "project.yaml").read_text())
    assert data["author"] == {
        "name": "Casey Kuo",
        "email": "casey@example.org",
        "organization": "IZKF",
    }


def test_project_view_command_shows_project_details(tmp_path: Path) -> None:
    project_dir = tmp_path / "study"
    completed = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr

    project_file = project_dir / "project.yaml"
    project_data = yaml.safe_load(project_file.read_text())
    project_data["active_pack"] = "izkf_pack"
    project_data["packs"] = [
        {
            "id": "izkf_pack",
            "ref": "/packs/izkf_pack",
            "binding": "default",
        }
    ]
    project_data["templates"] = [
        {
            "id": "demultiplex",
            "instance_id": "demultiplex_001",
            "path": "/data/fastq/run_001",
            "binding": {"ref": "default"},
            "params": {"threads": 8},
            "outputs": {
                "demux_fastq_files": [
                    "/data/fastq/run_001/results/output/S1_R1.fastq.gz",
                    "/data/fastq/run_001/results/output/S1_R2.fastq.gz",
                ]
            },
            "adopted": True,
        },
        {
            "id": "cellranger_atac",
            "instance_id": "cellranger_atac_001",
            "path": "cellranger_atac",
            "pack": {"id": "izkf_pack", "ref": "/packs/izkf_pack"},
            "params": {"fastq_dir": "/data/fastq/run_001/results/output/study"},
            "outputs": {"results_dir": "cellranger_atac/results"},
        },
    ]
    project_file.write_text(yaml.safe_dump(project_data, sort_keys=False))

    view = run_cli("project", "view", cwd=project_dir)
    assert view.returncode == 0, view.stderr
    assert "Project: study" in view.stdout
    assert "Active Pack: izkf_pack" in view.stdout
    assert "Run: demultiplex_001 (demultiplex)" in view.stdout
    assert "Run: cellranger_atac_001 (cellranger_atac)" in view.stdout
    assert "demux_fastq_files:" in view.stdout

    filtered = run_cli("project", "view", "cellranger_atac_001", cwd=project_dir)
    assert filtered.returncode == 0, filtered.stderr
    assert "Run: cellranger_atac_001 (cellranger_atac)" in filtered.stdout
    assert "Run: demultiplex_001 (demultiplex)" not in filtered.stdout

    view_json = run_cli("project", "view", "--format", "json", cwd=project_dir)
    assert view_json.returncode == 0, view_json.stderr
    payload = json.loads(view_json.stdout)
    assert payload["id"] == "study"
    assert payload["project_path"] == str(project_dir.resolve())
    assert len(payload["templates"]) == 2

    view_yaml = run_cli("project", "view", "cellranger_atac_001", "--format", "yaml", cwd=project_dir)
    assert view_yaml.returncode == 0, view_yaml.stderr
    payload_yaml = yaml.safe_load(view_yaml.stdout)
    assert payload_yaml["project_path"] == str(project_dir.resolve())
    assert len(payload_yaml["templates"]) == 1
    assert payload_yaml["templates"][0]["instance_id"] == "cellranger_atac_001"


def test_project_view_command_accepts_visible_run_path(tmp_path: Path) -> None:
    project_dir = tmp_path / "study"
    completed = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr

    (project_dir / "methods").mkdir()
    project_file = project_dir / "project.yaml"
    project_data = yaml.safe_load(project_file.read_text())
    project_data["templates"] = [
        {
            "id": "methods",
            "instance_id": "methods_001",
            "path": "methods",
            "history_path": "methods",
            "meta": "methods/.linkar/meta.json",
        }
    ]
    project_file.write_text(yaml.safe_dump(project_data, sort_keys=False), encoding="utf-8")

    viewed = run_cli("project", "view", str(project_dir / "methods"), "--format", "json", cwd=project_dir)
    assert viewed.returncode == 0, viewed.stderr
    payload = json.loads(viewed.stdout)
    assert [item["instance_id"] for item in payload["templates"]] == ["methods_001"]


def test_project_latest_command_returns_newest_matching_template_run(tmp_path: Path) -> None:
    project_dir = tmp_path / "study"
    completed = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr

    project_file = project_dir / "project.yaml"
    project_data = yaml.safe_load(project_file.read_text())
    project_data["templates"] = [
        {
            "id": "methods",
            "instance_id": "methods_001",
            "path": "methods",
            "history_path": ".linkar/runs/methods_001",
            "meta": ".linkar/runs/methods_001/.linkar/meta.json",
            "state": "completed",
        },
        {
            "id": "methods",
            "instance_id": "methods_002",
            "path": "methods",
            "history_path": "methods",
            "meta": "methods/.linkar/meta.json",
            "state": "completed",
        },
    ]
    project_file.write_text(yaml.safe_dump(project_data, sort_keys=False), encoding="utf-8")

    latest = run_cli("project", "latest", "methods", "--format", "json", cwd=project_dir)
    assert latest.returncode == 0, latest.stderr
    payload = json.loads(latest.stdout)
    assert payload["instance_id"] == "methods_002"
    assert payload["path"] == "methods"


def test_project_init_author_options_override_global_defaults(tmp_path: Path) -> None:
    env = {"LINKAR_HOME": str(tmp_path / "home")}
    configured = run_cli(
        "config",
        "author",
        "set",
        "--name",
        "Casey Kuo",
        "--email",
        "casey@example.org",
        "--organization",
        "IZKF",
        cwd=tmp_path,
        env_extra=env,
    )
    assert configured.returncode == 0, configured.stderr

    completed = run_cli(
        "project",
        "init",
        "--name",
        "study",
        "--author-name",
        "Alex Example",
        "--author-email",
        "alex@example.org",
        cwd=tmp_path,
        env_extra=env,
    )
    assert completed.returncode == 0, completed.stderr

    data = yaml.safe_load((tmp_path / "study" / "project.yaml").read_text())
    assert data["author"] == {
        "name": "Alex Example",
        "email": "alex@example.org",
        "organization": "IZKF",
    }


def test_project_author_commands_manage_existing_project_metadata(tmp_path: Path) -> None:
    project_dir = tmp_path / "study"
    completed = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr

    set_result = run_cli(
        "project",
        "author",
        "set",
        "--project",
        str(project_dir),
        "--name",
        "Juliane Bremer",
        "--email",
        "juliane@example.org",
        "--organization",
        "UKA",
        cwd=tmp_path,
    )
    assert set_result.returncode == 0, set_result.stderr

    shown = run_cli("project", "author", "show", "--project", str(project_dir), cwd=tmp_path)
    assert shown.returncode == 0, shown.stderr
    shown_payload = yaml.safe_load(shown.stdout)
    assert shown_payload["author"] == {
        "name": "Juliane Bremer",
        "email": "juliane@example.org",
        "organization": "UKA",
    }

    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project_data["author"] == {
        "name": "Juliane Bremer",
        "email": "juliane@example.org",
        "organization": "UKA",
    }

    cleared = run_cli("project", "author", "clear", "--project", str(project_dir), cwd=tmp_path)
    assert cleared.returncode == 0, cleared.stderr

    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert "author" not in project_data


def test_run_streams_output_when_template_requests_verbose_by_default(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    template_dir = pack_root / "templates" / "chatty"
    template_dir.mkdir(parents=True)
    (template_dir / "run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf 'hello from template\\n'\n",
        encoding="utf-8",
    )
    (template_dir / "run.sh").chmod(0o755)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: chatty",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "  verbose_by_default: true",
                "",
            ]
        ),
        encoding="utf-8",
    )

    completed = run_cli("run", "chatty", "--pack", str(pack_root), cwd=tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert "hello from template" in completed.stdout


def test_project_init_can_adopt_existing_run(tmp_path: Path) -> None:
    ad_hoc = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Adopted",
        cwd=tmp_path,
    )
    assert ad_hoc.returncode == 0, ad_hoc.stderr
    run_dir = Path(ad_hoc.stdout.strip())

    completed = run_cli("project", "init", "--name", "study", "--adopt", str(run_dir), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr

    data = yaml.safe_load((tmp_path / "study" / "project.yaml").read_text())
    assert len(data["templates"]) == 1
    entry = data["templates"][0]
    assert entry["id"] == "simple_echo"
    assert entry["instance_id"].startswith("simple_echo_")
    assert entry["state"] == "completed"
    assert entry["adopted"] is True
    assert entry["params"]["name"] == "Adopted"
    assert entry["outputs"]["greeting_file"].endswith("results/greeting.txt")
    assert entry["path"] == str(run_dir)
    assert entry["history_path"] == str(run_dir)


def test_project_adopt_run_imports_existing_linkar_run(tmp_path: Path) -> None:
    ad_hoc = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Later",
        cwd=tmp_path,
    )
    assert ad_hoc.returncode == 0, ad_hoc.stderr
    run_dir = Path(ad_hoc.stdout.strip())

    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    adopted = run_cli("project", "adopt-run", str(run_dir), cwd=tmp_path / "study")
    assert adopted.returncode == 0, adopted.stderr

    data = yaml.safe_load((tmp_path / "study" / "project.yaml").read_text())
    assert len(data["templates"]) == 1
    entry = data["templates"][0]
    assert entry["state"] == "completed"
    assert entry["adopted"] is True
    assert entry["params"]["name"] == "Later"
    assert entry["meta"].endswith(".linkar/meta.json")


def test_project_adopt_run_normalizes_relative_run_path_to_absolute(tmp_path: Path) -> None:
    ad_hoc = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=InsideProject",
        cwd=tmp_path,
    )
    assert ad_hoc.returncode == 0, ad_hoc.stderr
    source_run_dir = Path(ad_hoc.stdout.strip())

    project_dir = tmp_path / "study"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    imported_run_dir = project_dir / "imported_run"
    shutil.copytree(source_run_dir, imported_run_dir)

    adopted = run_cli("project", "adopt-run", "imported_run", cwd=project_dir)
    assert adopted.returncode == 0, adopted.stderr

    data = yaml.safe_load((project_dir / "project.yaml").read_text())
    entry = data["templates"][0]
    assert entry["state"] == "completed"
    assert entry["adopted"] is True
    assert entry["path"] == str(imported_run_dir.resolve())
    assert entry["history_path"] == str(imported_run_dir.resolve())


def test_project_remove_run_detaches_without_deleting_files(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    produced = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Detach",
        cwd=tmp_path / "study",
    )
    assert produced.returncode == 0, produced.stderr

    project_file = tmp_path / "study" / "project.yaml"
    data = yaml.safe_load(project_file.read_text())
    assert len(data["templates"]) == 1
    instance_id = data["templates"][0]["instance_id"]
    history_path = (tmp_path / "study" / data["templates"][0]["history_path"]).resolve()
    assert history_path.exists()

    removed = run_cli("project", "remove-run", instance_id, cwd=tmp_path / "study")
    assert removed.returncode == 0, removed.stderr
    assert "detached" in removed.stdout

    data = yaml.safe_load(project_file.read_text())
    assert data["templates"] == []
    assert history_path.exists()


def test_project_remove_run_can_delete_run_files(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    produced = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Delete",
        cwd=tmp_path / "study",
    )
    assert produced.returncode == 0, produced.stderr

    project_file = tmp_path / "study" / "project.yaml"
    data = yaml.safe_load(project_file.read_text())
    instance_id = data["templates"][0]["instance_id"]
    history_path = (tmp_path / "study" / data["templates"][0]["history_path"]).resolve()
    assert history_path.exists()

    removed = run_cli(
        "project",
        "remove-run",
        instance_id,
        "--delete-files",
        cwd=tmp_path / "study",
    )
    assert removed.returncode == 0, removed.stderr
    assert "deleted" in removed.stdout

    data = yaml.safe_load(project_file.read_text())
    assert data["templates"] == []
    assert not history_path.exists()


def test_project_remove_run_accepts_unique_template_id(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    produced = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Detach",
        cwd=tmp_path / "study",
    )
    assert produced.returncode == 0, produced.stderr

    removed = run_cli("project", "remove-run", "simple_echo", cwd=tmp_path / "study")
    assert removed.returncode == 0, removed.stderr
    assert "simple_echo_001" in removed.stdout


def test_project_remove_run_rejects_ambiguous_template_id(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    first = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=One",
        cwd=tmp_path / "study",
    )
    assert first.returncode == 0, first.stderr
    second = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Two",
        cwd=tmp_path / "study",
    )
    assert second.returncode == 0, second.stderr

    removed = run_cli("project", "remove-run", "simple_echo", cwd=tmp_path / "study")
    assert removed.returncode == 1
    assert "ambiguous" in removed.stderr
    assert "simple_echo_001" in removed.stderr
    assert "simple_echo_002" in removed.stderr
    assert "state=completed" in removed.stderr
    assert "path=simple_echo" in removed.stderr
    assert "history_path=.linkar/runs/simple_echo_001" in removed.stderr
    assert "run metadata JSON path" in removed.stderr


def test_project_prune_removes_older_duplicate_paths_and_deletes_orphaned_dirs(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_dir = tmp_path / "study"
    (project_dir / ".linkar" / "runs" / "methods_001").mkdir(parents=True)
    (project_dir / ".linkar" / "runs" / "methods_002").mkdir(parents=True)
    (project_dir / "methods" / "results").mkdir(parents=True)

    project_file = project_dir / "project.yaml"
    project_file.write_text(
        yaml.safe_dump(
            {
                "id": "study",
                "active_pack": None,
                "packs": [],
                "templates": [
                    {
                        "id": "methods",
                        "instance_id": "methods_001",
                        "path": "methods",
                        "history_path": ".linkar/runs/methods_001",
                    },
                    {
                        "id": "methods",
                        "instance_id": "methods_002",
                        "path": "methods",
                        "history_path": ".linkar/runs/methods_002",
                    },
                    {
                        "id": "methods",
                        "instance_id": "methods_003",
                        "path": "methods",
                        "history_path": "methods",
                    },
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    pruned = run_cli("project", "prune", cwd=project_dir)
    assert pruned.returncode == 0, pruned.stderr
    assert "removed=2" in pruned.stdout
    assert "deleted=2" in pruned.stdout
    assert "methods_001, methods_002" in pruned.stdout

    data = yaml.safe_load(project_file.read_text())
    assert [entry["instance_id"] for entry in data["templates"]] == ["methods_003"]
    assert not (project_dir / ".linkar" / "runs" / "methods_001").exists()
    assert not (project_dir / ".linkar" / "runs" / "methods_002").exists()
    assert (project_dir / "methods").exists()


def test_project_prune_dry_run_preserves_project_and_files(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_dir = tmp_path / "study"
    (project_dir / ".linkar" / "runs" / "methods_001").mkdir(parents=True)
    (project_dir / ".linkar" / "runs" / "methods_002").mkdir(parents=True)
    (project_dir / "methods" / "results").mkdir(parents=True)

    project_file = project_dir / "project.yaml"
    original = {
        "id": "study",
        "active_pack": None,
        "packs": [],
        "templates": [
            {
                "id": "methods",
                "instance_id": "methods_001",
                "path": "methods",
                "history_path": ".linkar/runs/methods_001",
            },
            {
                "id": "methods",
                "instance_id": "methods_002",
                "path": "methods",
                "history_path": "methods",
            },
        ],
    }
    project_file.write_text(yaml.safe_dump(original, sort_keys=False), encoding="utf-8")

    preview = run_cli("project", "prune", "--dry-run", cwd=project_dir)
    assert preview.returncode == 0, preview.stderr
    assert "dry-run" in preview.stdout
    assert "removed=1" in preview.stdout
    assert yaml.safe_load(project_file.read_text()) == original
    assert (project_dir / ".linkar" / "runs" / "methods_001").exists()
    assert (project_dir / "methods").exists()


def test_project_prune_can_filter_by_template_id(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_dir = tmp_path / "study"
    (project_dir / ".linkar" / "runs" / "methods_001").mkdir(parents=True)
    (project_dir / "methods" / "results").mkdir(parents=True)
    (project_dir / ".linkar" / "runs" / "export_001").mkdir(parents=True)
    (project_dir / "export" / "results").mkdir(parents=True)

    project_file = project_dir / "project.yaml"
    project_file.write_text(
        yaml.safe_dump(
            {
                "id": "study",
                "active_pack": None,
                "packs": [],
                "templates": [
                    {
                        "id": "methods",
                        "instance_id": "methods_001",
                        "path": "methods",
                        "history_path": ".linkar/runs/methods_001",
                    },
                    {
                        "id": "methods",
                        "instance_id": "methods_002",
                        "path": "methods",
                        "history_path": "methods",
                    },
                    {
                        "id": "export",
                        "instance_id": "export_001",
                        "path": "export",
                        "history_path": ".linkar/runs/export_001",
                    },
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    pruned = run_cli("project", "prune", "--template", "methods", cwd=project_dir)
    assert pruned.returncode == 0, pruned.stderr
    assert "template=methods" in pruned.stdout

    data = yaml.safe_load(project_file.read_text())
    assert [entry["instance_id"] for entry in data["templates"]] == ["methods_002", "export_001"]
    assert (project_dir / ".linkar" / "runs" / "export_001").exists()


def test_project_prune_can_keep_newest_two_runs_per_visible_path(tmp_path: Path) -> None:
    init = run_cli("project", "init", "--name", "study", cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_dir = tmp_path / "study"
    (project_dir / ".linkar" / "runs" / "methods_001").mkdir(parents=True)
    (project_dir / ".linkar" / "runs" / "methods_002").mkdir(parents=True)
    (project_dir / ".linkar" / "runs" / "methods_003").mkdir(parents=True)
    (project_dir / "methods" / "results").mkdir(parents=True)

    project_file = project_dir / "project.yaml"
    project_file.write_text(
        yaml.safe_dump(
            {
                "id": "study",
                "active_pack": None,
                "packs": [],
                "templates": [
                    {
                        "id": "methods",
                        "instance_id": "methods_001",
                        "path": "methods",
                        "history_path": ".linkar/runs/methods_001",
                    },
                    {
                        "id": "methods",
                        "instance_id": "methods_002",
                        "path": "methods",
                        "history_path": ".linkar/runs/methods_002",
                    },
                    {
                        "id": "methods",
                        "instance_id": "methods_003",
                        "path": "methods",
                        "history_path": "methods",
                    },
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    pruned = run_cli("project", "prune", "--keep", "2", cwd=project_dir)
    assert pruned.returncode == 0, pruned.stderr
    assert "keep=2" in pruned.stdout
    assert "removed=1" in pruned.stdout

    data = yaml.safe_load(project_file.read_text())
    assert [entry["instance_id"] for entry in data["templates"]] == ["methods_002", "methods_003"]
    assert not (project_dir / ".linkar" / "runs" / "methods_001").exists()
    assert (project_dir / ".linkar" / "runs" / "methods_002").exists()
    assert (project_dir / "methods").exists()


def test_pack_commands_manage_project_configuration(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    pack_one = tmp_path / "pack_one"
    pack_two = tmp_path / "pack_two"
    pack_one.mkdir()
    pack_two.mkdir()

    added = run_cli("pack", "add", str(pack_one), "--id", "pack_one", cwd=project_dir)
    assert added.returncode == 0, added.stderr
    assert "pack_one" in added.stdout

    added_two = run_cli(
        "pack",
        "add",
        str(pack_two),
        "--id",
        "pack_two",
        "--activate",
        cwd=project_dir,
    )
    assert added_two.returncode == 0, added_two.stderr

    listed = run_cli("pack", "list", cwd=project_dir)
    assert listed.returncode == 0, listed.stderr
    assert "*\tpack_two\t" in listed.stdout
    assert "-\tpack_one\t" in listed.stdout

    shown = run_cli("pack", "show", cwd=project_dir)
    assert shown.returncode == 0, shown.stderr
    assert "pack_two" in shown.stdout

    used = run_cli("pack", "use", "pack_one", cwd=project_dir)
    assert used.returncode == 0, used.stderr
    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project["active_pack"] == "pack_one"

    removed = run_cli("pack", "remove", "pack_two", cwd=project_dir)
    assert removed.returncode == 0, removed.stderr
    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert len(project["packs"]) == 1
    assert project["packs"][0]["id"] == "pack_one"


def test_pack_validate_command_supports_machine_readable_output(tmp_path: Path) -> None:
    valid = run_cli(
        "pack",
        "validate",
        str(ROOT / "examples" / "packs" / "chaining"),
        "--format",
        "json",
        cwd=tmp_path,
    )
    assert valid.returncode == 0, valid.stderr
    assert json.loads(valid.stdout)["valid"] is True

    pack_root = tmp_path / "broken-pack"
    make_template(pack_root / "templates", "consumer", "  input:\n    type: path", "true")
    (pack_root / "linkar_pack.yaml").write_text(
        "templates:\n  consumer:\n    params:\n      missing:\n        function: absent\n"
    )
    invalid = run_cli("pack", "validate", str(pack_root), "--format", "json", cwd=tmp_path)
    assert invalid.returncode == 1
    report = json.loads(invalid.stdout)
    assert report["valid"] is False
    assert {error["code"] for error in report["errors"]} == {"missing_function", "missing_param"}


def test_pack_add_without_project_shows_actionable_error(tmp_path: Path) -> None:
    pack_dir = tmp_path / "pack"
    pack_dir.mkdir()

    completed = run_cli("pack", "add", str(pack_dir), cwd=tmp_path)
    assert completed.returncode == 1
    assert "Adding a pack requires an active project." in completed.stderr
    assert "pass --project PATH" in completed.stderr
    assert "linkar project init --name demo" in completed.stderr


def test_global_pack_commands_manage_user_config(tmp_path: Path) -> None:
    home = tmp_path / "home"
    pack_one = tmp_path / "pack_one"
    pack_two = tmp_path / "pack_two"
    pack_one.mkdir()
    pack_two.mkdir()
    env = {"LINKAR_HOME": str(home)}

    added = run_cli("config", "pack", "add", str(pack_one), "--id", "pack_one", cwd=tmp_path, env_extra=env)
    assert added.returncode == 0, added.stderr
    assert "pack_one" in added.stdout

    added_two = run_cli("config", "pack", "add", str(pack_two), "--id", "pack_two", "--activate", cwd=tmp_path, env_extra=env)
    assert added_two.returncode == 0, added_two.stderr

    listed = run_cli("config", "pack", "list", cwd=tmp_path, env_extra=env)
    assert listed.returncode == 0, listed.stderr
    assert "*\tpack_two\t" in listed.stdout
    assert "-\tpack_one\t" in listed.stdout

    shown = run_cli("config", "pack", "show", cwd=tmp_path, env_extra=env)
    assert shown.returncode == 0, shown.stderr
    assert "pack_two" in shown.stdout

    used = run_cli("config", "pack", "use", "pack_one", cwd=tmp_path, env_extra=env)
    assert used.returncode == 0, used.stderr

    config = yaml.safe_load((home / "config.yaml").read_text())
    assert config["active_pack"] == "pack_one"

    removed = run_cli("config", "pack", "remove", "pack_two", cwd=tmp_path, env_extra=env)
    assert removed.returncode == 0, removed.stderr

    config = yaml.safe_load((home / "config.yaml").read_text())
    assert len(config["packs"]) == 1
    assert config["packs"][0]["id"] == "pack_one"


def test_project_init_rejects_path_and_name_together(tmp_path: Path) -> None:
    completed = run_cli("project", "init", "demo", "--name", "PROJECT1", cwd=tmp_path)
    assert completed.returncode == 1
    assert "Use either PATH or --name, not both" in completed.stderr


def test_help_output_is_clean_and_descriptive(tmp_path: Path, help_environment: bool) -> None:
    env = {"LINKAR_HOME": str(tmp_path / "home")}
    configured = run_help_cli(
        "config",
        "pack",
        "add",
        str(ROOT / "examples" / "packs" / "basic"),
        "--id",
        "basic",
        cwd=tmp_path,
        env_extra=env,
    )
    assert configured.returncode == 0, configured.stderr

    root_help = run_help_cli("--help", cwd=tmp_path, expect_color=help_environment)
    assert root_help.returncode == 0, root_help.stderr
    assert "human-friendly CLI" in root_help.stdout
    assert "machine-readable" in root_help.stdout
    assert "Commands" in root_help.stdout
    assert "linkar run simple_echo --pack" in root_help.stdout
    assert "linkar render demultiplex --outdir" in root_help.stdout
    assert "linkar serve --port 8000" in root_help.stdout
    assert "linkar mcp serve" in root_help.stdout
    assert "╭─ Options" in root_help.stdout

    run_help = run_help_cli("run", "--help", cwd=tmp_path, env_extra=env)
    assert run_help.returncode == 0, run_help.stderr
    assert "Run templates. Render-mode templates reuse the visible project bundle" in run_help.stdout
    assert "raw" not in run_help.stdout
    assert "linkar project init --name study" not in run_help.stdout
    assert "╭─ Options" in run_help.stdout
    assert "╭─ Commands" in run_help.stdout

    render_help = run_help_cli("render", "--help", cwd=tmp_path, env_extra=env)
    assert render_help.returncode == 0, render_help.stderr
    assert "Render template bundles without executing them." in render_help.stdout
    assert "raw" not in render_help.stdout
    assert "╭─ Options" in render_help.stdout
    assert "╭─ Commands" in render_help.stdout

    mcp_help = run_help_cli("mcp", "--help", cwd=tmp_path)
    assert mcp_help.returncode == 0, mcp_help.stderr
    assert "local MCP server" in mcp_help.stdout

    project_init_help = run_help_cli("project", "init", "--help", cwd=tmp_path)
    assert project_init_help.returncode == 0, project_init_help.stderr
    assert "use --name to create a new" in project_init_help.stdout.lower()
    assert "directory automatically." in project_init_help.stdout.lower()
    assert "linkar run simple_echo --pack" not in project_init_help.stdout
    assert "--name" in project_init_help.stdout
    assert "PROJECT_NAME" in project_init_help.stdout

    raw_help = run_help_cli("run", "raw", "--help", cwd=tmp_path)
    assert raw_help.returncode == 0, raw_help.stderr
    assert "Run any template by id or path" in raw_help.stdout
    assert "TEMPLATE" in raw_help.stdout
    assert "Options" in raw_help.stdout
    assert "╭─ Options" in raw_help.stdout


def test_bare_cli_shows_helpful_guidance(tmp_path: Path) -> None:
    completed = run_cli(cwd=tmp_path)
    assert completed.returncode == 0
    assert "Run reusable computational templates" in completed.stdout
    assert "Commands" in completed.stdout
    assert "Error" not in completed.stdout


def test_parser_errors_show_contextual_help(tmp_path: Path) -> None:
    env = {"LINKAR_HOME": str(tmp_path / "home")}
    configured = run_cli(
        "config",
        "pack",
        "add",
        str(ROOT / "examples" / "packs" / "basic"),
        "--id",
        "basic",
        cwd=tmp_path,
        env_extra=env,
    )
    assert configured.returncode == 0, configured.stderr

    completed = run_cli("run", cwd=tmp_path, env_extra=env)
    assert completed.returncode == 0
    assert "Usage: linkar run" in completed.stdout
    assert "Commands" in completed.stdout

    rendered = run_cli("render", cwd=tmp_path, env_extra=env)
    assert rendered.returncode == 0
    assert "Usage: linkar render" in rendered.stdout
    assert "Commands" in rendered.stdout


def test_run_template_updates_project(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    completed = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--project",
        str(project_dir),
        "--param",
        "name=Linkar",
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert len(project["templates"]) == 1
    instance = project["templates"][0]
    assert instance["id"] == "simple_echo"
    assert instance["state"] == "completed"
    results_file = project_dir / instance["path"] / "results" / "greeting.txt"
    assert results_file.read_text().strip() == "Hello, Linkar"

    meta = json.loads((project_dir / instance["meta"]).read_text())
    assert meta["template"] == "simple_echo"
    assert meta["template_version"] == "0.1.0"
    assert meta["params"]["name"] == "Linkar"
    assert meta["param_provenance"]["name"]["source"] == "explicit"
    assert instance["template_version"] == "0.1.0"


def test_template_version_is_recorded_for_custom_templates(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    template = make_template(
        tmp_path / "templates",
        "versioned_template",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/name.txt"
""",
        version="1.2.3",
    )

    completed = run_cli(
        "run",
        str(template),
        "--param",
        "name=Versioned",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    entry = project["templates"][0]
    assert entry["template_version"] == "1.2.3"

    meta = json.loads((project_dir / entry["meta"]).read_text())
    assert meta["template_version"] == "1.2.3"


def test_script_entry_renders_self_contained_run_launcher(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    template = make_template(
        tmp_path / "templates",
        "scripted_template",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/name.txt"
""",
        entry_name="script.sh",
    )

    completed = run_cli(
        "run",
        str(template),
        "--param",
        "name=Rendered",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    outdir = project_dir / project["templates"][0]["path"]
    assert (outdir / "run.sh").is_file()
    assert (outdir / "script.sh").is_file()
    assert (outdir / "results" / "name.txt").read_text().strip() == "Rendered"

    rerun = subprocess.run(
        [str(outdir / "run.sh")],
        text=True,
        capture_output=True,
        check=False,
    )
    assert rerun.returncode == 0, rerun.stderr
    assert (outdir / "results" / "name.txt").read_text().strip() == "Rendered"


def test_render_command_only_stages_launcher_without_running(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "render_only_cli",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/name.txt"
""",
    )

    completed = run_cli(
        "render",
        str(template),
        "--param",
        "name=Rendered",
        "--outdir",
        str(tmp_path / "rendered"),
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr

    rendered_dir = tmp_path / "rendered"
    assert (rendered_dir / "run.sh").is_file()
    assert not (rendered_dir / "linkar-run.sh").exists()
    assert not (rendered_dir / "linkar_template.yaml").exists()
    assert not (rendered_dir / "results" / "name.txt").exists()


def test_render_command_reports_existing_output_directory_without_traceback(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "render_existing_cli",
        "  name:\n    type: str\n    required: true",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    rendered_dir = tmp_path / "rendered"
    rendered_dir.mkdir()
    (rendered_dir / "old-file.txt").write_text("existing\n", encoding="utf-8")

    completed = run_cli(
        "render",
        str(template),
        "--param",
        "name=Rendered",
        "--outdir",
        str(rendered_dir),
        cwd=tmp_path,
    )

    assert completed.returncode == 1
    assert "Render output directory already exists and is not empty" in completed.stderr
    assert str(rendered_dir) in completed.stderr
    assert "Choose a different directory with --outdir" in completed.stderr
    assert "Traceback" not in completed.stderr


def test_collect_command_updates_outputs_after_manual_run(tmp_path: Path) -> None:
    completed = run_cli(
        "render",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Collected",
        "--outdir",
        str(tmp_path / "rendered"),
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr

    rendered_dir = tmp_path / "rendered"
    manual = subprocess.run(
        [str(rendered_dir / "run.sh")],
        cwd=rendered_dir,
        text=True,
        capture_output=True,
        check=False,
    )
    assert manual.returncode == 0, manual.stderr

    collect = run_cli("collect", str(rendered_dir), cwd=tmp_path)
    assert collect.returncode == 0, collect.stderr

    meta = json.loads((rendered_dir / ".linkar" / "meta.json").read_text())
    assert meta["outputs"]["greeting_file"] == str((rendered_dir / "results" / "greeting.txt").resolve())
    assert meta["state"] == "completed"
    assert collect.stdout.strip() == str(rendered_dir)

    collect_json = run_cli(
        "collect",
        str(rendered_dir),
        "--state",
        "failed",
        "--format",
        "json",
        cwd=tmp_path,
    )
    assert collect_json.returncode == 0, collect_json.stderr
    collect_payload = json.loads(collect_json.stdout)
    assert collect_payload["kind"] == "run_collect"
    assert collect_payload["state"] == "failed"
    assert collect_payload["project_updated"] is False


def test_clean_command_removes_template_declared_artifacts_from_template_dir(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "cleanup_template",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p .pixi work/subdir results
printf '%s\n' "${NAME}" > results/name.txt
printf 'cache\n' > .nextflow.log
printf 'keep\n' > results/keep.txt
""",
        cleanup=(
            "  - path: .pixi\n"
            "    type: dir\n"
            "  - path: work\n"
            "    type: dir\n"
            "  - glob: .nextflow.log*\n"
            "    type: file"
        ),
        run_mode="render",
    )

    rendered = run_cli(
        "run",
        str(template),
        "--param",
        "name=Cleanup",
        "--outdir",
        str(tmp_path / "rendered"),
        cwd=tmp_path,
    )
    assert rendered.returncode == 0, rendered.stderr

    rendered_dir = tmp_path / "rendered"
    assert (rendered_dir / ".pixi").is_dir()
    assert (rendered_dir / "work").is_dir()
    assert (rendered_dir / ".nextflow.log").is_file()

    dry_run = run_cli("clean", ".", "--dry-run", "--format", "json", cwd=rendered_dir)
    assert dry_run.returncode == 0, dry_run.stderr
    dry_payload = json.loads(dry_run.stdout)
    assert dry_payload["dry_run"] is True
    assert dry_payload["count"] == 3
    assert {item["display_path"] for item in dry_payload["items"]} == {".nextflow.log", ".pixi", "work"}
    assert (rendered_dir / ".pixi").is_dir()

    cleaned = run_cli("clean", ".", "--yes", "--format", "json", cwd=rendered_dir)
    assert cleaned.returncode == 0, cleaned.stderr
    payload = json.loads(cleaned.stdout)
    assert payload["kind"] == "project_clean"
    assert payload["count"] == 3
    assert not (rendered_dir / ".pixi").exists()
    assert not (rendered_dir / "work").exists()
    assert not (rendered_dir / ".nextflow.log").exists()
    assert (rendered_dir / "results" / "keep.txt").is_file()


def test_clean_command_defaults_to_current_directory(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "default_clean_target_template",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p .pixi results
printf 'keep\n' > results/keep.txt
""",
        cleanup="  - path: .pixi\n    type: dir",
        run_mode="render",
    )

    rendered = run_cli("run", str(template), "--outdir", str(tmp_path / "rendered"), cwd=tmp_path)
    assert rendered.returncode == 0, rendered.stderr

    rendered_dir = tmp_path / "rendered"
    assert (rendered_dir / ".pixi").is_dir()

    cleaned = run_cli("clean", "--yes", "--format", "json", cwd=rendered_dir)
    assert cleaned.returncode == 0, cleaned.stderr
    payload = json.loads(cleaned.stdout)
    assert payload["count"] == 1
    assert payload["items"][0]["display_path"] == ".pixi"
    assert not (rendered_dir / ".pixi").exists()
    assert (rendered_dir / "results" / "keep.txt").is_file()


def test_clean_command_previews_paths_before_interactive_confirmation(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "interactive_cleanup_template",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p .pixi results
printf 'cache\n' > .nextflow.log
printf 'keep\n' > results/keep.txt
""",
        cleanup=(
            "  - path: .pixi\n"
            "    type: dir\n"
            "  - glob: .nextflow.log*\n"
            "    type: file"
        ),
        run_mode="render",
    )

    rendered = run_cli("run", str(template), "--outdir", str(tmp_path / "rendered"), cwd=tmp_path)
    assert rendered.returncode == 0, rendered.stderr

    rendered_dir = tmp_path / "rendered"
    cleaned = run_cli("clean", ".", cwd=rendered_dir, input_text="y\n")
    assert cleaned.returncode == 0, cleaned.stderr
    assert "Cleanup candidates: 2 item(s)" in cleaned.stdout
    assert ".pixi" in cleaned.stdout
    assert ".nextflow.log" in cleaned.stdout
    assert str(rendered_dir / ".pixi") not in cleaned.stdout
    assert str(rendered_dir / ".nextflow.log") not in cleaned.stdout
    assert "Remove these cleanup item(s)?" in cleaned.stdout
    assert "2 item(s) removed" in cleaned.stdout
    assert not (rendered_dir / ".pixi").exists()
    assert not (rendered_dir / ".nextflow.log").exists()
    assert (rendered_dir / "results" / "keep.txt").is_file()


def test_clean_command_uses_latest_configured_pack_for_legacy_metadata(tmp_path: Path) -> None:
    pack_dir = tmp_path / "pack"
    template = make_template(
        pack_dir / "templates",
        "legacy_cleanup_template",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p disposable results
printf 'keep\n' > results/keep.txt
""",
        cleanup="  - path: disposable\n    type: dir",
        run_mode="render",
    )
    (pack_dir / "linkar_pack.yaml").write_text("templates:\n  legacy_cleanup_template: {}\n")
    env = {"LINKAR_HOME": str(tmp_path / "linkar-home")}
    configured = run_cli("config", "pack", "add", str(pack_dir), "--id", "test_pack", cwd=tmp_path, env_extra=env)
    assert configured.returncode == 0, configured.stderr

    rendered = run_cli("run", str(template), "--outdir", str(tmp_path / "rendered"), cwd=tmp_path, env_extra=env)
    assert rendered.returncode == 0, rendered.stderr
    rendered_dir = tmp_path / "rendered"
    meta_path = rendered_dir / ".linkar" / "meta.json"
    metadata = json.loads(meta_path.read_text())
    metadata.pop("cleanup", None)
    metadata["pack"] = {"ref": str(pack_dir), "revision": None}
    meta_path.write_text(json.dumps(metadata, indent=2))

    cleaned = run_cli("clean", ".", "--yes", "--format", "json", cwd=rendered_dir, env_extra=env)
    assert cleaned.returncode == 0, cleaned.stderr
    payload = json.loads(cleaned.stdout)
    assert payload["count"] == 1
    assert payload["items"][0]["display_path"] == "disposable"
    assert payload["templates"][0]["rules_source"] == "latest configured template (test_pack)"
    assert not (rendered_dir / "disposable").exists()
    assert (rendered_dir / "results" / "keep.txt").is_file()


def test_clean_command_prefers_latest_configured_cleanup_over_run_metadata(tmp_path: Path) -> None:
    pack_dir = tmp_path / "pack"
    template = make_template(
        pack_dir / "templates",
        "updated_cleanup_template",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p old-cache new-cache results
printf 'keep\n' > results/keep.txt
""",
        cleanup="  - path: old-cache\n    type: dir",
        run_mode="render",
    )
    (pack_dir / "linkar_pack.yaml").write_text("templates:\n  updated_cleanup_template: {}\n")
    env = {"LINKAR_HOME": str(tmp_path / "linkar-home")}
    configured = run_cli("config", "pack", "add", str(pack_dir), "--id", "test_pack", cwd=tmp_path, env_extra=env)
    assert configured.returncode == 0, configured.stderr

    rendered = run_cli("run", str(template), "--outdir", str(tmp_path / "rendered"), cwd=tmp_path, env_extra=env)
    assert rendered.returncode == 0, rendered.stderr
    rendered_dir = tmp_path / "rendered"
    assert (rendered_dir / "old-cache").is_dir()
    assert (rendered_dir / "new-cache").is_dir()

    linkar_template = pack_dir / "templates" / "updated_cleanup_template" / "linkar_template.yaml"
    linkar_template.write_text(
        linkar_template.read_text().replace(
            "  - path: old-cache\n    type: dir",
            "  - path: new-cache\n    type: dir",
        )
    )

    cleaned = run_cli("clean", ".", "--yes", "--format", "json", cwd=rendered_dir, env_extra=env)
    assert cleaned.returncode == 0, cleaned.stderr
    payload = json.loads(cleaned.stdout)
    assert payload["count"] == 1
    assert payload["items"][0]["display_path"] == "new-cache"
    assert payload["templates"][0]["rules_source"] == "latest configured template (test_pack)"
    assert (rendered_dir / "old-cache").is_dir()
    assert not (rendered_dir / "new-cache").exists()
    assert (rendered_dir / "results" / "keep.txt").is_file()


def test_clean_command_removes_template_declared_artifacts_from_project_root(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr
    template = make_template(
        tmp_path / "templates",
        "project_cleanup_template",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p .pixi __pycache__ results
printf 'ok\n' > results/ok.txt
""",
        cleanup=(
            "  - path: .pixi\n"
            "    type: dir\n"
            "  - path: __pycache__\n"
            "    type: dir"
        ),
        run_mode="render",
    )

    completed = run_cli("run", str(template), cwd=project_dir)
    assert completed.returncode == 0, completed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    outdir = project_dir / project["templates"][0]["path"]
    assert (outdir / ".pixi").is_dir()
    assert (outdir / "__pycache__").is_dir()

    workspace_preview = run_cli("clean", ".", "--dry-run", "--format", "json", cwd=outdir)
    assert workspace_preview.returncode == 0, workspace_preview.stderr
    preview_payload = json.loads(workspace_preview.stdout)
    assert {item["display_path"] for item in preview_payload["items"]} == {".pixi", "__pycache__"}

    cleaned = run_cli("clean", ".", "--yes", "--format", "json", cwd=project_dir)
    assert cleaned.returncode == 0, cleaned.stderr
    payload = json.loads(cleaned.stdout)
    assert payload["count"] == 2
    assert {item["display_path"] for item in payload["items"]} == {
        "project_cleanup_template/.pixi",
        "project_cleanup_template/__pycache__",
    }
    assert payload["templates"][0]["template"] == "project_cleanup_template"
    assert not (outdir / ".pixi").exists()
    assert not (outdir / "__pycache__").exists()
    assert (outdir / "results" / "ok.txt").is_file()


def test_template_cleanup_rejects_unsafe_paths(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "unsafe_cleanup_template",
        "",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
        cleanup="  - path: ../outside\n    type: dir",
    )

    with pytest.raises(TemplateValidationError, match="safe relative path"):
        load_template(template)


def test_clean_command_rejects_template_root_cleanup(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "root_cleanup_template",
        "",
        "#!/usr/bin/env bash\nset -euo pipefail\nmkdir -p results\n",
        cleanup="  - path: .\n    type: dir",
        run_mode="render",
    )

    rendered = run_cli("run", str(template), "--outdir", str(tmp_path / "rendered"), cwd=tmp_path)
    assert rendered.returncode == 0, rendered.stderr

    cleaned = run_cli("clean", ".", "--yes", "--format", "json", cwd=tmp_path / "rendered")
    assert cleaned.returncode != 0
    assert "cannot target the template root" in cleaned.stderr
    assert (tmp_path / "rendered").is_dir()


def test_collect_command_accepts_unique_template_id(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    rendered = run_cli(
        "render",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Collect",
        cwd=project_dir,
    )
    assert rendered.returncode == 0, rendered.stderr

    outdir = Path(rendered.stdout.strip())
    manual = subprocess.run(
        [str(outdir / "run.sh")],
        cwd=outdir,
        text=True,
        capture_output=True,
        check=False,
    )
    assert manual.returncode == 0, manual.stderr

    collected = run_cli("collect", "simple_echo", cwd=project_dir)
    assert collected.returncode == 0, collected.stderr
    assert collected.stdout.strip() == str(outdir)

    collected_json = run_cli("collect", "simple_echo", "--format", "json", cwd=project_dir)
    assert collected_json.returncode == 0, collected_json.stderr
    collected_payload = json.loads(collected_json.stdout)
    assert collected_payload["kind"] == "run_collect"
    assert collected_payload["state"] == "completed"
    assert collected_payload["project_updated"] is True
    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project_data["templates"][0]["state"] == "completed"
    meta = load_project_run_meta(project_dir)
    assert meta["state"] == "completed"


def test_run_and_render_commands_support_structured_output_formats(tmp_path: Path) -> None:
    run_json = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Structured",
        "--format",
        "json",
        cwd=tmp_path,
    )
    assert run_json.returncode == 0, run_json.stderr
    run_payload = json.loads(run_json.stdout)
    assert run_payload["kind"] == "run_submission"
    assert run_payload["template"] == "simple_echo"
    assert Path(run_payload["outdir"]).exists()

    render_yaml = run_cli(
        "render",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Structured",
        "--outdir",
        str(tmp_path / "structured_render"),
        "--format",
        "yaml",
        cwd=tmp_path,
    )
    assert render_yaml.returncode == 0, render_yaml.stderr
    render_payload = yaml.safe_load(render_yaml.stdout)
    assert render_payload["kind"] == "render_submission"
    assert render_payload["template"] == "simple_echo"
    assert Path(render_payload["outdir"]).exists()


def test_render_in_project_defaults_to_visible_project_template_dir(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    completed = run_cli(
        "render",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=ProjectRender",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    rendered_dir = project_dir / "simple_echo"
    assert completed.stdout.strip() == str(rendered_dir)
    assert (rendered_dir / "run.sh").is_file()
    assert not (rendered_dir / ".linkar").exists()
    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert (project_dir / project["templates"][0]["meta"]).is_file()
    assert not (project_dir / ".linkar" / "runs" / "simple_echo_001").exists()
    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert len(project["templates"]) == 1
    assert project["templates"][0]["id"] == "simple_echo"
    assert project["templates"][0]["state"] == "rendered"


def test_run_command_executes_even_for_legacy_render_mode_template(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "legacy_render_cli",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'executed\n' > "${LINKAR_RESULTS_DIR}/name.txt"
""",
    )
    spec_path = template / "linkar_template.yaml"
    spec_path.write_text(spec_path.read_text().replace("mode: direct", "mode: render"))

    completed = run_cli(
        "run",
        str(template),
        "--outdir",
        str(tmp_path / "executed"),
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    assert (tmp_path / "executed" / "results" / "name.txt").read_text().strip() == "executed"


def test_run_discovers_project_from_current_directory(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    completed = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Autodiscovery",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert len(project["templates"]) == 1
    assert project["templates"][0]["id"] == "simple_echo"
    assert project["templates"][0]["state"] == "completed"


def test_project_run_uses_stable_project_path_and_history_dir(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    completed = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=StablePath",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    assert outdir == (project_dir / "simple_echo")
    assert outdir.is_symlink()
    assert outdir.resolve().parent.name == "runs"
    assert (outdir / "results" / "greeting.txt").read_text().strip() == "Hello, StablePath"

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    entry = project["templates"][0]
    assert entry["path"] == "simple_echo"
    assert entry["history_path"] == ".linkar/runs/simple_echo_001"
    assert entry["meta"] == ".linkar/meta/simple_echo_001.json"
    assert not (outdir / ".linkar").exists()
    assert entry["state"] == "completed"


def test_project_run_uses_visible_project_dir_for_render_mode_template(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    template = make_template(
        tmp_path / "templates",
        "render_style_export",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'done\n' > "${LINKAR_RESULTS_DIR}/done.txt"
""",
    )
    spec_path = template / "linkar_template.yaml"
    spec_path.write_text(spec_path.read_text().replace("mode: direct", "mode: render"))

    completed = run_cli(
        "run",
        str(template),
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    assert outdir == (project_dir / "render_style_export")
    assert outdir.is_dir()
    assert not outdir.is_symlink()
    assert (outdir / "results" / "done.txt").read_text().strip() == "done"

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    entry = project["templates"][0]
    assert entry["id"] == "render_style_export"
    assert entry["path"] == "render_style_export"
    assert entry["history_path"] == "render_style_export"
    assert entry["meta"] == ".linkar/meta/render_style_export_001.json"
    assert not (outdir / ".linkar").exists()
    assert entry["state"] == "completed"


def test_project_run_replaces_existing_rendered_entry_for_render_mode_template(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    template = make_template(
        tmp_path / "templates",
        "render_then_run",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'done\n' > "${LINKAR_RESULTS_DIR}/done.txt"
""",
    )
    spec_path = template / "linkar_template.yaml"
    spec_path.write_text(spec_path.read_text().replace("mode: direct", "mode: render"))

    rendered = run_cli("render", str(template), cwd=project_dir)
    assert rendered.returncode == 0, rendered.stderr

    executed = run_cli("run", str(template), cwd=project_dir)
    assert executed.returncode == 0, executed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert len(project["templates"]) == 1
    entry = project["templates"][0]
    assert entry["id"] == "render_then_run"
    assert entry["state"] == "completed"
    assert (project_dir / entry["path"] / "results" / "done.txt").read_text().strip() == "done"


def test_project_run_reuses_existing_rendered_bundle_without_refresh(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    template = make_template(
        tmp_path / "templates",
        "render_bundle_reuse",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'original\n' > "${LINKAR_RESULTS_DIR}/mode.txt"
""",
    )
    spec_path = template / "linkar_template.yaml"
    spec_path.write_text(spec_path.read_text().replace("mode: direct", "mode: render"))

    rendered = run_cli("render", str(template), cwd=project_dir)
    assert rendered.returncode == 0, rendered.stderr

    rendered_run_sh = project_dir / "render_bundle_reuse" / "run.sh"
    rendered_run_sh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf 'modified\\n' > \"${LINKAR_RESULTS_DIR}/mode.txt\"\n",
        encoding="utf-8",
    )
    rendered_run_sh.chmod(0o755)

    executed = run_cli("run", str(template), cwd=project_dir)
    assert executed.returncode == 0, executed.stderr
    assert (project_dir / "render_bundle_reuse" / "results" / "mode.txt").read_text().strip() == "modified"


def test_project_run_refresh_rerenders_rendered_bundle(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    template = make_template(
        tmp_path / "templates",
        "render_bundle_refresh",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'original\n' > "${LINKAR_RESULTS_DIR}/mode.txt"
""",
    )
    spec_path = template / "linkar_template.yaml"
    spec_path.write_text(spec_path.read_text().replace("mode: direct", "mode: render"))

    rendered = run_cli("render", str(template), cwd=project_dir)
    assert rendered.returncode == 0, rendered.stderr

    rendered_run_sh = project_dir / "render_bundle_refresh" / "run.sh"
    rendered_run_sh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf 'modified\\n' > \"${LINKAR_RESULTS_DIR}/mode.txt\"\n",
        encoding="utf-8",
    )
    rendered_run_sh.chmod(0o755)

    executed = run_cli("run", str(template), "--refresh", cwd=project_dir)
    assert executed.returncode == 0, executed.stderr
    assert (project_dir / "render_bundle_refresh" / "results" / "mode.txt").read_text().strip() == "original"


def test_project_run_warns_about_stale_duplicate_render_entries(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    template = make_template(
        tmp_path / "templates",
        "render_bundle_warn",
        "",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'done\n' > "${LINKAR_RESULTS_DIR}/mode.txt"
""",
    )
    spec_path = template / "linkar_template.yaml"
    spec_path.write_text(spec_path.read_text().replace("mode: direct", "mode: render"))

    rendered = run_cli("render", str(template), cwd=project_dir)
    assert rendered.returncode == 0, rendered.stderr

    project_file = project_dir / "project.yaml"
    project_data = yaml.safe_load(project_file.read_text())
    project_data["templates"].insert(
        0,
        {
            "id": "render_bundle_warn",
            "instance_id": "render_bundle_warn_000",
            "path": "render_bundle_warn",
            "history_path": ".linkar/runs/render_bundle_warn_000",
            "meta": ".linkar/runs/render_bundle_warn_000/.linkar/meta.json",
            "state": "completed",
        },
    )
    project_file.write_text(yaml.safe_dump(project_data, sort_keys=False), encoding="utf-8")
    (project_dir / ".linkar" / "runs" / "render_bundle_warn_000" / ".linkar").mkdir(parents=True)

    executed = run_cli("run", str(template), cwd=project_dir)
    assert executed.returncode == 0, executed.stderr
    assert "Older project entries still reference the same visible path" in executed.stderr
    assert "linkar project prune --template render_bundle_warn" in executed.stderr


def test_bare_template_name_prefers_pack_template_over_visible_project_dir(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    pack_root = tmp_path / "pack"
    template_dir = pack_root / "templates" / "export"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: export",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "outputs:",
                "  results_dir: {}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (template_dir / "run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf 'pack-template\\n' > \"${LINKAR_RESULTS_DIR}/origin.txt\"\n",
        encoding="utf-8",
    )
    (template_dir / "run.sh").chmod(0o755)

    add_pack = run_cli("pack", "add", str(pack_root), "--id", "pack", cwd=project_dir)
    assert add_pack.returncode == 0, add_pack.stderr

    visible_dir = project_dir / "export"
    visible_dir.mkdir()
    (visible_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: export",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "outputs:",
                "  results_dir: {}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (visible_dir / "run.sh").write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf 'visible-dir-template\\n' > \"${LINKAR_RESULTS_DIR}/origin.txt\"\n",
        encoding="utf-8",
    )
    (visible_dir / "run.sh").chmod(0o755)

    completed = run_cli("run", "export", cwd=project_dir)
    assert completed.returncode == 0, completed.stderr
    assert (project_dir / "export" / "results" / "origin.txt").read_text().strip() == "pack-template"


def test_local_templates_can_chain_without_pack(tmp_path: Path) -> None:
    project_dir = tmp_path / "study"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    producer = make_template(
        tmp_path / "templates",
        "produce_fastq",
        "  sample_name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p "${LINKAR_RESULTS_DIR}/fastq"
printf '%s\n' "${SAMPLE_NAME}" > "${LINKAR_RESULTS_DIR}/fastq/sample.txt"
""",
    )
    consumer = make_template(
        tmp_path / "templates",
        "consume_fastq",
        "  results_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
test -f "${RESULTS_DIR}/fastq/sample.txt"
cp "${RESULTS_DIR}/fastq/sample.txt" "${LINKAR_RESULTS_DIR}/consumed.txt"
""",
    )

    produce = run_cli(
        "run",
        str(producer),
        "--param",
        "sample_name=S1",
        cwd=project_dir,
    )
    assert produce.returncode == 0, produce.stderr

    consume = run_cli("run", str(consumer), cwd=project_dir)
    assert consume.returncode == 0, consume.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert [entry["id"] for entry in project["templates"]] == ["produce_fastq", "consume_fastq"]
    consumed = project_dir / project["templates"][1]["path"] / "results" / "consumed.txt"
    assert consumed.read_text().strip() == "S1"

    consume_meta = json.loads((project_dir / project["templates"][1]["meta"]).read_text())
    assert consume_meta["param_provenance"]["results_dir"]["source"] == "project"


def test_ephemeral_run_uses_linkar_runs(tmp_path: Path) -> None:
    completed = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Ephemeral",
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    assert outdir.parent.name == "runs"
    assert outdir.parent.parent.name == ".linkar"
    assert (outdir / "results" / "greeting.txt").read_text().strip() == "Hello, Ephemeral"


def test_pixi_echo_can_run_as_real_template(tmp_path: Path) -> None:
    completed = run_cli(
        "run",
        "pixi_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=PixiRuntime",
        cwd=tmp_path,
    )
    skip_if_known_pixi_runtime_panic(completed)
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    assert (outdir / "pixi.toml").is_file()
    assert (outdir / "write_greeting.py").is_file()
    assert (outdir / "greeting.txt").read_text().strip() == "Hello from pixi, PixiRuntime"


def test_pixi_pytest_can_run_as_real_template(tmp_path: Path) -> None:
    completed = run_cli(
        "run",
        "pixi_pytest",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=PytestRuntime",
        cwd=tmp_path,
    )
    skip_if_known_pixi_runtime_panic(completed)
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    assert (outdir / "pixi.toml").is_file()
    assert (outdir / "test_greeting.py").is_file()
    report_text = (outdir / "pytest-report.xml").read_text()
    assert 'tests="1"' in report_text
    assert 'failures="0"' in report_text


def test_basic_example_templates_are_valid(tmp_path: Path) -> None:
    pack_root = ROOT / "examples" / "packs" / "basic"

    for template_id in [
        "simple_echo",
        "simple_file_input",
        "simple_boolean_flag",
        "download_test_data",
        "fastq_stats",
        "pixi_echo",
        "pixi_pytest",
    ]:
        completed = run_cli("test", template_id, "--pack", str(pack_root), cwd=tmp_path)
        assert completed.returncode == 0, completed.stderr


def test_chaining_example_pack_can_resolve_default_binding(tmp_path: Path) -> None:
    pack_root = ROOT / "examples" / "packs" / "chaining"
    project_dir = tmp_path / "project"

    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    added = run_cli("pack", "add", str(pack_root), "--id", "chaining", "--binding", "default", cwd=project_dir)
    assert added.returncode == 0, added.stderr

    produce = run_cli("run", "produce_message", "--message", "hello chain", cwd=project_dir)
    assert produce.returncode == 0, produce.stderr

    consume = run_cli("run", "consume_message", cwd=project_dir)
    assert consume.returncode == 0, consume.stderr

    outdir = Path(consume.stdout.strip())
    assert (outdir / "results" / "consumed.txt").read_text().strip() == "consumed: hello chain"


def test_pack_management_examples_follow_active_pack_selection(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    pack_one = ROOT / "examples" / "packs" / "pack_management" / "pack_one"
    pack_two = ROOT / "examples" / "packs" / "pack_management" / "pack_two"

    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr
    assert run_cli("pack", "add", str(pack_one), "--id", "pack_one", cwd=project_dir).returncode == 0
    assert run_cli("pack", "add", str(pack_two), "--id", "pack_two", "--activate", cwd=project_dir).returncode == 0

    completed = run_cli("run", "dup", "--name", "Example", cwd=project_dir)
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    assert (outdir / "results" / "out.txt").read_text().strip() == "pack two: Example"


def test_project_pack_configuration_is_used_for_template_lookup(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    hello_template = ROOT / "examples" / "packs" / "basic" / "templates" / "simple_echo"
    target_template = pack_root / "templates" / "simple_echo"
    shutil.copytree(hello_template, target_template)

    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root)}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    completed = run_cli(
        "run",
        "simple_echo",
        "--name",
        "ConfiguredPack",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    indexed = yaml.safe_load(project_file.read_text())
    assert indexed["templates"][0]["id"] == "simple_echo"
    assert indexed["templates"][0]["pack"]["id"] == "pack"


def test_global_pack_configuration_is_used_for_template_lookup(tmp_path: Path) -> None:
    home = tmp_path / "home"
    env = {"LINKAR_HOME": str(home)}
    pack_root = tmp_path / "pack"
    hello_template = ROOT / "examples" / "packs" / "basic" / "templates" / "simple_echo"
    target_template = pack_root / "templates" / "simple_echo"
    shutil.copytree(hello_template, target_template)

    added = run_cli("config", "pack", "add", str(pack_root), "--id", "global_pack", cwd=tmp_path, env_extra=env)
    assert added.returncode == 0, added.stderr

    completed = run_cli("run", "simple_echo", "--name", "GlobalPack", cwd=tmp_path, env_extra=env)
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    assert (outdir / "results" / "greeting.txt").read_text().strip() == "Hello, GlobalPack"


def test_project_pack_takes_precedence_over_global_pack(tmp_path: Path) -> None:
    home = tmp_path / "home"
    env = {"LINKAR_HOME": str(home)}
    global_pack = tmp_path / "global_pack"
    project_pack = tmp_path / "project_pack"
    make_template(
        global_pack / "templates",
        "dup",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'global %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/out.txt"
""",
    )
    make_template(
        project_pack / "templates",
        "dup",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'project %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/out.txt"
""",
    )

    added = run_cli("config", "pack", "add", str(global_pack), "--id", "global_pack", cwd=tmp_path, env_extra=env)
    assert added.returncode == 0, added.stderr

    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path, env_extra=env)
    assert init.returncode == 0, init.stderr
    assert run_cli("pack", "add", str(project_pack), "--id", "project_pack", cwd=project_dir, env_extra=env).returncode == 0

    completed = run_cli("run", "dup", "--name", "Chosen", cwd=project_dir, env_extra=env)
    assert completed.returncode == 0, completed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    outdir = project_dir / project["templates"][0]["path"]
    assert (outdir / "results" / "out.txt").read_text().strip() == "project Chosen"
    assert project["templates"][0]["pack"]["id"] == "project_pack"


def test_active_pack_resolves_duplicate_template_ids(tmp_path: Path) -> None:
    pack_one = tmp_path / "pack_one"
    pack_two = tmp_path / "pack_two"
    make_template(
        pack_one / "templates",
        "dup",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'one %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/out.txt"
""",
    )
    make_template(
        pack_two / "templates",
        "dup",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'two %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/out.txt"
""",
    )

    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr
    assert run_cli("pack", "add", str(pack_one), "--id", "pack_one", cwd=project_dir).returncode == 0
    assert run_cli("pack", "add", str(pack_two), "--id", "pack_two", "--activate", cwd=project_dir).returncode == 0

    completed = run_cli("run", "dup", "--name", "Linkar", cwd=project_dir)
    assert completed.returncode == 0, completed.stderr

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    outdir = project_dir / project["templates"][0]["path"]
    assert (outdir / "results" / "out.txt").read_text().strip() == "two Linkar"
    assert project["templates"][0]["pack"]["id"] == "pack_two"


def test_dynamic_template_help_exposes_template_specific_options(tmp_path: Path, help_environment: bool) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "fastqc",
        "  input:\n    type: path\n    required: true\n  threads:\n    type: int\n    default: 4",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${INPUT}" > "${LINKAR_RESULTS_DIR}/input.txt"
printf '%s\n' "${THREADS}" > "${LINKAR_RESULTS_DIR}/threads.txt"
""",
    )
    project_dir = tmp_path / "project"
    init = run_help_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root)}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    completed = run_help_cli("run", "fastqc", "--help", cwd=project_dir, expect_color=help_environment)
    assert completed.returncode == 0, completed.stderr
    assert "--input" in completed.stdout
    assert "PATH" in completed.stdout
    assert "--threads" in completed.stdout
    assert "INT" in completed.stdout
    assert "╭─ Options" in completed.stdout


def test_help_for_param_includes_description_text() -> None:
    help_text = help_for_param(
        "input_h5ad",
        {
            "type": "path",
            "description": "Preferred input for an existing AnnData file.",
        },
    )
    assert help_text == "input_h5ad (type: path)\nPreferred input for an existing AnnData file."


def test_template_flag_param_accepts_bare_option(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "flag_demo",
        "  prepare:\n    type: flag\n    default: false\n    description: Prepare without submitting.",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${PREPARE}" > "${LINKAR_RESULTS_DIR}/prepare.txt"
        """,
    )
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr
    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root)}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    completed = run_cli(
        "run",
        "flag_demo",
        "--prepare",
        cwd=project_dir,
    )

    assert completed.returncode == 0, completed.stderr
    outdir = Path(completed.stdout.strip())
    assert (outdir / "results" / "prepare.txt").read_text().strip() == "true"

    follow_up = run_cli("run", "flag_demo", cwd=project_dir)
    assert follow_up.returncode == 0, follow_up.stderr
    assert Path(follow_up.stdout.strip()) == outdir
    assert (outdir / "results" / "prepare.txt").read_text().strip() == "false"

    help_result = run_cli("run", "flag_demo", "--help", cwd=project_dir)
    assert help_result.returncode == 0, help_result.stderr
    assert "--prepare" in help_result.stdout
    assert "Prepare without submitting." in help_result.stdout
    assert "type: flag" not in help_result.stdout
    assert "FLAG" not in help_result.stdout


def test_dynamic_render_help_includes_template_param_descriptions(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "prep_help",
        (
            "  input_h5ad:\n"
            "    type: path\n"
            "    description: Preferred input for an existing AnnData file.\n"
            "  organism:\n"
            "    type: str\n"
            "    description: Required organism alias such as human or mouse.\n"
        ),
        """#!/usr/bin/env bash
set -euo pipefail
printf 'rendered\n' > "${LINKAR_RESULTS_DIR}/rendered.txt"
""",
        run_mode="render",
    )
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root)}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    completed = run_cli("render", "prep_help", "--help", cwd=project_dir)
    assert completed.returncode == 0, completed.stderr
    assert "--input-h5ad" in completed.stdout
    assert "--organism" in completed.stdout
    assert "Options" in completed.stdout


def test_template_test_command_runs_template_local_test_script(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "self_tested",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/name.txt"
""",
    )
    testdata = template / "testdata"
    testdata.mkdir()
    (testdata / "fixture.txt").write_text("fixture")
    test_script = template / "test.sh"
    test_script.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
test -d "${LINKAR_TEST_DIR}"
echo isolated-log
test -d "${LINKAR_RESULTS_DIR}"
test -d "${LINKAR_TESTDATA_DIR}"
cp "${LINKAR_TESTDATA_DIR}/fixture.txt" "${LINKAR_RESULTS_DIR}/copied.txt"
"""
    )
    test_script.chmod(0o755)

    completed = run_cli("test", str(template), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr
    workspace = Path(completed.stdout.strip())
    assert (workspace / "results" / "copied.txt").read_text().strip() == "fixture"
    assert not (template / ".linkar").exists()
    assert "isolated-log" in (workspace / ".linkar/logs/stdout.log").read_text()
    runtime = json.loads((workspace / ".linkar" / "runtime.json").read_text())
    assert runtime["success"] is True

    completed_json = run_cli("test", str(template), "--format", "json", cwd=tmp_path)
    assert completed_json.returncode == 0, completed_json.stderr
    test_payload = json.loads(completed_json.stdout)
    assert test_payload["kind"] == "test_submission"
    assert Path(test_payload["outdir"]).exists()


def test_template_test_command_can_resolve_template_from_pack(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    template = make_template(
        pack_root / "templates",
        "pack_tested",
        "  value:\n    type: str\n    default: ok",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${VALUE}" > "${LINKAR_RESULTS_DIR}/value.txt"
""",
    )
    test_script = template / "test.sh"
    test_script.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf 'pack test\n' > "${LINKAR_RESULTS_DIR}/result.txt"
"""
    )
    test_script.chmod(0o755)

    completed = run_cli("test", "pack_tested", "--pack", str(pack_root), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert Path(completed.stdout.strip()).exists()


def test_template_test_command_fails_cleanly_without_test_script(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "missing_test",
        "  value:\n    type: str\n    default: ok",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${VALUE}" > "${LINKAR_RESULTS_DIR}/value.txt"
""",
    )

    completed = run_cli("test", str(template), cwd=tmp_path)
    assert completed.returncode == 1
    assert "test.sh or test.py not found" in completed.stderr


def test_template_test_command_supports_python_entrypoint(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "python_tested",
        "  value:\n    type: str\n    default: ok",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${VALUE}" > "${LINKAR_RESULTS_DIR}/value.txt"
""",
    )
    test_python = template / "test.py"
    test_python.write_text(
        """from __future__ import annotations

import os
import subprocess
from pathlib import Path

os.environ.setdefault("VALUE", "ok")
os.environ.setdefault("LINKAR_RESULTS_DIR", "./.tmp-test/results")
Path(os.environ["LINKAR_RESULTS_DIR"]).mkdir(parents=True, exist_ok=True)
subprocess.run(["./run.sh"], check=True)
results_dir = Path(os.environ["LINKAR_RESULTS_DIR"])
assert (results_dir / "value.txt").read_text().strip() == "ok"
"""
    )

    completed = run_cli("test", str(template), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr
    assert Path(completed.stdout.strip()).exists()


def test_template_test_command_uses_locked_pixi_environment_for_python(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "pixi_python_tested",
        "  value:\n    type: str\n    default: ok",
        """#!/usr/bin/env bash
set -euo pipefail
""",
    )
    (template / "pixi.toml").write_text("[workspace]\nname = 'pixi-python-tested'\n")
    (template / "test.py").write_text("print('tested through pixi')\n")
    pixi_args = tmp_path / "pixi-args.txt"
    fake_pixi = tmp_path / "pixi"
    fake_pixi.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$@" > "${PIXI_ARGS_FILE}"
while [[ "$1" != "python" ]]; do shift; done
shift
exec python "$@"
"""
    )
    fake_pixi.chmod(0o755)

    completed = run_cli(
        "test",
        str(template),
        cwd=tmp_path,
        env_extra={"PIXI_EXE": str(fake_pixi), "PIXI_ARGS_FILE": str(pixi_args)},
    )
    assert completed.returncode == 0, completed.stderr
    args = pixi_args.read_text().splitlines()
    assert args[:4] == ["run", "--locked", "--manifest-path", str(template / "pixi.toml")]
    assert args[4] == "python"
    assert args[5] == str(template / "test.py")


def test_template_test_command_rejects_multiple_test_entrypoints(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "confused_test",
        "  value:\n    type: str\n    default: ok",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${VALUE}" > "${LINKAR_RESULTS_DIR}/value.txt"
""",
    )
    test_shell = template / "test.sh"
    test_shell.write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    test_shell.chmod(0o755)
    (template / "test.py").write_text("print('noop')\n")

    completed = run_cli("test", str(template), cwd=tmp_path)
    assert completed.returncode == 1
    assert "Both test.sh and test.py exist" in completed.stderr


def test_multiple_pack_flags_are_searched_in_order(tmp_path: Path) -> None:
    pack_one = tmp_path / "pack_one"
    pack_two = tmp_path / "pack_two"
    make_template(
        pack_two / "templates",
        "wave",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'Wave, %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/wave.txt"
""",
    )
    pack_one.mkdir(parents=True)

    completed = run_cli(
        "run",
        "wave",
        "--pack",
        str(pack_one),
        "--pack",
        str(pack_two),
        "--param",
        "name=Linkar",
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    outdir = Path(completed.stdout.strip())
    assert (outdir / "results" / "wave.txt").read_text().strip() == "Wave, Linkar"


def test_ambiguous_template_ids_across_packs_fail_clearly(tmp_path: Path) -> None:
    pack_one = tmp_path / "pack_one"
    pack_two = tmp_path / "pack_two"
    make_template(
        pack_one / "templates",
        "dup",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'one %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/out.txt"
""",
    )
    make_template(
        pack_two / "templates",
        "dup",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'two %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/out.txt"
""",
    )

    completed = run_cli(
        "run",
        "dup",
        "--pack",
        str(pack_one),
        "--pack",
        str(pack_two),
        "--param",
        "name=Linkar",
        cwd=tmp_path,
    )
    assert completed.returncode == 1
    assert "ambiguous across packs" in completed.stderr
    assert "Use --pack REF" in completed.stderr


def test_missing_template_suggests_pack_or_path_resolution(tmp_path: Path) -> None:
    completed = run_cli("run", "missing_template", cwd=tmp_path)

    assert completed.returncode == 1
    assert "Template not found: missing_template" in completed.stderr
    assert "explicit template path" in completed.stderr
    assert "linkar pack add REF" in completed.stderr


def test_missing_required_param_suggests_cli_binding_or_default(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "needs_name",
        "  sample_name:\n    type: str\n    required: true",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )

    completed = run_cli("run", str(template), cwd=tmp_path)

    assert completed.returncode == 1
    assert "Missing required param: sample_name" in completed.stderr
    assert "--sample-name VALUE" in completed.stderr
    assert "--param sample_name=VALUE" in completed.stderr
    assert "define a default in linkar_template.yaml" in completed.stderr


def test_binding_function_failures_surface_as_linkar_errors(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "needs_binding",
        "  samplesheet:\n    type: path\n    required: true",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    make_binding(
        pack_root,
        "needs_binding",
        "      samplesheet:\n        function: fail_samplesheet",
        function_name="fail_samplesheet",
        function_body="""def resolve(ctx):\n    raise RuntimeError('samplesheet could not be generated because no demultiplex demux_fastq_files output was found in the current project')\n""",
    )

    completed = run_cli(
        "run",
        "needs_binding",
        "--pack",
        str(pack_root),
        "--binding",
        "default",
        cwd=tmp_path,
    )

    assert completed.returncode == 1
    assert "Binding function failed for 'needs_binding.samplesheet'" in completed.stderr
    assert "no demultiplex demux_fastq_files output was found in the current project" in completed.stderr
    assert "Traceback" not in completed.stderr


def test_render_shows_structured_binding_warnings(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    template = make_template(
        pack_root / "templates",
        "warns_on_render",
        "  genome:\n    type: str\n    required: true",
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf '%s\\n' \"${GENOME}\" > \"${LINKAR_RESULTS_DIR}/genome.txt\"\n",
    )
    template_yaml = template / "linkar_template.yaml"
    template_yaml.write_text(
        template_yaml.read_text().replace("  entry: run.sh\n  mode: direct", "  command: >-\n    printf '%s\\n' \"${GENOME}\" > \"${LINKAR_RESULTS_DIR}/genome.txt\"\n  mode: render")
    )
    make_binding(
        pack_root,
        "warns_on_render",
        "      genome:\n        function: derive_genome",
        function_name="derive_genome",
        function_body=(
            "def resolve(ctx):\n"
            "    ctx.warn(\n"
            "        \"Could not derive genome from metadata.\",\n"
            "        action=\"Edit run.sh before execution.\",\n"
            "        fallback=\"__EDIT_ME_GENOME__\",\n"
            "    )\n"
            "    return '__EDIT_ME_GENOME__'\n"
        ),
    )

    completed = run_cli(
        "render",
        "warns_on_render",
        "--pack",
        str(pack_root),
        "--binding",
        "default",
        "--outdir",
        str(tmp_path / "rendered"),
        cwd=tmp_path,
    )

    assert completed.returncode == 0, completed.stderr
    assert "Could not derive genome from metadata." in completed.stderr
    assert "__EDIT_ME_GENOME__" in completed.stderr
    assert "Edit run.sh before execution." in completed.stderr
    meta = json.loads((tmp_path / "rendered" / ".linkar" / "meta.json").read_text())
    assert meta["warnings"] == [
        {
            "template": "warns_on_render",
            "param": "genome",
            "message": "Could not derive genome from metadata.",
            "action": "Edit run.sh before execution.",
            "fallback": "__EDIT_ME_GENOME__",
        }
    ]


def test_failed_run_writes_runtime_diagnostics(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "always_fails",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
echo "boom" >&2
exit 7
""",
    )

    completed = run_cli("run", str(template), "--param", "name=x", cwd=tmp_path)
    assert completed.returncode == 1
    assert "runtime.json" in completed.stderr

    runs_root = tmp_path / ".linkar" / "runs"
    run_dirs = list(runs_root.iterdir())
    assert len(run_dirs) == 1
    runtime = json.loads((run_dirs[0] / ".linkar" / "runtime.json").read_text())
    assert runtime["returncode"] == 7
    assert runtime["success"] is False
    assert "boom" in runtime["stderr"]


def test_pack_default_binding_can_resolve_param_from_named_output(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "produce_data",
        "  sample_name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p "${LINKAR_RESULTS_DIR}/dataset"
printf '%s\n' "${SAMPLE_NAME}" > "${LINKAR_RESULTS_DIR}/dataset/sample.txt"
""",
    )
    make_template(
        pack_root / "templates",
        "consume_data",
        "  source_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
cp "${SOURCE_DIR}/dataset/sample.txt" "${LINKAR_RESULTS_DIR}/consumed.txt"
""",
    )
    make_binding(
        pack_root,
        "consume_data",
        "      source_dir:\n        template: produce_data\n        output: results_dir",
    )

    project_dir = tmp_path / "study"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root), "binding": "default"}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    produce = run_cli(
        "run",
        "produce_data",
        "--sample-name",
        "S1",
        cwd=project_dir,
    )
    assert produce.returncode == 0, produce.stderr

    consume = run_cli("run", "consume_data", cwd=project_dir)
    assert consume.returncode == 0, consume.stderr
    outdir = Path(consume.stdout.strip())
    assert (outdir / "results" / "consumed.txt").read_text().strip() == "S1"
    meta = load_project_run_meta(project_dir)
    assert meta["param_provenance"]["source_dir"]["source"] == "binding"
    assert meta["param_provenance"]["source_dir"]["binding_source"] == "output"
    assert meta["param_provenance"]["source_dir"]["template"] == "produce_data"
    assert meta["param_provenance"]["source_dir"]["output"] == "results_dir"
    assert meta["pack"]["ref"] == str(pack_root.resolve())
    assert meta["binding"]["ref"] == "default"


def test_binding_output_rule_can_target_specific_template_id(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "produce_alpha",
        "  message:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${MESSAGE}" > "${LINKAR_RESULTS_DIR}/message.txt"
""",
    )
    make_template(
        pack_root / "templates",
        "produce_beta",
        "  message:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${MESSAGE}" > "${LINKAR_RESULTS_DIR}/message.txt"
""",
    )
    make_template(
        pack_root / "templates",
        "consume_selected",
        "  results_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
cp "${RESULTS_DIR}/message.txt" "${LINKAR_RESULTS_DIR}/selected.txt"
""",
    )
    make_binding(
        pack_root,
        "consume_selected",
        "      results_dir:\n        template: produce_alpha\n        output: results_dir",
    )

    project_dir = tmp_path / "study"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root), "binding": "default"}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    alpha = run_cli("run", "produce_alpha", "--message", "ALPHA", cwd=project_dir)
    assert alpha.returncode == 0, alpha.stderr
    beta = run_cli("run", "produce_beta", "--message", "BETA", cwd=project_dir)
    assert beta.returncode == 0, beta.stderr

    consume = run_cli("run", "consume_selected", cwd=project_dir)
    assert consume.returncode == 0, consume.stderr
    outdir = Path(consume.stdout.strip())
    assert (outdir / "results" / "selected.txt").read_text().strip() == "ALPHA"


def test_ad_hoc_binding_override_can_use_external_function(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "consume_literal",
        "  source_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
cp "${SOURCE_DIR}/sample.txt" "${LINKAR_RESULTS_DIR}/copied.txt"
""",
    )
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    (source_dir / "sample.txt").write_text("BOUND")
    binding_root = make_binding(
        tmp_path / "binding",
        "consume_literal",
        "      source_dir:\n        function: pick_source",
        function_name="pick_source",
        function_body=f"""from pathlib import Path

def resolve(ctx):
    return str(Path({str(source_dir)!r}).resolve())
""",
    )

    completed = run_cli(
        "run",
        "consume_literal",
        "--pack",
        str(pack_root),
        "--binding",
        str(binding_root),
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    outdir = Path(completed.stdout.strip())
    assert (outdir / "results" / "copied.txt").read_text().strip() == "BOUND"
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text())
    assert meta["param_provenance"]["source_dir"]["binding_source"] == "function"
    assert meta["binding"]["ref"] == str(binding_root.resolve())


def test_project_binding_choice_overrides_pack_default(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "consume_override",
        "  source_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
cp "${SOURCE_DIR}/sample.txt" "${LINKAR_RESULTS_DIR}/override.txt"
""",
    )
    make_binding(
        pack_root,
        "consume_override",
        "      source_dir:\n        value: /definitely/missing",
    )
    source_dir = tmp_path / "real_source"
    source_dir.mkdir()
    (source_dir / "sample.txt").write_text("OVERRIDE")
    override_binding = make_binding(
        tmp_path / "override_binding",
        "consume_override",
        f"      source_dir:\n        value: {str(source_dir)!r}",
    )

    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root), "binding": str(override_binding)}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    completed = run_cli("run", "consume_override", cwd=project_dir)
    assert completed.returncode == 0, completed.stderr
    outdir = Path(completed.stdout.strip())
    assert (outdir / "results" / "override.txt").read_text().strip() == "OVERRIDE"
    meta = load_project_run_meta(project_dir)
    assert meta["param_provenance"]["source_dir"]["binding_source"] == "value"
    assert meta["binding"]["ref"] == str(override_binding.resolve())


def test_default_parameter_provenance_is_recorded(tmp_path: Path) -> None:
    template = make_template(
        tmp_path / "templates",
        "with_default",
        "  greeting:\n    type: str\n    default: hi",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${GREETING}" > "${LINKAR_RESULTS_DIR}/greeting.txt"
""",
    )

    completed = run_cli("run", str(template), cwd=tmp_path)
    assert completed.returncode == 0, completed.stderr
    outdir = Path(completed.stdout.strip())
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text())
    assert meta["params"]["greeting"] == "hi"
    assert meta["param_provenance"]["greeting"]["source"] == "default"


def test_git_pack_reference_is_cached_and_revision_is_recorded(tmp_path: Path) -> None:
    pack_root = tmp_path / "remote_pack"
    make_template(
        pack_root / "templates",
        "git_wave",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'Git wave, %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/wave.txt"
""",
    )
    git_url = f"git+{create_git_repo(pack_root)}"
    linkar_home = tmp_path / "linkar_home"
    linkar_home.mkdir()

    completed = run_cli(
        "run",
        "git_wave",
        "--pack",
        git_url,
        "--param",
        "name=Linkar",
        cwd=tmp_path,
        env_extra={"LINKAR_HOME": str(linkar_home)},
    )
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text())
    assert meta["pack"]["ref"] == git_url
    assert meta["pack"]["revision"]
    cache_root = linkar_home / "assets"
    assert cache_root.exists()


def test_global_git_pack_update_fast_forwards_cached_pack(tmp_path: Path) -> None:
    pack_root = tmp_path / "remote_pack"
    template = make_template(
        pack_root / "templates",
        "git_wave",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'Git wave, %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/wave.txt"
""",
    )
    git_url = f"git+{create_git_repo(pack_root)}"
    linkar_home = tmp_path / "linkar_home_update"
    linkar_home.mkdir()
    env = {"LINKAR_HOME": str(linkar_home)}

    added = run_cli("config", "pack", "add", git_url, "--id", "remote", cwd=tmp_path, env_extra=env)
    assert added.returncode == 0, added.stderr
    before = run_cli("config", "pack", "list", "--format", "yaml", cwd=tmp_path, env_extra=env)
    assert before.returncode == 0, before.stderr
    before_revision = yaml.safe_load(before.stdout)[0]["revision"]

    template_yaml = template / "linkar_template.yaml"
    template_yaml.write_text(template_yaml.read_text().replace("git_wave", "git_wave"))
    (pack_root / "README.md").write_text("updated\n")
    run_git("add", ".", cwd=pack_root)
    run_git("commit", "-m", "update pack", cwd=pack_root)

    updated = run_cli("config", "pack", "update", "remote", "--format", "yaml", cwd=tmp_path, env_extra=env)
    assert updated.returncode == 0, updated.stderr
    result = yaml.safe_load(updated.stdout)[0]
    assert result["id"] == "remote"
    assert result["action"] == "updated"
    assert result["before"] == before_revision
    assert result["after"] != before_revision


def test_project_git_pack_update_fast_forwards_cached_pack(tmp_path: Path) -> None:
    pack_root = tmp_path / "remote_project_pack"
    make_template(
        pack_root / "templates",
        "git_project_wave",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'Project wave, %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/wave.txt"
""",
    )
    git_url = f"git+{create_git_repo(pack_root)}"
    linkar_home = tmp_path / "linkar_home_project_update"
    linkar_home.mkdir()
    env = {"LINKAR_HOME": str(linkar_home)}
    project_dir = tmp_path / "project"

    init = run_cli("project", "init", str(project_dir), cwd=tmp_path, env_extra=env)
    assert init.returncode == 0, init.stderr
    added = run_cli("pack", "add", git_url, "--id", "remote_project", cwd=project_dir, env_extra=env)
    assert added.returncode == 0, added.stderr
    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project_data["packs"][0]["revision"]
    before = run_cli("pack", "list", "--format", "yaml", cwd=project_dir, env_extra=env)
    assert before.returncode == 0, before.stderr
    before_revision = yaml.safe_load(before.stdout)[0]["revision"]

    (pack_root / "README.md").write_text("project update\n")
    run_git("add", ".", cwd=pack_root)
    run_git("commit", "-m", "update project pack", cwd=pack_root)

    updated = run_cli("pack", "update", "remote_project", "--format", "yaml", cwd=project_dir, env_extra=env)
    assert updated.returncode == 0, updated.stderr
    result = yaml.safe_load(updated.stdout)[0]
    assert result["id"] == "remote_project"
    assert result["action"] == "updated"
    assert result["before"] == before_revision
    assert result["after"] != before_revision
    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project_data["packs"][0]["revision"] == result["after"]


def test_project_git_pack_revision_lock_controls_template_resolution(tmp_path: Path) -> None:
    pack_root = tmp_path / "remote_project_lock_pack"
    template = make_template(
        pack_root / "templates",
        "git_locked_wave",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'Locked v1, %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/wave.txt"
""",
        version="1.2.3",
    )
    git_url = f"git+{create_git_repo(pack_root)}"
    linkar_home = tmp_path / "linkar_home_project_lock"
    linkar_home.mkdir()
    env = {"LINKAR_HOME": str(linkar_home)}
    project_dir = tmp_path / "project"

    init = run_cli("project", "init", str(project_dir), cwd=tmp_path, env_extra=env)
    assert init.returncode == 0, init.stderr
    added = run_cli("pack", "add", git_url, "--id", "locked", cwd=project_dir, env_extra=env)
    assert added.returncode == 0, added.stderr
    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    locked_revision = project_data["packs"][0]["revision"]
    assert locked_revision

    first_outdir = tmp_path / "first"
    first = run_cli(
        "run",
        "git_locked_wave",
        "--param",
        "name=Linkar",
        "--outdir",
        str(first_outdir),
        cwd=project_dir,
        env_extra=env,
    )
    assert first.returncode == 0, first.stderr
    assert (first_outdir / "results" / "wave.txt").read_text() == "Locked v1, Linkar\n"

    run_script = template / "run.sh"
    run_script.write_text(run_script.read_text().replace("Locked v1", "Locked v2"))
    template_yaml = template / "linkar_template.yaml"
    template_yaml.write_text(template_yaml.read_text().replace("version: 1.2.3", "version: 1.2.4"))
    make_template(
        pack_root / "templates",
        "git_locked_new",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'New, %s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/new.txt"
""",
        version="0.1.0",
    )
    run_git("add", ".", cwd=pack_root)
    run_git("commit", "-m", "update locked pack", cwd=pack_root)

    second_outdir = tmp_path / "second"
    second = run_cli(
        "run",
        "git_locked_wave",
        "--param",
        "name=Linkar",
        "--outdir",
        str(second_outdir),
        cwd=project_dir,
        env_extra=env,
    )
    assert second.returncode == 0, second.stderr
    assert "Pack update available: locked" in second.stderr
    assert "locked " in second.stderr
    assert "latest " in second.stderr
    assert "linkar pack update locked" in second.stderr
    assert (second_outdir / "results" / "wave.txt").read_text() == "Locked v1, Linkar\n"
    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project_data["packs"][0]["revision"] == locked_revision

    status = run_cli("pack", "status", "--check-remote", "--format", "yaml", cwd=project_dir, env_extra=env)
    assert status.returncode == 0, status.stderr
    status_payload = yaml.safe_load(status.stdout)
    assert status_payload[0]["id"] == "locked"
    assert status_payload[0]["status"] == "update_available"
    assert status_payload[0]["locked_revision"] == locked_revision
    assert status_payload[0]["source_revision"] != locked_revision
    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project_data["packs"][0]["revision"] == locked_revision

    status_with_templates = run_cli(
        "pack",
        "status",
        "--templates",
        "--check-remote",
        "--format",
        "yaml",
        cwd=project_dir,
        env_extra=env,
    )
    assert status_with_templates.returncode == 0, status_with_templates.stderr
    status_payload = yaml.safe_load(status_with_templates.stdout)
    assert status_payload[0]["status"] == "update_available"
    templates = {template["id"]: template for template in status_payload[0]["templates"]}
    assert templates["git_locked_wave"]["locked_version"] == "1.2.3"
    assert templates["git_locked_wave"]["latest_version"] == "1.2.4"
    assert templates["git_locked_wave"]["status"] == "changed"
    assert templates["git_locked_new"]["locked_version"] is None
    assert templates["git_locked_new"]["latest_version"] == "0.1.0"
    assert templates["git_locked_new"]["status"] == "added"

    updated = run_cli("pack", "update", "locked", "--format", "yaml", cwd=project_dir, env_extra=env)
    assert updated.returncode == 0, updated.stderr
    result = yaml.safe_load(updated.stdout)[0]
    assert result["after"] != locked_revision
    project_data = yaml.safe_load((project_dir / "project.yaml").read_text())
    assert project_data["packs"][0]["revision"] == result["after"]

    third_outdir = tmp_path / "third"
    third = run_cli(
        "run",
        "git_locked_wave",
        "--param",
        "name=Linkar",
        "--outdir",
        str(third_outdir),
        cwd=project_dir,
        env_extra=env,
    )
    assert third.returncode == 0, third.stderr
    assert "Pack update available" not in third.stderr
    assert (third_outdir / "results" / "wave.txt").read_text() == "Locked v2, Linkar\n"

    status = run_cli("pack", "status", "--format", "yaml", cwd=project_dir, env_extra=env)
    assert status.returncode == 0, status.stderr
    status_payload = yaml.safe_load(status.stdout)
    assert status_payload[0]["status"] == "current"


def test_git_binding_reference_can_be_loaded_from_cache(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "git_bound",
        "  source_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
cp "${SOURCE_DIR}/sample.txt" "${LINKAR_RESULTS_DIR}/copied.txt"
""",
    )
    source_dir = tmp_path / "git_source"
    source_dir.mkdir()
    (source_dir / "sample.txt").write_text("REMOTE")
    binding_root = make_binding(
        tmp_path / "remote_binding",
        "git_bound",
        "      source_dir:\n        function: locate_source",
        function_name="locate_source",
        function_body=f"""from pathlib import Path

def resolve(ctx):
    return str(Path({str(source_dir)!r}).resolve())
""",
    )
    git_url = f"git+{create_git_repo(binding_root)}"
    linkar_home = tmp_path / "linkar_home_binding"
    linkar_home.mkdir()

    completed = run_cli(
        "run",
        "git_bound",
        "--pack",
        str(pack_root),
        "--binding",
        git_url,
        cwd=tmp_path,
        env_extra={"LINKAR_HOME": str(linkar_home)},
    )
    assert completed.returncode == 0, completed.stderr
    outdir = Path(completed.stdout.strip())
    assert (outdir / "results" / "copied.txt").read_text().strip() == "REMOTE"
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text())
    assert meta["binding"]["ref"] == git_url


def test_project_runs_command_lists_indexed_runs(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    completed = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=ListRuns",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    runs = run_cli("project", "runs", cwd=project_dir)
    assert runs.returncode == 0, runs.stderr
    assert "simple_echo_001\tsimple_echo\t" in runs.stdout


def test_templates_command_lists_templates_from_configured_project_packs(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "listed_template",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/name.txt"
""",
        version="1.2.3",
        description="Template used for listing tests",
        outputs="  results_dir: {}\n  name_file: {}",
    )
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root)}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    completed = run_cli("templates", cwd=project_dir)
    assert completed.returncode == 0, completed.stderr
    assert f"PACK\t{pack_root.resolve()}" in completed.stdout
    assert "listed_template\tTemplate used for listing tests\tname\tresults_dir,name_file\t1.2.3" in completed.stdout

    templates_json = run_cli("templates", "--format", "json", cwd=project_dir)
    assert templates_json.returncode == 0, templates_json.stderr
    payload_json = json.loads(templates_json.stdout)
    assert payload_json[0]["id"] == "listed_template"
    assert payload_json[0]["version"] == "1.2.3"

    templates_yaml = run_cli("templates", "--format", "yaml", cwd=project_dir)
    assert templates_yaml.returncode == 0, templates_yaml.stderr
    payload_yaml = yaml.safe_load(templates_yaml.stdout)
    assert payload_yaml[0]["id"] == "listed_template"
    assert payload_yaml[0]["description"] == "Template used for listing tests"


def test_pack_list_commands_support_json_and_yaml_formats(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    pack_root = tmp_path / "izkf_pack"
    pack_root.mkdir()
    project_file = project_dir / "project.yaml"
    project_data = yaml.safe_load(project_file.read_text())
    project_data["active_pack"] = "izkf_pack"
    project_data["packs"] = [{"id": "izkf_pack", "ref": str(pack_root), "binding": "default"}]
    project_file.write_text(yaml.safe_dump(project_data, sort_keys=False))

    project_json = run_cli("pack", "list", "--format", "json", cwd=project_dir)
    assert project_json.returncode == 0, project_json.stderr
    project_payload = json.loads(project_json.stdout)
    assert project_payload[0]["id"] == "izkf_pack"
    assert project_payload[0]["binding"] == "default"

    project_yaml = run_cli("pack", "list", "--format", "yaml", cwd=project_dir)
    assert project_yaml.returncode == 0, project_yaml.stderr
    project_payload_yaml = yaml.safe_load(project_yaml.stdout)
    assert project_payload_yaml[0]["active"] is True

    env = {"LINKAR_HOME": str(tmp_path / "home")}
    configured = run_cli(
        "config",
        "pack",
        "add",
        str(pack_root),
        "--id",
        "izkf_pack",
        cwd=tmp_path,
        env_extra=env,
    )
    assert configured.returncode == 0, configured.stderr

    global_json = run_cli("config", "pack", "list", "--format", "json", cwd=tmp_path, env_extra=env)
    assert global_json.returncode == 0, global_json.stderr
    global_payload = json.loads(global_json.stdout)
    assert global_payload[0]["id"] == "izkf_pack"

    global_yaml = run_cli("config", "pack", "list", "--format", "yaml", cwd=tmp_path, env_extra=env)
    assert global_yaml.returncode == 0, global_yaml.stderr
    global_payload_yaml = yaml.safe_load(global_yaml.stdout)
    assert global_payload_yaml[0]["active"] is True


def test_run_metadata_collects_declared_outputs_from_default_results_subpaths(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "declared_outputs",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p "${LINKAR_RESULTS_DIR}/output" "${LINKAR_RESULTS_DIR}/reports"
printf '%s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/output/name.txt"
printf '<html>%s</html>\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/reports/report.html"
""",
        outputs="  results_dir: {}\n  output_dir: {}\n  report_html:\n    path: reports/report.html",
    )

    completed = run_cli(
        "run",
        "declared_outputs",
        "--pack",
        str(pack_root),
        "--param",
        "name=Linkar",
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text())
    assert meta["outputs"] == {
        "results_dir": str((outdir / "results").resolve()),
        "output_dir": str((outdir / "results" / "output").resolve()),
        "report_html": str((outdir / "results" / "reports" / "report.html").resolve()),
    }


def test_run_metadata_collects_declared_glob_outputs(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "glob_outputs",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p "${LINKAR_RESULTS_DIR}/fastqc"
printf '<html>%s-1</html>\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/fastqc/a_fastqc.html"
printf '<html>%s-2</html>\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/fastqc/b_fastqc.html"
""",
        outputs="  fastqc_reports:\n    glob: fastqc/*_fastqc.html",
    )

    completed = run_cli(
        "run",
        "glob_outputs",
        "--pack",
        str(pack_root),
        "--param",
        "name=Linkar",
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr

    outdir = Path(completed.stdout.strip())
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text())
    assert meta["outputs"] == {
        "fastqc_reports": [
            str((outdir / "results" / "fastqc" / "a_fastqc.html").resolve()),
            str((outdir / "results" / "fastqc" / "b_fastqc.html").resolve()),
        ]
    }


def test_project_binding_can_pass_glob_output_into_list_path_param(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    producer = make_template(
        tmp_path / "templates",
        "produce_reports",
        "  sample_name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p "${LINKAR_RESULTS_DIR}/fastqc"
printf '<html>%s-A</html>\n' "${SAMPLE_NAME}" > "${LINKAR_RESULTS_DIR}/fastqc/a_fastqc.html"
printf '<html>%s-B</html>\n' "${SAMPLE_NAME}" > "${LINKAR_RESULTS_DIR}/fastqc/b_fastqc.html"
""",
        outputs="  fastqc_reports:\n    glob: fastqc/*_fastqc.html",
    )
    consumer = make_template(
        tmp_path / "templates",
        "consume_reports",
        "  report_files:\n    type: list[path]\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
IFS=':' read -r -a files <<< "${REPORT_FILES}"
printf '%s\n' "${#files[@]}" > "${LINKAR_RESULTS_DIR}/count.txt"
printf '%s\n' "${files[0]}" > "${LINKAR_RESULTS_DIR}/first.txt"
""",
    )
    binding_root = make_binding(
        tmp_path / "binding",
        "consume_reports",
        "      report_files:\n        template: produce_reports\n        output: fastqc_reports",
    )

    producer_run = run_template(
        producer,
        params={"sample_name": "demo"},
        project=project_dir,
    )
    producer_outdir = Path(producer_run["outdir"])
    assert (producer_outdir / "results" / "fastqc" / "a_fastqc.html").exists()

    consumer_run = run_template(
        consumer,
        project=project_dir,
        binding_ref=str(binding_root),
    )

    consumer_outdir = Path(consumer_run["outdir"])
    assert (consumer_outdir / "results" / "count.txt").read_text().strip() == "2"
    assert (consumer_outdir / "results" / "first.txt").read_text().strip().endswith("a_fastqc.html")
    meta = load_project_run_meta(project_dir)
    assert meta["param_provenance"]["report_files"]["binding_source"] == "output"
    assert meta["param_provenance"]["report_files"]["output"] == "fastqc_reports"


def test_binding_override_example_pack_can_switch_between_default_and_override_bindings(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    pack_root = ROOT / "examples" / "packs" / "binding_overrides"
    override_binding = pack_root / "override_binding"

    add = run_cli("pack", "add", str(pack_root), "--id", "binding_overrides", "--binding", "default", cwd=project_dir)
    assert add.returncode == 0, add.stderr

    produce = run_cli("run", "produce_data", "--value", "project", cwd=project_dir)
    assert produce.returncode == 0, produce.stderr

    consume_default = run_cli("run", "consume_data", cwd=project_dir)
    assert consume_default.returncode == 0, consume_default.stderr
    default_outdir = Path(consume_default.stdout.strip())
    assert (default_outdir / "results" / "copied.txt").read_text().strip() == "project"

    consume_override = run_cli("run", "consume_data", "--binding", str(override_binding), cwd=project_dir)
    assert consume_override.returncode == 0, consume_override.stderr
    override_outdir = Path(consume_override.stdout.strip())
    assert (override_outdir / "results" / "copied.txt").read_text().strip() == "override"


def test_inspect_run_command_returns_metadata_json(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    completed = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=Inspect",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    inspected = run_cli("inspect", "run", "simple_echo_001", cwd=project_dir)
    assert inspected.returncode == 0, inspected.stderr
    metadata = json.loads(inspected.stdout)
    assert metadata["template"] == "simple_echo"
    assert metadata["params"]["name"] == "Inspect"

    inspected_yaml = run_cli("inspect", "run", "simple_echo_001", "--format", "yaml", cwd=project_dir)
    assert inspected_yaml.returncode == 0, inspected_yaml.stderr
    metadata_yaml = yaml.safe_load(inspected_yaml.stdout)
    assert metadata_yaml["template"] == "simple_echo"
    assert metadata_yaml["params"]["name"] == "Inspect"

    visible_path = project_dir / "simple_echo"
    assert not (visible_path / ".linkar").exists()
    inspected_by_path = run_cli("inspect", "run", str(visible_path), cwd=project_dir)
    assert inspected_by_path.returncode == 0, inspected_by_path.stderr
    assert json.loads(inspected_by_path.stdout)["instance_id"] == "simple_echo_001"

    project = yaml.safe_load((project_dir / "project.yaml").read_text())
    central_meta = project_dir / project["templates"][0]["meta"]
    collected_by_workspace = run_cli("collect", str(visible_path), "--format", "json", cwd=tmp_path)
    assert collected_by_workspace.returncode == 0, collected_by_workspace.stderr
    assert json.loads(collected_by_workspace.stdout)["project_updated"] is True

    collected_by_meta = run_cli("collect", str(central_meta), "--format", "json", cwd=tmp_path)
    assert collected_by_meta.returncode == 0, collected_by_meta.stderr
    assert json.loads(collected_by_meta.stdout)["project_updated"] is True


def test_legacy_project_run_layout_remains_inspectable_and_collectable(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    run_dir = project_dir / "legacy"
    state_dir = run_dir / ".linkar"
    results_dir = run_dir / "results"
    state_dir.mkdir(parents=True)
    results_dir.mkdir()
    (results_dir / "answer.txt").write_text("still readable\n")
    (state_dir / "meta.json").write_text(
        json.dumps(
            {
                "template": "legacy",
                "template_version": "1.0.0",
                "instance_id": "legacy_001",
                "params": {},
                "declared_outputs": {"results_dir": {}},
                "outputs": {},
                "run_mode": "run",
                "state": "completed",
            }
        )
    )
    (state_dir / "runtime.json").write_text(json.dumps({"success": True, "returncode": 0}))

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["templates"] = [
        {
            "id": "legacy",
            "instance_id": "legacy_001",
            "path": "legacy",
            "history_path": "legacy",
            "meta": "legacy/.linkar/meta.json",
            "params": {},
            "outputs": {},
            "state": "completed",
        }
    ]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    inspected = run_cli("inspect", "run", "legacy_001", cwd=project_dir)
    assert inspected.returncode == 0, inspected.stderr
    assert json.loads(inspected.stdout)["template"] == "legacy"

    runtime = inspect_runtime("legacy_001", project=project_dir)
    assert runtime["success"] is True

    collected = run_cli("collect", "legacy_001", "--format", "json", cwd=project_dir)
    assert collected.returncode == 0, collected.stderr
    payload = json.loads(collected.stdout)
    assert payload["outdir"] == str(run_dir)
    assert payload["outputs"]["results_dir"] == str(results_dir)


def test_inspect_run_command_accepts_unique_template_id(tmp_path: Path) -> None:
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    completed = run_cli(
        "run",
        "simple_echo",
        "--pack",
        str(ROOT / "examples" / "packs" / "basic"),
        "--param",
        "name=InspectTemplate",
        cwd=project_dir,
    )
    assert completed.returncode == 0, completed.stderr

    inspected = run_cli("inspect", "run", "simple_echo", cwd=project_dir)
    assert inspected.returncode == 0, inspected.stderr
    metadata = json.loads(inspected.stdout)
    assert metadata["instance_id"] == "simple_echo_001"
    assert metadata["params"]["name"] == "InspectTemplate"


def test_project_runs_command_supports_json_and_yaml_formats(tmp_path: Path) -> None:
    project_dir = tmp_path / "study"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project_data = yaml.safe_load(project_file.read_text())
    project_data["templates"] = [
        {"id": "demultiplex", "instance_id": "demultiplex_001", "path": "/tmp/demux"},
        {"id": "cellranger_atac", "instance_id": "cellranger_atac_001", "path": "/tmp/atac"},
    ]
    project_file.write_text(yaml.safe_dump(project_data, sort_keys=False))

    runs_json = run_cli("project", "runs", "--format", "json", cwd=project_dir)
    assert runs_json.returncode == 0, runs_json.stderr
    payload_json = json.loads(runs_json.stdout)
    assert [item["instance_id"] for item in payload_json] == ["demultiplex_001", "cellranger_atac_001"]

    runs_yaml = run_cli("project", "runs", "--format", "yaml", cwd=project_dir)
    assert runs_yaml.returncode == 0, runs_yaml.stderr
    payload_yaml = yaml.safe_load(runs_yaml.stdout)
    assert [item["id"] for item in payload_yaml] == ["demultiplex", "cellranger_atac"]


def test_run_verbose_streams_template_stdout_and_stderr(tmp_path: Path) -> None:
    template_root = tmp_path / "templates"
    make_template(
        template_root,
        "verbose_demo",
        "  message:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf 'stdout:%s\\n' "${MESSAGE}"
printf 'stderr:%s\\n' "${MESSAGE}" >&2
printf '%s\\n' "${MESSAGE}" > "${LINKAR_RESULTS_DIR}/message.txt"
""",
    )

    completed = run_cli(
        "run",
        str(template_root / "verbose_demo"),
        "--param",
        "message=hello",
        "--verbose",
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    assert "stdout:hello" in completed.stdout
    assert "stderr:hello" in completed.stderr

    outdir = Path(completed.stdout.strip().splitlines()[-1])
    assert (outdir / "results" / "message.txt").read_text().strip() == "hello"


def test_print_metadata_renders_rich_run_inspection_view(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    ui = CliUI()
    ui.console = Console(record=True, force_terminal=True, width=120, theme=THEME)
    metadata = {
        "template": "demultiplex",
        "template_version": "1.2.3",
        "instance_id": "demultiplex_001",
        "params": {
            "bcl_dir": "/data/run",
            "samplesheet": "./samplesheet.csv",
            "threads": 4,
        },
        "param_provenance": {
            "bcl_dir": {"source": "explicit"},
            "samplesheet": {
                "source": "binding",
                "binding_source": "function",
                "name": "get_api_samplesheet",
            },
            "threads": {"source": "default"},
        },
        "outputs": {
            "results_dir": "/tmp/demux/results",
            "report_files": ["/tmp/demux/results/a.txt", "/tmp/demux/results/b.txt"],
        },
        "software": [{"name": "linkar", "version": __version__}],
        "pack": {"ref": "/packs/izkf", "revision": "abc123"},
        "binding": {"ref": "default"},
        "command": ["/tmp/demux/run.sh"],
        "timestamp": "2026-04-02T12:00:00+00:00",
        "run_mode": "run",
        "template_run_mode": "direct",
    }

    ui.print_metadata(metadata)

    rendered = ui.console.export_text()
    assert "Run Details" in rendered
    assert "demultiplex_001" in rendered
    assert "binding:function:get_api_samplesheet" in rendered
    assert "No outputs collected yet" not in rendered
    assert "/tmp/demux/run.sh" in rendered


def test_print_project_view_renders_rich_project_summary(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    ui = CliUI()
    ui.console = Console(record=True, force_terminal=True, width=120, theme=THEME)
    project_data = {
        "id": "study",
        "active_pack": "izkf_pack",
        "author": {"name": "Casey Kuo", "organization": "IZKF"},
        "packs": [{"id": "izkf_pack", "ref": "/packs/izkf_pack", "binding": "default"}],
        "templates": [
            {
                "id": "cellranger_atac",
                "instance_id": "cellranger_atac_001",
                "path": "cellranger_atac",
                "binding": {"ref": "default"},
                "state": "completed",
                "adopted": True,
                "params": {
                    "cellranger_atac_bin": "/data/shared/10xGenomics/bin/cellranger-atac-2.2.0/bin/cellranger-atac",
                    "fastq_dir": "/data/fastq/260330_A01742_0623_AHL7YGDRX7/results/output/260330_Yildiz_ZimmerBensch_BioII_scATAcseq",
                    "localcores": 64,
                },
                "outputs": {
                    "count_web_summaries": [
                        "/data/projects/260330_Yildiz_ZimmerBensch_BioII_scATAcseq/cellranger_atac/results/counts/Ctrl_f/outs/web_summary.html",
                        "/data/projects/260330_Yildiz_ZimmerBensch_BioII_scATAcseq/cellranger_atac/results/counts/Ctrl_m/outs/web_summary.html",
                        "/data/projects/260330_Yildiz_ZimmerBensch_BioII_scATAcseq/cellranger_atac/results/counts/KO_f/outs/web_summary.html",
                        "/data/projects/260330_Yildiz_ZimmerBensch_BioII_scATAcseq/cellranger_atac/results/counts/KO_m/outs/web_summary.html",
                        "/data/projects/260330_Yildiz_ZimmerBensch_BioII_scATAcseq/cellranger_atac/results/combined/outs/web_summary.html",
                        "/data/projects/260330_Yildiz_ZimmerBensch_BioII_scATAcseq/cellranger_atac/results/combined/outs/summary.csv",
                    ]
                },
            }
        ],
    }

    ui.print_project_view(project_data, project_path=tmp_path / "study", runs=project_data["templates"])

    rendered = ui.console.export_text()
    assert "Project Overview" in rendered
    assert "Run Summary" in rendered
    assert "cellranger_atac_001" in rendered
    assert "count_web_summaries" in rendered
    assert "completed (adopted)" in rendered
    assert "default" in rendered
    assert "... (+1 more)" in rendered
    assert "cellranger-atac-2.2" in rendered
    assert "260330_Yildiz_ZimmerBensch_Bio" in rendered
    assert "counts/Ctrl_f/outs/we" in rendered


def test_print_metadata_renders_generic_mapping_as_rich_panel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    ui = CliUI()
    ui.console = Console(record=True, force_terminal=True, width=120, theme=THEME)

    ui.print_metadata(
        {
            "author": {
                "name": "Casey Kuo",
                "email": "casey@example.org",
                "organization": "IZKF",
            }
        }
    )

    rendered = ui.console.export_text()
    assert "Author" in rendered
    assert "Casey Kuo" in rendered
    assert "casey@example.org" in rendered
    assert "IZKF" in rendered


def test_print_runs_and_packs_render_rich_panels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    ui = CliUI()
    ui.console = Console(record=True, force_terminal=True, width=120, theme=THEME)

    ui.print_runs(
        [
            {
                "instance_id": "cellranger_atac_001",
                "id": "cellranger_atac",
                "path": "/data/projects/demo/cellranger_atac",
                "state": "completed",
                "adopted": True,
                "binding": {"ref": "default"},
                "template_version": "0.1.0",
            }
        ]
    )
    ui.print_packs(
        [
            {
                "id": "izkf_pack",
                "ref": "/home/ckuo/github/izkf_pack",
                "binding": "default",
                "active": True,
            }
        ]
    )

    rendered = ui.console.export_text()
    assert "Run Catalog" in rendered
    assert "Recorded Runs" in rendered
    assert "Pack Summary" in rendered
    assert "Configured Packs" in rendered
    assert "completed (adopted)" in rendered
    assert "default" in rendered
    assert "0.1.0" in rendered
    assert "/home/ckuo/github/izkf_pack" in rendered


def test_print_pack_status_templates_keeps_terminal_table_compact(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    ui = CliUI()
    ui.console = Console(record=True, force_terminal=True, width=120, theme=THEME)
    ui.error_console = Console(record=True, force_terminal=True, width=120, theme=THEME)

    ui.print_pack_status(
        [
            {
                "id": "izkf_pack",
                "ref": "github:IZKF-Genomics/izkf_pack",
                "status": "update_available",
                "locked_revision": "a" * 40,
                "source_revision": "b" * 40,
                "checked_remote": True,
                "active": True,
                "templates": [
                    {
                        "id": "scrna_prep",
                        "locked_version": "0.1.0",
                        "latest_version": "0.2.0",
                        "status": "changed",
                        "required_inputs": ["input_h5ad"],
                        "expected_outputs": ["results_dir"],
                    }
                ],
            }
        ]
    )

    rendered = ui.console.export_text()
    assert "Pack Templates" in rendered
    assert "Locked" in rendered
    assert "Latest" in rendered
    assert "changed" in rendered
    assert "Required Inputs" not in rendered
    assert "Outputs" not in rendered
    assert "input_h5ad" not in rendered


def test_print_templates_render_rich_summary_and_group_panels(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    ui = CliUI()
    ui.console = Console(record=True, force_terminal=True, width=120, theme=THEME)

    ui.print_templates(
        [
            {
                "id": "simple_echo",
                "description": "Echo one value",
                "required_inputs": [],
                "expected_outputs": ["results_dir"],
                "version": "0.1.0",
                "pack_ref": "/packs/basic",
            },
            {
                "id": "fastqc",
                "description": "Run FastQC",
                "required_inputs": ["input"],
                "expected_outputs": ["results_dir"],
                "version": "1.0.0",
                "pack_ref": "/packs/secondary",
            },
        ]
    )

    rendered = ui.console.export_text()
    assert "Template Summary" in rendered
    assert "Total Templates" in rendered
    assert "Pack Groups" in rendered
    assert "simple_echo" in rendered
    assert "fastqc" in rendered
    assert "/packs/basic" in rendered
    assert "/packs/secondary" in rendered


def test_empty_states_render_clear_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    ui = CliUI()
    ui.console = Console(record=True, force_terminal=True, width=120, theme=THEME)

    ui.print_runs([])
    ui.print_packs([])
    ui.print_templates([])

    rendered = ui.console.export_text()
    assert "No runs recorded." in rendered
    assert "No packs configured." in rendered
    assert "No templates found." in rendered


def test_project_runs_aggregate_runs_in_project_order(tmp_path: Path) -> None:
    project_dir = tmp_path / "study"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    producer = make_template(
        tmp_path / "templates",
        "produce_fastq",
        "  sample_name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
mkdir -p "${LINKAR_RESULTS_DIR}/fastq"
printf '%s\n' "${SAMPLE_NAME}" > "${LINKAR_RESULTS_DIR}/fastq/sample.txt"
""",
    )
    consumer = make_template(
        tmp_path / "templates",
        "consume_fastq",
        "  results_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
test -f "${RESULTS_DIR}/fastq/sample.txt"
cp "${RESULTS_DIR}/fastq/sample.txt" "${LINKAR_RESULTS_DIR}/consumed.txt"
""",
    )

    produce = run_cli("run", str(producer), "--param", "sample_name=S1", cwd=project_dir)
    assert produce.returncode == 0, produce.stderr
    consume = run_cli("run", str(consumer), cwd=project_dir)
    assert consume.returncode == 0, consume.stderr

    runs = run_cli("project", "runs", "--format", "json", cwd=project_dir)
    assert runs.returncode == 0, runs.stderr
    payload = json.loads(runs.stdout)
    assert [item["id"] for item in payload] == ["produce_fastq", "consume_fastq"]
    assert [item["instance_id"] for item in payload] == ["produce_fastq_001", "consume_fastq_001"]
    assert payload[0]["params"]["sample_name"] == "S1"


def test_core_raises_typed_project_and_template_errors(tmp_path: Path) -> None:
    broken_project = tmp_path / "broken_project"
    broken_project.mkdir()
    (broken_project / "project.yaml").write_text("templates: []\n")
    try:
        load_project(broken_project)
    except ProjectValidationError as exc:
        assert exc.code == "invalid_project"
    else:
        raise AssertionError("Expected ProjectValidationError")

    broken_template = tmp_path / "broken_template"
    broken_template.mkdir()
    (broken_template / "linkar_template.yaml").write_text("id: broken\nrun: {}\n")
    try:
        load_template(broken_template)
    except TemplateValidationError as exc:
        assert exc.code == "invalid_template"
    else:
        raise AssertionError("Expected TemplateValidationError")


def test_resolve_project_assets_returns_structured_pack_info(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "asset_template",
        "  name:\n    type: str\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "${NAME}" > "${LINKAR_RESULTS_DIR}/name.txt"
""",
    )
    project_dir = tmp_path / "project"
    init = run_cli("project", "init", str(project_dir), cwd=tmp_path)
    assert init.returncode == 0, init.stderr

    project_file = project_dir / "project.yaml"
    project = yaml.safe_load(project_file.read_text())
    project["packs"] = [{"ref": str(pack_root), "binding": "default"}]
    project_file.write_text(yaml.safe_dump(project, sort_keys=False))

    assets = resolve_project_assets(project_dir)
    assert assets == [
        {
            "pack_id": "pack",
            "pack_ref": str(pack_root.resolve()),
            "pack_root": str(pack_root.resolve()),
            "pack_revision": None,
            "binding": "default",
            "active": True,
        }
    ]


def test_missing_binding_asset_raises_typed_error(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    make_template(
        pack_root / "templates",
        "binding_error",
        "  source_dir:\n    type: path\n    required: true",
        """#!/usr/bin/env bash
set -euo pipefail
cp "${SOURCE_DIR}/sample.txt" "${LINKAR_RESULTS_DIR}/copied.txt"
""",
    )
    try:
        run_template(
            "binding_error",
            pack_refs=[str(pack_root)],
            binding_ref=str(tmp_path / "missing_binding"),
        )
    except AssetResolutionError as exc:
        assert exc.code == "asset_resolution_error"
        assert "Asset not found" in str(exc)
    else:
        raise AssertionError("Expected AssetResolutionError")
