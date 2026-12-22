"""Updater checks use local Git repositories and fake installers, never real upgrades."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from click.testing import CliRunner
import pytest
import yaml

from linkar import __version__
from linkar.assets import asset_cache_dir, update_remote_asset
from linkar.cli import app
from linkar.errors import LinkarError
from linkar.runtime.maintenance import maintenance_lock
from linkar.runtime.pack_validation import validate_pack
from linkar.updates import install, service, source
from linkar.updates.install import Installation
from linkar.updates.source import UpdateError


def git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def commit(root):
    git(root, "add", ".")
    git(root, "commit", "-qm", "fixture")
    return git(root, "rev-parse", "HEAD")


def make_pack(root):
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Synthetic")
    git(root, "config", "user.email", "synthetic@example.invalid")
    (root / "linkar_pack.yaml").write_text("templates: {}\n")
    (root / "templates").mkdir()
    (root / "templates/.gitkeep").touch()
    commit(root)
    return "git+" + root.as_uri()


@pytest.fixture
def update_context(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("LINKAR_HOME", str(home))
    installation = Installation("pipx", tmp_path / "venv", tmp_path / "venv/bin/python",
                                "0.9.0", "a" * 40, "/fake/pipx")
    monkeypatch.setattr(service, "detect_installation", lambda: installation)
    candidate = {"version": "0.10.0", "revision": "b" * 40,
                 "source": "ci_main", "requires_python": ">=3.9"}
    monkeypatch.setattr(service, "linkar_candidate", lambda _: dict(candidate))
    calls = []
    monkeypatch.setattr(service, "apply_installation", lambda *args: calls.append(args))
    return home, installation, candidate, calls


def configure(home, refs):
    home.mkdir(exist_ok=True)
    path = home / "config.yaml"
    data = {"packs": [{"id": f"pack{i}", "ref": ref} for i, ref in enumerate(refs)]}
    path.write_text(yaml.safe_dump(data))
    return path.read_bytes()


def test_check_is_read_only_even_without_existing_home(update_context):
    home, _, _, calls = update_context
    result = service.perform_update(check=True, all_packs=True)
    assert result["ok"] and result["linkar"]["status"] == "available"
    assert not home.exists() and not calls


def test_all_updates_global_cache_but_retains_project_lock_and_config(tmp_path, update_context):
    home, _, _, calls = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    original_config = configure(home, [ref])
    project = tmp_path / "project.yaml"
    project.write_text(yaml.safe_dump({"packs": [{"ref": ref, "revision": before}]}))
    project_bytes = project.read_bytes()
    (tmp_path / "origin/new.txt").write_text("new")
    after = commit(tmp_path / "origin")
    checked = service.perform_update(all_packs=True, check=True)
    assert checked["packs"][0]["status"] == "available"
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == before
    assert not calls
    result = service.perform_update(all_packs=True)
    assert result["ok"] and result["outcome"] == "completed" and len(calls) == 1
    assert result["packs"][0]["status"] == "updated"
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == after
    assert (home / "config.yaml").read_bytes() == original_config
    assert project.read_bytes() == project_bytes
    assert Path(result["receipt"]).stat().st_mode & 0o777 == 0o600


def test_update_alone_never_fetches_or_updates_pack(tmp_path, update_context, monkeypatch):
    home, _, _, calls = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    configure(home, [ref])
    monkeypatch.setattr(service, "stage_repository", lambda *a: pytest.fail("Unexpected pack fetch"))
    result = service.perform_update()
    assert result["ok"] and len(calls) == 1
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == before


@pytest.mark.parametrize("problem", ["dirty", "incompatible", "invalid_spec", "diverged"])
def test_pack_preflight_failure_blocks_every_mutation(tmp_path, update_context, problem):
    home, _, _, calls = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    configure(home, [ref])
    if problem == "dirty":
        (asset_cache_dir(ref) / "uncommitted.txt").write_text("keep")
    elif problem == "diverged":
        git(asset_cache_dir(ref), "config", "user.name", "Synthetic")
        git(asset_cache_dir(ref), "config", "user.email", "synthetic@example.invalid")
        (asset_cache_dir(ref) / "local.txt").write_text("keep")
        before = commit(asset_cache_dir(ref))
        (tmp_path / "origin/upstream.txt").write_text("different")
        commit(tmp_path / "origin")
    else:
        requirement = ">=99" if problem == "incompatible" else "broken!"
        (tmp_path / "origin/linkar_pack.yaml").write_text(
            yaml.safe_dump({"templates": {}, "compatibility": {"linkar": requirement}}))
        commit(tmp_path / "origin")
    result = service.perform_update(all_packs=True)
    assert not result["ok"] and result["packs"][0]["status"] == "blocked"
    assert not calls and git(asset_cache_dir(ref), "rev-parse", "HEAD") == before


def test_pinned_and_local_packs_not_retargeted(tmp_path, update_context):
    home, _, _, _ = update_context
    ref = make_pack(tmp_path / "origin")
    first = git(tmp_path / "origin", "rev-parse", "HEAD")
    pinned = ref + "@" + first
    update_remote_asset(pinned)
    (tmp_path / "origin/later.txt").write_text("new")
    commit(tmp_path / "origin")
    configure(home, [pinned, str(tmp_path / "origin")])
    result = service.perform_update(all_packs=True)
    assert result["ok"]
    assert [item["status"] for item in result["packs"]] == ["pinned", "skipped"]
    assert git(asset_cache_dir(pinned), "rev-parse", "HEAD") == first


def test_no_release_downgrade(update_context):
    _, installation, _, calls = update_context
    installation.version = "1.0.0"
    result = service.perform_update()
    assert result["linkar"]["status"] == "unchanged" and not calls
    assert result["linkar"]["after"] == "1.0.0"


def test_self_failure_stops_packs_and_retains_uncertain_receipt(tmp_path, update_context, monkeypatch):
    home, _, _, _ = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    configure(home, [ref])
    (tmp_path / "origin/new.txt").write_text("new")
    commit(tmp_path / "origin")
    def fail(*args):
        raise UpdateError("Synthetic installer failure")
    monkeypatch.setattr(service, "apply_installation", fail)
    result = service.perform_update(all_packs=True)
    assert not result["ok"] and result["outcome"] == "needs_attention"
    assert result["linkar"]["status"] == "needs_attention"
    assert result["linkar"]["after"] is None
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == before
    assert json.loads(Path(result["receipt"]).read_text())["outcome"] == "needs_attention"


def test_partial_pack_failure_reports_actual_successes(tmp_path, update_context, monkeypatch):
    home, _, _, _ = update_context
    refs = [make_pack(tmp_path / f"origin{i}") for i in range(2)]
    before = [update_remote_asset(ref).after for ref in refs]
    configure(home, refs)
    for i in range(2):
        (tmp_path / f"origin{i}/new.txt").write_text("new")
        commit(tmp_path / f"origin{i}")
    original = service.install_pack
    def install_one(action):
        if action["report"]["id"] == "pack1":
            raise UpdateError("Synthetic second pack failure")
        original(action)
    monkeypatch.setattr(service, "install_pack", install_one)
    result = service.perform_update(all_packs=True)
    assert not result["ok"]
    assert [item["status"] for item in result["packs"]] == ["updated", "needs_attention"]
    assert git(asset_cache_dir(refs[0]), "rev-parse", "HEAD") != before[0]
    assert git(asset_cache_dir(refs[1]), "rev-parse", "HEAD") == before[1]


def test_missing_cache_is_installed_at_qualified_commit(tmp_path, update_context):
    home, _, _, _ = update_context
    ref = make_pack(tmp_path / "origin")
    configure(home, [ref])
    result = service.perform_update(all_packs=True)
    assert result["ok"]
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == git(tmp_path / "origin", "rev-parse", "HEAD")
    assert git(asset_cache_dir(ref), "remote", "get-url", "origin") == (tmp_path / "origin").as_uri()


def test_execution_lock_blocks_updates_before_network(update_context, monkeypatch):
    monkeypatch.setattr(service, "linkar_candidate", lambda *a: pytest.fail("Unexpected network check"))
    with maintenance_lock():
        with pytest.raises(LinkarError, match="active"):
            service.perform_update()


def test_cli_check_and_all_are_structured(update_context):
    result = CliRunner().invoke(app, ["update", "--all", "--check", "--format", "json"])
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["check"] and body["project_locks"] == "unchanged"


class FakeDistribution:
    version = __version__
    direct = {"vcs_info": {"commit_id": "a" * 40}}
    def read_text(self, name):
        return json.dumps(self.direct)
    def locate_file(self, name):
        import linkar
        return Path(linkar.__file__)


@pytest.fixture
def installation_context(tmp_path, monkeypatch):
    prefix = tmp_path / "venvs/linkar"
    prefix.mkdir(parents=True)
    monkeypatch.setattr(install.sys, "prefix", str(prefix))
    monkeypatch.setattr(install.sys, "executable", str(prefix / "bin/python"))
    monkeypatch.setattr(install.metadata, "distribution", lambda _: FakeDistribution())
    monkeypatch.setattr(install.shutil, "which", lambda tool: f"/fake/{tool}")
    monkeypatch.setattr(install, "command_output", lambda _: str(prefix.parent))
    return prefix


def test_pipx_detection_preserves_extras_and_targets_exact_environment(installation_context):
    prefix = installation_context
    (prefix / "pipx_metadata.json").write_text(json.dumps({"main_package": {
        "package": "linkar", "package_or_url": "linkar[mcp] @ git+https://github.com/chaochungkuo/linkar.git"}}))
    value = install.detect_installation()
    assert value.manager == "pipx" and value.reason is None and value.extras == ("mcp",)
    assert value.install_command("b" * 40) == ["/fake/pipx", "install", "--force",
        "linkar[mcp] @ git+https://github.com/chaochungkuo/linkar.git@" + "b" * 40]


@pytest.mark.parametrize("pip_args", [[], ["--force-reinstall"]])
def test_pipx_manager_generated_force_receipt_remains_updateable(installation_context, pip_args):
    prefix = installation_context
    (prefix / "pipx_metadata.json").write_text(json.dumps({"main_package": {
        "package": "linkar", "package_or_url": "linkar", "pip_args": pip_args}}))
    value = install.detect_installation()
    assert value.manager == "pipx" and value.reason is None
    assert value.install_command("b" * 40) == ["/fake/pipx", "install", "--force",
        "linkar @ git+https://github.com/chaochungkuo/linkar.git@" + "b" * 40]


@pytest.mark.parametrize("pip_args", ["--force-reinstall", None, {}, ["--force-reinstall", "--no-deps"],
                                     ["--index-url", "https://example.invalid"], ["--force-reinstall", "--force-reinstall"]])
def test_pipx_genuine_or_malformed_custom_arguments_remain_blocked(installation_context, pip_args):
    prefix = installation_context
    (prefix / "pipx_metadata.json").write_text(json.dumps({"main_package": {
        "package": "linkar", "package_or_url": "linkar", "pip_args": pip_args}}))
    value = install.detect_installation()
    assert value.reason
    with pytest.raises(UpdateError, match="pip arguments"):
        value.install_command("b" * 40)


@pytest.mark.parametrize("problem", ["suffix", "injected", "target", "editable", "plain", "fork", "local", "archive"])
def test_unsupported_installations_never_generate_update_command(installation_context, monkeypatch, problem):
    prefix = installation_context
    receipt = {"main_package": {"package": "linkar", "package_or_url": "linkar"}}
    if problem == "suffix": receipt["main_package"]["suffix"] = "-dev"
    if problem == "injected": receipt["injected_packages"] = {"extra": {}}
    if problem != "plain": (prefix / "pipx_metadata.json").write_text(json.dumps(receipt))
    if problem == "target": monkeypatch.setattr(install, "command_output", lambda _: "/wrong/venvs")
    if problem == "editable": monkeypatch.setattr(FakeDistribution, "direct", {"dir_info": {"editable": True}})
    if problem == "fork": monkeypatch.setattr(FakeDistribution, "direct", {"url":"https://github.com/other/linkar.git", "vcs_info":{"commit_id":"a"*40}})
    if problem == "local": monkeypatch.setattr(FakeDistribution, "direct", {"url": "file:///synthetic/source", "dir_info": {}})
    if problem == "archive": monkeypatch.setattr(FakeDistribution, "direct", {"url": "https://example.invalid/custom-linkar.zip", "archive_info": {}})
    value = install.detect_installation()
    assert value.reason
    with pytest.raises(UpdateError): value.install_command("b" * 40)


def test_uv_detection_preserves_extras_and_refuses_injections(installation_context):
    prefix = installation_context
    receipt = prefix / "uv-receipt.toml"
    receipt.write_text('[tool]\nrequirements = [{name="linkar", extras=["mcp"]}]\nentrypoints=[]\n')
    value = install.detect_installation()
    assert value.manager == "uv" and value.reason is None
    assert value.install_command("b" * 40)[:5] == ["/fake/uv", "tool", "install", "--force", "--reinstall"]
    assert "linkar[mcp] @ git+" in value.install_command("b" * 40)[-1]
    receipt.write_text('[tool]\nrequirements = [{name="linkar"},{name="extra"}]\n')
    assert install.detect_installation().reason
    receipt.write_text('[tool]\nrequirements = [{name="linkar",extras="mcp"}]\n')
    assert install.detect_installation().reason


def test_installer_verification_refuses_wrong_commit(installation_context, monkeypatch):
    value = Installation("pipx", installation_context, installation_context / "bin/python", "0.9.0", executable="/fake/pipx")
    monkeypatch.setattr(value, "confirm_target", lambda: None)
    class Process:
        def wait(self, **kwargs): return 0
    monkeypatch.setattr(install.subprocess, "Popen", lambda *a, **k: Process())
    monkeypatch.setattr(install, "command_output", lambda *a, **k: json.dumps({"version": "0.10.0", "direct": {"vcs_info": {"commit_id": "wrong"}}}))
    with pytest.raises(UpdateError, match="differs"):
        install.apply_installation(value, {"version": "0.10.0", "revision": "b" * 40})


def test_compatibility_is_optional_but_invalid_requirements_fail(tmp_path):
    make_pack(tmp_path / "pack")
    assert validate_pack(tmp_path / "pack")["valid"]
    path = tmp_path / "pack/linkar_pack.yaml"
    path.write_text('templates: {}\ncompatibility:\n  linkar: ">=99"\n')
    assert not validate_pack(tmp_path / "pack")["valid"]
    assert validate_pack(tmp_path / "pack", linkar_version="99.0")["valid"]


def test_ssh_user_is_not_mistaken_for_revision():
    from linkar.assets import parse_remote_ref
    assert parse_remote_ref("git+ssh://git@github.com/ORG/pack.git") == (
        "git+ssh://git@github.com/ORG/pack.git", None)
    assert parse_remote_ref("git+ssh://git@github.com/ORG/pack.git@main") == (
        "git+ssh://git@github.com/ORG/pack.git", "main")


def test_credential_url_is_redacted_before_any_fetch(update_context, monkeypatch):
    home, _, _, calls = update_context
    configure(home, ["git+https://secret-token@github.com/ORG/pack.git"])
    monkeypatch.setattr(service, "stage_repository", lambda *a: pytest.fail("Credential URL fetched"))
    result = service.perform_update(all_packs=True)
    assert not result["ok"] and not calls
    assert "secret-token" not in json.dumps(result)


def test_main_candidate_requires_successful_latest_ci(tmp_path, monkeypatch):
    repo = tmp_path / "origin"
    make_pack(repo)
    (repo / "pyproject.toml").write_text('[project]\nname="linkar"\nversion="0.10.0"\nrequires-python=">=3.9"\n')
    sha = commit(repo)
    monkeypatch.setattr(source, "SOURCE_URL", repo.as_uri())
    success = {"id": 1, "head_sha": sha, "head_branch": "main", "event": "push",
               "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success"}
    runs = [success]
    monkeypatch.setattr(source, "github_json", lambda path, **k: None if path == "releases/latest" else {"workflow_runs": runs})
    candidate = source.linkar_candidate(tmp_path / "success")
    assert candidate["revision"] == sha and candidate["source"] == "ci_main"
    runs.append({**success, "id": 2, "conclusion": "failure"})
    with pytest.raises(UpdateError, match="successful"):
        source.linkar_candidate(tmp_path / "failure")


def test_stable_release_uses_tag_and_checks_package_version(tmp_path, monkeypatch):
    repo = tmp_path / "origin"
    make_pack(repo)
    (repo / "pyproject.toml").write_text('[project]\nname="linkar"\nversion="0.10.0"\n')
    sha = commit(repo)
    git(repo, "tag", "v0.10.0")
    monkeypatch.setattr(source, "SOURCE_URL", repo.as_uri())
    monkeypatch.setattr(source, "github_json", lambda *a, **k: {"tag_name": "v0.10.0"})
    assert source.linkar_candidate(tmp_path / "staged")["revision"] == sha


@pytest.mark.parametrize("problem", ["applying", "needs_attention", "malformed", "future_version", "fifo", "symlink"])
def test_unresolved_receipt_blocks_check_and_apply_before_network(update_context, monkeypatch, problem):
    home, _, _, calls = update_context
    directory = home / "update-receipts"
    directory.mkdir(parents=True, mode=0o700)
    receipt = directory / "previous.json"
    if problem == "fifo":
        os.mkfifo(receipt)
    elif problem == "symlink":
        target = home / "external.json"
        target.write_text("{}")
        receipt.symlink_to(target)
    else:
        content = {"kind": "update", "schema_version": 1, "ok": False,
                   "outcome": problem, "linkar": {"status": "updating"}, "packs": []}
        if problem == "future_version":
            content.update(schema_version=2, outcome="completed", ok=True, linkar={"status": "updated"})
        receipt.write_text("{" if problem == "malformed" else json.dumps(content))
    before = sorted(path.name for path in directory.iterdir())
    monkeypatch.setattr(service, "linkar_candidate", lambda *_: pytest.fail("Network check must remain fenced"))
    for check in (True, False):
        result = service.perform_update(check=check)
        assert not result["ok"] and result["outcome"] == "blocked"
        assert result["unresolved_receipts"] == [str(receipt)]
        assert sorted(path.name for path in directory.iterdir()) == before
    assert not calls


def test_completed_receipt_allows_a_later_update_and_own_receipt_does_not_block(update_context):
    home, _, _, calls = update_context
    first = service.perform_update()
    assert first["ok"]
    assert json.loads(Path(first["receipt"]).read_text())["outcome"] == "completed"
    second = service.perform_update()
    assert second["ok"] and first["receipt"] != second["receipt"] and len(calls) == 2
    assert len(list((home / "update-receipts").glob("*.json"))) == 2


def test_configuration_changed_during_installation_stops_pack_mutation(tmp_path, update_context, monkeypatch):
    home, _, _, _ = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    configure(home, [ref])
    (tmp_path / "origin/new.txt").write_text("new")
    commit(tmp_path / "origin")
    monkeypatch.setattr(service, "apply_installation", lambda *_: (home / "config.yaml").write_text("packs: []\n"))
    monkeypatch.setattr(service, "install_pack", lambda *_: pytest.fail("Changed configuration must stop pack apply"))
    result = service.perform_update(all_packs=True)
    assert not result["ok"] and result["linkar"]["status"] == "updated"
    assert "configuration changed" in result["message"]
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == before


@pytest.mark.parametrize("change", ["origin", "branch"])
def test_pack_identity_changed_during_self_installation_stops_cache_apply(tmp_path, update_context, monkeypatch, change):
    home, _, _, _ = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    configure(home, [ref])
    (tmp_path / "origin/new.txt").write_text("new")
    commit(tmp_path / "origin")
    def concurrent_change(*_):
        if change == "origin":
            git(asset_cache_dir(ref), "remote", "set-url", "origin", "https://example.invalid/another.git")
        else:
            git(asset_cache_dir(ref), "checkout", "-b", "different")
    monkeypatch.setattr(service, "apply_installation", concurrent_change)
    result = service.perform_update(all_packs=True)
    assert not result["ok"] and result["packs"][0]["status"] == "needs_attention"
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == before


def test_unchanged_commit_on_wrong_branch_is_a_preflight_blocker(tmp_path, update_context):
    home, _, _, calls = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    configure(home, [ref])
    git(asset_cache_dir(ref), "checkout", "-b", "different")
    result = service.perform_update(all_packs=True)
    assert not result["ok"] and "branch differs" in result["packs"][0]["message"]
    assert not calls and git(asset_cache_dir(ref), "rev-parse", "HEAD") == before


def test_inflight_receipt_records_unknown_after_and_blocks_other_receipts(tmp_path, update_context, monkeypatch):
    home, _, _, _ = update_context
    ref = make_pack(tmp_path / "origin")
    before = update_remote_asset(ref).after
    configure(home, [ref])
    (tmp_path / "origin/new.txt").write_text("new")
    commit(tmp_path / "origin")
    def interruption(*_):
        directory = home / "update-receipts"
        active = json.loads(next(directory.glob("*.json")).read_text())
        assert active["linkar"]["status"] == "updating"
        assert active["linkar"]["after"] is None and active["linkar"]["after_revision"] is None
        (directory / "another.json").write_text(json.dumps({"kind": "update", "ok": False, "outcome": "applying"}))
    monkeypatch.setattr(service, "apply_installation", interruption)
    result = service.perform_update(all_packs=True)
    assert not result["ok"] and "Another unresolved" in result["message"]
    assert git(asset_cache_dir(ref), "rev-parse", "HEAD") == before


@pytest.mark.parametrize("problem", ["ci_identity", "python_requirement"])
def test_invalid_candidate_metadata_fails_closed(tmp_path, monkeypatch, problem):
    repo = tmp_path / "origin"
    make_pack(repo)
    requirement = "broken!" if problem == "python_requirement" else ">=3.9"
    (repo / "pyproject.toml").write_text('[project]\nname="linkar"\nversion="0.10.0"\nrequires-python="' + requirement + '"\n')
    sha = commit(repo)
    monkeypatch.setattr(source, "SOURCE_URL", repo.as_uri())
    success = {"id": "invalid" if problem == "ci_identity" else 1, "head_sha": sha,
               "head_branch": "main", "event": "push", "path": ".github/workflows/ci.yml",
               "status": "completed", "conclusion": "success"}
    monkeypatch.setattr(source, "github_json", lambda path, **_: None if path == "releases/latest" else {"workflow_runs": [success]})
    with pytest.raises(UpdateError, match="metadata|requirement"):
        source.linkar_candidate(tmp_path / "staged")
