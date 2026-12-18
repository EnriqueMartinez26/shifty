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
EOF
  exit 1
}

normalize_store() {
  local requested="$1" repo check_path
  [[ "$requested" = /* || "$requested" =~ ^[A-Za-z]:/ ]] || die "asset store debe ser una ruta absoluta: $requested"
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
  *) usage ;;
esac
