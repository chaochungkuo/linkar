"""Durable local preparation and single-launch execution, without a scheduler."""
from __future__ import annotations

from linkar.runtime.maintenance import execution_guard

import fcntl
import json
import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from linkar.runtime.bindings import resolve_params_detailed_with_warnings
from linkar.runtime.runs import collect_outputs_from_declared, write_render_script
from linkar.runtime.shared import atomic_write_text, env_key, format_env_value, utc_now, write_json
from linkar.runtime.templates import load_template
from linkar.runtime.usage import redact, redact_params, sensitive_values, sensitive_names, sensitive_output
from linkar.runtime.process_output import BoundedLog
from .request import MachineError, bundle_hashes, canonical_hash, copy_tree, read_regular_json, read_regular_text, sha256, verify_revision

TERMINAL = {"succeeded", "failed"}
STOP_GRACE_SECONDS = 3
DRAIN_SECONDS = 2


def now() -> str:
    return utc_now().isoformat()


def root(document: dict[str, Any]) -> Path:
    workspace = Path(document["workspace"])
    for path in (workspace, workspace / ".linkar", workspace / ".linkar" / "machine"):
        if path.is_symlink() or path != path.resolve():
            raise MachineError("unsafe_workspace", "Machine state parents cannot traverse symlinks")
    return workspace / ".linkar" / "machine"


def load_json(path: Path) -> dict[str, Any]:
    return read_regular_json(path)


@contextmanager
def workspace_lock(document: dict[str, Any]):
    workspace = Path(document["workspace"])
    if workspace.exists() and not root(document).exists() and any(workspace.iterdir()):
        raise MachineError("workspace_in_use", "Machine workspace must be empty or already owned")
    root(document).mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root(document) / "lock"
    if path.is_symlink():
        raise MachineError("unsafe_workspace", "Execution lock cannot be a symlink")
    with path.open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MachineError("execution_busy", "This workspace is locked by another operation") from None
        yield


def state(document: dict[str, Any]) -> dict[str, Any]:
    result = load_json(root(document) / "state.json")
    if result.get("request_sha256") != canonical_hash(document) or result.get("execution_id") != document["execution_id"]:
        raise MachineError("request_conflict", "Execution identity or request content differs")
    if result.get("pending_event"):
        try:
            with workspace_lock(document):
                result = repair_pending(document, load_json(root(document) / "state.json"))
        except MachineError as exc:
            if exc.code != "execution_busy":
                raise
    return result


def repair_pending(document: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    if result.get("request_sha256") != canonical_hash(document) or result.get("execution_id") != document["execution_id"]:
        raise MachineError("request_conflict", "Execution identity or request content differs")
    event = result.get("pending_event")
    if not event:
        return result
    path = root(document) / "events.jsonl"
    content = read_regular_text(path, limit=1024 * 1024) if path.exists() else ""
    events = [json.loads(line) for line in content.splitlines() if line]
    previous = next((item for item in events if item.get("sequence") == event["sequence"]), None)
    if previous is not None and previous != event:
        raise MachineError("event_conflict", "Persisted lifecycle event conflicts with pending event")
    if previous is None:
        if events and events[-1]["sequence"] != event["sequence"] - 1:
            raise MachineError("event_conflict", "Lifecycle event sequence is discontinuous")
        atomic_write_text(path, content + json.dumps(event, sort_keys=True) + "\n")
    result = {key: value for key, value in result.items() if key != "pending_event"}
    write_json(root(document) / "state.json", result)
    return result


def transition(document: dict[str, Any], value: str, **fields: Any) -> dict[str, Any]:
    previous_path = root(document) / "state.json"
    previous = load_json(previous_path) if previous_path.exists() else {}
    result = {**previous, "schema_version": 1, "execution_id": document["execution_id"],
              "request_sha256": canonical_hash(document), "state": value,
              "updated_at": now(), **fields}
    sequence = previous.get("event_sequence", 0) + 1
    event = {"schema_version": 1, "execution_id": document["execution_id"],
             "sequence": sequence, "stage": value, "event": "state_changed", "timestamp": result["updated_at"]}
    result["event_sequence"] = sequence
    result["pending_event"] = event
    write_json(previous_path, result)
    return repair_pending(document, result)


@execution_guard
def prepare(document: dict[str, Any]) -> dict[str, Any]:
    with workspace_lock(document):
        if (root(document) / "state.json").exists():
            current = repair_pending(document, state(document))
            if current["state"] == "preparing":
                raise MachineError("needs_attention", "An interrupted preparation requires a new workspace")
            return current
        verify_revision(document)
        template_root = Path(document["pack"]) / "templates" / document["template_id"]
        if not template_root.resolve().is_relative_to(Path(document["pack"])):
            raise MachineError("unsafe_bundle", "Template escapes pack root")
        template = load_template(template_root)
        if template.id != document["template_id"]:
            raise MachineError("invalid_request", "Template identity differs from requested template")
        if template.render_command:
            raise MachineError("unsupported_template", "Machine preparation does not execute render hooks")
        if set(document["params"]) - set(template.params):
            raise MachineError("invalid_request", "Unknown template parameters")
        resolved, _provenance, _ = resolve_params_detailed_with_warnings(template, cli_params=document["params"])
        sensitive = sensitive_names(template)
        if any(item["param"] in sensitive for item in document.get("frozen_inputs", [])):
            raise MachineError("invalid_request", "Sensitive parameters cannot be frozen inputs")
        safe_params = redact_params(template, resolved)
        write_json(root(document) / "request.json", {**document, "params": redact_params(template, document["params"])})
        transition(document, "preparing", started_at=None, finished_at=None, success=None)
        workspace = Path(document["workspace"])
        copy_tree(template.root, workspace)
        helpers = Path(document["pack"]) / "functions"
        if helpers.exists():
            copy_tree(helpers, root(document) / "pack" / "functions")
        frozen = []
        for item in document.get("frozen_inputs", []):
            key = item["param"]
            source = Path(document["params"][key])
            if not source.is_file() or source.stat().st_size > 32 * 1024 * 1024 or sha256(source) != item["sha256"]:
                raise MachineError("input_changed", "Frozen input checksum does not match")
            target = root(document) / "frozen" / f"{key}-{source.name}"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            if sha256(target) != item["sha256"]:
                raise MachineError("input_changed", "Frozen input changed during capture")
            resolved[key] = str(target)
            frozen.append({"path": str(target), "sha256": item["sha256"], "param": key})
        # Snapshot helper files as well as the template. Machine mode does not
        # resolve mutable global packs or execute binding functions.
        discard_output = sensitive_output(template)
        template = replace(template, pack_root=root(document) / "pack")
        launcher = write_render_script(workspace / "run.sh", template, resolved,
                                       document["execution_id"], None, workspace, sensitive=sensitive)
        if sensitive:
            launcher.chmod(0o700)
        prepared_params = {**resolved, **{key: safe_params[key] for key in sensitive if key in safe_params}}
        prepared = {"params": prepared_params, "sensitive_params": sorted(sensitive), "sensitive_output": discard_output, "frozen_inputs": frozen,
                    "command": ["bash", str(launcher)], "outputs": template.outputs,
                    "cleanup": template.cleanup, "template_version": template.version,
                    "bundle": bundle_hashes(workspace)}
        write_json(root(document) / "prepared.json", prepared)
        write_json(workspace / ".linkar" / "meta.json", {
            "template": template.id, "instance_id": document["execution_id"],
            "machine_execution": True, "state": "prepared", "workspace": ".",
            "cleanup": template.cleanup, "declared_outputs": template.outputs,
            "run_mode": "machine", "params": prepared_params})
        return transition(document, "prepared", prepared_sha256=sha256(root(document) / "prepared.json"))


def validate_outputs(workspace: Path, declared: dict[str, Any]) -> dict[str, Any]:
    results = (workspace / "results").resolve()
    if results != workspace / "results":
        raise MachineError("invalid_outputs", "Results root cannot be a symlink")
    for name, spec in declared.items():
        spec = spec or {}
        for key in ("path", "glob"):
            value = spec.get(key)
            if value is not None and (not isinstance(value, str) or Path(value).is_absolute() or ".." in Path(value).parts):
                raise MachineError("invalid_outputs", f"Output {name} has an unsafe path")
    outputs = collect_outputs_from_declared(declared, workspace)
    for name, spec in declared.items():
        spec = spec or {}
        value = outputs.get(name)
        values = value if isinstance(value, list) else [value] if value else []
        if (spec.get("required") and not values) or len(values) < spec.get("min_count", 0):
            raise MachineError("missing_outputs", f"Required output is missing: {name}")
        for value in values:
            if not Path(value).resolve().is_relative_to(results):
                raise MachineError("invalid_outputs", f"Output escapes results: {name}")
    return outputs


@execution_guard
def execute(document: dict[str, Any]) -> dict[str, Any]:
    with workspace_lock(document):
        current = repair_pending(document, state(document))
        if current["state"] in TERMINAL:
            return current
        if current["state"] != "prepared":
            raise MachineError("needs_attention", "Existing launch intent must be reconciled, never replayed")
        if sha256(root(document) / "prepared.json") != current.get("prepared_sha256"):
            raise MachineError("bundle_changed", "Prepared execution definition changed")
        prepared = load_json(root(document) / "prepared.json")
        workspace = Path(document["workspace"])
        if bundle_hashes(workspace) != prepared["bundle"]:
            raise MachineError("bundle_changed", "Prepared files changed; use a new reviewed workspace")
        for item in prepared["frozen_inputs"]:
            if sha256(Path(item["path"])) != item["sha256"]:
                raise MachineError("input_changed", "Prepared input checksum differs")
        execution_params = dict(prepared["params"])
        secrets = []
        if prepared.get("sensitive_params"):
            template = load_template(workspace)
            resolved, _, _ = resolve_params_detailed_with_warnings(template, cli_params=document["params"])
            for key in prepared["sensitive_params"]:
                if key in resolved:
                    execution_params[key] = resolved[key]
            secrets = sensitive_values(set(prepared["sensitive_params"]), resolved)
        environment = os.environ.copy()
        for key in list(environment):
            if key.startswith("LINKAR_"):
                environment.pop(key)
        environment.update({env_key(key): format_env_value(value) for key, value in execution_params.items()})
        environment.update({"LINKAR_EXECUTION_ID": document["execution_id"],
                            "LINKAR_EVENT_FILE": str(root(document) / "template_events.jsonl"),
                            "LINKAR_PACK_ROOT": str(root(document) / "pack")})
        manifest = next((item for item in prepared["frozen_inputs"] if item["param"] == "samplesheet"), None)
        if manifest:
            environment["LINKAR_SAMPLESHEET_SHA256"] = manifest["sha256"]
        transition(document, "launching", started_at=now())
        process = None
        received = []
        previous_handlers = {}

        def terminate(signum, _frame):
            received.append((signum, time.monotonic()))
            if process is not None and process.poll() is None:
                try:
                    os.killpg(process.pid, signum)
                except ProcessLookupError:
                    pass

        for signum in (signal.SIGTERM, signal.SIGINT):
            previous_handlers[signum] = signal.signal(signum, terminate)
        try:
            if received:
                return transition(document, "failed", success=False, finished_at=now(), returncode=-received[-1][0])
            process = subprocess.Popen(prepared["command"], cwd=workspace, env=environment,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            if received:
                terminate(received[-1][0], None)
            transition(document, "running", pid=process.pid)
            logs = [BoundedLog(root(document) / name, secrets, discard=prepared.get("sensitive_output", False)) for name in ("stdout.log", "stderr.log")]
            threads = [threading.Thread(target=log.pump, args=(stream,), daemon=True)
                       for log, stream in zip(logs, (process.stdout, process.stderr))]
            for thread in threads:
                thread.start()
            while True:
                try:
                    returncode = process.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    if received and time.monotonic() - received[0][1] >= STOP_GRACE_SECONDS:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        try:
                            returncode = process.wait(timeout=DRAIN_SECONDS)
                        except subprocess.TimeoutExpired:
                            raise MachineError("needs_attention", "Process did not stop after escalation") from None
                        break
            for thread in threads:
                thread.join(timeout=DRAIN_SECONDS)
            if any(thread.is_alive() for thread in threads):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                for thread in threads:
                    thread.join(timeout=DRAIN_SECONDS)
                if any(thread.is_alive() for thread in threads):
                    raise MachineError("needs_attention", "Descendant log pipes remain open")
                # The shell's zero exit did not establish completion of its
                # remaining children. Killing a possible output writer cannot
                # produce a validated success for this attempt.
                return transition(document, "failed", success=False, returncode=returncode,
                                  failure_code="descendant_processes", finished_at=now())
            if any(log.error for log in logs):
                raise MachineError("needs_attention", "Execution logs could not be persisted")
            log_fields = {"stdout_bytes": logs[0].total, "stderr_bytes": logs[1].total}
            if returncode != 0 or received:
                return transition(document, "failed", success=False, returncode=returncode,
                                  finished_at=now(), **log_fields)
            transition(document, "validating", returncode=returncode, **log_fields)
            try:
                outputs = validate_outputs(workspace, prepared["outputs"])
            except MachineError as exc:
                return transition(document, "failed", success=False, failure_code=exc.code,
                                  finished_at=now())
            meta_path = workspace / ".linkar" / "meta.json"
            metadata = load_json(meta_path)
            outputs = redact(outputs, secrets)
            metadata.update({"state": "completed", "outputs": outputs})
            write_json(meta_path, metadata)
            write_json(root(document) / "outputs.json", outputs)
            return transition(document, "succeeded", success=True, finished_at=now(),
                              output_count=len(outputs))
        except OSError:
            # Failure before Popen returns is known; later I/O failures can leave
            # a live process, so retain the launch fence for supervisor recovery.
            if process is None:
                return transition(document, "failed", success=False, failure_code="launch_failed", finished_at=now())
            raise MachineError("needs_attention", "Execution I/O failed; inspect supervisor before recovery") from None
        finally:
            for signum, handler in previous_handlers.items():
                signal.signal(signum, handler)
