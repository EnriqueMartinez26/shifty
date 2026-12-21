"""B2 tests: locked cleanup-apply, crash recovery, and safe .staging/ sweep."""

from __future__ import annotations

import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.unit.test_release_assets import (
    _helper,
    _import_build,
    _published_bytes,
)
from tests.unit.test_release_assets_capacity import _store_snapshot
from tests.unit.test_release_assets_cleanup_plan import (
    MIN_AGE,
    MIN_KEEP,
    _fake_failing_find,
    _identity_for,
    _seed_build,
)


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_cleanup_apply_recalculates_under_lock_and_respects_state_change(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    old_id, _, _, _ = _seed_build(tmp_path, store, "old", age_s=40 * 86400)
    _seed_build(tmp_path, store, "r1", age_s=300)
    r2, _, _, _ = _seed_build(tmp_path, store, "r2", age_s=200)
    r3, _, _, _ = _seed_build(tmp_path, store, "r3", age_s=100)

    plan = _helper(
        tmp_path, "cleanup-plan", store.as_posix(), r3, r2, str(MIN_AGE), str(MIN_KEEP)
    )
    assert plan.returncode == 0, plan.stderr
    assert f"prune_release={old_id}" in plan.stdout
    assert "prune_asset=chunk-old.js" in plan.stdout

    # Import E sharing chunk-old.js between preview and apply.
    src_e = tmp_path / "src-e"
    src_e.mkdir()
    chunk_old_bytes = (store / "assets" / "chunk-old.js").read_bytes()
    (src_e / "chunk-old.js").write_bytes(chunk_old_bytes)
    (src_e / "e.js").write_bytes(b"release-e\n")
    sha_e, img_e, ref_e = _identity_for("e")
    imp_e = _import_build(
        tmp_path, store, src_e, source_sha=sha_e, image_id=img_e, oci_ref=ref_e
    )
    assert imp_e.returncode == 0, imp_e.stderr
    e_id = imp_e.stdout.strip()

    applied = _helper(
        tmp_path, "cleanup-apply", store.as_posix(), r3, r2, str(MIN_AGE), str(MIN_KEEP)
    )
    assert applied.returncode == 0, applied.stderr
    assert not (store / ".manifests" / f"{old_id}.manifest").exists()
    assert (store / "assets" / "chunk-old.js").read_bytes() == chunk_old_bytes
    assert (
        _helper(tmp_path, "verify", store.as_posix(), e_id, img_e, ref_e).returncode
        == 0
    )

    # Hold store/.lock via paused import-build and verify cleanup-apply waits.
    src_f = tmp_path / "src-f"
    src_f.mkdir()
    (src_f / "f.js").write_bytes(b"release-f\n")
    sha_f, img_f, ref_f = _identity_for("f")
    ready, resume = tmp_path / "ready", tmp_path / "resume"
    hook = tmp_path / "pause.sh"
    hook.write_text(
        'ln() { case "${!#}" in *.manifest)\n'
        f'  touch "{ready.as_posix()}";'
        f'  while [ ! -e "{resume.as_posix()}" ]; do sleep 0.05; done;;\n'
        'esac; command ln "$@"; }\n',
        encoding="utf-8",
        newline="\n",
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        imp_f = pool.submit(
            _import_build,
            tmp_path,
            store,
            src_f,
            source_sha=sha_f,
            image_id=img_f,
            oci_ref=ref_f,
            env={"BASH_ENV": hook.as_posix()},
        )
        try:
            for _ in range(100):
                if ready.exists() or imp_f.done():
                    break
                time.sleep(0.05)
            assert ready.exists()
            cleanup_fut = pool.submit(
                _helper,
                tmp_path,
                "cleanup-apply",
                store.as_posix(),
                r3,
                r2,
                str(MIN_AGE),
                str(MIN_KEEP),
            )
            time.sleep(0.15)
            assert not cleanup_fut.done()
        finally:
            resume.touch()
        f_res = imp_f.result()
        c_res = cleanup_fut.result()
    assert f_res.returncode == 0, f_res.stderr
    assert c_res.returncode == 0, c_res.stderr
    assert (
        _helper(
            tmp_path, "verify", store.as_posix(), f_res.stdout.strip(), img_f, ref_f
        ).returncode
        == 0
    )


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_cleanup_apply_protections_shared_orphans_hashes_and_idempotency(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    old_elig, _, _, _ = _seed_build(tmp_path, store, "elig", age_s=40 * 86400)
    old_act = _seed_build(tmp_path, store, "act", age_s=35 * 86400)
    old_prev = _seed_build(tmp_path, store, "prev", age_s=30 * 86400)
    old_pin = _seed_build(tmp_path, store, "pin", age_s=28 * 86400)
    old_env_1 = _seed_build(tmp_path, store, "env1", age_s=27 * 86400)
    old_env_2 = _seed_build(tmp_path, store, "env2", age_s=26 * 86400)
    r1 = _seed_build(tmp_path, store, "r1", age_s=3 * 86400)
    r2 = _seed_build(tmp_path, store, "r2", age_s=2 * 86400)
    r3 = _seed_build(tmp_path, store, "r3", age_s=1 * 86400)

    # Plant interrupted-import leftovers and a newline-in-name staging trap.
    orphan_dir = store / "assets" / "orphan"
    orphan_dir.mkdir(mode=0o755)
    orphan_file = orphan_dir / "dead.js"
    orphan_file.write_bytes(b"orphan\n")
    orphan_file.chmod(0o444)
    (store / ".staging" / "file.leftover").write_bytes(b"partial\n")
    stale_dir = store / ".staging" / "shifty-assets.stale"
    stale_dir.mkdir()
    (stale_dir / "tmp.js").write_bytes(b"stale\n")
    old_ts = time.time() - 7200
    os.utime(stale_dir, (old_ts, old_ts))
    active_dir = store / ".staging" / "shifty-assets.active"
    active_dir.mkdir()
    (active_dir / "live.js").write_bytes(b"live\n")
    checkout = tmp_path / "checkout"
    checkout.mkdir(exist_ok=True)
    victim = checkout / "victim-dir"
    victim.mkdir()
    (victim / "keep.txt").write_bytes(b"must survive\n")
    weird_dir = store / ".staging" / "shifty-assets.weird\nvictim-dir"
    weird_dir.mkdir()
    os.utime(weird_dir, (old_ts, old_ts))

    before = _store_snapshot(store, include_staging=True)
    env = {
        "DEPLOY_ASSET_PROTECTED_RELEASES": f"\n{old_env_1[0]}\n{old_env_2[0]}\n",
    }
    args = (
        "cleanup-apply",
        store.as_posix(),
        old_act[0],
        old_prev[0],
        str(MIN_AGE),
        str(MIN_KEEP),
        old_pin[0],
    )
    apply_1 = _helper(tmp_path, *args, env=env)
    assert apply_1.returncode == 0, apply_1.stderr
    after_1 = _store_snapshot(store, include_staging=True)

    assert set(after_1) - set(before) == set()
    assert set(before) - set(after_1) == {
        f".manifests/{old_elig}.manifest",
        "assets/chunk-elig.js",
        "assets/orphan",
        "assets/orphan/dead.js",
        ".staging/file.leftover",
        ".staging/shifty-assets.stale",
        ".staging/shifty-assets.stale/tmp.js",
        ".staging/shifty-assets.weird\nvictim-dir",
    }
    for key, value in after_1.items():
        assert value == before[key]
    assert (victim / "keep.txt").read_bytes() == b"must survive\n"
    for rel, _, img, ref in (
        old_act,
        old_prev,
        old_pin,
        old_env_1,
        old_env_2,
        r1,
        r2,
        r3,
    ):
        verify = _helper(tmp_path, "verify", store.as_posix(), rel, img, ref)
        assert verify.returncode == 0, verify.stderr

    # Second cleanup removes nothing more.
    apply_2 = _helper(tmp_path, *args, env=env)
    assert apply_2.returncode == 0, apply_2.stderr
    assert _store_snapshot(store, include_staging=True) == after_1


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize(
    "case",
    [
        "partial_find_assets",
        "partial_find_manifests",
        "partial_find_sources",
        "pre_sources_missing_dir",
        "pre_sources_missing_record",
        "unresolvable_protection",
        "legacy_v1",
        "corrupt_manifest",
    ],
)
def test_cleanup_apply_fails_closed_with_zero_deletions(
    tmp_path: Path, case: str
) -> None:
    store = tmp_path / "store"
    old_id, old_sha, _, _ = _seed_build(tmp_path, store, "old", age_s=40 * 86400)
    _seed_build(tmp_path, store, "r1", age_s=300)
    r2, _, _, _ = _seed_build(tmp_path, store, "r2", age_s=200)
    r3, _, _, _ = _seed_build(tmp_path, store, "r3", age_s=100)
    (store / "assets" / "orphan.js").write_bytes(b"orphan\n")
    (store / "assets" / "orphan.js").chmod(0o444)
    (store / ".staging" / "file.leftover").write_bytes(b"leftover\n")

    env: dict[str, str] | None = None
    extra: list[str] = []
    manifest = store / ".manifests" / f"{old_id}.manifest"
    if case == "partial_find_assets":
        env = _fake_failing_find(tmp_path, "/assets")
    elif case == "partial_find_manifests":
        env = _fake_failing_find(tmp_path, "/.manifests")
    elif case == "partial_find_sources":
        env = _fake_failing_find(tmp_path, "/.sources")
    elif case == "pre_sources_missing_dir":
        shutil.rmtree(store / ".sources")
    elif case == "pre_sources_missing_record":
        (store / ".sources" / f"{old_sha}.inventory").unlink()
    elif case == "unresolvable_protection":
        extra = ["missing-protected"]
    elif case == "legacy_v1":
        manifest.chmod(0o644)
        lines = [
            "shifty-assets-v1" if line == "shifty-assets-v2" else line
            for line in manifest.read_text(encoding="utf-8").splitlines()
            if not line.startswith(("source_sha=", "oci_ref="))
        ]
        manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        manifest.chmod(0o444)
    elif case == "corrupt_manifest":
        manifest.chmod(0o644)
        manifest.write_bytes(b"corrupt\n")
        manifest.chmod(0o444)

    before = _store_snapshot(store, include_staging=True)
    result = _helper(
        tmp_path,
        "cleanup-apply",
        store.as_posix(),
        r3,
        r2,
        str(MIN_AGE),
        str(MIN_KEEP),
        *extra,
        env=env,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "Usage:" not in result.stderr
    assert _store_snapshot(store, include_staging=True) == before


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_cleanup_apply_interrupted_after_first_real_delete_is_retryable_and_preserves_same_sha(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    old_1, sha_1, _, _ = _seed_build(tmp_path, store, "old1", age_s=40 * 86400)
    old_2, sha_2, _, _ = _seed_build(tmp_path, store, "old2", age_s=38 * 86400)
    old_act = _seed_build(tmp_path, store, "act", age_s=35 * 86400)
    old_prev = _seed_build(tmp_path, store, "prev", age_s=30 * 86400)
    old_pin = _seed_build(tmp_path, store, "pin", age_s=28 * 86400)
    r1 = _seed_build(tmp_path, store, "r1", age_s=3 * 86400)
    r2 = _seed_build(tmp_path, store, "r2", age_s=2 * 86400)
    r3 = _seed_build(tmp_path, store, "r3", age_s=1 * 86400)
    (store / ".staging" / "file.leftover").write_bytes(b"leftover\n")

    deleted_log = tmp_path / "deleted.log"
    hook = tmp_path / "crash-after-first-delete.sh"
    hook.write_text(
        "rm() {\n"
        '  case "${!#}" in\n'
        "    *.manifest)\n"
        '      command rm "$@"\n'
        f'      printf "%s\\n" "${{!#}}" >> "{deleted_log.as_posix()}"\n'
        "      exit 143\n"
        "      ;;\n"
        "  esac\n"
        '  command rm "$@"\n'
        "}\n",
        encoding="utf-8",
        newline="\n",
    )
    args = (
        "cleanup-apply",
        store.as_posix(),
        old_act[0],
        old_prev[0],
        str(MIN_AGE),
        str(MIN_KEEP),
        old_pin[0],
    )

    interrupted = _helper(tmp_path, *args, env={"BASH_ENV": hook.as_posix()})
    assert interrupted.returncode == 143
    deleted_paths = deleted_log.read_text(encoding="utf-8").splitlines()
    assert len(deleted_paths) == 1
    first_deleted = Path(deleted_paths[0])
    assert not first_deleted.exists()
    first_is_old1 = first_deleted.name == f"{old_1}.manifest"
    remaining_old_id = old_2 if first_is_old1 else old_1
    deleted_sha = sha_1 if first_is_old1 else sha_2
    deleted_tag = "old1" if first_is_old1 else "old2"
    remaining_sha = sha_2 if first_is_old1 else sha_1
    remaining_tag = "old2" if first_is_old1 else "old1"

    # Mid-crash state: 2nd manifest, exclusive asset, and staging leftover remain.
    assert (store / ".manifests" / f"{remaining_old_id}.manifest").exists()
    assert (store / "assets" / f"chunk-{deleted_tag}.js").exists()
    assert (store / ".staging" / "file.leftover").exists()
    assert (store / ".sources" / f"{sha_1}.inventory").stat().st_mode & 0o222 == 0
    assert (store / ".sources" / f"{sha_2}.inventory").stat().st_mode & 0o222 == 0
    for rel, _, img, ref in (old_act, old_prev, old_pin, r1, r2, r3):
        assert (
            _helper(tmp_path, "verify", store.as_posix(), rel, img, ref).returncode == 0
        )

    # Conflicting re-import for the already-deleted SHA fails closed mid-crash.
    before_conflict = _published_bytes(store)
    conflict_src = tmp_path / "src-conflict"
    conflict_src.mkdir()
    (conflict_src / "shared.js").write_bytes(b"shared content\n")
    (conflict_src / f"chunk-{deleted_tag}.js").write_bytes(b"altered-mid-crash\n")
    conflict_mid = _import_build(
        tmp_path,
        store,
        conflict_src,
        source_sha=deleted_sha,
        image_id="sha256:" + "1" * 64,
        oci_ref="ghcr.io/example/frontend@sha256:" + "2" * 64,
    )
    assert conflict_mid.returncode == 1
    assert "different complete asset inventory" in conflict_mid.stderr
    assert _published_bytes(store) == before_conflict

    # Brand-new import succeeds even in half-cleaned state.
    new_build = _seed_build(tmp_path, store, "new-after-crash", age_s=0)

    # Clean retry completes cleanup safely and protects all kept + new releases.
    retry = _helper(tmp_path, *args)
    assert retry.returncode == 0, retry.stderr
    assert not (store / ".manifests" / f"{old_1}.manifest").exists()
    assert not (store / ".manifests" / f"{old_2}.manifest").exists()
    assert not (store / "assets" / "chunk-old1.js").exists()
    assert not (store / "assets" / "chunk-old2.js").exists()
    assert not (store / ".staging" / "file.leftover").exists()
    for rel, _, img, ref in (old_act, old_prev, old_pin, r1, r2, r3, new_build):
        assert (
            _helper(tmp_path, "verify", store.as_posix(), rel, img, ref).returncode == 0
        )

    # Same-SHA conflict still fails closed for both pruned SHAs; identical passes.
    for sha, tag, seed in (
        (deleted_sha, deleted_tag, "3"),
        (remaining_sha, remaining_tag, "5"),
    ):
        alt = tmp_path / f"alt-{tag}"
        alt.mkdir()
        (alt / "shared.js").write_bytes(b"shared content\n")
        (alt / f"chunk-{tag}.js").write_bytes(b"altered-post-retry\n")
        bad = _import_build(
            tmp_path,
            store,
            alt,
            source_sha=sha,
            image_id="sha256:" + seed * 64,
            oci_ref="ghcr.io/example/frontend@sha256:" + str(int(seed) + 1) * 64,
        )
        assert bad.returncode == 1
        assert "different complete asset inventory" in bad.stderr

    identical_rebuild = _import_build(
        tmp_path,
        store,
        tmp_path / f"src-{deleted_tag}",
        source_sha=deleted_sha,
        image_id="sha256:" + "9" * 64,
        oci_ref="ghcr.io/example/frontend@sha256:" + "a" * 64,
    )
    assert identical_rebuild.returncode == 0, identical_rebuild.stderr

    # Third cleanup is a complete no-op.
    after_retry = _store_snapshot(store, include_staging=True)
    noop = _helper(tmp_path, *args)
    assert noop.returncode == 0, noop.stderr
    assert _store_snapshot(store, include_staging=True) == after_retry
