from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from linkar.machine_support.execution import prepare, execute, state
from linkar.machine_support.request import MachineError, read_request
from linkar.runtime.cleanup import clean_project_artifacts
from linkar.runtime.runs import collect_run_outputs
from linkar.runtime.runs import execute_subprocess
from linkar.runtime.runs import run_template
from linkar.runtime.shared import write_json


@pytest.fixture
def request_file(tmp_path):
    pack = tmp_path / "pack"
    template = pack / "templates" / "demo"
    template.mkdir(parents=True)
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("sample,index\nsynthetic,ACGT\n")
    (template / "script.sh").write_text(
        '#!/bin/bash\nset -euo pipefail\nmkdir -p results\n'
        'echo launched >> "${LINKAR_OUTPUT_DIR}/launch_count"\n'
        'cp "$SAMPLESHEET" results/output.txt\n'
    )
    (template / "script.sh").chmod(0o755)
    (template / "linkar_template.yaml").write_text(yaml.safe_dump({
        "id": "demo", "version": "1.0.0", "params": {"samplesheet": {"type": "path", "required": True}},
        "outputs": {"output": {"path": "output.txt", "required": True}},
        "cleanup": [{"path": "scratch", "type": "dir"}], "run": {"entry": "script.sh"}}))
    document = {"schema_version": 1, "execution_id": "synthetic-001", "template_id": "demo",
                "pack": str(pack), "workspace": str(tmp_path / "run"),
                "params": {"samplesheet": str(manifest)},
                "frozen_inputs": [{"param": "samplesheet", "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}]}
    path = tmp_path / "request.json"
    write_json(path, document)
    return path


def document(request_file):
    return read_request(request_file)


def run_cli(request_file, command, **kwargs):
    return subprocess.run([sys.executable, "-m", "linkar.machine", command, "--request", str(request_file)],
                          capture_output=True, text=True, timeout=10, **kwargs)


def wait_state(doc, expected):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        current = state(doc)
        if current["state"] == expected:
            return current
        time.sleep(0.01)
    raise AssertionError(f"Did not reach {expected}")


def test_prepare_is_idempotent_and_execution_is_single_launch(request_file):
    doc = document(request_file)
    first = prepare(doc)
    assert first["state"] == "prepared" and first["success"] is None
    assert prepare(doc) == first
    result = execute(doc)
    assert result["state"] == "succeeded"
    assert execute(doc) == result
    workspace = Path(doc["workspace"])
    assert (workspace / "launch_count").read_text().splitlines() == ["launched"]
    assert (workspace / "results" / "output.txt").read_text().startswith("sample,index")
    events = [json.loads(line) for line in (workspace / ".linkar/machine/events.jsonl").read_text().splitlines()]
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert [event["stage"] for event in events] == ["preparing", "prepared", "launching", "running", "validating", "succeeded"]


def test_conflicting_request_and_modified_prepared_script_are_rejected(request_file):
    doc = document(request_file)
    prepare(doc)
    conflicting = {**doc, "execution_id": "another"}
    with pytest.raises(MachineError, match="identity"):
        prepare(conflicting)
    (Path(doc["workspace"]) / "run.sh").write_text("exit 0\n")
    with pytest.raises(MachineError, match="Prepared files changed"):
        execute(doc)
    assert not (Path(doc["workspace"]) / "launch_count").exists()


def test_modified_execution_definition_is_rejected(request_file):
    doc = document(request_file)
    prepare(doc)
    path = Path(doc["workspace"]) / ".linkar/machine/prepared.json"
    prepared = json.loads(path.read_text())
    prepared["command"] = ["bash", "-c", "touch launched"]
    write_json(path, prepared)
    with pytest.raises(MachineError, match="definition changed"):
        execute(doc)


def test_frozen_source_is_captured_and_does_not_follow_later_edits(request_file):
    doc = document(request_file)
    prepare(doc)
    Path(doc["params"]["samplesheet"]).write_text("changed")
    assert execute(doc)["state"] == "succeeded"
    assert "synthetic" in (Path(doc["workspace"]) / "results/output.txt").read_text()


def test_wrong_frozen_checksum_blocks_preparation(request_file):
    doc = document(request_file)
    Path(doc["params"]["samplesheet"]).write_text("changed")
    with pytest.raises(MachineError, match="checksum"):
        prepare(doc)
    assert state(doc)["state"] == "preparing"
    with pytest.raises(MachineError, match="interrupted preparation"):
        prepare(doc)


def test_missing_required_output_fails_despite_zero_exit(request_file):
    doc = document(request_file)
    (Path(doc["pack"]) / "templates/demo/script.sh").write_text("#!/bin/bash\nexit 0\n")
    prepare(doc)
    result = execute(doc)
    assert result["state"] == "failed" and result["returncode"] == 0
    assert result["failure_code"] == "missing_outputs"
    assert execute(doc) == result


def test_nonzero_exit_is_retained_and_not_retried(request_file):
    doc = document(request_file)
    script = Path(doc["pack"]) / "templates/demo/script.sh"
    script.write_text(script.read_text() + "echo synthetic-failure >&2\nexit 17\n")
    prepare(doc)
    result = execute(doc)
    assert result["state"] == "failed" and result["returncode"] == 17
    assert execute(doc) == result
    assert "synthetic-failure" in (Path(doc["workspace"]) / ".linkar/machine/stderr.log").read_text()


def test_logs_are_bounded_and_do_not_pollute_machine_stdout(request_file):
    doc = document(request_file)
    script = Path(doc["pack"]) / "templates/demo/script.sh"
    script.write_text(script.read_text() + f"{sys.executable} -c 'import sys; sys.stdout.write(\"x\" * 5000000)'\n")
    assert run_cli(request_file, "prepare").returncode == 0
    result = run_cli(request_file, "execute")
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["data"]["stdout_bytes"] == 5000000
    logs = list((Path(doc["workspace"]) / ".linkar/machine").glob("stdout.log*"))
    assert len(logs) <= 2 and sum(path.stat().st_size for path in logs) <= 2 * 1024 * 1024
    assert len(result.stdout) < 65536


def test_status_is_readable_while_locked_and_duplicate_launch_is_refused(request_file):
    doc = document(request_file)
    script = Path(doc["pack"]) / "templates/demo/script.sh"
    script.write_text(script.read_text() + "sleep 30\n")
    prepare(doc)
    process = subprocess.Popen([sys.executable, "-m", "linkar.machine", "execute", "--request", str(request_file)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        wait_state(doc, "running")
        status = run_cli(request_file, "status")
        assert json.loads(status.stdout)["data"]["state"] == "running"
        duplicate = run_cli(request_file, "execute")
        assert duplicate.returncode == 1
        assert json.loads(duplicate.stdout)["error"]["code"] == "execution_busy"
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=5)
        assert state(doc)["state"] == "failed"
        assert (Path(doc["workspace"]) / "launch_count").read_text().splitlines() == ["launched"]
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)


def test_hard_killed_runner_leaves_launch_fence(request_file):
    doc = document(request_file)
    script = Path(doc["pack"]) / "templates/demo/script.sh"
    script.write_text(script.read_text() + "sleep 30\n")
    prepare(doc)
    process = subprocess.Popen([sys.executable, "-m", "linkar.machine", "execute", "--request", str(request_file)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    group = None
    try:
        group = wait_state(doc, "running")["pid"]
        process.kill()
        process.communicate(timeout=5)
        retry = run_cli(request_file, "execute")
        assert json.loads(retry.stdout)["error"]["code"] == "needs_attention"
    finally:
        if group:
            try:
                os.killpg(group, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)


def test_collect_cannot_manufacture_machine_success_and_cleanup_is_frozen(request_file):
    doc = document(request_file)
    prepare(doc)
    workspace = Path(doc["workspace"])
    with pytest.raises(Exception, match="Machine-owned"):
        collect_run_outputs(workspace)
    with pytest.raises(Exception, match="validated execution success"):
        clean_project_artifacts(workspace)
    execute(doc)
    (workspace / "scratch").mkdir()
    result = clean_project_artifacts(workspace)
    assert result["count"] == 1 and not (workspace / "scratch").exists()
    assert result["templates"][0]["rules_source"] == "frozen machine metadata"
    assert (workspace / ".linkar/machine/state.json").exists()


def test_atomic_write_retains_previous_document_on_replace_failure(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    write_json(path, {"state": "prepared"})
    def refuse(*_args):
        raise OSError("synthetic disk error")
    monkeypatch.setattr("linkar.runtime.shared.os.replace", refuse)
    with pytest.raises(OSError):
        write_json(path, {"state": "running"})
    assert json.loads(path.read_text()) == {"state": "prepared"}
    assert sorted(item.name for item in tmp_path.iterdir()) == ["state.json"]


def test_nested_state_symlink_and_template_identity_are_rejected(request_file, tmp_path):
    doc = document(request_file)
    workspace = Path(doc["workspace"])
    workspace.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (workspace / ".linkar").symlink_to(external, target_is_directory=True)
    with pytest.raises(MachineError, match="symlinks"):
        prepare(doc)
    assert not list(external.iterdir())
    (workspace / ".linkar").unlink()
    spec = Path(doc["pack"]) / "templates/demo/linkar_template.yaml"
    content = yaml.safe_load(spec.read_text())
    content["id"] = "different"
    spec.write_text(yaml.safe_dump(content))
    with pytest.raises(MachineError, match="identity differs"):
        prepare(doc)


def test_added_symlink_directory_cannot_escape_bundle_verification(request_file, tmp_path):
    doc = document(request_file)
    prepare(doc)
    external = tmp_path / "external"
    external.mkdir()
    (Path(doc["workspace"]) / "new-assets").symlink_to(external, target_is_directory=True)
    with pytest.raises(MachineError, match="symlink"):
        execute(doc)


def test_terminal_event_is_repaired_after_journal_write_failure(request_file, monkeypatch):
    doc = document(request_file)
    prepare(doc)
    from linkar.machine_support import execution
    original = execution.atomic_write_text
    refused = False
    def fail_terminal(path, content):
        nonlocal refused
        if path.name == "events.jsonl" and '"stage": "succeeded"' in content and not refused:
            refused = True
            raise OSError("synthetic event journal disk error")
        return original(path, content)
    monkeypatch.setattr(execution, "atomic_write_text", fail_terminal)
    with pytest.raises(MachineError, match="I/O failed"):
        execute(doc)
    snapshot = state(doc)
    assert snapshot["state"] == "succeeded" and "pending_event" not in snapshot
    assert execute(doc) == snapshot
    events = [json.loads(line) for line in (Path(doc["workspace"]) / ".linkar/machine/events.jsonl").read_text().splitlines()]
    assert [event["stage"] for event in events].count("succeeded") == 1
    assert (Path(doc["workspace"]) / "launch_count").read_text().splitlines() == ["launched"]


def test_signal_escalates_when_child_ignores_term(request_file):
    doc = document(request_file)
    script = Path(doc["pack"]) / "templates/demo/script.sh"
    script.write_text(script.read_text() + "trap '' TERM\ntouch term_ready\nwhile :; do sleep .1; done\n")
    prepare(doc)
    process = subprocess.Popen([sys.executable, "-m", "linkar.machine", "execute", "--request", str(request_file)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        wait_state(doc, "running")
        # Wait for the child to install its handler without making correctness
        # depend on scheduler timing: its loop follows the durable marker.
        deadline = time.monotonic() + 2
        while not (Path(doc["workspace"]) / "term_ready").exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert (Path(doc["workspace"]) / "term_ready").exists()
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=6)
        assert state(doc)["state"] == "failed"
    finally:
        if process.poll() is None:
            os.killpg(state(doc)["pid"], signal.SIGKILL)
            process.kill()
            process.communicate(timeout=5)


def test_generic_capture_replaces_invalid_utf8_and_preserves_umask(tmp_path):
    result, _, _ = execute_subprocess([sys.executable, "-c", "import os; os.write(1,bytes([255]))"],
                                     cwd=tmp_path, env=os.environ.copy())
    assert result.returncode == 0 and result.stdout == "\ufffd"
    path = tmp_path / "manual.json"
    ordinary = tmp_path / "ordinary.txt"
    ordinary.write_text("test")
    write_json(path, {"state": "rendered"})
    assert (path.stat().st_mode & 0o777) == (ordinary.stat().st_mode & 0o777)


def test_fifo_request_is_rejected_without_blocking(tmp_path):
    fifo = tmp_path / "request.json"
    os.mkfifo(fifo)
    result = run_cli(fifo, "prepare")
    assert result.returncode == 1


def test_fifo_prepared_definition_is_rejected_without_blocking(request_file):
    doc = document(request_file)
    prepare(doc)
    path = Path(doc["workspace"]) / ".linkar/machine/prepared.json"
    path.unlink()
    os.mkfifo(path)
    result = run_cli(request_file, "execute")
    assert result.returncode == 1
    assert json.loads(result.stdout)["error"]["code"] == "invalid_state"


def test_manual_run_has_prestart_record_and_interrupt_is_not_success(request_file, monkeypatch, tmp_path):
    doc = document(request_file)
    monkeypatch.chdir(tmp_path)
    def interrupt(_command, *, cwd, **_kwargs):
        snapshot = json.loads((cwd / ".linkar/runtime.json").read_text())
        assert snapshot["state"] == "running" and snapshot["success"] is None
        raise KeyboardInterrupt()
    monkeypatch.setattr("linkar.runtime.runs.execute_subprocess", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run_template(str(Path(doc["pack"]) / "templates/demo"), params=doc["params"], outdir=doc["workspace"])
    snapshot = json.loads((Path(doc["workspace"]) / ".linkar/runtime.json").read_text())
    assert snapshot["state"] == "interrupted" and snapshot["success"] is None


def test_manual_output_capture_retains_only_bounded_tail(tmp_path):
    result, _, _ = execute_subprocess([sys.executable, "-c", "import sys; sys.stdout.write('x'*4000000+'END')"],
                                     cwd=tmp_path, env=os.environ.copy())
    assert result.returncode == 0 and result.stdout.endswith("END")
    assert len(result.stdout) == 1024 * 1024
    assert sum(path.stat().st_size for path in (tmp_path / ".linkar/logs").glob("stdout.log*")) <= 2 * 1024 * 1024


def test_zero_exit_with_remaining_output_writer_is_not_success(request_file):
    doc = document(request_file)
    script = Path(doc["pack"]) / "templates/demo/script.sh"
    script.write_text(script.read_text() + "sleep 30 &\nexit 0\n")
    prepare(doc)
    result = execute(doc)
    assert result["state"] == "failed" and result["returncode"] == 0
    assert result["failure_code"] == "descendant_processes"


@pytest.mark.parametrize("field,value", [("schema_version", True), ("execution_id", "../escape"),
                                        ("template_id", "../escape"), ("unknown", 1)])
def test_invalid_requests_fail_before_workspace_creation(request_file, field, value):
    doc = json.loads(request_file.read_text())
    doc[field] = value
    write_json(request_file, doc)
    result = run_cli(request_file, "prepare")
    assert result.returncode == 1 and json.loads(result.stdout)["ok"] is False
    assert not Path(doc["workspace"]).exists()


def test_machine_sensitive_parameter_redacts_records_and_logs(request_file):
    doc = document(request_file)
    pack = Path(doc["pack"])
    template = pack / "templates" / "demo"
    spec = yaml.safe_load((template / "linkar_template.yaml").read_text())
    spec["params"]["token"] = {"type": "str", "required": True}
    (template / "linkar_template.yaml").write_text(yaml.safe_dump(spec))
    (pack / "linkar_usage.yaml").write_text("templates:\n  demo:\n    sensitive_params: [token]\n")
    with (template / "script.sh").open("a") as script:
        script.write('printf "%s\\n" "$TOKEN"\n')
    doc["params"]["token"] = "machine-secret-value"
    prepare(doc)
    assert execute(doc)["state"] == "succeeded"
    workspace = Path(doc["workspace"])
    for path in (workspace / ".linkar").rglob("*"):
        if path.is_file():
            assert b"machine-secret-value" not in path.read_bytes()
    assert "[REDACTED]" in (workspace / ".linkar/machine/stdout.log").read_text()
    assert "machine-secret-value" not in (workspace / "run.sh").read_text()
