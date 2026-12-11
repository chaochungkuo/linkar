"""Discovery never installs software, fetches into a pack, or rewrites locks."""
from __future__ import annotations

import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError

from click.testing import CliRunner
import pytest
import yaml

from linkar.cli import app
from linkar.runtime.config import linkar_home_dir
from linkar.updates import discovery as probe
from linkar.updates import information as info
from linkar.updates import notice

REAL_RELEASE = probe.latest_release

@pytest.fixture(autouse=True)
def offline_release(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe, "latest_release", lambda deadline: {"latest_version": "9.0.0", "release_url": "https://github.com/chaochungkuo/linkar/releases/tag/v9.0.0"})


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True, stderr=subprocess.DEVNULL, timeout=5).strip()


def repository(root):
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    (root / "marker").write_text("old")
    git(root, "add", ".")
    git(root, "commit", "-qm", "old")
    return git(root, "rev-parse", "HEAD")


def register(ref, **kwargs):
    path = linkar_home_dir() / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"active_pack": "fixture", "packs": [{"id": "fixture", "ref": ref, **kwargs}]}))
    return path


def test_cached_read_never_fetches_creates_home_or_guesses_current(monkeypatch):
    monkeypatch.setattr(probe, "git", lambda *a, **k: pytest.fail("cached read invoked Git"))
    monkeypatch.setattr(probe, "latest_release", lambda *a: pytest.fail("cached read contacted network"))
    report = info.update_info()
    assert report["ok"] and not report["complete"]
    assert report["linkar"]["update_available"] is None
    assert report["linkar"]["stale"] and not linkar_home_dir().exists()


def test_global_branch_uses_ls_remote_without_cloning_or_fetching(tmp_path):
    upstream = tmp_path / "upstream"
    revision = repository(upstream)
    ref = "git+" + upstream.as_uri()
    config = register(ref)
    before = config.read_bytes()
    context = info.scope()
    assert not Path(context["packs"][0]["root"]).exists()
    report = info.update_info(refresh_remote=True)
    pack = report["packs"][0]
    assert report["ok"] and report["qualification"] == "not_evaluated"
    assert pack["status"] == "not_cached" and pack["latest_revision"] == revision
    assert pack["update_available"] is None
    assert not Path(pack["root"]).exists() and config.read_bytes() == before
    assert info.cache_path(context).stat().st_mode & 0o777 == 0o600


def test_dirty_local_checkout_compares_its_upstream_without_changing_files(tmp_path):
    upstream = tmp_path / "upstream"
    old = repository(upstream)
    local = tmp_path / "local"
    subprocess.run(["git", "clone", "--quiet", upstream.as_uri(), str(local)], check=True, timeout=5)
    (upstream / "marker").write_text("new")
    git(upstream, "commit", "-qam", "new")
    latest = git(upstream, "rev-parse", "HEAD")
    (local / "marker").write_text("user changes")
    (local / "untracked").write_text("retained")
    register(str(local))
    before = git(local, "status", "--porcelain")
    report = info.update_info(refresh_remote=True)
    pack = report["packs"][0]
    assert report["ok"] and pack["status"] == "upstream_changed"
    assert pack["installed_revision"] == old and pack["latest_revision"] == latest
    assert pack["maintenance"] == "external"
    assert git(local, "rev-parse", "HEAD") == old
    assert git(local, "rev-parse", "origin/main") == old
    assert git(local, "status", "--porcelain") == before
    assert (local / "marker").read_text() == "user changes"


def test_project_locks_and_explicit_commit_stay_pinned_without_resolution(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    path = project / "project.yaml"
    path.write_text(yaml.safe_dump({"id": "test", "packs": [{"id": "locked", "ref": "github:owner/pack", "revision": "a" * 40}]}))
    before = path.read_bytes()
    monkeypatch.setattr(probe, "remote_revision", lambda *a: pytest.fail("resolved pinned remote"))
    report = info.update_info(project=str(project), packs=("github:owner/other@" + "b" * 40,), refresh_remote=True)
    assert report["ok"] and len(report["packs"]) == 2
    assert all(p["status"] == "pinned" and not p["update_available"] for p in report["packs"])
    assert report["project"] == str(project)
    assert report["packs"][0]["installed_revision"] is None
    assert report["packs"][0]["pin_matches"] is None
    assert path.read_bytes() == before
    assert not (linkar_home_dir() / "assets").exists()


def test_annotated_tag_is_pinned_and_branch_with_same_name_wins(tmp_path):
    root = tmp_path / "repo"
    revision = repository(root)
    git(root, "tag", "-am", "stable", "stable")
    ref = "git+" + root.as_uri() + "@stable"
    register(ref)
    pack = info.update_info(refresh_remote=True)["packs"][0]
    assert pack["latest_revision"] == revision and pack["status"] == "pinned"
    assert probe.remote_revision(root.as_uri(), "refs/tags/stable", time.monotonic() + 2)["reference_kind"] == "tag"
    assert probe.remote_revision(root.as_uri(), "refs/heads/main", time.monotonic() + 2)["latest_revision"] == revision
    git(root, "branch", "stable")
    assert probe.remote_revision(root.as_uri(), "stable", time.monotonic() + 2)["reference_kind"] == "branch"


def test_refresh_failure_retains_last_good_evidence_and_exposes_error(monkeypatch):
    original = info.update_info(refresh_remote=True)
    checked = original["linkar"]["checked_at"]
    def fail(_):
        raise HTTPError("https://example.invalid", 403, "hidden", None, None)
    monkeypatch.setattr(probe, "latest_release", fail)
    report = info.update_info(refresh_remote=True)
    assert not report["ok"] and report["refresh_status"] == "failed"
    assert report["linkar"]["latest_version"] == "9.0.0"
    assert report["linkar"]["checked_at"] == checked
    assert report["linkar"]["stale"] and report["linkar"]["error"] == "remote_unavailable"


def test_offline_never_probes_network_and_is_not_reported_current(monkeypatch):
    monkeypatch.setenv("LINKAR_OFFLINE", "1")
    monkeypatch.setattr(probe, "latest_release", lambda *a: pytest.fail("offline request"))
    report = info.update_info(refresh_remote=True)
    assert not report["ok"] and report["linkar"]["error"] == "offline"
    assert report["linkar"]["update_available"] is None


def test_background_refresh_throttles_even_failures_and_excludes_concurrent_workers(monkeypatch):
    monkeypatch.setenv("LINKAR_OFFLINE", "1")
    context = info.scope()
    first = info.refresh(context, force=False)
    second = info.refresh(context, force=False)
    assert second["last_attempt_at"] == first["last_attempt_at"]
    path = info.cache_path(context)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert info.refresh(context)["refresh_status"] == "busy"


@pytest.mark.parametrize("value", ["[]", "{broken", '{"schema_version":99}', '{"schema_version":1,"linkar":null,"packs":[]}',
    '{"schema_version":1,"linkar":{"latest_version":[]},"packs":[]}',
    '{"schema_version":1,"last_attempt_at":NaN,"linkar":{},"packs":[]}'])
def test_invalid_cache_is_unknown_not_current(value):
    path = info.cache_path(info.scope())
    path.parent.mkdir(parents=True)
    path.write_text(value)
    report = info.update_info()
    assert report["linkar"]["update_available"] is None and report["linkar"]["stale"]


def test_cache_fifo_and_symlink_are_ignored_without_blocking(tmp_path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    assert info.read_cache(fifo) == {}
    link = tmp_path / "link"
    link.symlink_to(fifo)
    assert info.read_cache(link) == {}


@pytest.mark.parametrize("arguments", [["templates", "--format", "json"], ["templates", "--format=yaml"], ["serve"], ["mcp", "serve"], ["completion", "bash"], ["updates", "--refresh"], ["update"]])
def test_nonhuman_commands_do_not_read_cache_or_spawn(arguments, monkeypatch):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(notice, "scope", lambda *a: pytest.fail("should be disabled"))
    notice.maybe_notice(arguments)


@pytest.mark.parametrize("condition", ["pipe", "disabled", "offline", "completion"])
def test_automatic_notice_opt_outs(condition, monkeypatch):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: condition != "pipe")
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    if condition != "pipe":
        monkeypatch.setenv({"disabled": "LINKAR_NO_UPDATE_CHECK", "offline": "LINKAR_OFFLINE", "completion": "_LINKAR_COMPLETE"}[condition], "1")
    monkeypatch.setattr(notice, "scope", lambda *a: pytest.fail("should not read metadata"))
    notice.maybe_notice(["--help"])


def test_fresh_notice_goes_only_to_stderr_without_network_or_refresh(monkeypatch, capsys):
    info.update_info(refresh_remote=True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(notice.subprocess, "Popen", lambda *a, **k: pytest.fail("fresh cache spawned a worker"))
    notice.maybe_notice(["--help"])
    captured = capsys.readouterr()
    assert captured.out == "" and "Linkar update available:" in captured.err
    notice.maybe_notice(["--version"])
    assert "Linkar update available:" in capsys.readouterr().err


def test_cold_cache_starts_detached_worker_without_foreground_network(monkeypatch):
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    calls = []
    monkeypatch.setattr(notice.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(probe, "latest_release", lambda *a: pytest.fail("foreground network"))
    notice.maybe_notice(["--help"])
    assert len(calls) == 1 and calls[0][1]["start_new_session"] is True
    assert calls[0][1]["stderr"] == subprocess.DEVNULL


def test_changed_local_head_suppresses_stale_pack_notice(monkeypatch, capsys):
    register("github:owner/pack")
    monkeypatch.setattr(probe, "head", lambda *a: "a" * 40)
    monkeypatch.setattr(probe, "remote_revision", lambda *a: {"latest_revision": "b" * 40, "reference_kind": "branch"})
    info.update_info(refresh_remote=True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    notice.maybe_notice(["--help"])
    assert "Pack upstream changed" in capsys.readouterr().err
    monkeypatch.setattr(probe, "head", lambda *a: "b" * 40)
    notice.maybe_notice(["--help"])
    assert "Pack upstream changed" not in capsys.readouterr().err


@pytest.mark.parametrize("format", ["json", "yaml"])
def test_cli_structured_output_is_parseable_and_refresh_failure_nonzero(format, monkeypatch):
    runner = CliRunner()
    response = runner.invoke(app, ["updates", "--format", format])
    assert response.exit_code == 0
    parsed = json.loads(response.output) if format == "json" else yaml.safe_load(response.output)
    assert parsed["kind"] == "update_info" and parsed["qualification"] == "not_evaluated"
    monkeypatch.setenv("LINKAR_OFFLINE", "1")
    response = runner.invoke(app, ["updates", "--refresh", "--format", format])
    assert response.exit_code == 1
    parsed = json.loads(response.output) if format == "json" else yaml.safe_load(response.output)
    assert not parsed["ok"] and parsed["linkar"]["error"] == "offline"


def test_credentials_and_remote_helpers_never_reach_remote_probe(monkeypatch):
    register("git+https://user:secret@example.invalid/pack.git")
    monkeypatch.setattr(probe, "remote_revision", lambda *a: pytest.fail("unsafe remote"))
    report = info.update_info(refresh_remote=True)
    text = json.dumps(report)
    assert "secret" not in text and "user:" not in text
    assert report["packs"][0]["error"] == "unsafe_remote"
    with pytest.raises(probe.DiscoveryError):
        probe.safe_url("ext::execute helper")


def test_release_metadata_validates_stable_tag_and_response_size(monkeypatch):
    real = REAL_RELEASE
    def response(data):
        return io.BytesIO(data)
    monkeypatch.setattr(probe, "urlopen", lambda *a, **k: response(b'{"tag_name":"v2.0.0","draft":false,"prerelease":false}'))
    assert real(time.monotonic() + 2)["latest_version"] == "2.0.0"
    for data in (b'{"tag_name":"v2.0.0-rc1"}', b'[]', b'x' * (probe.LIMIT + 1)):
        monkeypatch.setattr(probe, "urlopen", lambda *a, **k: response(data))
        with pytest.raises((probe.DiscoveryError, ValueError)):
            real(time.monotonic() + 2)


def test_deadline_prevents_new_probe(monkeypatch):
    monkeypatch.setattr(probe.subprocess, "Popen", lambda *a, **k: pytest.fail("expired budget started command"))
    with pytest.raises(probe.DiscoveryError, match="timeout"):
        probe.git(["ls-remote", "--", "https://example.invalid", "HEAD"], time.monotonic() - 1)


def test_exhausted_total_budget_marks_remaining_packs_unknown(monkeypatch):
    register("github:owner/pack")
    clock = [100.0]
    monkeypatch.setattr(info.time, "monotonic", lambda: clock[0])
    def release(_):
        clock[0] += info.REFRESH_BUDGET + 1
        return {"latest_version": "9.0.0"}
    monkeypatch.setattr(probe, "latest_release", release)
    monkeypatch.setattr(probe, "head", lambda *a: pytest.fail("expired pack probe"))
    report = info.update_info(refresh_remote=True)
    assert not report["ok"] and not report["complete"]
    assert report["packs"][0]["error"] == "timeout"


def test_cli_main_renders_help_and_notice_in_separate_streams(monkeypatch):
    import linkar.cli as cli
    info.update_info(refresh_remote=True)
    class Terminal(io.StringIO):
        def isatty(self):
            return True
    stdout, stderr = Terminal(), Terminal()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setattr(sys, "argv", ["linkar", "--help"])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert exited.value.code == 0
    assert "Usage" in stdout.getvalue()
    assert "Linkar update available" not in stdout.getvalue()
    assert "Linkar update available" in stderr.getvalue()


def test_new_configuration_cannot_reuse_old_pack_snapshot():
    register("github:owner/pack")
    context = info.scope()
    report = info.result(context, {})
    wrong = {**context["packs"][0], "id": "different", "status": "upstream_changed",
             "update_available": True, "checked_at": time.time()}
    report.update(packs=[wrong])
    info.write_cache(info.cache_path(context), report)
    current = info.update_info()["packs"][0]
    assert current["id"] == "fixture" and current["status"] == "not_checked"


def test_explicit_context_is_forwarded_to_background_worker(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.yaml").write_text("id: fixture\npacks: []\n")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    commands = []
    monkeypatch.setattr(notice.subprocess, "Popen", lambda command, **k: commands.append(command))
    notice.maybe_notice(["run", "example", "--project=" + str(project), "--pack", "github:owner/pack"])
    assert commands[0][-4:] == ["--project", str(project), "--pack", "github:owner/pack"]


def test_stale_known_release_remains_visible_and_refreshes_in_background(monkeypatch, capsys):
    info.update_info(refresh_remote=True)
    path = info.cache_path(info.scope())
    cached = info.read_cache(path)
    cached["last_attempt_at"] -= info.TTL + 1
    cached["linkar"]["checked_at"] -= info.TTL + 1
    info.write_cache(path, cached)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    commands = []
    monkeypatch.setattr(notice.subprocess, "Popen", lambda command, **k: commands.append(command))
    notice.maybe_notice(["--help"])
    assert "cached; refresh needed" in capsys.readouterr().err
    assert len(commands) == 1


def test_timed_out_git_probe_terminates_its_process_group(monkeypatch):
    real_popen = subprocess.Popen
    children = []
    def sleeper(command, **kwargs):
        process = real_popen([sys.executable, "-c", "import time;time.sleep(10)"], **kwargs)
        children.append(process)
        return process
    monkeypatch.setattr(probe.subprocess, "Popen", sleeper)
    with pytest.raises(probe.DiscoveryError, match="timeout"):
        probe.git(["ls-remote", "--", "https://example.invalid", "HEAD"], time.monotonic() + 0.05)
    assert children and children[0].poll() is not None


def test_missing_posix_locking_does_not_break_cached_cli(monkeypatch):
    monkeypatch.setitem(sys.modules, "fcntl", None)
    runner = CliRunner()
    cached = runner.invoke(app, ["updates", "--format", "json"])
    assert cached.exit_code == 0 and json.loads(cached.output)["kind"] == "update_info"
    remote = runner.invoke(app, ["updates", "--refresh"])
    assert remote.exit_code == 1 and "POSIX" in remote.output


def test_cached_reads_do_not_require_posix_open_flags(monkeypatch):
    info.update_info(refresh_remote=True)
    monkeypatch.delattr(info.os, "O_NONBLOCK", raising=False)
    report = info.update_info()
    assert report["linkar"]["latest_version"] == "9.0.0"
    assert report["complete"] and not report["linkar"]["stale"]


def test_recorded_pin_is_not_fabricated_installed_identity(tmp_path):
    root = tmp_path / "local"
    observed = repository(root)
    register(str(root), revision="a" * 40)
    report = info.update_info(refresh_remote=True)
    pack = report["packs"][0]
    assert pack["installed_revision"] == observed
    assert pack["locked_revision"] == "a" * 40 and pack["pin_matches"] is False
    assert pack["status"] == "pinned" and pack["update_available"] is False
