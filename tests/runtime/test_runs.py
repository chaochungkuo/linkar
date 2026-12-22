from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from linkar.errors import ExecutionError, ProjectValidationError, TemplateValidationError
from linkar.runtime.config import save_global_config
from linkar.runtime.config import load_global_config
from linkar.runtime.projects import init_project, load_project
from linkar.runtime.shared import save_yaml
from linkar.runtime.runs import (
    collect_run_outputs,
    collect_declared_glob_output,
    collect_outputs,
    default_output_relative_path,
    determine_project_alias_dir,
    determine_outdir,
    determine_render_outdir,
    determine_test_dir,
    localize_render_params,
    next_instance_id,
    render_mode_launcher_path,
    render_template,
    resolve_declared_output_path,
    ensure_required_tools_available,
    sync_project_alias,
    template_execution_environment,
    should_exclude_runtime_path,
    should_render_shell_wrapper,
    should_use_pty_for_verbose_output,
    stage_runtime_bundle,
    run_template,
    remove_project_run,
)
from linkar.runtime.templates import load_template


def make_template(root: Path, template_id: str, body: str, *, entry_name: str = "run.sh") -> Path:
    template_dir = root / template_id
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                f"id: {template_id}",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "outputs:",
                "  results_dir: {}",
                "run:",
                f"  entry: {entry_name}",
                "  mode: direct",
                "",
            ]
        )
    )
    entry = template_dir / entry_name
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(body)
    entry.chmod(0o755)
    return template_dir


def test_load_template_accepts_legacy_template_yaml_filename(tmp_path: Path) -> None:
    template_dir = tmp_path / "legacy_template"
    template_dir.mkdir(parents=True)
    (template_dir / "template.yaml").write_text(
        "\n".join(
            [
                "id: legacy_template",
                "outputs:",
                "  results_dir: {}",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )
    (template_dir / "run.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    (template_dir / "run.sh").chmod(0o755)

    template = load_template(template_dir)

    assert template.id == "legacy_template"


def test_load_template_accepts_run_command_without_entry(tmp_path: Path) -> None:
    template_dir = tmp_path / "command_template"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: command_template",
                "run:",
                "  mode: direct",
                "  command: echo hello",
                "",
            ]
        )
    )

    template = load_template(template_dir)

    assert template.run_entry is None
    assert template.run_command == "echo hello"


def test_load_template_parses_run_verbose_by_default(tmp_path: Path) -> None:
    template_dir = tmp_path / "verbose_template"
    template_dir.mkdir(parents=True)
    (template_dir / "run.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    (template_dir / "run.sh").chmod(0o755)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: verbose_template",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "  verbose_by_default: true",
                "",
            ]
        )
    )

    template = load_template(template_dir)

    assert template.run_verbose_by_default is True


def test_load_template_rejects_both_run_entry_and_run_command(tmp_path: Path) -> None:
    template_dir = tmp_path / "bad_command_template"
    template_dir.mkdir(parents=True)
    (template_dir / "run.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    (template_dir / "run.sh").chmod(0o755)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: bad_command_template",
                "run:",
                "  entry: run.sh",
                "  command: echo hello",
                "  mode: direct",
                "",
            ]
        )
    )

    with pytest.raises(TemplateValidationError, match="both run.entry and run.command"):
        load_template(template_dir)


def test_next_instance_id_uses_project_history_count(tmp_path: Path) -> None:
    project_path = init_project(tmp_path / "project")
    project = load_project(project_path.parent)
    project.data["templates"] = [
        {"id": "demo", "instance_id": "demo_001"},
        {"id": "other", "instance_id": "other_001"},
        {"id": "demo", "instance_id": "demo_002"},
    ]

    assert next_instance_id("demo", project) == "demo_003"
    assert next_instance_id("other", project) == "other_002"


def test_determine_outdir_and_testdir_follow_project_and_ephemeral_rules(tmp_path: Path) -> None:
    template_dir = make_template(tmp_path / "templates", "demo", "#!/usr/bin/env bash\n")
    template = load_template(template_dir)
    project_path = init_project(tmp_path / "project")
    project = load_project(project_path.parent)

    outdir = determine_outdir(template, project, None, "demo_001")
    assert outdir == (project.root / ".linkar" / "runs" / "demo_001").resolve()
    assert determine_project_alias_dir(template, project) == (project.root / "demo").resolve()
    assert determine_render_outdir(template, project, None, "demo_001") == (project.root / "demo").resolve()

    testdir = determine_test_dir(template, project, None)
    assert testdir.parent.parent == (project.root / ".linkar").resolve()
    assert testdir.parent.name == "tests"

    ephemeral_outdir = determine_outdir(template, None, None, "demo_999")
    assert ephemeral_outdir.parent.parent.name == ".linkar"
    assert ephemeral_outdir.parent.name == "runs"
    assert determine_render_outdir(template, None, None, "demo_999") == ephemeral_outdir


def test_sync_project_alias_points_stable_project_path_to_history_dir(tmp_path: Path) -> None:
    history_dir = tmp_path / ".linkar" / "runs" / "demo_001"
    history_dir.mkdir(parents=True)
    alias_dir = tmp_path / "demo"

    sync_project_alias(history_dir, alias_dir)

    assert alias_dir.is_symlink()
    assert alias_dir.resolve() == history_dir.resolve()


def test_stage_runtime_bundle_copies_support_files_but_excludes_test_only_files(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "pack" / "templates",
        "pixi_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    (template_dir / "pixi.toml").write_text("[workspace]\nname='demo'\n")
    (template_dir / "helper.py").write_text("print('helper')\n")
    (template_dir / "test.sh").write_text("#!/usr/bin/env bash\n")
    (template_dir / "test.py").write_text("print('test')\n")
    (template_dir / "testdata").mkdir()
    (template_dir / "testdata" / "fixture.txt").write_text("fixture\n")
    (template_dir / ".pixi").mkdir()
    (template_dir / ".pixi" / "cache").write_text("ignored\n")

    template = load_template(template_dir)
    output_dir = tmp_path / "run"
    output_dir.mkdir()

    stage_runtime_bundle(template, output_dir)

    assert (output_dir / "run.sh").is_file()
    assert (output_dir / "pixi.toml").is_file()
    assert (output_dir / "helper.py").is_file()
    assert not (output_dir / "test.sh").exists()
    assert not (output_dir / "test.py").exists()
    assert not (output_dir / "testdata").exists()
    assert not (output_dir / ".pixi").exists()


def test_stage_runtime_bundle_reports_copy_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "copy_fail_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    (template_dir / "support.txt").write_text("support\n", encoding="utf-8")
    template = load_template(template_dir)
    output_dir = tmp_path / "run"
    output_dir.mkdir()

    def fail_copy2(src: Path, dst: Path) -> None:
        raise PermissionError("permission denied for test")

    monkeypatch.setattr("linkar.runtime.runs.shutil.copy2", fail_copy2)

    with pytest.raises(ExecutionError) as exc_info:
        stage_runtime_bundle(template, output_dir)

    message = str(exc_info.value)
    assert "Could not stage template file into the run directory" in message
    assert "permission denied for test" in message
    assert "--outdir" in message


def test_localize_render_params_reports_bound_file_copy_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "localize_fail_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    spec_path = template_dir / "linkar_template.yaml"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace(
            "  name:\n    type: str\n    required: true",
            "  samplesheet:\n    type: path\n    required: true",
        ),
        encoding="utf-8",
    )
    source_file = tmp_path / "samplesheet.csv"
    source_file.write_text("sample\n", encoding="utf-8")
    template = load_template(template_dir)
    output_dir = tmp_path / "rendered"
    output_dir.mkdir()

    def fail_copy2(src: Path, dst: Path) -> None:
        raise PermissionError("cannot preserve metadata")

    monkeypatch.setattr("linkar.runtime.runs.shutil.copy2", fail_copy2)

    with pytest.raises(ExecutionError) as exc_info:
        localize_render_params(
            template,
            {"samplesheet": str(source_file)},
            {"samplesheet": {"source": "binding"}},
            output_dir,
        )

    message = str(exc_info.value)
    assert "Could not copy staged file parameter 'samplesheet'" in message
    assert "cannot preserve metadata" in message
    assert "--outdir" in message


def test_render_stage_copy_snapshots_explicit_file_and_tracks_manual_edits(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "staged_input_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    spec_path = template_dir / "linkar_template.yaml"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace(
            "  name:\n    type: str\n    required: true",
            "  samplesheet:\n    type: path\n    required: true\n    stage: copy",
        ),
        encoding="utf-8",
    )
    source_file = tmp_path / "RunManifest.csv"
    source_file.write_text("sample,lane\nS1,1\n", encoding="utf-8")

    result = render_template(
        template_dir,
        params={"samplesheet": str(source_file)},
        outdir=tmp_path / "rendered",
    )
    outdir = Path(result["history_outdir"])
    snapshot = outdir / "RunManifest.csv"
    meta_path = outdir / ".linkar" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    staged = meta["param_provenance"]["samplesheet"]["staged_file"]

    assert snapshot.read_text(encoding="utf-8") == "sample,lane\nS1,1\n"
    assert meta["params"]["samplesheet"] == "./RunManifest.csv"
    assert staged["original_path"] == str(source_file.resolve())
    assert staged["snapshot_path"] == "./RunManifest.csv"
    assert len(staged["render_sha256"]) == 64

    snapshot.write_text("sample,lane\nS1,1\nS2,2\n", encoding="utf-8")
    collect_run_outputs(outdir, state="rendered")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    staged = meta["param_provenance"]["samplesheet"]["staged_file"]
    assert staged["execution_sha256"] != staged["render_sha256"]
    assert staged["manually_modified_after_render"] is True


def test_render_stage_reference_keeps_explicit_file_external(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "referenced_input_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    spec_path = template_dir / "linkar_template.yaml"
    spec_path.write_text(
        spec_path.read_text(encoding="utf-8").replace(
            "  name:\n    type: str\n    required: true",
            "  input_h5ad:\n    type: path\n    required: true\n    stage: reference",
        ),
        encoding="utf-8",
    )
    source_file = tmp_path / "matrix.h5ad"
    source_file.write_bytes(b"matrix")

    result = render_template(
        template_dir,
        params={"input_h5ad": str(source_file)},
        outdir=tmp_path / "rendered",
    )
    outdir = Path(result["history_outdir"])
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text(encoding="utf-8"))
    assert meta["params"]["input_h5ad"] == str(source_file.resolve())
    assert not (outdir / "matrix.h5ad").exists()
    assert "staged_file" not in meta["param_provenance"]["input_h5ad"]


def test_render_shell_wrapper_detection_only_applies_to_script_sh_entries(tmp_path: Path) -> None:
    direct_template = load_template(make_template(tmp_path / "templates", "direct_demo", "#!/usr/bin/env bash\n"))
    scripted_template = load_template(
        make_template(tmp_path / "templates", "script_demo", "#!/usr/bin/env bash\n", entry_name="script.sh")
    )

    assert should_render_shell_wrapper(direct_template) is False
    assert should_render_shell_wrapper(scripted_template) is True


def test_runtime_bundle_exclusion_helper_matches_current_policy() -> None:
    assert should_exclude_runtime_path(Path("test.sh")) is True
    assert should_exclude_runtime_path(Path("test.py")) is True
    assert should_exclude_runtime_path(Path("testdata")) is True
    assert should_exclude_runtime_path(Path(".pixi")) is True
    assert should_exclude_runtime_path(Path(".rattler-cache")) is True
    assert should_exclude_runtime_path(Path("run.sh")) is False


def test_should_use_pty_for_verbose_output_requires_real_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeStream:
        def __init__(self, is_tty: bool) -> None:
            self._is_tty = is_tty

        def isatty(self) -> bool:
            return self._is_tty

    monkeypatch.setattr("linkar.runtime.runs.sys.stdin", FakeStream(True))
    monkeypatch.setattr("linkar.runtime.runs.sys.stdout", FakeStream(True))
    monkeypatch.setattr("linkar.runtime.runs.sys.stderr", FakeStream(True))
    monkeypatch.setattr("linkar.runtime.runs.os.name", "posix")
    assert should_use_pty_for_verbose_output() is True

    monkeypatch.setattr("linkar.runtime.runs.sys.stderr", FakeStream(False))
    assert should_use_pty_for_verbose_output() is False
    assert should_exclude_runtime_path(Path("pixi.toml")) is False


def test_default_output_relative_path_uses_results_dir_conventions() -> None:
    assert default_output_relative_path("results_dir") == Path(".")
    assert default_output_relative_path("fastqc_dir") == Path("fastqc")
    assert default_output_relative_path("output_dir") == Path("output")
    assert default_output_relative_path("report_html") == Path("report_html")


def test_resolve_declared_output_path_supports_default_and_explicit_paths(tmp_path: Path) -> None:
    outdir = tmp_path / "demo_001"
    outdir.mkdir()

    assert resolve_declared_output_path("fastqc_dir", {}, outdir) == (outdir / "results" / "fastqc").resolve()
    assert resolve_declared_output_path(
        "report_html",
        {"path": "reports/report.html"},
        outdir,
    ) == (outdir / "results" / "reports" / "report.html").resolve()


def test_collect_declared_glob_output_returns_sorted_matches(tmp_path: Path) -> None:
    outdir = tmp_path / "run"
    (outdir / "results" / "fastqc").mkdir(parents=True)
    (outdir / "results" / "fastqc" / "b_fastqc.html").write_text("<html>b</html>\n")
    (outdir / "results" / "fastqc" / "a_fastqc.html").write_text("<html>a</html>\n")

    matches = collect_declared_glob_output({"glob": "fastqc/*_fastqc.html"}, outdir)

    assert matches == [
        str((outdir / "results" / "fastqc" / "a_fastqc.html").resolve()),
        str((outdir / "results" / "fastqc" / "b_fastqc.html").resolve()),
    ]


def test_collect_outputs_uses_declared_relative_paths_when_present(tmp_path: Path) -> None:
    template_dir = make_template(tmp_path / "templates", "outputs_demo", "#!/usr/bin/env bash\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: outputs_demo",
                "outputs:",
                "  results_dir: {}",
                "  output_dir: {}",
                "  report_html:",
                "    path: reports/report.html",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )
    template = load_template(template_dir)
    outdir = tmp_path / "run"
    (outdir / "results" / "output").mkdir(parents=True)
    (outdir / "results" / "reports").mkdir(parents=True)
    (outdir / "results" / "reports" / "report.html").write_text("<html></html>\n")

    outputs = collect_outputs(template, outdir)

    assert outputs == {
        "results_dir": str((outdir / "results").resolve()),
        "output_dir": str((outdir / "results" / "output").resolve()),
        "report_html": str((outdir / "results" / "reports" / "report.html").resolve()),
    }


def test_collect_outputs_records_declared_glob_outputs_as_lists(tmp_path: Path) -> None:
    template_dir = make_template(tmp_path / "templates", "glob_demo", "#!/usr/bin/env bash\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: glob_demo",
                "outputs:",
                "  fastqc_reports:",
                "    glob: fastqc/*_fastqc.html",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )
    template = load_template(template_dir)
    outdir = tmp_path / "run"
    (outdir / "results" / "fastqc").mkdir(parents=True)
    (outdir / "results" / "fastqc" / "a_fastqc.html").write_text("<html>a</html>\n")
    (outdir / "results" / "fastqc" / "b_fastqc.html").write_text("<html>b</html>\n")

    outputs = collect_outputs(template, outdir)

    assert outputs == {
        "fastqc_reports": [
            str((outdir / "results" / "fastqc" / "a_fastqc.html").resolve()),
            str((outdir / "results" / "fastqc" / "b_fastqc.html").resolve()),
        ]
    }


def test_collect_outputs_falls_back_to_results_dir_for_legacy_templates(tmp_path: Path) -> None:
    template_dir = make_template(tmp_path / "templates", "legacy_demo", "#!/usr/bin/env bash\n")
    template = load_template(template_dir)
    outdir = tmp_path / "run"
    (outdir / "results").mkdir(parents=True)

    assert collect_outputs(template, outdir) == {"results_dir": str((outdir / "results").resolve())}


def test_render_template_stages_bundle_and_writes_launcher_without_executing(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "render_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf 'executed\\n' > \"${LINKAR_RESULTS_DIR}/executed.txt\"\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_demo",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "",
            ]
        )
    )

    result = render_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "rendered")
    rendered_dir = Path(result["history_outdir"])
    launcher = render_mode_launcher_path(rendered_dir)

    assert result["run_mode"] == "render"
    assert rendered_dir.is_dir()
    assert (rendered_dir / "run.sh").is_file()
    assert launcher.is_file()
    assert not (rendered_dir / ".linkar" / "template-entry-run.sh").exists()
    assert not (rendered_dir / "linkar_template.yaml").exists()
    assert not (rendered_dir / "results" / "executed.txt").exists()
    text = launcher.read_text(encoding="utf-8")
    assert 'Run ./run.sh from inside ${expected_dir}' in text
    assert 'cd "${script_dir}"' not in text
    assert 'export NAME=demo' in text
    assert 'template-entry-run.sh' not in text
    assert "printf 'executed\\n'" in text

    completed = subprocess.run(
        ["bash", str(launcher.resolve())],
        cwd=rendered_dir,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert (rendered_dir / "results" / "executed.txt").read_text(encoding="utf-8") == "executed\n"


def test_render_and_run_expose_linkar_pack_root_for_pack_templates(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "pack" / "templates",
        "pack_root_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf '%s\\n' \"${LINKAR_PACK_ROOT:-}\" > \"${LINKAR_RESULTS_DIR}/pack_root.txt\"\n",
    )
    template = load_template(template_dir)
    assert template.pack_root == (tmp_path / "pack").resolve()

    render_result = render_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "rendered")
    rendered_dir = Path(render_result["history_outdir"])
    completed = subprocess.run(
        ["bash", str((rendered_dir / "run.sh").resolve())],
        cwd=rendered_dir,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert (rendered_dir / "results" / "pack_root.txt").read_text(encoding="utf-8").strip() == str(
        (tmp_path / "pack").resolve()
    )

    run_result = run_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "run")
    run_dir = Path(run_result["history_outdir"])
    assert (run_dir / "results" / "pack_root.txt").read_text(encoding="utf-8").strip() == str(
        (tmp_path / "pack").resolve()
    )


def test_render_template_can_execute_optional_render_command(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "render_prepare_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf 'run\\n' > \"${LINKAR_RESULTS_DIR}/run.txt\"\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_prepare_demo",
                "outputs:",
                "  prepared_file:",
                "    path: prepared.txt",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "render:",
                "  command: |",
                "    printf 'prepared\\n' > \"${LINKAR_RESULTS_DIR}/prepared.txt\"",
                "",
            ]
        )
    )

    result = render_template(template_dir, outdir=tmp_path / "rendered")
    rendered_dir = Path(result["history_outdir"])
    runtime = json.loads((rendered_dir / ".linkar" / "runtime.json").read_text(encoding="utf-8"))
    meta = json.loads((rendered_dir / ".linkar" / "meta.json").read_text(encoding="utf-8"))

    assert (rendered_dir / "results" / "prepared.txt").read_text(encoding="utf-8") == "prepared\n"
    assert not (rendered_dir / "results" / "run.txt").exists()
    assert runtime["success"] is True
    assert meta["outputs"]["prepared_file"] == str((rendered_dir / "results" / "prepared.txt").resolve())


def test_render_template_does_not_update_project_history_or_alias(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "render_project_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_project_demo",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "",
            ]
        )
    )
    project_path = init_project(tmp_path / "project")
    project = load_project(project_path.parent)

    result = render_template(template_dir, params={"name": "demo"}, project=project)

    project_after = load_project(project.root)
    assert len(project_after.data["templates"]) == 1
    entry = project_after.data["templates"][0]
    assert entry["id"] == "render_project_demo"
    assert entry["state"] == "rendered"
    assert "adopted" not in entry
    assert entry["path"] == "render_project_demo"
    assert entry["history_path"] == "render_project_demo"
    assert (project.root / "render_project_demo").is_dir()
    assert Path(result["history_outdir"]) == (project.root / "render_project_demo").resolve()


def test_render_template_rerender_fails_when_output_dir_exists(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "render_replace_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_replace_demo",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "",
            ]
        )
    )
    project_path = init_project(tmp_path / "project")
    project = load_project(project_path.parent)

    first = render_template(template_dir, params={"name": "first"}, project=project)
    with pytest.raises(ExecutionError, match="Render output directory already exists and is not empty"):
        render_template(template_dir, params={"name": "second"}, project=project)

    project_after = load_project(project.root)
    assert len(project_after.data["templates"]) == 1
    entry = project_after.data["templates"][0]
    assert entry["state"] == "rendered"
    assert entry["params"]["name"] == "first"
    assert entry["instance_id"] == first["instance_id"]


def test_run_template_exposes_refresh_state_to_render_mode_runtime(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "render_refresh_env",
        (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "printf '%s\\n' \"${LINKAR_REFRESH}\" > \"${LINKAR_RESULTS_DIR}/refresh.txt\"\n"
        ),
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_refresh_env",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "outputs:",
                "  refresh:",
                "    path: refresh.txt",
                "",
            ]
        )
    )
    project_path = init_project(tmp_path / "project")
    project = load_project(project_path.parent)

    first = run_template(template_dir, project=project)
    first_outdir = Path(first["outdir"])
    assert (first_outdir / "results" / "refresh.txt").read_text().strip() == "false"

    refreshed = run_template(template_dir, project=project, refresh=True)
    refreshed_outdir = Path(refreshed["outdir"])
    assert refreshed_outdir == first_outdir
    assert (refreshed_outdir / "results" / "refresh.txt").read_text().strip() == "true"


def test_render_template_explicit_outdir_fails_when_directory_exists(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "render_existing_outdir_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_existing_outdir_demo",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "",
            ]
        )
    )
    outdir = tmp_path / "rendered"
    outdir.mkdir()
    (outdir / "existing.txt").write_text("keep me\n", encoding="utf-8")

    with pytest.raises(ExecutionError) as exc_info:
        render_template(template_dir, outdir=outdir)

    message = str(exc_info.value)
    assert "Render output directory already exists and is not empty" in message
    assert str(outdir) in message
    assert "Choose a different directory with --outdir" in message


def test_run_template_records_failed_project_run_state(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "run_fail_demo",
        "#!/usr/bin/env bash\nset -euo pipefail\nexit 9\n",
    )
    project_path = init_project(tmp_path / "project")
    project = load_project(project_path.parent)

    with pytest.raises(ExecutionError, match="Template execution failed with exit code 9"):
        run_template(template_dir, params={"name": "demo"}, project=project)

    project_after = load_project(project.root)
    assert len(project_after.data["templates"]) == 1
    entry = project_after.data["templates"][0]
    assert entry["id"] == "run_fail_demo"
    assert entry["state"] == "failed"
    runtime_path = project.root / ".linkar" / "runtime" / f"{entry['instance_id']}.json"
    runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
    assert runtime["success"] is False


def test_render_template_uses_default_binding_for_active_global_pack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    linkar_home = tmp_path / "linkar-home"
    monkeypatch.setenv("LINKAR_HOME", str(linkar_home))

    pack_root = tmp_path / "pack"
    template_dir = pack_root / "templates" / "global_default_binding_demo"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: global_default_binding_demo",
                "params:",
                "  source_dir:",
                "    type: path",
                "    required: true",
                "run:",
                "  mode: render",
                "  command: >-",
                "    printf '%s\\n' \"${source_dir}\" > \"${LINKAR_RESULTS_DIR}/source.txt\"",
                "",
            ]
        )
    )
    functions_dir = pack_root / "functions"
    functions_dir.mkdir()
    (functions_dir / "derive_render_outdir.py").write_text(
        "from pathlib import Path\n"
        "\n"
        "def resolve(ctx):\n"
        "    source = Path(ctx.resolved_params['source_dir'])\n"
        f"    return str(Path({str((tmp_path / 'global-render-root')).__repr__()}) / source.name)\n"
    )
    save_yaml(
        pack_root / "linkar_pack.yaml",
        {
            "templates": {
                "global_default_binding_demo": {
                    "outdir": {
                        "function": "derive_render_outdir",
                    }
                }
            }
        },
    )

    config = load_global_config()
    config.data["packs"] = [{"id": "demo_pack", "ref": str(pack_root)}]
    config.data["active_pack"] = "demo_pack"
    save_global_config(config)

    source_dir = tmp_path / "inputs" / "run_global"
    source_dir.mkdir(parents=True)

    result = render_template(
        "global_default_binding_demo",
        params={"source_dir": str(source_dir)},
    )

    outdir = Path(result["history_outdir"])
    assert outdir == (tmp_path / "global-render-root" / "run_global").resolve()
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text(encoding="utf-8"))
    assert meta["binding"]["ref"] == "default"
    assert meta["outdir_provenance"]["binding_source"] == "function"


def test_render_template_uses_bound_outdir_function(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    template_dir = pack_root / "templates" / "render_bound_outdir"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_bound_outdir",
                "params:",
                "  source_dir:",
                "    type: path",
                "    required: true",
                "run:",
                "  mode: render",
                "  command: >-",
                "    printf '%s\\n' \"${source_dir}\" > \"${LINKAR_RESULTS_DIR}/source.txt\"",
                "",
            ]
        )
    )
    functions_dir = pack_root / "functions"
    functions_dir.mkdir()
    (functions_dir / "derive_render_outdir.py").write_text(
        "from pathlib import Path\n"
        "\n"
        "def resolve(ctx):\n"
        "    source = Path(ctx.resolved_params['source_dir'])\n"
        f"    return str(Path({str((tmp_path / 'rendered-root')).__repr__()}) / source.name)\n"
    )
    save_yaml(
        pack_root / "linkar_pack.yaml",
        {
            "templates": {
                "render_bound_outdir": {
                    "outdir": {
                        "function": "derive_render_outdir",
                    }
                }
            }
        },
    )

    source_dir = tmp_path / "inputs" / "run_a"
    source_dir.mkdir(parents=True)

    result = render_template(
        template_dir,
        params={"source_dir": str(source_dir)},
        binding_ref="default",
    )

    outdir = Path(result["history_outdir"])
    assert outdir == (tmp_path / "rendered-root" / "run_a").resolve()
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text(encoding="utf-8"))
    assert meta["outdir_provenance"]["binding_source"] == "function"
    assert meta["outdir_provenance"]["name"] == "derive_render_outdir"


def test_render_template_explicit_outdir_overrides_bound_outdir(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    template_dir = pack_root / "templates" / "render_outdir_precedence"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: render_outdir_precedence",
                "params:",
                "  source_dir:",
                "    type: path",
                "    required: true",
                "run:",
                "  mode: render",
                "  command: >-",
                "    printf '%s\\n' \"${source_dir}\" > \"${LINKAR_RESULTS_DIR}/source.txt\"",
                "",
            ]
        )
    )
    functions_dir = pack_root / "functions"
    functions_dir.mkdir()
    (functions_dir / "derive_render_outdir.py").write_text(
        "def resolve(ctx):\n"
        f"    return {str((tmp_path / 'should-not-be-used')).__repr__()}\n"
    )
    save_yaml(
        pack_root / "linkar_pack.yaml",
        {
            "templates": {
                "render_outdir_precedence": {
                    "outdir": {
                        "function": "derive_render_outdir",
                    }
                }
            }
        },
    )

    explicit_outdir = tmp_path / "explicit-render"
    source_dir = tmp_path / "inputs" / "run_b"
    source_dir.mkdir(parents=True)

    result = render_template(
        template_dir,
        params={"source_dir": str(source_dir)},
        binding_ref="default",
        outdir=explicit_outdir,
    )

    outdir = Path(result["history_outdir"])
    assert outdir == explicit_outdir.resolve()
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text(encoding="utf-8"))
    assert meta["outdir_provenance"]["source"] == "cli"


def test_direct_run_command_executes_without_template_wrapper_script(tmp_path: Path) -> None:
    template_dir = tmp_path / "command_direct"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: command_direct",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "run:",
                "  mode: direct",
                "  command: >-",
                "    printf '%s\\n' \"${NAME}\" > \"${LINKAR_RESULTS_DIR}/name.txt\"",
                "",
            ]
        )
    )

    result = run_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "out")
    outdir = Path(result["history_outdir"])

    assert (outdir / "results" / "name.txt").read_text() == "demo\n"
    assert (outdir / "run.sh").is_file()
    assert not (outdir / "linkar-run.sh").exists()


def test_render_template_with_run_command_writes_single_launcher(tmp_path: Path) -> None:
    template_dir = tmp_path / "command_render"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: command_render",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "run:",
                "  mode: render",
                "  command: >-",
                "    printf '%s\\n' \"${NAME}\" > \"${LINKAR_RESULTS_DIR}/name.txt\"",
                "",
            ]
        )
    )

    result = render_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "rendered")
    outdir = Path(result["history_outdir"])
    launcher = render_mode_launcher_path(outdir)

    assert launcher.is_file()
    assert not (outdir / "linkar_template.yaml").exists()
    assert "bash -lc" not in launcher.read_text(encoding="utf-8")
    text = launcher.read_text(encoding="utf-8")
    assert 'Run ./run.sh from inside ${expected_dir}' in text
    assert 'cd "${script_dir}"' not in text
    assert "name=demo" in text
    assert "NAME=demo" not in text
    assert "./results" in text
    assert not (outdir / "results" / "name.txt").exists()


def test_render_template_preserves_empty_default_path_params(tmp_path: Path) -> None:
    template_dir = tmp_path / "empty_path_defaults"
    template_dir.mkdir(parents=True)
    (template_dir / "run.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\n")
    (template_dir / "run.sh").chmod(0o755)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: empty_path_defaults",
                "params:",
                "  input_h5ad:",
                "    type: path",
                '    default: ""',
                "  sample_metadata:",
                "    type: path",
                '    default: ""',
                "run:",
                "  mode: render",
                "  entry: run.sh",
                "",
            ]
        )
    )

    project_path = init_project(tmp_path / "project")
    project = load_project(project_path.parent)

    result = render_template(template_dir, project=project)
    outdir = Path(result["history_outdir"])
    launcher_text = render_mode_launcher_path(outdir).read_text(encoding="utf-8")
    project_after = load_project(project.root)
    entry = project_after.data["templates"][0]

    assert entry["params"]["input_h5ad"] == ""
    assert entry["params"]["sample_metadata"] == ""
    assert "export INPUT_H5AD=''" in launcher_text
    assert "export SAMPLE_METADATA=''" in launcher_text


def test_render_template_supports_explicit_param_placeholders(tmp_path: Path) -> None:
    template_dir = tmp_path / "command_render_param_placeholder"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: command_render_param_placeholder",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "run:",
                "  mode: render",
                "  command: >-",
                "    printf '%s\\n' \"${param:name}\" > \"${LINKAR_RESULTS_DIR}/name.txt\"",
                "",
            ]
        )
    )

    result = render_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "rendered")
    launcher = render_mode_launcher_path(Path(result["history_outdir"]))
    text = launcher.read_text(encoding="utf-8")

    assert "${param:name}" not in text
    assert "name=demo" in text
    assert 'printf \'%s\\n\' "${name}"' in text
    assert "${param:name:+x}" not in text


def test_run_template_supports_explicit_param_placeholders(tmp_path: Path) -> None:
    template_dir = tmp_path / "command_direct_param_placeholder"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: command_direct_param_placeholder",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "run:",
                "  mode: direct",
                "  command: >-",
                "    printf '%s\\n' \"${param:name}\" > \"${LINKAR_RESULTS_DIR}/name.txt\"",
                "",
            ]
        )
    )

    result = run_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "out")
    outdir = Path(result["history_outdir"])

    assert (outdir / "results" / "name.txt").read_text() == "demo\n"
    launcher_text = (outdir / "run.sh").read_text(encoding="utf-8")
    assert "${param:name}" not in launcher_text
    assert 'export NAME=demo' in launcher_text
    assert '"${NAME}"' in launcher_text


def test_render_template_supports_param_placeholder_expansions(tmp_path: Path) -> None:
    template_dir = tmp_path / "command_render_param_expansion"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: command_render_param_expansion",
                "params:",
                "  name:",
                "    type: str",
                '    default: ""',
                "run:",
                "  mode: render",
                "  command: >-",
                '    printf \'%s\\n\' ${param:name:+--name "${param:name}"} > "${LINKAR_RESULTS_DIR}/cmd.txt"',
                "",
            ]
        )
    )

    result = render_template(template_dir, params={"name": "demo"}, outdir=tmp_path / "rendered")
    text = render_mode_launcher_path(Path(result["history_outdir"])).read_text(encoding="utf-8")

    assert "${param:name:+--name" not in text
    assert '${name:+--name "${name}"}' in text


def test_run_template_executes_even_when_template_declares_legacy_render_mode(tmp_path: Path) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "legacy_render_mode",
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf 'executed\\n' > \"${LINKAR_RESULTS_DIR}/executed.txt\"\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: legacy_render_mode",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "",
            ]
        )
    )

    result = run_template(template_dir, outdir=tmp_path / "executed")
    outdir = Path(result["history_outdir"])

    assert result["run_mode"] == "run"
    assert (outdir / "results" / "executed.txt").read_text() == "executed\n"


def test_render_template_localizes_bound_file_params_into_render_dir(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    template_dir = pack_root / "templates" / "bound_file_render"
    template_dir.mkdir(parents=True)
    cached_dir = tmp_path / "cache"
    cached_dir.mkdir()
    cached_file = cached_dir / "samplesheet.csv"
    cached_file.write_text("sample_id\nS1\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: bound_file_render",
                "params:",
                "  samplesheet:",
                "    type: path",
                "    required: true",
                "run:",
                "  command: >-",
                '    printf "%s\\n" "${samplesheet}" > "./results/path.txt"',
                "",
            ]
        )
    )
    functions_dir = pack_root / "functions"
    functions_dir.mkdir()
    (functions_dir / "provide_samplesheet.py").write_text(
        "def resolve(ctx):\n"
        f"    return {cached_file.as_posix()!r}\n"
    )
    save_yaml(
        pack_root / "linkar_pack.yaml",
        {
            "templates": {
                "bound_file_render": {
                    "params": {
                        "samplesheet": {
                            "function": "provide_samplesheet"
                        }
                    }
                }
            }
        },
    )

    result = render_template(template_dir, binding_ref="default", outdir=tmp_path / "rendered")
    outdir = Path(result["history_outdir"])

    assert (outdir / "samplesheet.csv").read_text() == "sample_id\nS1\n"
    text = (outdir / "run.sh").read_text(encoding="utf-8")
    assert "samplesheet=./samplesheet.csv" in text
    assert str(cached_file) not in text


def test_render_template_overwrites_staged_file_when_bound_file_uses_same_name(tmp_path: Path) -> None:
    pack_root = tmp_path / "pack"
    template_dir = pack_root / "templates" / "samplesheet_collision"
    template_dir.mkdir(parents=True)
    cached_dir = tmp_path / "cache"
    cached_dir.mkdir()
    cached_file = cached_dir / "samplesheet.csv"
    cached_file.write_text("from_api\n")
    (template_dir / "samplesheet.csv").write_text("from_template\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: samplesheet_collision",
                "params:",
                "  samplesheet:",
                "    type: path",
                "    required: true",
                "run:",
                "  command: >-",
                '    printf "%s\\n" "${samplesheet}" > "./results/path.txt"',
                "",
            ]
        )
    )
    functions_dir = pack_root / "functions"
    functions_dir.mkdir()
    (functions_dir / "provide_samplesheet.py").write_text(
        "def resolve(ctx):\n"
        f"    return {cached_file.as_posix()!r}\n"
    )
    save_yaml(
        pack_root / "linkar_pack.yaml",
        {
            "templates": {
                "samplesheet_collision": {
                    "params": {
                        "samplesheet": {
                            "function": "provide_samplesheet"
                        }
                    }
                }
            }
        },
    )

    result = render_template(template_dir, binding_ref="default", outdir=tmp_path / "rendered")
    outdir = Path(result["history_outdir"])

    assert (outdir / "samplesheet.csv").read_text() == "from_api\n"
    assert not (outdir / "samplesheet_samplesheet.csv").exists()


def test_collect_run_outputs_updates_rendered_meta_after_manual_execution(tmp_path: Path) -> None:
    template_dir = tmp_path / "command_render_collect"
    template_dir.mkdir(parents=True)
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: command_render_collect",
                "outputs:",
                "  report_file:",
                "    path: report.txt",
                "run:",
                "  command: >-",
                '    printf "done\\n" > "./results/report.txt"',
                "",
            ]
        )
    )

    rendered = render_template(template_dir, outdir=tmp_path / "rendered")
    outdir = Path(rendered["history_outdir"])
    subprocess.run([str(outdir / "run.sh")], cwd=outdir, check=True)

    result = collect_run_outputs(outdir)
    meta = json.loads((outdir / ".linkar" / "meta.json").read_text(encoding="utf-8"))

    assert result["outputs"]["report_file"] == str((outdir / "results" / "report.txt").resolve())
    assert meta["outputs"]["report_file"] == str((outdir / "results" / "report.txt").resolve())
    assert result["state"] == "completed"
    assert meta["state"] == "completed"
    assert "collected_at" in meta


def test_collect_run_outputs_merges_template_outputs_contract(tmp_path: Path) -> None:
    outdir = tmp_path / "adoptable_project"
    linkar_dir = outdir / ".linkar"
    linkar_dir.mkdir(parents=True)
    fastq = outdir / "sample_R1_001.fastq.gz"
    report = outdir / "qc" / "multiqc" / "multiqc_report.html"
    report.parent.mkdir(parents=True)
    fastq.write_text("fastq\n", encoding="utf-8")
    report.write_text("report\n", encoding="utf-8")

    metadata = {
        "template": "demultiplex",
        "instance_id": "demultiplex_001",
        "params": {"sample_project": "adoptable_project"},
        "declared_outputs": {
            "results_dir": {"path": ".."},
            "multiqc_report": {"path": "../qc/multiqc/multiqc_report.html"},
        },
        "outputs": {},
    }
    (linkar_dir / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    (outdir / "template_outputs.json").write_text(
        json.dumps(
            {
                "template": "demultiplex",
                "outputs": {
                    "demux_fastq_files": [str(fastq.resolve())],
                    "multiqc_report": str(report.resolve()),
                },
            }
        ),
        encoding="utf-8",
    )

    result = collect_run_outputs(outdir)
    refreshed = json.loads((linkar_dir / "meta.json").read_text(encoding="utf-8"))

    assert result["outputs"]["demux_fastq_files"] == [str(fastq.resolve())]
    assert result["outputs"]["multiqc_report"] == str(report.resolve())
    assert refreshed["outputs"] == result["outputs"]
    assert refreshed["state"] == "completed"


def test_load_template_parses_tool_requirements(tmp_path: Path) -> None:
    template_dir = make_template(tmp_path / "templates", "tool_demo", "#!/usr/bin/env bash\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: tool_demo",
                "tools:",
                "  required:",
                "    - pixi",
                "  required_any:",
                "    - [bcl-convert, bcl_convert]",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )

    template = load_template(template_dir)

    assert template.tools_required == ["pixi"]
    assert template.tools_required_any == [["bcl-convert", "bcl_convert"]]


def test_load_template_rejects_invalid_tool_requirements(tmp_path: Path) -> None:
    template_dir = make_template(tmp_path / "templates", "broken_tools", "#!/usr/bin/env bash\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: broken_tools",
                "tools:",
                "  required_any:",
                "    - pixi",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )

    with pytest.raises(TemplateValidationError, match="tools.required_any entries must be non-empty lists"):
        load_template(template_dir)


def test_ensure_required_tools_available_reports_missing_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    template_dir = make_template(tmp_path / "templates", "missing_tools", "#!/usr/bin/env bash\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: missing_tools",
                "tools:",
                "  required:",
                "    - missingcmd",
                "  required_any:",
                "    - [tool_a, tool_b]",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )
    template = load_template(template_dir)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

    with pytest.raises(ExecutionError, match="missing required commands: missingcmd; missing any of: tool_a, tool_b"):
        ensure_required_tools_available(template)


def test_template_execution_environment_exposes_pixi_exe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pixi_exe = tmp_path / "pixi-bin" / "pixi"
    pixi_exe.parent.mkdir()
    pixi_exe.write_text("#!/usr/bin/env bash\nexit 0\n")
    pixi_exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    monkeypatch.setenv("PIXI_EXE", str(pixi_exe))

    env = template_execution_environment()

    assert env["PATH"].split(os.pathsep, maxsplit=1)[0] == str(pixi_exe.parent)

    template_dir = make_template(tmp_path / "templates", "pixi_tool", "#!/usr/bin/env bash\n")
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: pixi_tool",
                "tools:",
                "  required:",
                "    - pixi",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )
    ensure_required_tools_available(load_template(template_dir))


def test_run_template_checks_required_tools_before_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "tool_checked",
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf 'ran\\n' > \"${LINKAR_RESULTS_DIR}/done.txt\"\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: tool_checked",
                "params:",
                "  name:",
                "    type: str",
                "    required: true",
                "tools:",
                "  required:",
                "    - missingcmd",
                "run:",
                "  entry: run.sh",
                "  mode: direct",
                "",
            ]
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

    with pytest.raises(ExecutionError, match="Template 'tool_checked' cannot run because required tools are unavailable"):
        run_template(template_dir, params={"name": "demo"})


def test_render_template_checks_required_tools_before_creating_output_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template_dir = make_template(
        tmp_path / "templates",
        "tool_checked_render",
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf 'rendered\\n' > \"${LINKAR_RESULTS_DIR}/done.txt\"\n",
    )
    (template_dir / "linkar_template.yaml").write_text(
        "\n".join(
            [
                "id: tool_checked_render",
                "tools:",
                "  required:",
                "    - missingcmd",
                "run:",
                "  entry: run.sh",
                "  mode: render",
                "",
            ]
        )
    )
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    outdir = tmp_path / "rendered"

    with pytest.raises(
        ExecutionError,
        match="Template 'tool_checked_render' cannot run because required tools are unavailable",
    ):
        render_template(template_dir, outdir=outdir)

    assert not outdir.exists()


def test_next_instance_id_reserves_existing_records_and_orphan_directories(tmp_path: Path) -> None:
    project = load_project(init_project(tmp_path / "project"))
    project.data["templates"] = [{"id": "demo", "instance_id": "demo_006"}]
    state_dir = project.root / ".linkar"
    (state_dir / "runs" / "demo_008").mkdir(parents=True)
    (state_dir / "runtime").mkdir(exist_ok=True)
    (state_dir / "runtime" / "demo_010.json").write_text("{}")
    assert next_instance_id("demo", project) == "demo_011"


def test_project_alias_does_not_replace_an_ordinary_file(tmp_path: Path) -> None:
    history = tmp_path / "history"
    history.mkdir()
    alias = tmp_path / "demo"
    alias.write_text("important")
    with pytest.raises(ProjectValidationError, match="already exists"):
        sync_project_alias(history, alias)
    assert alias.read_text() == "important"


@pytest.mark.parametrize("adopted", [False, True])
def test_remove_run_with_protected_history_preserves_records(tmp_path: Path, adopted: bool) -> None:
    project = load_project(init_project(tmp_path / "project"))
    history = tmp_path / "shared"
    history.mkdir()
    (history / "important").write_text("data")
    project.data["templates"] = [
        {"id": "demo", "instance_id": "demo_001", "path": str(history), "adopted": adopted}
    ]
    if not adopted:
        project.data["templates"].append(
            {"id": "demo", "instance_id": "demo_002", "path": str(history)}
        )
    save_yaml(project.root / "project.yaml", project.data)
    with pytest.raises(ProjectValidationError, match="Cannot delete run files"):
        remove_project_run("demo_001", project=project, delete_files=True)
    assert (history / "important").read_text() == "data"
    assert load_project(project.root).data["templates"][0]["instance_id"] == "demo_001"


def test_run_stage_copy_tracks_execution_snapshot(tmp_path: Path) -> None:
    template = make_template(
        tmp_path, "stage_demo", '#!/usr/bin/env bash\ncat "$SAMPLESHEET" > results/copy.txt\n'
    )
    spec = template / "linkar_template.yaml"
    spec.write_text(spec.read_text().replace(
        "  name:\n    type: str\n    required: true",
        "  samplesheet:\n    type: path\n    required: true\n    stage: copy",
    ))
    source = tmp_path / "input.txt"
    source.write_text("source")
    result = run_template(template, params={"samplesheet": str(source)}, outdir=tmp_path / "out")
    outdir = Path(result["history_outdir"])
    assert (outdir / "results/copy.txt").read_text() == "source"
    meta = json.loads(Path(result["meta"]).read_text())
    record = meta["param_provenance"]["samplesheet"]["staged_file"]
    assert record["execution_sha256"] == record["render_sha256"]
    assert record["snapshot_path"] == "./input.txt"

    local = outdir / "input.txt"
    local.write_text("reviewed")
    result = run_template(template, params={"samplesheet": str(local)}, outdir=outdir)
    assert (outdir / "results/copy.txt").read_text() == "reviewed"
    meta = json.loads(Path(result["meta"]).read_text())
    assert meta["param_provenance"]["samplesheet"]["staged_file"]["original_path"] == str(local)
    assert local.read_text() == "reviewed"


def test_reused_command_launcher_preserves_edits_and_resets_flags(tmp_path: Path) -> None:
    template = tmp_path / "demo"
    template.mkdir()
    (template / "linkar_template.yaml").write_text(
        "id: demo\nparams:\n  prepare:\n    type: flag\n    default: false\n"
        "run:\n  mode: render\n  command: >-\n"
        "    printf '%s' \"${prepare}\" > ./results/flag.txt\n"
    )
    project = init_project(tmp_path / "project")
    first = render_template(template, params={"prepare": True}, project=project)
    launcher = Path(first["outdir"]) / "run.sh"
    launcher.write_text(launcher.read_text() + "\nprintf edited > ./results/edit.txt\n")
    edited_text = launcher.read_text()
    for _ in range(2):
        run_template(template, project=project)
        assert launcher.read_text() == edited_text
        assert (launcher.parent / "results/flag.txt").read_text() == "false"
        assert (launcher.parent / "results/edit.txt").read_text() == "edited"


def test_sensitive_params_and_generated_output_are_not_persisted(tmp_path: Path, capsys) -> None:
    pack = tmp_path / "pack"
    template = pack / "templates" / "secret_demo"
    template.mkdir(parents=True)
    (template / "linkar_template.yaml").write_text(
        "id: secret_demo\nparams:\n  token: {type: str, required: true}\nrun: {entry: script.sh}\n"
    )
    script = template / "script.sh"
    script.write_text('#!/bin/bash\nset -e\nprintf "%s\\n" "$TOKEN" generated-password"-value"\n')
    script.chmod(0o755)
    (pack / "linkar_usage.yaml").write_text(
        "templates:\n  secret_demo:\n    sensitive_params: [token]\n    sensitive_output: true\n"
    )
    project = init_project(tmp_path / "project")
    result = run_template(template, params={"token": "private-token-value"}, project=project, verbose=True)
    terminal = capsys.readouterr().out
    assert "private-token-value" in terminal and "generated-password-value" in terminal
    metadata = json.loads(Path(result["meta"]).read_text())
    assert metadata["params"]["token"] == "[REDACTED]"
    for path in (project.parent / ".linkar").rglob("*"):
        if path.is_file():
            assert b"private-token-value" not in path.read_bytes()
            assert b"generated-password-value" not in path.read_bytes()
    assert "private-token-value" not in project.read_text()
    assert json.loads(Path(result["runtime"]).read_text())["stdout"] == ""


def test_rendered_sensitive_params_require_reentry_for_reuse(tmp_path: Path) -> None:
    from linkar.errors import ParameterResolutionError

    pack = tmp_path / "pack"
    template = pack / "templates" / "secret_demo"
    template.mkdir(parents=True)
    (template / "linkar_template.yaml").write_text(
        "id: secret_demo\nparams:\n  token: {type: str, required: true}\nrun: {entry: script.sh, mode: render}\n"
    )
    script = template / "script.sh"
    script.write_text('#!/bin/bash\nset -e\nprintf "%s\\n" "$TOKEN"\n')
    script.chmod(0o755)
    (pack / "linkar_usage.yaml").write_text("templates:\n  secret_demo:\n    sensitive_params: [token]\n")
    project = init_project(tmp_path / "project")
    result = render_template(template, params={"token": "private-token-value"}, project=project)
    assert json.loads(Path(result["meta"]).read_text())["params"]["token"] == "[REDACTED]"
    launcher = Path(result["outdir"], "run.sh")
    assert launcher.stat().st_mode & 0o777 == 0o700
    assert "private-token-value" not in launcher.read_text()
    with pytest.raises(ParameterResolutionError, match="Missing required param: token"):
        run_template(template, project=project)


def test_run_command_sensitive_launcher_reads_environment(tmp_path: Path) -> None:
    template = tmp_path / "pack" / "templates" / "credentials"
    template.mkdir(parents=True)
    (template / "linkar_template.yaml").write_text(
        "id: credentials\nparams:\n  token: {type: str, required: true}\n"
        "run:\n  command: 'printf \"%s\\n\" \"${param:token}\"'\n"
    )
    (template.parents[1] / "linkar_usage.yaml").write_text(
        "templates:\n  credentials:\n    sensitive_params: [token]\n"
    )
    result = render_template(template, params={"token": "private-token-value"}, outdir=tmp_path / "render")
    launcher = Path(result["outdir"]) / "run.sh"
    assert "private-token-value" not in launcher.read_text()
    completed = subprocess.run(
        ["bash", str(launcher)], cwd=launcher.parent, env={**os.environ, "TOKEN": "manual-value"},
        capture_output=True, text=True, check=True,
    )
    assert completed.stdout.strip() == "manual-value"
