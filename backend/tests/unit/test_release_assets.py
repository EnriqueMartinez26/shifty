"""Filesystem contracts for the inert release-assets store foundation."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.unit.host_falso import BASH, REPO_ROOT


HELPER = REPO_ROOT / "scripts" / "release-assets.sh"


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
