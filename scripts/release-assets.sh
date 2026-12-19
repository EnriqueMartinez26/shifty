#!/usr/bin/env bash
# Immutable, host-backed frontend asset store initialization.
set -euo pipefail
export LC_ALL=C

die() {
  printf 'release-assets: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat >&2 <<EOF
Usage: $0 <command> <args>
  store STORE
  prepare STORE
  validate STORE ASSET_DIR
  release-id SOURCE_SHA IMAGE_ID OCI_REF

SOURCE_SHA is a full Git SHA; IMAGE_ID is the Docker config ID.
OCI_REF must be an explicit registry/repository@sha256:digest, never a tag.
EOF
  exit 1
}

valid_oci_ref() {
  local ref="$1" repository="${1%%@*}"
  local registry="${repository%%/*}"
  local host='[a-z0-9]+([.-][a-z0-9]+)*(:[0-9]{1,5})?'
  local component='[a-z0-9]+(([._]|__|-+)[a-z0-9]+)*'
  # A bare first component is a Docker Hub namespace, not an explicit host.
  [[ "$registry" == localhost || "$registry" == *.* || "$registry" == *:* ]] || return 1
  [[ "${#repository}" -le 255 &&
    "$ref" =~ ^$host(/$component)+@sha256:[a-f0-9]{64}$ ]]
}

check_build_identity() {
  local source_sha="$1" image_id="$2" oci_ref="$3"
  [[ "$source_sha" =~ ^[a-f0-9]{40}$ ]] ||
    die "invalid source SHA: expected a full lowercase Git SHA"
  [[ "$image_id" =~ ^sha256:[a-f0-9]{64}$ ]] ||
    die "invalid Docker image ID: expected sha256: plus 64 lowercase hex digits"
  valid_oci_ref "$oci_ref" ||
    die "invalid OCI reference: expected registry/repository@sha256:<64 lowercase hex digits>, not a tag"
}

build_release_id() {
  local hash
  check_build_identity "$@"
  hash="$(printf '%s\n' "$@" | sha256sum)" || die "could not hash the build identity"
  hash="${hash%% *}"
  [[ "$hash" =~ ^[a-f0-9]{64}$ ]] || die "invalid hash for build identity"
  printf 'build-%s\n' "$hash"
}

normalize_store() {
  local requested="$1" repo check_path absolute=0
  [[ "$requested" = /* ]] && absolute=1
  # A drive-letter path is absolute only under Git Bash/Cygwin; on Linux
  # `C:/x` is relative to the working directory.
  case "${OSTYPE:-}" in
    msys* | cygwin*) [[ "$requested" =~ ^[A-Za-z]:/ ]] && absolute=1 ;;
  esac
  [[ "$absolute" = 1 ]] || die "asset store debe ser una ruta absoluta: $requested"
  [[ "$requested" != *'/../'* && "$requested" != */.. ]] ||
    die "asset store no puede ser la raiz ni contener traversal: $requested"
  check_path="$(realpath -m -s -- "$requested")" ||
    die "no pude normalizar asset store: $requested"
  while [[ "$check_path" == */ && "$check_path" != / && ! "$check_path" =~ ^[A-Za-z]:/$ ]]; do
    check_path="${check_path%/}"
  done
  [[ ! -L "$check_path" ]] || die "asset store no puede ser un symlink: $requested"
  requested="$(realpath -m -- "$requested")" || die "no pude normalizar asset store: $requested"
  [[ "$requested" != / && ! "$requested" =~ ^[A-Za-z]:/?$ ]] ||
    die "asset store no puede ser la raiz ni contener traversal: $requested"
  if [[ -z "${SHIFTY_DIR:-}" ]]; then
    SHIFTY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  fi
  if [[ -n "${SHIFTY_DIR:-}" && -d "$SHIFTY_DIR" ]]; then
    repo="$(realpath -m -- "$SHIFTY_DIR")"
    case "$requested/" in
      "$repo/"*) die "asset store debe vivir fuera del checkout ($repo)" ;;
    esac
  fi
  printf '%s\n' "$requested"
}

prepare_store() {
  local requested="$1"
  requested="$(normalize_store "$requested")"
  if ! mkdir -p -- "$requested" 2>/dev/null || [[ ! -w "$requested" ]]; then
    die "no pude crear o escribir el asset store $requested (crearlo como root: install -d -o deploy -g deploy -m 0755 $requested)"
  fi
  requested="$(realpath -m -- "$requested")"
  [[ ! -L "$requested/assets" && ! -L "$requested/.manifests" && ! -L "$requested/.staging" ]] ||
    die "asset store contiene un directorio de primer nivel symlink"
  mkdir -p -- "$requested/assets" "$requested/.manifests" "$requested/.staging"
  # nginx workers need to traverse the bind-mounted public tree even if the
  # deploy user's login shell has a restrictive umask. Metadata and staging
  # stay private to the publisher.
  chmod 0755 -- "$requested/assets"
  chmod 0700 -- "$requested/.manifests" "$requested/.staging"
  STORE="$requested"
}

validate_source() {
  local requested="$1" source file relative invalid hash count=0 total=0 size
  # -s keeps symlink components visible after lexical normalization, including /./ aliases.
  source="$(realpath -m -s -- "$requested")" || die "no pude normalizar directorio de assets: $requested"
  [[ -d "$source" && ! -L "$source" ]] || die "directorio de assets invalido: $requested"
  invalid="$(find -P "$source" -mindepth 1 ! -type d ! -type f -print -quit)"
  [[ -z "$invalid" ]] || die "asset no regular o symlink rechazado: ${invalid#"$source"/}"
  while IFS= read -r -d '' file; do
    relative="${file#"$source"/}"
    [[ "$relative" =~ ^[A-Za-z0-9._/+@-]+$ && "$relative" != /* &&
      "$relative" != */ && "$relative" != *//* ]] || die "ruta de asset invalida: $relative"
    local component
    local IFS=/
    local -a components=()
    read -r -a components <<<"$relative"
    for component in "${components[@]}"; do
      [[ "$component" != . && "$component" != .. && "$component" != .* && -n "$component" ]] ||
        die "ruta de asset invalida: $relative"
    done
    hash="$(sha256sum <"$file")"
    hash="${hash%% *}"
    size="$(wc -c <"$file" | tr -d '[:space:]')"
    [[ "$hash" =~ ^[a-fA-F0-9]{64}$ && "$size" =~ ^[0-9]+$ ]] ||
      die "no pude calcular hash/tamano de $relative"
    total=$((total + size))
    count=$((count + 1))
  done < <(find -P "$source" -type f -print0 | LC_ALL=C sort -z)
  [[ "$count" -gt 0 ]] || die "la imagen no contiene archivos en /usr/share/nginx/html/assets"
  printf 'count=%s\ntotal=%s\n' "$count" "$total" >&2
}

cmd_validate() {
  [[ "$#" = 2 ]] || usage
  local store source
  store="$(normalize_store "$1")"
  validate_source "$2"
  prepare_store "$store"
}

cmd_store() {
  [[ "$#" = 1 ]] || usage
  normalize_store "$1"
}

case "${1:-}" in
  store)
    [[ "$#" = 2 ]] || usage
    cmd_store "$2"
    ;;
  prepare)
    [[ "$#" = 2 ]] || usage
    prepare_store "$2"
    printf '%s\n' "$STORE"
    ;;
  validate)
    cmd_validate "${@:2}"
    ;;
  release-id)
    [[ "$#" = 4 ]] || usage
    build_release_id "${@:2}"
    ;;
  *) usage ;;
esac
