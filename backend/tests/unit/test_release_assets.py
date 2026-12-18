"""Filesystem contracts for the inert release-assets store foundation."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from tests.unit.host_falso import BASH, REPO_ROOT


HELPER = REPO_ROOT / "scripts" / "release-assets.sh"
SOURCE_SHA = "a" * 40
IMAGE_ID = "sha256:" + "b" * 64
OCI_REF = "ghcr.io/example/frontend@sha256:" + "c" * 64


def _helper(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    if BASH is None:
        pytest.skip("Git Bash or bash is required")
    checkout = tmp_path / "checkout"
    checkout.mkdir(exist_ok=True)
    return subprocess.run(
        [BASH, str(HELPER), *args],
        cwd=checkout,
        env={**os.environ, "SHIFTY_DIR": checkout.as_posix(), **(env or {})},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_store_rejects_relative_path_without_creating_it(tmp_path: Path) -> None:
    result = _helper(tmp_path, "store", "relative-store")

    assert result.returncode == 1
    assert "ruta absoluta" in result.stderr
    assert not (tmp_path / "checkout" / "relative-store").exists()


@pytest.mark.parametrize("subcommand", ["store", "prepare"])
def test_drive_letter_path_is_rejected_on_linux_without_creating_it(
    tmp_path: Path, subcommand: str
) -> None:
    # Review of #373 (2026-12-17): on Linux `C:/x` is a relative path, but it
    # was accepted as absolute and `prepare C:/x` created the store under the
    # working directory when that directory was outside the checkout.
    if os.name == "nt" or BASH is None:
        pytest.skip("Linux only: drive-letter paths are absolute under Git Bash")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    work = tmp_path / "work"
    work.mkdir()

    result = subprocess.run(
        [BASH, str(HELPER), subcommand, "C:/x"],
        cwd=work,
        env={**os.environ, "SHIFTY_DIR": checkout.as_posix()},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "ruta absoluta" in result.stderr
    assert not list(work.iterdir())
    assert not list(checkout.iterdir())


def test_store_rejects_dotdot_path_segments(tmp_path: Path) -> None:
    requested = (tmp_path / ".." / "outside-store").as_posix()

    result = _helper(tmp_path, "store", requested)

    assert result.returncode == 1
    assert "traversal" in result.stderr
    assert not (tmp_path.parent / "outside-store").exists()


def test_store_rejects_filesystem_root(tmp_path: Path) -> None:
    result = _helper(tmp_path, "store", Path(tmp_path.anchor).as_posix())

    assert result.returncode == 1
    assert "raiz" in result.stderr


def test_store_rejects_checkout_path_without_creating_it(tmp_path: Path) -> None:
    checkout_store = tmp_path / "checkout" / "asset-store"

    result = _helper(tmp_path, "store", checkout_store.as_posix())

    assert result.returncode == 1
    assert "fuera del checkout" in result.stderr
    assert not checkout_store.exists()


def test_prepare_keeps_private_store_root_and_limits_public_directory_permissions(
    tmp_path: Path,
) -> None:
    if os.name == "nt":
        pytest.skip("Windows NTFS does not expose POSIX directory modes")
    store = tmp_path / "private-store"
    store.mkdir(mode=0o700)
    store.chmod(0o700)

    result = _helper(tmp_path, "prepare", store.as_posix())

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == store.as_posix()
    assert store.stat().st_mode & 0o777 == 0o700
    assert (store / "assets").stat().st_mode & 0o777 == 0o755
    assert (store / ".manifests").stat().st_mode & 0o777 == 0o700
    assert (store / ".staging").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("subcommand", ["store", "prepare"])
def test_rejects_symlink_store_with_trailing_slash(
    tmp_path: Path, subcommand: str
) -> None:
    real_store = tmp_path / "real-store"
    real_store.mkdir()
    symlink_store = tmp_path / "symlink-store"
    try:
        symlink_store.symlink_to(real_store, target_is_directory=True)
    except OSError:
        pytest.skip("Windows symlink creation requires extra privileges")

    result = _helper(tmp_path, subcommand, symlink_store.as_posix() + "/")

    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert not (real_store / "assets").exists()


@pytest.mark.parametrize("directory", ["assets", ".manifests", ".staging"])
def test_prepare_rejects_symlinked_store_subdirectories(
    tmp_path: Path, directory: str
) -> None:
    store = tmp_path / "host-assets"
    store.mkdir()
    outside = tmp_path / f"outside-{directory.replace('.', 'metadata')}"
    outside.mkdir()
    try:
        (store / directory).symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Windows symlink creation requires extra privileges")

    result = _helper(tmp_path, "prepare", store.as_posix())

    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert not list(outside.iterdir())


@pytest.mark.parametrize("subcommand", ["store", "prepare"])
def test_rejects_store_symlink_dot_suffix_without_mutating_target(
    tmp_path: Path, subcommand: str
) -> None:
    real_store = tmp_path / "real-store"
    real_store.mkdir()
    sentinel = real_store / "sentinel.bin"
    sentinel.write_bytes(b"must remain untouched")
    linked_store = tmp_path / "linked-store"
    try:
        linked_store.symlink_to(real_store, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Native directory symlink creation failed: {exc}")
    before_target = {path.name: path.read_bytes() for path in real_store.iterdir()}

    result = _helper(tmp_path, subcommand, linked_store.as_posix() + "/.")

    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert {
        path.name: path.read_bytes() for path in real_store.iterdir()
    } == before_target
    assert linked_store.is_symlink()


def test_prepare_dot_suffix_and_store_trailing_slash_remain_supported(
    tmp_path: Path,
) -> None:
    store = tmp_path / "host-assets"

    prepared = _helper(tmp_path, "prepare", store.as_posix() + "/.")

    assert prepared.returncode == 0, prepared.stderr
    assert prepared.stdout.strip() == store.as_posix()
    prepared_with_slash = _helper(tmp_path, "prepare", store.as_posix() + "/")
    assert prepared_with_slash.returncode == 0, prepared_with_slash.stderr
    assert prepared_with_slash.stdout.strip() == store.as_posix()
    normalized = _helper(tmp_path, "store", store.as_posix() + "/")
    assert normalized.returncode == 0, normalized.stderr
    assert normalized.stdout.strip() == store.as_posix()


@pytest.mark.parametrize("suffix", ["", "/", "/."])
def test_validate_rejects_symlink_source_before_creating_store(
    tmp_path: Path, suffix: str
) -> None:
    source = tmp_path / "real-assets"
    source.mkdir()
    (source / "app.js").write_text("console.log('safe');\n", encoding="utf-8")
    alias = tmp_path / "assets-alias"
    try:
        alias.symlink_to(source, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Native directory symlink creation failed: {exc}")
    store = tmp_path / "host-assets"

    result = _helper(tmp_path, "validate", store.as_posix(), alias.as_posix() + suffix)

    assert result.returncode == 1
    assert "directorio de assets invalido" in result.stderr
    assert not store.exists()
    assert not (store / "assets").exists()
    assert not (store / ".manifests").exists()
    assert not (store / ".staging").exists()
    assert (source / "app.js").read_text(encoding="utf-8") == "console.log('safe');\n"


def test_validate_rejects_invalid_assets_without_creating_store(tmp_path: Path) -> None:
    store = tmp_path / "host-assets"
    source = tmp_path / "assets"
    source.mkdir()
    (source / ".private.js").write_text("private\n", encoding="utf-8")

    result = _helper(tmp_path, "validate", store.as_posix(), source.as_posix())

    assert result.returncode == 1
    assert "ruta de asset invalida" in result.stderr
    assert not store.exists()


def test_validate_accepts_valid_assets_with_trailing_slash_and_keeps_store_immutable(
    tmp_path: Path,
) -> None:
    store = tmp_path / "host-assets"
    store.mkdir()
    (store / "assets").mkdir()
    (store / ".manifests").mkdir()
    asset = store / "assets" / "existing.js"
    manifest = store / ".manifests" / "release.manifest"
    asset.write_bytes(b"immutable asset")
    manifest.write_bytes(b"immutable manifest")
    source = tmp_path / "source-assets"
    source.mkdir()
    (source / "app.js").write_text("console.log('ok');\n", encoding="utf-8")
    before_asset = asset.read_bytes()
    before_manifest = manifest.read_bytes()

    result = _helper(tmp_path, "validate", store.as_posix(), source.as_posix() + "/")

    assert result.returncode == 0, result.stderr
    assert "count=1" in result.stderr
    assert not list((store / ".staging").iterdir())
    assert asset.read_bytes() == before_asset
    assert manifest.read_bytes() == before_manifest


def test_validate_rejects_symlink_store_dot_suffix_before_mutating_target(
    tmp_path: Path,
) -> None:
    target = tmp_path / "real-store"
    target.mkdir()
    alias = tmp_path / "store-alias"
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Native directory symlink creation failed: {exc}")
    source = tmp_path / "assets"
    source.mkdir()
    (source / "app.js").write_text("console.log('safe');\n", encoding="utf-8")

    result = _helper(tmp_path, "validate", alias.as_posix() + "/.", source.as_posix())

    assert result.returncode == 1
    assert "symlink" in result.stderr
    assert not list(target.iterdir())
    assert alias.is_symlink()


@pytest.mark.parametrize("name", [".private.js", "bad name.js"])
def test_validate_rejection_preserves_existing_store_and_state(
    tmp_path: Path, name: str
) -> None:
    store = tmp_path / "store"
    prepared = _helper(tmp_path, "prepare", store.as_posix())
    assert prepared.returncode == 0, prepared.stderr
    (store / "assets" / "existing.js").write_bytes(b"immutable asset")
    (store / ".manifests" / "release").write_bytes(b"immutable manifest")
    (store / ".staging" / "preexisting").write_bytes(b"unrelated staging")
    state = tmp_path / "current"
    state.write_bytes(b"immutable state")
    source = tmp_path / "source"
    source.mkdir()
    (source / name).write_bytes(b"invalid asset")
    before = {
        path.relative_to(store).as_posix(): path.read_bytes()
        for path in store.rglob("*")
        if path.is_file()
    }

    result = _helper(tmp_path, "validate", store.as_posix(), source.as_posix())

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"release-assets: ruta de asset invalida: {name}\n"
    assert {
        path.relative_to(store).as_posix(): path.read_bytes()
        for path in store.rglob("*")
        if path.is_file()
    } == before
    assert [path.name for path in (store / ".staging").iterdir()] == ["preexisting"]
    assert state.read_bytes() == b"immutable state"


def test_prepare_sets_directory_modes_under_restrictive_umask(tmp_path: Path) -> None:
    if os.name == "nt" or BASH is None:
        pytest.skip("POSIX permissions and bash are required")
    store = tmp_path / "store"
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    result = subprocess.run(
        [
            BASH,
            "-c",
            'umask 077; exec "$@"',
            "--",
            BASH,
            str(HELPER),
            "prepare",
            str(store),
        ],
        env={**os.environ, "SHIFTY_DIR": str(checkout)},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert store.stat().st_mode & 0o777 == 0o700
    assert (store / "assets").stat().st_mode & 0o777 == 0o755
    assert (store / ".manifests").stat().st_mode & 0o777 == 0o700
    assert (store / ".staging").stat().st_mode & 0o777 == 0o700


def test_release_id_binds_source_image_and_oci_digest(tmp_path: Path) -> None:
    identities = [
        (SOURCE_SHA, IMAGE_ID, OCI_REF),
        ("d" * 40, IMAGE_ID, OCI_REF),
        (SOURCE_SHA, "sha256:" + "d" * 64, OCI_REF),
        (SOURCE_SHA, IMAGE_ID, OCI_REF[:-64] + "d" * 64),
    ]
    results = [_helper(tmp_path, "release-id", *identity) for identity in identities]

    assert all(result.returncode == 0 for result in results)
    assert len({result.stdout for result in results}) == len(identities)
    expected = hashlib.sha256(
        f"{SOURCE_SHA}\n{IMAGE_ID}\n{OCI_REF}\n".encode()
    ).hexdigest()
    assert results[0].stdout == f"build-{expected}\n"


@pytest.mark.parametrize(
    "source,image,ref",
    [
        ("short", IMAGE_ID, OCI_REF),
        (SOURCE_SHA, "sha256:bad", OCI_REF),
        (SOURCE_SHA, IMAGE_ID, "ghcr.io/example/frontend:latest"),
        (SOURCE_SHA, IMAGE_ID, "namespace/frontend@sha256:" + "c" * 64),
    ],
)
def test_release_id_rejects_unverifiable_identity(
    tmp_path: Path, source: str, image: str, ref: str
) -> None:
    result = _helper(tmp_path, "release-id", source, image, ref)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "invalid" in result.stderr
