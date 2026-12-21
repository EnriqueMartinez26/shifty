"""B1 tests: .sources/ inventory records on import and read-only cleanup-plan."""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path

import pytest

from tests.unit.test_release_assets import (
    _helper,
    _import_build,
    _published_bytes,
)
from tests.unit.test_release_assets_capacity import (
    _age_manifest,
    _store_snapshot,
)

MIN_AGE = 1209600
MIN_KEEP = 3


def _identity_for(tag: str) -> tuple[str, str, str]:
    digest = hashlib.sha256(tag.encode("utf-8")).hexdigest()
    source_sha = digest[:40]
    image_id = "sha256:" + hashlib.sha256(f"img:{tag}".encode()).hexdigest()
    oci_ref = (
        "ghcr.io/example/frontend@sha256:"
        + hashlib.sha256(f"ref:{tag}".encode()).hexdigest()
    )
    return source_sha, image_id, oci_ref


def _seed_build(
    tmp_path: Path,
    store: Path,
    tag: str,
    *,
    age_s: int = 0,
    shared: bytes = b"shared content\n",
    extra: bytes | None = None,
) -> tuple[str, str, str, str]:
    source = tmp_path / f"src-{tag}"
    source.mkdir(exist_ok=True)
    (source / "shared.js").write_bytes(shared)
    chunk_bytes = extra if extra is not None else f"chunk-{tag}\n".encode()
    (source / f"chunk-{tag}.js").write_bytes(chunk_bytes)
    source_sha, image_id, oci_ref = _identity_for(tag)
    result = _import_build(
        tmp_path,
        store,
        source,
        source_sha=source_sha,
        image_id=image_id,
        oci_ref=oci_ref,
    )
    assert result.returncode == 0, result.stderr
    release_id = result.stdout.strip()
    if age_s > 0:
        _age_manifest(
            store / ".manifests" / f"{release_id}.manifest",
            int(time.time()) - age_s,
        )
    return release_id, source_sha, image_id, oci_ref


def _fake_failing_find(tmp_path: Path, target_suffix: str) -> dict[str, str]:
    real_find = shutil.which("find")
    assert real_find is not None
    bin_dir = tmp_path / f"find-fail-{target_suffix.strip('/').replace('.', '_')}"
    bin_dir.mkdir(exist_ok=True)
    wrapper = bin_dir / "find"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'for arg in "$@"; do\n'
        f'  case "$arg" in\n'
        f'    *"{target_suffix}"|*"{target_suffix}/"*)\n'
        f'      "{real_find}" "$@" | '
        'awk \'BEGIN{RS="\\0";ORS="\\0"} NR==1{print;exit}\'\n'
        "      printf 'find: simulated I/O error\\n' >&2\n"
        "      exit 1\n"
        "      ;;\n"
        "  esac\n"
        "done\n"
        f'exec "{real_find}" "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    wrapper.chmod(0o755)
    return {"PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_import_build_publishes_source_inventory_record_and_enforces_it(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    first_id, source_sha, _, _ = _seed_build(tmp_path, store, "pub1")
    sources_dir = store / ".sources"
    record = sources_dir / f"{source_sha}.inventory"
    assert sources_dir.is_dir()
    assert sources_dir.stat().st_mode & 0o777 == 0o700
    assert record.is_file()
    assert record.stat().st_mode & 0o222 == 0
    rec_inode = record.stat().st_ino
    rec_bytes = record.read_bytes()

    # Second build for the same SHA with identical assets reuses the record.
    rebuilt = _import_build(
        tmp_path,
        store,
        tmp_path / "src-pub1",
        source_sha=source_sha,
        image_id="sha256:" + "1" * 64,
        oci_ref="ghcr.io/example/frontend@sha256:" + "2" * 64,
    )
    assert rebuilt.returncode == 0, rebuilt.stderr
    assert record.stat().st_ino == rec_inode
    assert record.read_bytes() == rec_bytes

    # Simulate post-cleanup state: manifests removed while .sources record stays.
    for rel_id in (first_id, rebuilt.stdout.strip()):
        (store / ".manifests" / f"{rel_id}.manifest").unlink()
    before_conflict = _published_bytes(store)

    conflict_src = tmp_path / "src-conflict"
    conflict_src.mkdir()
    (conflict_src / "shared.js").write_bytes(b"shared content\n")
    (conflict_src / "chunk-pub1.js").write_bytes(b"tampered bytes\n")
    conflict = _import_build(
        tmp_path,
        store,
        conflict_src,
        source_sha=source_sha,
        image_id="sha256:" + "3" * 64,
        oci_ref="ghcr.io/example/frontend@sha256:" + "4" * 64,
    )
    assert conflict.returncode == 1
    assert conflict.stdout == ""
    assert "different complete asset inventory" in conflict.stderr
    assert _published_bytes(store) == before_conflict

    identical = _import_build(
        tmp_path,
        store,
        tmp_path / "src-pub1",
        source_sha=source_sha,
        image_id="sha256:" + "5" * 64,
        oci_ref="ghcr.io/example/frontend@sha256:" + "6" * 64,
    )
    assert identical.returncode == 0, identical.stderr


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize("case", ["new_sha", "existing_sha"])
def test_import_build_manifest_failure_rolls_back_only_attempt_created_source_record(
    tmp_path: Path, case: str
) -> None:
    store = tmp_path / "store"
    _, sha, _, _ = _seed_build(tmp_path, store, "base")
    before = _store_snapshot(store, include_staging=True)
    base_record = store / ".sources" / f"{sha}.inventory"
    base_inode = base_record.stat().st_ino
    base_bytes = base_record.read_bytes()

    hook = tmp_path / "fail-manifest-ln.sh"
    hook.write_text(
        'ln() { case "${!#}" in *.manifest) return 71;; esac; command ln "$@"; }\n',
        encoding="utf-8",
        newline="\n",
    )

    if case == "new_sha":
        new_src = tmp_path / "src-new"
        new_src.mkdir()
        (new_src / "only-new.js").write_bytes(b"new payload\n")
        new_sha, new_img, new_ref = _identity_for("new-sha")
        result = _import_build(
            tmp_path,
            store,
            new_src,
            source_sha=new_sha,
            image_id=new_img,
            oci_ref=new_ref,
            env={"BASH_ENV": hook.as_posix()},
        )
        assert result.returncode != 0
        assert result.stdout == ""
        assert not (store / ".sources" / f"{new_sha}.inventory").exists()
    else:
        result = _import_build(
            tmp_path,
            store,
            tmp_path / "src-base",
            source_sha=sha,
            image_id="sha256:" + "7" * 64,
            oci_ref="ghcr.io/example/frontend@sha256:" + "8" * 64,
            env={"BASH_ENV": hook.as_posix()},
        )
        assert result.returncode != 0
        assert result.stdout == ""
        assert base_record.exists()
        assert base_record.stat().st_ino == base_inode
        assert base_record.read_bytes() == base_bytes

    assert _store_snapshot(store, include_staging=True) == before


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_cleanup_plan_is_read_only_without_lock_and_on_readonly_store(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    old_id, _, _, _ = _seed_build(tmp_path, store, "old", age_s=MIN_AGE + 3600)
    r1, _, _, _ = _seed_build(tmp_path, store, "r1", age_s=100)
    r2, _, _, _ = _seed_build(tmp_path, store, "r2", age_s=50)
    r3, _, _, _ = _seed_build(tmp_path, store, "r3", age_s=10)
    (store / ".lock").unlink()
    before = _store_snapshot(store, include_staging=True, include_meta=True)

    plan_unlocked = _helper(
        tmp_path,
        "cleanup-plan",
        store.as_posix(),
        r3,
        r2,
        str(MIN_AGE),
        str(MIN_KEEP),
    )
    assert plan_unlocked.returncode == 0, plan_unlocked.stderr
    assert f"prune_release={old_id}" in plan_unlocked.stdout
    assert "prune_asset=chunk-old.js" in plan_unlocked.stdout
    assert f"keep_release={r1}" in plan_unlocked.stdout
    assert not (store / ".lock").exists()
    assert _store_snapshot(store, include_staging=True, include_meta=True) == before

    dirs = [
        store,
        store / "assets",
        store / ".manifests",
        store / ".sources",
        store / ".staging",
    ]
    saved_modes = {d: d.stat().st_mode & 0o777 for d in dirs}
    try:
        for d in dirs:
            d.chmod(0o555)
        plan_ro = _helper(
            tmp_path,
            "cleanup-plan",
            store.as_posix(),
            r3,
            r2,
            str(MIN_AGE),
            str(MIN_KEEP),
        )
        assert plan_ro.returncode == 0, plan_ro.stderr
        assert f"prune_release={old_id}" in plan_ro.stdout
    finally:
        for d, mode in saved_modes.items():
            d.chmod(mode)
    assert _store_snapshot(store, include_staging=True, include_meta=True) == before


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize("mode", ["no_sources_dir", "missing_one_source_record"])
def test_cleanup_plan_fails_closed_on_pre_sources_store_without_modifying_anything(
    tmp_path: Path, mode: str
) -> None:
    store = tmp_path / "store"
    _, old_sha, _, _ = _seed_build(tmp_path, store, "old", age_s=40 * 86400)
    _, r1_sha, r1_img, r1_ref = _seed_build(tmp_path, store, "r1", age_s=300)
    r2, _, _, _ = _seed_build(tmp_path, store, "r2", age_s=200)
    r3, _, _, _ = _seed_build(tmp_path, store, "r3", age_s=100)

    if mode == "no_sources_dir":
        shutil.rmtree(store / ".sources")
    else:
        (store / ".sources" / f"{old_sha}.inventory").unlink()

    # An idempotent retry of a pre-.sources build must not implicitly backfill.
    retry = _import_build(
        tmp_path,
        store,
        tmp_path / "src-r1",
        source_sha=r1_sha,
        image_id=r1_img,
        oci_ref=r1_ref,
    )
    assert retry.returncode == 0, retry.stderr
    if mode == "no_sources_dir":
        assert not (store / ".sources").exists()

    before = _store_snapshot(store, include_staging=True, include_meta=True)
    result = _helper(
        tmp_path, "cleanup-plan", store.as_posix(), r3, r2, str(MIN_AGE), str(MIN_KEEP)
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "Usage:" not in result.stderr
    assert ".sources" in result.stderr
    assert _store_snapshot(store, include_staging=True, include_meta=True) == before


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize("target", ["/assets", "/.manifests", "/.sources"])
def test_cleanup_plan_aborts_on_incomplete_enumeration(
    tmp_path: Path, target: str
) -> None:
    store = tmp_path / "store"
    _seed_build(tmp_path, store, "old", age_s=40 * 86400)
    _seed_build(tmp_path, store, "r1", age_s=300)
    r2, _, _, _ = _seed_build(tmp_path, store, "r2", age_s=200)
    r3, _, _, _ = _seed_build(tmp_path, store, "r3", age_s=100)
    before = _store_snapshot(store, include_staging=True, include_meta=True)

    env = _fake_failing_find(tmp_path, target)
    result = _helper(
        tmp_path,
        "cleanup-plan",
        store.as_posix(),
        r3,
        r2,
        str(MIN_AGE),
        str(MIN_KEEP),
        env=env,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "Usage:" not in result.stderr
    assert "incomplete" in result.stderr
    assert _store_snapshot(store, include_staging=True, include_meta=True) == before


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize(
    "case",
    [
        "empty_current",
        "missing_current",
        "missing_previous",
        "missing_protected",
        "invalid_id",
        "unreadable_manifest",
        "corrupt_manifest",
        "writable_manifest",
        "legacy_v1",
        "writable_source_record",
        "conflicting_source_record",
        "age_too_low",
        "keep_min_too_low",
    ],
)
def test_cleanup_plan_aborts_on_unresolvable_protection_or_invalid_state(
    tmp_path: Path, case: str
) -> None:
    store = tmp_path / "store"
    old_id, old_sha, _, _ = _seed_build(tmp_path, store, "old", age_s=40 * 86400)
    _seed_build(tmp_path, store, "r1", age_s=300)
    r2, _, _, _ = _seed_build(tmp_path, store, "r2", age_s=200)
    r3, _, _, _ = _seed_build(tmp_path, store, "r3", age_s=100)
    target_manifest = store / ".manifests" / f"{old_id}.manifest"
    target_record = store / ".sources" / f"{old_sha}.inventory"
    saved_manifest_mode = target_manifest.stat().st_mode & 0o777
    saved_record_mode = (
        target_record.stat().st_mode & 0o777 if target_record.exists() else None
    )

    cur, prev, age, keep = r3, r2, str(MIN_AGE), str(MIN_KEEP)
    extra: list[str] = []
    if case == "empty_current":
        cur = ""
    elif case == "missing_current":
        cur = "missing-active"
    elif case == "missing_previous":
        prev = "missing-prev"
    elif case == "missing_protected":
        extra = ["missing-protected"]
    elif case == "invalid_id":
        extra = ["../bad"]
    elif case == "unreadable_manifest":
        target_manifest.chmod(0o000)
    elif case == "corrupt_manifest":
        target_manifest.chmod(0o644)
        target_manifest.write_bytes(b"corrupt\n")
        target_manifest.chmod(0o444)
    elif case == "writable_manifest":
        target_manifest.chmod(0o644)
    elif case == "legacy_v1":
        target_manifest.chmod(0o644)
        text = target_manifest.read_text(encoding="utf-8")
        lines = [
            "shifty-assets-v1" if line == "shifty-assets-v2" else line
            for line in text.splitlines()
            if not line.startswith(("source_sha=", "oci_ref="))
        ]
        target_manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        target_manifest.chmod(0o444)
    elif case == "writable_source_record":
        target_record.chmod(0o644)
    elif case == "conflicting_source_record":
        target_record.chmod(0o644)
        target_record.write_text(
            f"shifty-source-inventory-v1\nsource_sha={old_sha}\n"
            f"inventory_sha256={'0' * 64}\n",
            encoding="utf-8",
            newline="\n",
        )
        target_record.chmod(0o444)
    elif case == "age_too_low":
        age = str(MIN_AGE - 1)
    elif case == "keep_min_too_low":
        keep = str(MIN_KEEP - 1)

    try:
        before = (
            _store_snapshot(store, include_staging=True)
            if case != "unreadable_manifest"
            else None
        )
        result = _helper(
            tmp_path, "cleanup-plan", store.as_posix(), cur, prev, age, keep, *extra
        )
        assert result.returncode == 1
        assert result.stdout == ""
        assert "Usage:" not in result.stderr
        if before is not None:
            assert _store_snapshot(store, include_staging=True) == before
    finally:
        target_manifest.chmod(saved_manifest_mode)
        if saved_record_mode is not None and target_record.exists():
            target_record.chmod(saved_record_mode)
    assert target_manifest.exists()
    assert target_record.exists()


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_cleanup_plan_respects_multiline_protected_env_and_escapes_staging_names(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    old_a = _seed_build(tmp_path, store, "ml-a", age_s=40 * 86400)
    old_b = _seed_build(tmp_path, store, "ml-b", age_s=39 * 86400)
    _seed_build(tmp_path, store, "ml-r1", age_s=300)
    _seed_build(tmp_path, store, "ml-r2", age_s=200)
    r3 = _seed_build(tmp_path, store, "ml-r3", age_s=100)

    weird_dir = store / ".staging" / "shifty-assets.weird\nvictim-dir"
    weird_dir.mkdir()
    old_ts = time.time() - 7200
    os.utime(weird_dir, (old_ts, old_ts))
    before = _store_snapshot(store, include_staging=True, include_meta=True)

    result = _helper(
        tmp_path,
        "cleanup-plan",
        store.as_posix(),
        r3[0],
        "",
        str(MIN_AGE),
        str(MIN_KEEP),
        env={"DEPLOY_ASSET_PROTECTED_RELEASES": f"\n{old_a[0]}\n{old_b[0]}\n"},
    )

    assert result.returncode == 0, result.stderr
    assert f"keep_release={old_a[0]}" in result.stdout
    assert f"keep_release={old_b[0]}" in result.stdout
    assert f"prune_release={old_a[0]}" not in result.stdout
    assert f"prune_release={old_b[0]}" not in result.stdout
    staging_lines = [
        line for line in result.stdout.splitlines() if line.startswith("prune_staging=")
    ]
    assert len(staging_lines) == 1
    assert "victim-dir" in staging_lines[0]
    assert _store_snapshot(store, include_staging=True, include_meta=True) == before
