"""Regression tests for the public payload-cache and stale-marketplace issues.

Traceability: PRD-SPEC-002, PRD-MOUNT-003/004, PRD-RELEASE-001/002;
ACC-007, ACC-008, ACC-011, ACC-012. See implementation 046 and acceptance 42.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import pal.production_mount as production_mount
from pal.errors import ProductionError
from pal.integrity import check_library_contents
from pal.io import formatted_json_bytes, sha256_file, tree_digest
from pal.production_mount import _build_target_plan
from pal.publishing import (
    compose_production,
    create_release,
    validate_development_revision,
    validate_production_version,
)
from tests.test_publishing import commit_unit, setup_library


def _install_legacy_bytecode(
    library: Path,
    unit_id: str,
    revision_id: str,
) -> tuple[Path, dict[str, Any], Path]:
    """Add a historical ``__pycache__`` entry to an already committed artifact."""

    revision_root = library / f"development/units/{unit_id}/revisions/{revision_id}"
    manifest_path = next(revision_root.glob("artifacts/*/artifact.json"))
    artifact = json.loads(manifest_path.read_text(encoding="utf-8"))
    payload_root = manifest_path.parent / artifact["payload_root"]
    bytecode = payload_root / f"skills/{unit_id}/__pycache__/helper.cpython-314.pyc"
    bytecode.parent.mkdir(parents=True)
    bytecode.write_bytes(b"legacy machine-local bytecode")
    artifact["files"].append(
        {
            "path": bytecode.relative_to(payload_root).as_posix(),
            "sha256": sha256_file(bytecode),
        }
    )
    artifact["tree_sha256"] = tree_digest(payload_root)
    manifest_path.write_bytes(formatted_json_bytes(artifact))

    revision_path = revision_root / "revision.json"
    revision = json.loads(revision_path.read_text(encoding="utf-8"))
    for reference in revision["artifacts"]:
        if reference["artifact_id"] == artifact["artifact_id"]:
            reference["manifest"]["sha256"] = sha256_file(manifest_path)
    revision_path.write_bytes(formatted_json_bytes(revision))
    return manifest_path, artifact, bytecode


def test_creation_excludes_runtime_cache_and_os_metadata(tmp_path: Path) -> None:
    library, config = setup_library(tmp_path, "issue-31-creation")
    revision_id = commit_unit(
        tmp_path,
        library,
        config,
        "cache-skill",
        extra_files={
            "__pycache__/helper.cpython-314.pyc": b"runtime cache",
            "scripts/.DS_Store": b"finder metadata",
            ".git/config": b"[core]\n",
        },
    )
    revision_root = library / f"development/units/cache-skill/revisions/{revision_id}"
    artifact = json.loads(next(revision_root.glob("artifacts/*/artifact.json")).read_text())
    paths = {entry["path"] for entry in artifact["files"]}

    assert paths == {"skills/cache-skill/SKILL.md"}
    assert not list(revision_root.rglob("*.pyc"))
    assert not list(revision_root.rglob(".DS_Store"))
    assert not list(revision_root.rglob(".git"))


def test_historical_artifact_with_missing_bytecode_stays_readable(tmp_path: Path) -> None:
    library, config = setup_library(tmp_path, "issue-31-legacy")
    revision_id = commit_unit(tmp_path, library, config, "legacy-cache-skill")
    _manifest_path, _artifact, bytecode = _install_legacy_bytecode(
        library, "legacy-cache-skill", revision_id
    )

    assert validate_development_revision(library, "legacy-cache-skill", revision_id)
    release = create_release(library, "legacy-cache-skill", revision_id)
    production = compose_production(library, [release["release_id"]])
    version_id = production["production_version_id"]

    # Simulate a backup/migration that excludes Python bytecode on every layer.
    for path in library.rglob("*.pyc"):
        path.unlink()
    assert not bytecode.exists()

    validate_production_version(library, version_id)
    checks = check_library_contents(library)["content_checks"]
    assert checks[0]["state"] == "healthy"

    plan = _build_target_plan(
        library,
        config,
        "issue-31-legacy",
        version_id,
        activation_time="2026-11-30T00:00:00Z",
        executables={"codex": "codex"},
    )
    for files in plan.cli_projection_files.values():
        assert not any("__pycache__" in path or path.endswith(".pyc") for path in files)
    assert not any("__pycache__" in path or path.endswith(".pyc") for path in plan.projection_files)

    production_mount._materialize_plan(plan)
    production_mount._verify_files(
        plan.projection_root,
        plan.projection_files,
        "legacy production projection",
    )
    runtime_cache = plan.projection_root / "skills/legacy-cache-skill/__pycache__/runtime.pyc"
    runtime_cache.parent.mkdir(parents=True)
    runtime_cache.write_bytes(b"runtime cache after activation")
    production_mount._verify_files(
        plan.projection_root,
        plan.projection_files,
        "legacy production projection with runtime cache",
    )


def test_installed_tree_tolerates_missing_or_extra_bytecode(tmp_path: Path) -> None:
    expected = tmp_path / "expected"
    actual = tmp_path / "actual"
    for root in (expected, actual):
        (root / "skills/example").mkdir(parents=True)
        (root / "skills/example/SKILL.md").write_bytes(b"---\nname: example\n---\nBody\n")
        (root / "skills/example/helper.py").write_bytes(b"print('helper')\n")
        (root / "skills/example/extra.py").write_bytes(b"print('extra')\n")
    (expected / "skills/example/__pycache__").mkdir()
    (expected / "skills/example/__pycache__/helper.cpython-314.pyc").write_bytes(b"old")
    (actual / "skills/example/__pycache__").mkdir()
    (actual / "skills/example/__pycache__/helper.cpython-314.pyc").write_bytes(b"new")
    (actual / "skills/example/__pycache__/extra.cpython-314.pyc").write_bytes(b"extra")

    production_mount._verify_installed_tree(actual, expected)


def _codex_plan(tmp_path: Path) -> SimpleNamespace:
    plan = SimpleNamespace(
        library_id="issue-32",
        plugin_name="pal-issue-32",
        marketplace_name="",
        projection_root=tmp_path / "projection",
        executables={"codex": "codex"},
    )
    prefix = production_mount._production_library_prefix(plan)
    plan.marketplace_name = f"{prefix}current-market"
    plan.old_marketplace_name = f"{prefix}oldhash-market"
    return plan


class FakeCodexState:
    def __init__(self, plan: SimpleNamespace) -> None:
        self.plan = plan
        self.installed = [
            {
                "pluginId": f"pal-issue-32@{plan.old_marketplace_name}",
                "name": "pal-issue-32",
                "installed": True,
                "enabled": True,
                "source": {"path": str(plan.projection_root / "old")},
            },
            {
                "pluginId": (f"{plan.plugin_name}@{plan.marketplace_name}"),
                "name": plan.plugin_name,
                "installed": True,
                "enabled": True,
                "source": {
                    "path": str(
                        plan.projection_root / "codex/marketplace/plugins" / plan.plugin_name
                    )
                },
            },
            {
                "pluginId": "other-tool@external-market",
                "name": "other-tool",
                "installed": True,
                "enabled": True,
                "source": {"path": str(plan.projection_root / "external")},
            },
        ]
        self.marketplaces = [
            {
                "name": plan.old_marketplace_name,
                "root": str(plan.projection_root / "old-marketplace"),
            },
            {
                "name": plan.marketplace_name,
                "root": str(plan.projection_root / "codex/marketplace"),
            },
        ]
        self.calls: list[tuple[str, ...]] = []


@pytest.mark.parametrize("cli_id", ["codex", "claude-code"])
def test_stale_production_cache_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli_id: str
) -> None:
    plan = _codex_plan(tmp_path)
    if cli_id == "claude-code":
        home = tmp_path / "claude"
        monkeypatch.setattr(production_mount, "_claude_home", lambda: home)
    else:
        home = tmp_path / "codex"
        monkeypatch.setattr(production_mount, "_codex_home", lambda: home)
    cache = home / "plugins/cache"
    stale = cache / f"{plan.old_marketplace_name}/plugin/version"
    current = cache / f"{plan.marketplace_name}/plugin/version"
    unrelated = cache / "pal-production-other-library-oldhash-market/plugin/version"
    for path in (stale, current, unrelated):
        path.mkdir(parents=True)

    production_mount._cleanup_target_cache(plan, cli_id=cli_id)

    assert not stale.exists()
    assert current.is_dir()
    assert unrelated.is_dir()


def test_codex_cleanup_removes_only_pal_owned_stale_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _codex_plan(tmp_path)
    state = FakeCodexState(plan)

    monkeypatch.setattr(production_mount, "_codex_plugins", lambda _exe: list(state.installed))
    monkeypatch.setattr(
        production_mount,
        "_codex_marketplaces",
        lambda _exe: list(state.marketplaces),
    )

    def fake_run(args: list[str], _label: str) -> dict[str, Any]:
        state.calls.append(tuple(args))
        if args[1:3] == ["plugin", "remove"]:
            state.installed = [item for item in state.installed if item.get("pluginId") != args[3]]
        elif args[1:4] == ["plugin", "marketplace", "remove"]:
            state.marketplaces = [
                item for item in state.marketplaces if item.get("name") != args[4]
            ]
        return {}

    monkeypatch.setattr(production_mount, "_run_json", fake_run)

    production_mount._cleanup_stale_codex(plan)

    assert [item["pluginId"] for item in state.installed] == [
        f"{plan.plugin_name}@{plan.marketplace_name}",
        "other-tool@external-market",
    ]
    assert [item["name"] for item in state.marketplaces] == [plan.marketplace_name]
    assert (
        "codex",
        "plugin",
        "remove",
        f"pal-issue-32@{plan.old_marketplace_name}",
        "--json",
    ) in state.calls
    assert (
        "codex",
        "plugin",
        "marketplace",
        "remove",
        plan.old_marketplace_name,
        "--json",
    ) in state.calls


def test_codex_current_plugin_with_wrong_source_is_reinstalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _codex_plan(tmp_path)
    state = FakeCodexState(plan)
    current = next(
        item
        for item in state.installed
        if item["pluginId"] == f"{plan.plugin_name}@{plan.marketplace_name}"
    )
    current["source"] = {"path": str(tmp_path / "stale-projection")}
    monkeypatch.setattr(production_mount, "_codex_plugins", lambda _exe: list(state.installed))

    calls: list[tuple[str, ...]] = []

    def fake_run(args: list[str], _label: str) -> dict[str, Any]:
        calls.append(tuple(args))
        return {}

    monkeypatch.setattr(production_mount, "_run_json", fake_run)

    production_mount._repair_current_codex_installation(plan)

    assert (
        "codex",
        "plugin",
        "remove",
        f"{plan.plugin_name}@{plan.marketplace_name}",
        "--json",
    ) in calls
    state.installed = [current]
    with pytest.raises(ProductionError, match="指向其他生产投影"):
        production_mount._verify_codex_installed(plan)


def test_claude_cleanup_removes_only_pal_owned_stale_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _codex_plan(tmp_path)
    plan.executables = {"claude-code": "claude"}
    plugins = [
        {"id": f"pal-issue-32@{plan.old_marketplace_name}", "enabled": True},
        {"id": f"pal-issue-32@{plan.marketplace_name}", "enabled": True},
        {"id": "other-tool@external-market", "enabled": True},
    ]
    marketplaces = [
        {"name": plan.old_marketplace_name},
        {"name": plan.marketplace_name},
        {"name": "external-market"},
    ]
    calls: list[tuple[str, ...]] = []

    monkeypatch.setattr(production_mount, "_claude_plugins", lambda _exe: list(plugins))
    monkeypatch.setattr(
        production_mount,
        "_claude_marketplaces",
        lambda _exe: list(marketplaces),
    )

    def fake_run(args: list[str], _label: str) -> None:
        calls.append(tuple(args))
        if args[1:3] == ["plugin", "uninstall"]:
            plugins[:] = [item for item in plugins if item.get("id") != args[3]]
        elif args[1:4] == ["plugin", "marketplace", "remove"]:
            marketplaces[:] = [item for item in marketplaces if item.get("name") != args[4]]

    monkeypatch.setattr(production_mount, "_run_text", fake_run)

    production_mount._cleanup_stale_claude(plan)

    assert [item["id"] for item in plugins] == [
        f"pal-issue-32@{plan.marketplace_name}",
        "other-tool@external-market",
    ]
    assert [item["name"] for item in marketplaces] == [
        plan.marketplace_name,
        "external-market",
    ]
    assert (
        "claude",
        "plugin",
        "uninstall",
        f"pal-issue-32@{plan.old_marketplace_name}",
    ) in calls
    assert (
        "claude",
        "plugin",
        "marketplace",
        "remove",
        plan.old_marketplace_name,
    ) in calls


def test_pre_fix_mount_bundle_with_bytecode_digest_remains_valid(tmp_path: Path) -> None:
    library, config = setup_library(tmp_path, "issue-31-mounted")
    revision_id = commit_unit(tmp_path, library, config, "mounted-cache-skill")
    release = create_release(library, "mounted-cache-skill", revision_id)
    version_id = compose_production(library, [release["release_id"]])["production_version_id"]
    plan = _build_target_plan(
        library,
        config,
        "issue-31-mounted",
        version_id,
        activation_time="2026-11-30T00:00:00Z",
        executables={"codex": "codex"},
    )
    production_mount._materialize_plan(plan)

    bundle_path = plan.mount_root / "bundle.json"
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))

    # Reproduce the pre-fix bundle: projections and their recorded digests
    # include a __pycache__ file, while current code excludes it from new plans.
    for cli_id in [reference["cli_id"] for reference in bundle["cli_records"]]:
        cli_root = plan.projection_root / cli_id
        skill = next(cli_root.rglob("SKILL.md"))
        bytecode = skill.parent / "__pycache__/helper.cpython-314.pyc"
        bytecode.parent.mkdir(parents=True)
        bytecode.write_bytes(b"legacy projection bytecode")
        files = {
            path.relative_to(cli_root).as_posix(): path.read_bytes()
            for path in cli_root.rglob("*")
            if path.is_file()
        }
        record_path = plan.mount_root / f"{cli_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["projection_tree_sha256"] = production_mount._files_digest(files)
        record_path.write_bytes(formatted_json_bytes(record))

    for reference in bundle["cli_records"]:
        reference["sha256"] = sha256_file(plan.mount_root / reference["path"])
    bundle_path.write_bytes(formatted_json_bytes(bundle))

    validated = production_mount.validate_production_mount(library, version_id, config_root=config)
    assert validated["production_version_id"] == version_id
    rebuilt = _build_target_plan(
        library,
        config,
        "issue-31-mounted",
        version_id,
        activation_time="2026-11-30T00:00:00Z",
        executables={},
        create_layout=False,
    )
    assert rebuilt.bundle == json.loads(bundle_path.read_text(encoding="utf-8"))
