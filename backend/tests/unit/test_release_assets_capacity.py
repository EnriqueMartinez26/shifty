"""Capacity enforcement and read-only preflight tests for release-assets."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

import pytest

from tests.unit.test_release_assets import (
    IMAGE_ID,
    OCI_REF,
    SOURCE_SHA,
    _build_source,
    _helper,
    _import_build,
    _published_bytes,
)


def _fake_df(
    tmp_path: Path,
    avail_kb: int,
    *,
    log: Path | None = None,
    fail: bool = False,
    name: str | None = None,
) -> dict[str, str]:
    bin_dir = tmp_path / (name or f"df-bin-{avail_kb}-{int(fail)}")
    bin_dir.mkdir(exist_ok=True)
    df_script = bin_dir / "df"
    log_line = (
        f'printf "df %s\\n" "$*" >> "{log.as_posix()}"\n' if log is not None else ""
    )
    if fail:
        body = f"#!/bin/sh\n{log_line}printf 'df: simulated error\\n' >&2\nexit 1\n"
    else:
        body = (
            "#!/bin/sh\n"
            f"{log_line}"
            "printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n'\n"
            f"printf '/dev/test 999999 1 {avail_kb} 50%% /\\n'\n"
        )
    df_script.write_text(body, encoding="utf-8", newline="\n")
    df_script.chmod(0o755)
    return {"PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}


def _store_snapshot(
    store: Path,
    *,
    include_staging: bool = False,
    include_meta: bool = False,
) -> dict[str, tuple[object, ...]]:
    snapshot: dict[str, tuple[object, ...]] = {}
    if not store.exists():
        return snapshot
    lock = store / ".lock"
    if lock.exists() or lock.is_symlink():
        st = lock.lstat()
        snapshot[".lock"] = (
            ("meta", st.st_mode, st.st_mtime_ns) if include_meta else ("present",)
        )
    roots = ["assets", ".manifests", ".sources"]
    if include_staging:
        roots.append(".staging")
    for folder in roots:
        root = store / folder
        if not root.exists():
            continue
        if include_meta:
            st = root.lstat()
            snapshot[f"{folder}/"] = ("dir", st.st_mode, st.st_mtime_ns)
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(store).as_posix()
            st = path.lstat()
            if path.is_symlink():
                entry: tuple[object, ...] = ("symlink", os.readlink(path))
            elif path.is_dir():
                entry = ("dir",)
            else:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                entry = ("file", digest)
            if include_meta:
                entry = (*entry, st.st_mode, st.st_mtime_ns)
            snapshot[rel] = entry
    return snapshot


def _age_manifest(manifest: Path, timestamp: int) -> None:
    manifest.chmod(0o644)
    try:
        updated = re.sub(
            r"^imported_at=\d+$",
            f"imported_at={timestamp}",
            manifest.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        manifest.write_text(updated, encoding="utf-8", newline="\n")
    finally:
        manifest.chmod(0o444)


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize("case", ["empty_store", "with_prior_release"])
def test_import_build_out_of_space_aborts_without_mutating_store(
    tmp_path: Path, case: str
) -> None:
    store = tmp_path / "store"
    source_a = _build_source(tmp_path, "source-a")
    prior_id = ""
    if case == "with_prior_release":
        first = _import_build(tmp_path, store, source_a)
        assert first.returncode == 0, first.stderr
        prior_id = first.stdout.strip()
        _age_manifest(store / ".manifests" / f"{prior_id}.manifest", 1)
    before = _published_bytes(store) if store.exists() else {}

    source_b = tmp_path / "source-b"
    source_b.mkdir()
    (source_b / "new.js").write_bytes(b"n" * 4096)
    df_log = tmp_path / "df.log"
    env = {
        **_fake_df(tmp_path, 0, log=df_log),
        "RELEASE_ASSET_MIN_FREE_BYTES": "1024",
    }

    result = _import_build(tmp_path, store, source_b, source_sha="e" * 40, env=env)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "espacio insuficiente" in result.stderr
    assert df_log.exists()
    assert (_published_bytes(store) if store.exists() else {}) == before
    assert not list((store / ".staging").iterdir())
    if prior_id:
        verify = _helper(
            tmp_path, "verify", store.as_posix(), prior_id, IMAGE_ID, OCI_REF
        )
        assert verify.returncode == 0, verify.stderr


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_import_build_exact_byte_accounting_and_headroom(tmp_path: Path) -> None:
    store = tmp_path / "store"
    source_1 = tmp_path / "source-1"
    source_1.mkdir()
    (source_1 / "shared.js").write_bytes(b"s" * 32768)
    first = _import_build(tmp_path, store, source_1)
    assert first.returncode == 0, first.stderr
    first_id = first.stdout.strip()
    before = _published_bytes(store)

    source_2 = tmp_path / "source-2"
    source_2.mkdir()
    (source_2 / "shared.js").write_bytes(b"s" * 32768)
    (source_2 / "new.js").write_bytes(b"n" * 12288)
    sha_2 = "e" * 40
    image_2 = "sha256:" + "d" * 64
    ref_2 = "ghcr.io/example/frontend@sha256:" + "f" * 64

    # 16 KiB available: > new (12 KiB), but < new (12 KiB) + reserve (8 KiB).
    low_env = {
        **_fake_df(tmp_path, 16, name="df-low"),
        "RELEASE_ASSET_MIN_FREE_BYTES": "8192",
    }
    low = _import_build(
        tmp_path,
        store,
        source_2,
        source_sha=sha_2,
        image_id=image_2,
        oci_ref=ref_2,
        env=low_env,
    )
    assert low.returncode == 1
    assert low.stdout == ""
    assert "espacio insuficiente" in low.stderr
    assert _published_bytes(store) == before
    assert not list((store / ".staging").iterdir())

    # 20 KiB available: == new (12 KiB) + reserve (8 KiB),
    # < shared+new+reserve (52 KiB) and < 2*new+reserve (32 KiB).
    fit_env = {
        **_fake_df(tmp_path, 20, name="df-fit"),
        "RELEASE_ASSET_MIN_FREE_BYTES": "8192",
    }
    fit = _import_build(
        tmp_path,
        store,
        source_2,
        source_sha=sha_2,
        image_id=image_2,
        oci_ref=ref_2,
        env=fit_env,
    )
    assert fit.returncode == 0, fit.stderr
    second_id = fit.stdout.strip()
    assert second_id and second_id != first_id
    for rel, img, ref in (
        (first_id, IMAGE_ID, OCI_REF),
        (second_id, image_2, ref_2),
    ):
        verify = _helper(tmp_path, "verify", store.as_posix(), rel, img, ref)
        assert verify.returncode == 0, verify.stderr


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize("bad_reserve", ["-1", "abc", ""])
def test_import_build_rejects_invalid_reserve_before_publishing(
    tmp_path: Path, bad_reserve: str
) -> None:
    store = tmp_path / "store"
    source = _build_source(tmp_path, "source")

    result = _import_build(
        tmp_path,
        store,
        source,
        env={"RELEASE_ASSET_MIN_FREE_BYTES": bad_reserve},
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "minimo de espacio libre" in result.stderr
    assert _published_bytes(store) == {} if store.exists() else True
    assert not (store / ".manifests").exists() or not list(
        (store / ".manifests").iterdir()
    )


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
def test_import_build_verified_retry_succeeds_below_payload_size(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    source = tmp_path / "source"
    source.mkdir()
    (source / "bundle.js").write_bytes(b"b" * 16384)
    first = _import_build(tmp_path, store, source)
    assert first.returncode == 0, first.stderr
    first_id = first.stdout.strip()
    before = _published_bytes(store)

    df_log = tmp_path / "df.log"
    zero_env = {
        **_fake_df(tmp_path, 0, log=df_log),
        "RELEASE_ASSET_MIN_FREE_BYTES": "1048576",
    }

    retry = _import_build(tmp_path, store, source, env=zero_env)
    assert retry.returncode == 0, retry.stderr
    assert retry.stdout.strip() == first_id
    assert _published_bytes(store) == before
    assert not df_log.exists()

    # Same SHA, new image/ref shares 100% of assets (new_bytes=0) but still
    # needs disk space to write a new manifest.
    same_sha_rebuild = _import_build(
        tmp_path,
        store,
        source,
        image_id="sha256:" + "d" * 64,
        oci_ref="ghcr.io/example/frontend@sha256:" + "f" * 64,
        env=zero_env,
    )
    assert same_sha_rebuild.returncode == 1
    assert same_sha_rebuild.stdout == ""
    assert "espacio insuficiente" in same_sha_rebuild.stderr
    assert df_log.exists()
    assert _published_bytes(store) == before

    # Distinct build with new asset also fails on zero space.
    other = tmp_path / "other"
    other.mkdir()
    (other / "other.js").write_bytes(b"o" * 4096)
    distinct = _import_build(tmp_path, store, other, source_sha="e" * 40, env=zero_env)
    assert distinct.returncode == 1
    assert distinct.stdout == ""
    assert "espacio insuficiente" in distinct.stderr
    assert _published_bytes(store) == before


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux POSIX modes")
@pytest.mark.parametrize("mode", ["capacity", "capacity-bytes"])
@pytest.mark.parametrize("store_state", ["missing", "existing_unlocked"])
def test_capacity_preflight_informs_without_mutating_store(
    tmp_path: Path, mode: str, store_state: str
) -> None:
    store = tmp_path / "store"
    source = _build_source(tmp_path, "source")
    if store_state == "existing_unlocked":
        assert _import_build(tmp_path, store, source).returncode == 0
        (store / ".lock").unlink()
    before = _store_snapshot(store, include_staging=True, include_meta=True)

    ample_env = _fake_df(tmp_path, 1024, name="df-ample")
    low_env = _fake_df(tmp_path, 0, name="df-low")

    if mode == "capacity":
        extra_dir = tmp_path / "extra"
        extra_dir.mkdir()
        (extra_dir / "new.js").write_bytes(b"x" * 4096)
        ok = _helper(
            tmp_path,
            "capacity",
            store.as_posix(),
            "1024",
            extra_dir.as_posix(),
            env=ample_env,
        )
        low = _helper(
            tmp_path,
            "capacity",
            store.as_posix(),
            "1024",
            extra_dir.as_posix(),
            env=low_env,
        )
    else:
        ok = _helper(
            tmp_path,
            "capacity-bytes",
            store.as_posix(),
            "1024",
            "4096",
            env=ample_env,
        )
        low = _helper(
            tmp_path,
            "capacity-bytes",
            store.as_posix(),
            "1024",
            "0",
            env=low_env,
        )

    assert ok.returncode == 0, ok.stderr
    assert "capacidad ok" in ok.stderr
    assert low.returncode == 1
    assert low.stdout == ""
    assert "Usage:" not in low.stderr
    assert "espacio insuficiente" in low.stderr

    if store_state == "missing":
        assert not store.exists()
    else:
        assert not (store / ".lock").exists()
        assert _store_snapshot(store, include_staging=True, include_meta=True) == before


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux flock/POSIX modes")
@pytest.mark.parametrize(
    "failure", ["partial_dd_enospc", "manifest_write_enospc", "manifest_link_fail"]
)
def test_import_build_post_check_write_failure_rolls_back_partials(
    tmp_path: Path, failure: str
) -> None:
    store = tmp_path / "store"
    source = _build_source(tmp_path, "source")
    first = _import_build(tmp_path, store, source)
    assert first.returncode == 0, first.stderr
    first_id = first.stdout.strip()
    before = _published_bytes(store)

    source_b = tmp_path / "source-b"
    source_b.mkdir()
    (source_b / "new1.js").write_bytes(b"first file\n")
    (source_b / "sub").mkdir()
    (source_b / "sub" / "new2.js").write_bytes(b"second file\n")

    df_log = tmp_path / "df.log"
    count_file = tmp_path / "dd.count"
    hooks = {
        "partial_dd_enospc": (
            "dd() {\n"
            f'  n=0; [ -f "{count_file.as_posix()}" ] && n=$(cat "{count_file.as_posix()}")\n'
            f'  n=$((n + 1)); printf "%s" "$n" > "{count_file.as_posix()}"\n'
            '  if [ "$n" -eq 2 ]; then\n'
            '    printf "partial" > "${2#of=}"\n'
            '    printf "dd: No space left on device\\n" >&2\n'
            "    return 1\n"
            "  fi\n"
            '  command dd "$@"\n'
            "}\n"
        ),
        "manifest_write_enospc": (
            'cat() {\n  case "${1:-}" in --) return 1;; esac\n  command cat "$@"\n}\n'
        ),
        "manifest_link_fail": (
            'ln() { case "${!#}" in *.manifest) return 71;; esac; command ln "$@"; }\n'
        ),
    }
    hook = tmp_path / f"hook-{failure}.sh"
    hook.write_text(hooks[failure], encoding="utf-8", newline="\n")
    env = {
        **_fake_df(tmp_path, 10240, log=df_log),
        "RELEASE_ASSET_MIN_FREE_BYTES": "1024",
        "BASH_ENV": hook.as_posix(),
    }

    result = _import_build(tmp_path, store, source_b, source_sha="e" * 40, env=env)

    assert df_log.exists()
    assert result.returncode != 0
    assert result.stdout == ""
    assert _published_bytes(store) == before
    assert not (store / "assets" / "sub").exists()
    assert not list((store / ".staging").iterdir())
    verify = _helper(tmp_path, "verify", store.as_posix(), first_id, IMAGE_ID, OCI_REF)
    assert verify.returncode == 0, verify.stderr


@pytest.mark.skipif(os.name == "nt", reason="Requires Linux POSIX modes")
def test_capacity_rejects_symlinked_parent_dir_for_new_asset(tmp_path: Path) -> None:
    store = tmp_path / "store"
    outside = tmp_path / "outside"
    outside.mkdir()
    (store / "assets").mkdir(parents=True, mode=0o755)
    (store / "assets" / "sub").symlink_to(outside, target_is_directory=True)
    source = tmp_path / "source"
    (source / "sub").mkdir(parents=True)
    (source / "sub" / "new.js").write_bytes(b"new bytes\n")

    result = _helper(
        tmp_path,
        "capacity",
        store.as_posix(),
        "0",
        source.as_posix(),
        env=_fake_df(tmp_path, 1024),
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "directorio de asset inseguro" in result.stderr
    assert not list(outside.iterdir())
