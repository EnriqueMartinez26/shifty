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
  identity STORE RELEASE_ID
  verify STORE RELEASE_ID [IMAGE_ID [OCI_REF]]

SOURCE_SHA is a full Git SHA; IMAGE_ID is the Docker config ID.
OCI_REF must be an explicit registry/repository@sha256:digest, never a tag.
For v2, verify requires both IMAGE_ID and OCI_REF, or neither for integrity only.
identity prints verified manifest fields. Neither command publishes assets.
EOF
  exit 1
}

valid_release() {
  [[ "$1" =~ ^[A-Za-z0-9_.-]+$ ]] && [[ "$1" != . ]] && [[ "$1" != .. ]]
}

valid_image_id() {
  [[ "$1" =~ ^sha256:[a-fA-F0-9]{64}$ ]]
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

valid_relative_path() {
  local path="$1" component
  local -a components=()
  [[ "$path" =~ ^[A-Za-z0-9._/+@-]+$ ]] || return 1
  [[ "$path" != /* && "$path" != */ && "$path" != *//* ]] || return 1
  local IFS=/
  read -r -a components <<<"$path"
  for component in "${components[@]}"; do
    [[ "$component" != . && "$component" != .. && "$component" != .* && -n "$component" ]] || return 1
  done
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
    valid_relative_path "$relative" || die "ruta de asset invalida: $relative"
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

parent_is_safe() {
  local root="$1" relative="$2" parent component dmode
  local -a components=()
  parent="${relative%/*}"
  [[ "$parent" != "$relative" ]] || parent=""
  local IFS=/
  read -r -a components <<<"$parent"
  # The public root must be readable/traversable even for a flat asset path.
  for component in "" "${components[@]}"; do
    [[ -z "$component" ]] || root="$root/$component"
    if [[ -L "$root" || ( -e "$root" && ! -d "$root" ) ]]; then
      return 1
    fi
    if [[ -d "$root" ]]; then
      dmode="$(stat -c '%a' -- "$root" 2>/dev/null || true)"
      [[ "$dmode" =~ ^[0-7]+$ ]] || return 1
      (( (8#$dmode & 0005) == 0005 )) || return 1
    fi
  done
}

check_existing_asset() {
  local path="$1" expected_hash="$2" expected_size="$3" actual_hash actual_size
  [[ ! -L "$path" ]] || return 1
  [[ -f "$path" ]] || return 1
  actual_hash="$(sha256sum <"$path")"
  actual_hash="${actual_hash%% *}"
  actual_size="$(wc -c <"$path" | tr -d '[:space:]')"
  [[ "${actual_hash,,}" = "${expected_hash,,}" && "$actual_size" = "$expected_size" ]] || return 1
  local mode
  mode="$(stat -c '%a' -- "$path" 2>/dev/null || true)"
  [[ "$mode" =~ ^[0-7]+$ ]] || return 1
  (( (8#$mode & 0222) == 0 && (8#$mode & 0004) == 0004 )) || return 1
}

manifest_field() {
  local key="$1" line
  IFS= read -r line || die "manifest truncado: $3"
  [[ "$line" = "$key="* ]] || die "invalid manifest header: missing $key in $3"
  printf -v "$2" '%s' "${line#*=}"
}

verify_manifest() {
  local store="$1" release="$2" expected_image="$3" manifest="$4" expected_ref="$5"
  local magic rel image imported count total marker hash size path file
  local source_sha=- oci_ref=- bound_id line mode seen=0 bytes=0
  local -A paths=()
  [[ -f "$manifest" && ! -L "$manifest" ]] || die "manifest faltante o invalido: $manifest"
  mode="$(stat -c '%a' -- "$manifest" 2>/dev/null || true)"
  [[ "$mode" =~ ^[0-7]+$ ]] || die "no pude verificar permisos del manifest: $manifest"
  (( (8#$mode & 0222) == 0 )) || die "manifest modificable rechazado: $manifest"
  # shellcheck disable=SC2094 # manifest_field assigns shell variables, not the manifest.
  {
    IFS= read -r magic || die "manifest truncado: $manifest"
    manifest_field release rel "$manifest"
    manifest_field image image "$manifest"
    manifest_field imported_at imported "$manifest"
    [[ "$rel" = "$release" ]] || die "manifest de release incorrecto: $manifest"
    valid_image_id "$image" || die "image identity invalida en $manifest"
    case "$magic" in
      shifty-assets-v1)
        [[ -z "$expected_ref" ]] ||
          die "legacy manifest for $release has no recorded OCI reference; cannot verify $expected_ref"
        ;;
      shifty-assets-v2)
        manifest_field source_sha source_sha "$manifest"
        manifest_field oci_ref oci_ref "$manifest"
        bound_id="$(build_release_id "$source_sha" "$image" "$oci_ref")" ||
          die "invalid build identity in manifest: $manifest"
        [[ "$release" = "$bound_id" ]] ||
          die "manifest release ID does not match its build identity: $manifest"
        [[ -z "$expected_image" || -n "$expected_ref" ]] ||
          die "verify for build $release requires both IMAGE_ID and OCI_REF, or neither for asset integrity only"
        ;;
      *) die "unsupported manifest format in $manifest: $magic" ;;
    esac
    if [[ -n "$expected_image" && "$image" != "$expected_image" ]] ||
      [[ -n "$expected_ref" && "$oci_ref" != "$expected_ref" ]]; then
      die "release $release: artifact mismatch; expected Docker image $image and OCI reference $oci_ref; got $expected_image and ${expected_ref:--}. Restore the recorded artifact; do not use a mutable tag."
    fi
    manifest_field file_count count "$manifest"
    manifest_field total_bytes total "$manifest"
    IFS= read -r marker || die "manifest truncado: $manifest"
    [[ "$imported" =~ ^(0|[1-9][0-9]{0,14})$ &&
      "$count" =~ ^[1-9][0-9]*$ && "$total" =~ ^(0|[1-9][0-9]*)$ &&
      "$marker" = files_begin ]] || die "cabecera invalida en $manifest"
    while IFS= read -r line || [[ -n "$line" ]]; do
      hash="${line%%$'\t'*}"
      [[ "$line" != "$hash" ]] || die "entrada sin tabuladores en $manifest"
      line="${line#*$'\t'}"
      size="${line%%$'\t'*}"
      [[ "$line" != "$size" ]] || die "entrada incompleta en $manifest"
      path="${line#*$'\t'}"
      [[ "$hash" =~ ^[a-fA-F0-9]{64}$ && "$size" =~ ^(0|[1-9][0-9]{0,14})$ ]] ||
        die "entrada invalida en $manifest"
      valid_relative_path "$path" || die "ruta invalida en $manifest: $path"
      [[ ! ${paths[$path]+present} ]] || die "duplicate asset path in $manifest: $path"
      paths["$path"]=1
      parent_is_safe "$store/assets" "$path" || die "directorio de asset inseguro: $path"
      file="$store/assets/$path"
      check_existing_asset "$file" "$hash" "$size" || die "asset ausente, modificable o con hash distinto: $path"
      seen=$((seen + 1))
      (( bytes <= 9223372036854775807 - size )) || die "asset byte count overflows in $manifest"
      bytes=$((bytes + size))
    done
  } <"$manifest"
  [[ "$seen" = "$count" && "$bytes" = "$total" ]] ||
    die "conteo/tamano no coincide en $manifest"
  MANIFEST_IMAGE_ID="$image"
  MANIFEST_SOURCE_SHA="$source_sha"
  MANIFEST_OCI_REF="$oci_ref"
}

resolve_manifest_store() {
  STORE="$(normalize_store "$1")"
  [[ -d "$STORE/assets" && -d "$STORE/.manifests" &&
    ! -L "$STORE/assets" && ! -L "$STORE/.manifests" ]] ||
    die "asset store invalido o con directorios symlink: $STORE"
}

cmd_verify() {
  local store="$1" release="$2" image_id="$3" oci_ref="$4"
  valid_release "$release" || die "release invalido: $release"
  [[ -z "$image_id" ]] || valid_image_id "$image_id" || die "invalid expected Docker image ID: $image_id"
  [[ -z "$oci_ref" ]] || valid_oci_ref "$oci_ref" || die "invalid expected OCI reference: $oci_ref"
  resolve_manifest_store "$store"
  verify_manifest "$STORE" "$release" "$image_id" "$STORE/.manifests/$release.manifest" "$oci_ref"
  printf 'release-assets: verificado %s\n' "$release" >&2
}

cmd_identity() {
  local store="$1" release="$2"
  valid_release "$release" || die "release invalido: $release"
  resolve_manifest_store "$store"
  verify_manifest "$STORE" "$release" "" "$STORE/.manifests/$release.manifest" ""
  printf 'release=%s\nsource_sha=%s\nimage=%s\noci_ref=%s\n' \
    "$release" "$MANIFEST_SOURCE_SHA" "$MANIFEST_IMAGE_ID" "$MANIFEST_OCI_REF"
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
  identity)
    [[ "$#" = 3 ]] || usage
    cmd_identity "$2" "$3"
    ;;
  verify)
    [[ "$#" = 3 || ( "$#" = 4 && -n "$4" ) ||
      ( "$#" = 5 && -n "$4" && -n "$5" ) ]] || usage
    cmd_verify "$2" "$3" "${4:-}" "${5:-}"
    ;;
  *) usage ;;
esac
