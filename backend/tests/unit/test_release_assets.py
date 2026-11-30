"""Filesystem contracts for the inert release-assets store foundation."""

from __future__ import annotations

import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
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
    (store / "assets").mkdir(parents=True)
    (store / ".manifests").mkdir()
    (store / "assets" / "existing.js").write_bytes(b"immutable asset")
    (store / ".manifests" / "release").write_bytes(b"immutable manifest")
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
    assert not (store / ".staging").exists()
    assert state.read_bytes() == b"immutable state"


SOURCE_SHA = "a" * 40
IMAGE_ID = "sha256:" + "b" * 64
OCI_REF = "ghcr.io/example/frontend@sha256:" + "c" * 64


def _manifest_fixture(
    tmp_path: Path, *, legacy: bool = False
) -> tuple[Path, str, Path]:
    store = tmp_path / "store"
    (store / "assets").mkdir(parents=True)
    (store / ".manifests").mkdir()
    payload = b"console.log('immutable');\n"
    asset = store / "assets" / "app.js"
    asset.write_bytes(payload)
    asset.chmod(0o444)
    identity = f"{SOURCE_SHA}\n{IMAGE_ID}\n{OCI_REF}\n"
    release = (
        "legacy" if legacy else "build-" + hashlib.sha256(identity.encode()).hexdigest()
    )
    text = f"shifty-assets-v{1 if legacy else 2}\nrelease={release}\nimage={IMAGE_ID}\nimported_at=1\n"
    if not legacy:
        text += f"source_sha={SOURCE_SHA}\noci_ref={OCI_REF}\n"
    text += f"file_count=1\ntotal_bytes={len(payload)}\nfiles_begin\n"
    text += f"{hashlib.sha256(payload).hexdigest()}\t{len(payload)}\tapp.js\n"
    manifest = store / ".manifests" / f"{release}.manifest"
    manifest.write_text(text, encoding="utf-8", newline="\n")
    manifest.chmod(0o444)
    return store, release, manifest


def test_release_id_binds_source_image_and_oci_reference(tmp_path: Path) -> None:
    results = [
        _helper(tmp_path, "release-id", source, image, ref)
        for source, image, ref in [
            (SOURCE_SHA, IMAGE_ID, OCI_REF),
            ("d" * 40, IMAGE_ID, OCI_REF),
            (SOURCE_SHA, "sha256:" + "d" * 64, OCI_REF),
            (SOURCE_SHA, IMAGE_ID, OCI_REF[:-64] + "d" * 64),
        ]
    ]
    assert all(result.returncode == 0 for result in results)
    assert len({result.stdout for result in results}) == 4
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


@pytest.mark.parametrize("legacy", [False, True])
def test_manifest_identity_and_verification(tmp_path: Path, legacy: bool) -> None:
    store, release, manifest = _manifest_fixture(tmp_path, legacy=legacy)
    before = manifest.read_bytes()
    result = _helper(tmp_path, "identity", store.as_posix(), release)
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        f"release={release}\nsource_sha={'-' if legacy else SOURCE_SHA}\n"
        f"image={IMAGE_ID}\noci_ref={'-' if legacy else OCI_REF}\n"
    )
    for expected in [[], [IMAGE_ID] if legacy else [IMAGE_ID, OCI_REF]]:
        verified = _helper(tmp_path, "verify", store.as_posix(), release, *expected)
        assert verified.returncode == 0, verified.stderr
        assert verified.stdout == ""
        assert verified.stderr == f"release-assets: verificado {release}\n"
    assert manifest.read_bytes() == before
    assert not (store / ".staging").exists()
    assert not (store / ".lock").exists()


@pytest.mark.parametrize(
    "legacy,expected,diagnostic",
    [
        (False, [IMAGE_ID], "requires both IMAGE_ID and OCI_REF"),
        (False, ["sha256:" + "d" * 64, OCI_REF], "artifact mismatch"),
        (False, [IMAGE_ID, OCI_REF[:-64] + "d" * 64], "artifact mismatch"),
        (True, [IMAGE_ID, OCI_REF], "no recorded OCI reference"),
    ],
)
def test_manifest_rejects_unbound_or_wrong_artifact(
    tmp_path: Path, legacy: bool, expected: list[str], diagnostic: str
) -> None:
    store, release, manifest = _manifest_fixture(tmp_path, legacy=legacy)
    before = manifest.read_bytes()
    result = _helper(tmp_path, "verify", store.as_posix(), release, *expected)
    assert result.returncode == 1
    assert diagnostic in result.stderr
    assert manifest.read_bytes() == before


@pytest.mark.parametrize(
    "old,new,diagnostic",
    [
        ("shifty-assets-v2", "shifty-assets-v3", "unsupported manifest format"),
        ("image=", "wrong=", "missing image"),
        (SOURCE_SHA, "d" * 40, "does not match its build identity"),
        ("imported_at=1", "imported_at=-1", "cabecera invalida"),
        ("file_count=1", "file_count=2", "conteo/tamano"),
        ("total_bytes=26", "total_bytes=27", "conteo/tamano"),
        ("app.js", "../app.js", "ruta invalida"),
        ("app.js", "missing.js", "asset ausente"),
        ("files_begin\n", "files_begin\nnot-an-entry\n", "sin tabuladores"),
    ],
)
def test_manifest_rejects_corruption(
    tmp_path: Path, old: str, new: str, diagnostic: str
) -> None:
    store, release, manifest = _manifest_fixture(tmp_path)
    original = manifest.read_text(encoding="utf-8")
    assert old in original
    manifest.chmod(0o644)
    manifest.write_text(original.replace(old, new), encoding="utf-8", newline="\n")
    manifest.chmod(0o444)
    before = manifest.read_bytes()
    result = _helper(tmp_path, "verify", store.as_posix(), release)
    assert result.returncode == 1
    assert diagnostic in result.stderr
    assert manifest.read_bytes() == before


@pytest.mark.parametrize(
    "mutation,diagnostic",
    [
        ("writable-manifest", "manifest modificable"),
        ("writable-asset", "asset ausente"),
        ("tampered-asset", "asset ausente"),
        ("duplicate", "duplicate asset path"),
    ],
)
def test_manifest_rejects_mutable_or_duplicated_content(
    tmp_path: Path, mutation: str, diagnostic: str
) -> None:
    store, release, manifest = _manifest_fixture(tmp_path)
    target = (
        manifest
        if mutation in {"writable-manifest", "duplicate"}
        else store / "assets" / "app.js"
    )
    target.chmod(0o644)
    if mutation == "tampered-asset":
        target.write_bytes(b"tampered")
    elif mutation == "duplicate":
        content = manifest.read_text(encoding="utf-8")
        manifest.write_text(
            content + content.splitlines()[-1] + "\n", encoding="utf-8", newline="\n"
        )
    if mutation in {"tampered-asset", "duplicate"}:
        target.chmod(0o444)
    result = _helper(tmp_path, "verify", store.as_posix(), release)
    assert result.returncode == 1
    assert diagnostic in result.stderr


@pytest.mark.parametrize("command", ["identity", "verify"])
def test_manifest_reader_does_not_create_missing_store(
    tmp_path: Path, command: str
) -> None:
    store = tmp_path / "missing-store"
    result = _helper(tmp_path, command, store.as_posix(), "release")
    assert result.returncode == 1
    assert "asset store invalido" in result.stderr
    assert not store.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows NTFS lacks POSIX directory modes")
@pytest.mark.parametrize("command", ["identity", "verify"])
def test_manifest_reader_rejects_private_asset_root(
    tmp_path: Path, command: str
) -> None:
    store, release, _ = _manifest_fixture(tmp_path)
    public = store / "assets"
    public.chmod(0o700)
    before = {
        path.relative_to(store): path.read_bytes()
        for path in store.rglob("*")
        if path.is_file()
    }
    result = _helper(tmp_path, command, store.as_posix(), release)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "directorio de asset inseguro: app.js" in result.stderr
    assert {
        path.relative_to(store): path.read_bytes()
        for path in store.rglob("*")
        if path.is_file()
    } == before
    assert public.stat().st_mode & 0o777 == 0o700
    assert not (store / ".staging").exists()
    assert not (store / ".lock").exists()


def _import_tree(tmp_path: Path, release: str) -> Path:
    source = tmp_path / release
    (source / "fonts").mkdir(parents=True)
    (source / "shared.js").write_bytes(b"shared\n")
    (source / f"chunk-{release}.js").write_bytes(release.encode())
    (source / "fonts" / f"{release}.woff2").write_bytes(release.encode())
    return source


def _stored_bytes(store: Path) -> dict[str, bytes]:
    return {
        path.relative_to(store).as_posix(): path.read_bytes()
        for folder in ("assets", ".manifests")
        for path in (store / folder).rglob("*")
        if path.is_file()
    }


def _import_assets(  # type: ignore[no-untyped-def]
    tmp_path: Path, store: Path, source: Path, release: str = "A", **kwargs
):
    return _helper(
        tmp_path,
        "import",
        store.as_posix(),
        release,
        IMAGE_ID,
        source.as_posix(),
        **kwargs,
    )


@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_coexists_is_idempotent_and_preserves_readers(tmp_path: Path) -> None:
    store = tmp_path / "store"
    first = _import_tree(tmp_path, "A")
    for release, source in [("A", first), ("B", _import_tree(tmp_path, "B"))]:
        result = _import_assets(tmp_path, store, source, release)
        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        verified = _helper(tmp_path, "verify", store.as_posix(), release, IMAGE_ID)
        assert verified.returncode == 0, verified.stderr
    before = _stored_bytes(store)
    repeated = _import_assets(tmp_path, store, first)
    assert repeated.returncode == 0, repeated.stderr
    assert "ya estaba importado" in repeated.stderr
    assert _stored_bytes(store) == before
    assert len(list((store / ".manifests").iterdir())) == 2
    assert not list((store / ".staging").iterdir())


@pytest.mark.parametrize(
    "collision", ["asset", "manifest", "lock-asset", "lock-manifest"]
)
@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_collision_preserves_every_published_byte(
    tmp_path: Path, collision: str
) -> None:
    store = tmp_path / "store"
    first = _import_tree(tmp_path, "A")
    assert _import_assets(tmp_path, store, first).returncode == 0
    second = _import_tree(tmp_path, "B")
    if collision.startswith("lock-"):
        target = store / (
            "assets/shared.js" if collision == "lock-asset" else ".manifests/A.manifest"
        )
        (store / ".lock").unlink()
        os.link(target, store / ".lock")
        before_mode = target.stat().st_mode
        assert _helper(tmp_path, "verify", store.as_posix(), "A").returncode == 0
    if collision == "asset":
        (second / "shared.js").write_bytes(b"different bytes")
    before = _stored_bytes(store)
    result = _import_assets(
        tmp_path, store, second, "A" if collision == "manifest" else "B"
    )
    assert result.returncode == 1
    if collision.startswith("lock-"):
        assert target.stat().st_mode == before_mode
        assert _helper(tmp_path, "verify", store.as_posix(), "A").returncode == 0
    else:
        assert (
            "colision" in result.stderr
            if collision == "asset"
            else "different assets" in result.stderr
        )
    assert _stored_bytes(store) == before
    assert not list((store / ".staging").iterdir())


@pytest.mark.parametrize("failure", ["asset", "manifest", "copy", "tamper", "fifo"])
@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_failure_recovers_without_deleting_existing_records(
    tmp_path: Path, failure: str
) -> None:
    store = tmp_path / "store"
    assert _import_assets(tmp_path, store, _import_tree(tmp_path, "A")).returncode == 0
    before = _stored_bytes(store)
    hook = tmp_path / "failure.sh"
    hook.write_text(
        "calls=0\nln() {\n calls=$((calls + 1))\n"
        + (
            ' case "${!#}" in *.manifest) return 71;; esac\n'
            if failure == "manifest"
            else ""
        )
        + (' [ "$calls" -ne 2 ] || return 73\n' if failure == "asset" else "")
        + ' command ln "$@"\n}\n'
        + ("dd() { return 74; }\n" if failure == "copy" else "")
        + (
            'dd() { command dd "$@"; printf changed >>"${2#of=}"; }\n'
            if failure == "tamper"
            else ""
        )
        + (
            'dd() { file="${1#if=}"; rm -- "$file"; mkfifo -- "$file"; command timeout 2 dd "$@"; }\n'
            if failure == "fifo"
            else ""
        ),
        encoding="utf-8",
        newline="\n",
    )
    result = _import_assets(
        tmp_path,
        store,
        _import_tree(tmp_path, "B"),
        "B",
        env={"BASH_ENV": hook.as_posix()},
    )
    assert result.returncode not in (0, 124)
    assert _stored_bytes(store) == before
    assert not list((store / ".staging").iterdir())
    assert _helper(tmp_path, "verify", store.as_posix(), "A").returncode == 0
    if failure == "fifo":
        changed = tmp_path / "B" / "chunk-B.js"
        assert changed.is_fifo()
        changed.unlink()
        changed.write_bytes(b"B")
    recovered = _import_assets(tmp_path, store, tmp_path / "B", "B")
    assert recovered.returncode == 0, recovered.stderr


@pytest.mark.parametrize(
    "invalid", ["dotfile", "symlink", "fifo", "release", "reserved"]
)
@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_rejects_unsafe_input_before_publication(
    tmp_path: Path, invalid: str
) -> None:
    store = tmp_path / "store"
    source = _import_tree(tmp_path, "A")
    release = "../escape" if invalid == "release" else "A"
    if invalid == "reserved":
        release = "build-" + "a" * 64
    elif invalid == "dotfile":
        (source / ".env").write_bytes(b"private")
    elif invalid == "symlink":
        try:
            (source / "alias.js").symlink_to(source / "shared.js")
        except OSError as exc:
            pytest.skip(f"Symlink creation unavailable: {exc}")
    elif invalid == "fifo":
        if not hasattr(os, "mkfifo"):
            pytest.skip("FIFO files require POSIX")
        os.mkfifo(source / "pipe")
    result = _import_assets(tmp_path, store, source, release)
    assert result.returncode == 1
    assert result.stdout == ""
    diagnostic = {
        "dotfile": "ruta de asset invalida",
        "symlink": "symlink rechazado",
        "fifo": "no regular",
        "release": "release invalido",
        "reserved": "build release IDs",
    }[invalid]
    assert diagnostic in result.stderr
    assert _stored_bytes(store) == {}
    assert not list((store / ".staging").glob("*"))


def test_import_requires_locking_before_publishing(tmp_path: Path) -> None:
    store = tmp_path / "store"
    source = _import_tree(tmp_path, "A")
    hook = tmp_path / "no-flock.sh"
    hook.write_text(
        'command() { [ "$*" != "-v flock" ] || return 1; builtin command "$@"; }\n',
        encoding="utf-8",
        newline="\n",
    )
    result = _import_assets(tmp_path, store, source, env={"BASH_ENV": hook.as_posix()})
    assert result.returncode == 1
    assert "flock es obligatorio" in result.stderr
    assert _stored_bytes(store) == {}
    assert not list((store / ".staging").iterdir())
    assert not (store / ".lock").exists()


@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_serializes_writers_and_readers_see_only_verified_releases(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    assert _import_assets(tmp_path, store, _import_tree(tmp_path, "A")).returncode == 0
    ready, resume = tmp_path / "ready", tmp_path / "resume"
    hook = tmp_path / "pause.sh"
    hook.write_text(
        'ln() { case "${!#}" in *.manifest)\n'
        f' touch "{ready}"; while [ ! -e "{resume}" ]; do sleep 0.05; done;;\n'
        ' esac; command ln "$@"; }\n',
        encoding="utf-8",
        newline="\n",
    )
    source = _import_tree(tmp_path, "B")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(
            _import_assets,
            tmp_path,
            store,
            source,
            "B",
            env={"BASH_ENV": hook.as_posix()},
        )
        try:
            for _ in range(100):
                if ready.exists() or first.done():
                    break
                time.sleep(0.05)
            assert ready.exists()
            second = pool.submit(_import_assets, tmp_path, store, source, "B")
            time.sleep(0.1)
            assert not second.done()
            assert _helper(tmp_path, "verify", store.as_posix(), "A").returncode == 0
            assert _helper(tmp_path, "verify", store.as_posix(), "B").returncode == 1
        finally:
            resume.touch()
        assert first.result().returncode == 0
        assert second.result().returncode == 0
    assert _helper(tmp_path, "verify", store.as_posix(), "B").returncode == 0
    assert not list((store / ".staging").iterdir())


def _import_build(
    tmp_path: Path,
    store: Path,
    source: Path,
    *,
    source_sha: str = SOURCE_SHA,
    image_id: str = IMAGE_ID,
    oci_ref: str = OCI_REF,
) -> subprocess.CompletedProcess[str]:
    return _helper(
        tmp_path,
        "import-build",
        store.as_posix(),
        source_sha,
        image_id,
        oci_ref,
        source.as_posix(),
    )


@pytest.mark.parametrize(
    ("identity", "error"),
    [
        ({"source_sha": "a" * 12}, "invalid source SHA"),
        ({"image_id": "latest"}, "invalid Docker image ID"),
        (
            {"oci_ref": "ghcr.io/example/frontend:" + SOURCE_SHA},
            "invalid OCI reference",
        ),
        ({"oci_ref": OCI_REF.partition("/")[2]}, "invalid OCI reference"),
    ],
)
def test_import_build_rejects_invalid_identity_before_touching_store(
    tmp_path: Path, identity: dict[str, str], error: str
) -> None:
    store = tmp_path / "store"
    source = _import_tree(tmp_path, "A")

    result = _import_build(tmp_path, store, source, **identity)

    assert result.returncode == 1
    assert result.stdout == ""
    assert error in result.stderr
    assert not store.exists()


@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_build_publishes_verified_v2_and_preserves_legacy(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    source = _import_tree(tmp_path, "A")
    legacy = _import_assets(tmp_path, store, source)
    assert legacy.returncode == 0, legacy.stderr
    assert legacy.stdout == ""
    before = _stored_bytes(store)
    identity = f"{SOURCE_SHA}\n{IMAGE_ID}\n{OCI_REF}\n"
    release = "build-" + hashlib.sha256(identity.encode()).hexdigest()

    imported = _import_build(tmp_path, store, source)

    assert imported.returncode == 0, imported.stderr
    assert imported.stdout == f"{release}\n"
    manifest = store / ".manifests" / f"{release}.manifest"
    body = manifest.read_bytes()
    assert body.startswith(b"shifty-assets-v2\n")
    for asset in (path for path in source.rglob("*") if path.is_file()):
        payload = asset.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        relative = asset.relative_to(source).as_posix()
        assert f"{digest}\t{len(payload)}\t{relative}\n".encode() in body
    assert manifest.stat().st_mode & 0o777 == 0o444
    verified = _helper(tmp_path, "verify", store.as_posix(), release, IMAGE_ID, OCI_REF)
    assert verified.returncode == 0, verified.stderr
    stored_identity = _helper(tmp_path, "identity", store.as_posix(), release)
    assert stored_identity.returncode == 0, stored_identity.stderr
    assert stored_identity.stdout == (
        f"release={release}\nsource_sha={SOURCE_SHA}\nimage={IMAGE_ID}\noci_ref={OCI_REF}\n"
    )
    assert _stored_bytes(store) == {**before, f".manifests/{release}.manifest": body}

    repeated = _import_build(tmp_path, store, source)
    assert repeated.returncode == 0, repeated.stderr
    assert repeated.stdout == imported.stdout
    assert "ya estaba importado" in repeated.stderr
    assert _stored_bytes(store) == {**before, f".manifests/{release}.manifest": body}
    assert not list((store / ".staging").iterdir())

    reserved = _import_assets(tmp_path, store, source, release)
    assert reserved.returncode == 1
    assert reserved.stdout == ""
    assert "build release IDs are reserved" in reserved.stderr
    assert _stored_bytes(store) == {**before, f".manifests/{release}.manifest": body}


@pytest.mark.parametrize("same_assets", [True, False])
@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_build_can_record_distinct_builds_of_same_source(
    tmp_path: Path, same_assets: bool
) -> None:
    store = tmp_path / "store"
    original_source = _import_tree(tmp_path, "A")
    original = _import_build(tmp_path, store, original_source)
    assert original.returncode == 0, original.stderr
    original_id = original.stdout.strip()
    original_bytes = _stored_bytes(store)
    shared = store / "assets" / "shared.js"
    inode = shared.stat().st_ino
    rebuilt_source = original_source if same_assets else _import_tree(tmp_path, "B")
    rebuilt_image = "sha256:" + "d" * 64
    rebuilt_ref = OCI_REF.partition("@")[0] + "@sha256:" + "e" * 64

    rebuilt = _import_build(
        tmp_path, store, rebuilt_source, image_id=rebuilt_image, oci_ref=rebuilt_ref
    )

    assert rebuilt.returncode == 0, rebuilt.stderr
    rebuilt_id = rebuilt.stdout.strip()
    assert rebuilt_id != original_id
    for release, image, ref in (
        (original_id, IMAGE_ID, OCI_REF),
        (rebuilt_id, rebuilt_image, rebuilt_ref),
    ):
        verified = _helper(tmp_path, "verify", store.as_posix(), release, image, ref)
        assert verified.returncode == 0, verified.stderr
    wrong_build = _helper(
        tmp_path, "verify", store.as_posix(), original_id, rebuilt_image, rebuilt_ref
    )
    assert wrong_build.returncode == 1
    assert wrong_build.stdout == ""
    assert "artifact mismatch" in wrong_build.stderr
    current_bytes = _stored_bytes(store)
    assert {path: current_bytes[path] for path in original_bytes} == original_bytes
    assert shared.stat().st_ino == inode
    assert (store / "assets" / "chunk-B.js").exists() == (not same_assets)


@pytest.mark.parametrize(
    "change", ["replace", "add", "remove", "other-build-collision"]
)
@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_build_rejects_conflicts_without_overwriting(
    tmp_path: Path, change: str
) -> None:
    store = tmp_path / "store"
    source = _import_tree(tmp_path, "A")
    original = _import_build(tmp_path, store, source)
    assert original.returncode == 0, original.stderr
    before = _stored_bytes(store)
    if change in ("replace", "other-build-collision"):
        (source / "shared.js").write_bytes(b"conflicting content")
    elif change == "add":
        (source / "added.js").write_bytes(b"new content")
    else:
        (source / "chunk-A.js").unlink()
    different_build = change == "other-build-collision"

    result = _import_build(
        tmp_path,
        store,
        source,
        image_id="sha256:" + "d" * 64 if different_build else IMAGE_ID,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert ("colision" if different_build else "different assets") in result.stderr
    assert _stored_bytes(store) == before
    assert not list((store / ".staging").iterdir())


@pytest.mark.skipif(os.name == "nt", reason="Mutating import requires Linux flock")
def test_import_build_rejects_existing_manifest_without_bound_identity(
    tmp_path: Path,
) -> None:
    store, release, manifest = _manifest_fixture(tmp_path)
    manifest.chmod(0o644)
    manifest.write_bytes(
        manifest.read_bytes()
        .replace(b"shifty-assets-v2\n", b"shifty-assets-v1\n")
        .replace(f"source_sha={SOURCE_SHA}\noci_ref={OCI_REF}\n".encode(), b"")
    )
    manifest.chmod(0o444)
    before = _stored_bytes(store)
    source = _import_tree(tmp_path, "A")

    result = _import_build(tmp_path, store, source)

    assert result.returncode == 1
    assert result.stdout == ""
    assert (
        f"legacy manifest for {release} has no recorded OCI reference" in result.stderr
    )
    assert _stored_bytes(store) == before
    assert not list((store / ".staging").iterdir())
