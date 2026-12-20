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
  capacity STORE MIN_FREE_BYTES ASSET_DIR [ASSET_DIR ...]
  capacity-bytes STORE MIN_FREE_BYTES ASSET_BYTES [ASSET_BYTES ...]
  import-build STORE SOURCE_SHA IMAGE_ID OCI_REF ASSET_DIR [MIN_FREE_BYTES]
  release-id SOURCE_SHA IMAGE_ID OCI_REF
  identity STORE RELEASE_ID
  verify STORE RELEASE_ID [IMAGE_ID [OCI_REF]]

SOURCE_SHA is a full Git SHA; IMAGE_ID is the Docker config ID.
OCI_REF must be an explicit registry/repository@sha256:digest, never a tag.
For v2, verify requires both IMAGE_ID and OCI_REF, or neither for integrity only.
identity prints verified manifest fields. Neither command publishes assets.
capacity and capacity-bytes are advisory read-only preflights; they do not
reserve space. import-build checks capacity under the store lock using
MIN_FREE_BYTES or RELEASE_ASSET_MIN_FREE_BYTES (default 0) before copying new
payload or publishing the manifest, and prints its release ID.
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
  local requested="$1" entries="${2:-/dev/null}" source file relative invalid hash count=0 total=0 size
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
    printf '%s\t%s\t%s\n' "$hash" "$size" "$relative" >>"$entries"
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
  MANIFEST_TIMESTAMP="$imported"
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

acquire_store_lock() {
  command -v flock >/dev/null 2>&1 || die "flock es obligatorio para serializar operaciones en $STORE"
  [[ ! -L "$STORE/.lock" && ( ! -e "$STORE/.lock" || -f "$STORE/.lock" ) ]] ||
    die "lock del asset store invalido: $STORE/.lock"
  exec 9>>"$STORE/.lock"
  [[ ! -L "$STORE/.lock" && -f "$STORE/.lock" && "$STORE/.lock" -ef /proc/self/fd/9 ]] ||
    die "lock del asset store cambio durante la apertura: $STORE/.lock"
  [[ "$(stat -Lc '%h' -- /proc/self/fd/9)" = 1 ]] || die "lock del asset store tiene aliases: $STORE/.lock"
  flock -w 60 9 || die "no pude adquirir lock del asset store: $STORE"
  [[ ! -L "$STORE/.lock" && "$STORE/.lock" -ef /proc/self/fd/9 ]] ||
    die "lock del asset store cambio durante la espera: $STORE/.lock"
  chmod 0600 -- /proc/self/fd/9
}

trap_cleanup_signals() {
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

clear_cleanup_signals() {
  trap - EXIT INT TERM
}

write_manifest() {
  local release="$1" image_id="$2" imported_at="$3" entries="$4" output="$5"
  local source_sha="$6" oci_ref="$7" version=1 count total
  [[ -z "$source_sha" ]] || version=2
  count="$(wc -l <"$entries" | tr -d '[:space:]')"
  total="$(awk -F '\t' '{ total += $2 } END { printf "%.0f", total }' "$entries")"
  {
    printf 'shifty-assets-v%s\nrelease=%s\nimage=%s\nimported_at=%s\n' \
      "$version" "$release" "$image_id" "$imported_at"
    if [[ "$version" = 2 ]]; then
      printf 'source_sha=%s\noci_ref=%s\n' "$source_sha" "$oci_ref"
    fi
    printf 'file_count=%s\ntotal_bytes=%s\nfiles_begin\n' "$count" "$total"
    cat -- "$entries"
  } >"$output"
}

path_referenced() {
  local target="$1" manifest
  for manifest in "$STORE"/.manifests/*.manifest "$STORE"/.manifests/.*.manifest; do
    [[ -f "$manifest" ]] || continue
    awk -F '\t' -v target="$target" '$3 == target { found=1; exit } END { exit !found }' "$manifest" && return 0
  done
  return 1
}

cleanup_import() {
  local temp_path relative dest
  if [[ -f "$IMPORT_PUBLISHED" ]]; then
    while IFS=$'\t' read -r temp_path relative; do
      [[ -n "$temp_path" && -n "$relative" ]] || continue
      if (( IMPORT_SUCCEEDED == 0 )); then
        if valid_relative_path "$relative"; then
          dest="$STORE/assets/$relative"
          # The temp hard link proves this invocation created the destination.
          # Leave it alone if another verified manifest now references it.
          if [[ -f "$temp_path" && -f "$dest" && ! -L "$dest" && "$temp_path" -ef "$dest" ]] &&
            ! path_referenced "$relative"; then
            rm -f -- "$dest" || true
          fi
        fi
      fi
      rm -f -- "$temp_path" 2>/dev/null || true
    done <"$IMPORT_PUBLISHED"
  fi
  [[ -z "$IMPORT_TEMP" ]] || rm -f -- "$IMPORT_TEMP" 2>/dev/null || true
  [[ -z "$IMPORT_ENTRIES" ]] || rm -f -- "$IMPORT_ENTRIES" 2>/dev/null || true
  [[ -z "$IMPORT_EXPECTED" ]] || rm -f -- "$IMPORT_EXPECTED" 2>/dev/null || true
  [[ -z "$IMPORT_PUBLISHED" ]] || rm -f -- "$IMPORT_PUBLISHED" 2>/dev/null || true
  [[ -z "$IMPORT_INVENTORY" ]] || rm -f -- "$IMPORT_INVENTORY" 2>/dev/null || true
  [[ -z "$IMPORT_CANDIDATE_INVENTORY" ]] || rm -f -- "$IMPORT_CANDIDATE_INVENTORY" 2>/dev/null || true
  if [[ -n "$IMPORT_CREATED_DIRS" && -f "$IMPORT_CREATED_DIRS" ]]; then
    if (( IMPORT_SUCCEEDED == 0 )); then
      local -a created_dirs=()
      local dir_path idx
      mapfile -t created_dirs <"$IMPORT_CREATED_DIRS"
      for (( idx=${#created_dirs[@]} - 1; idx >= 0; idx-- )); do
        dir_path="${created_dirs[idx]}"
        [[ -n "$dir_path" && -d "$dir_path" && ! -L "$dir_path" ]] || continue
        rmdir -- "$dir_path" 2>/dev/null || true
      done
    fi
    rm -f -- "$IMPORT_CREATED_DIRS" 2>/dev/null || true
  fi
}

parse_nonneg_int() {
  local raw="$1" label="$2" out_var="$3" stripped
  [[ "$raw" =~ ^[0-9]+$ ]] || die "$label invalido: $raw"
  stripped="${raw#"${raw%%[!0]*}"}"
  [[ -n "$stripped" ]] || stripped=0
  if (( ${#stripped} > 19 )) || {
    (( ${#stripped} == 19 )) &&
      (( 10#${stripped:0:10} > 9223372036 ||
        (10#${stripped:0:10} == 9223372036 && 10#${stripped:10} > 854775807) ))
  }; then
    die "$label fuera de rango: $raw"
  fi
  printf -v "$out_var" '%s' "$stripped"
}

safe_add() {
  local a="$1" b="$2" label="$3" out_var="$4"
  (( a <= 9223372036854775807 - b )) || die "$label fuera de rango"
  printf -v "$out_var" '%s' "$((a + b))"
}

available_bytes_for_path() {
  local target="$1" out_var="$2" probe="$1" df_output free_kb max_kb
  while [[ ! -e "$probe" && "$probe" != "/" ]]; do
    probe="${probe%/*}"
    [[ -n "$probe" ]] || probe="/"
  done
  [[ -d "$probe" && ! -L "$probe" ]] || die "no pude resolver directorio para espacio libre: $target"
  df_output="$(df -Pk -- "$probe")" || die "no pude verificar el espacio libre del asset store"
  free_kb="$(awk 'NR == 2 { print $4 }' <<<"$df_output")"
  parse_nonneg_int "$free_kb" "espacio libre (KiB)" free_kb
  max_kb=$((9223372036854775807 / 1024))
  (( free_kb <= max_kb )) || die "espacio libre (bytes) fuera de rango"
  printf -v "$out_var" '%s' "$((free_kb * 1024))"
}

check_capacity_budget() {
  local target="$1" new_bytes="$2" min_free="$3" require_positive="$4" need free_bytes
  safe_add "$new_bytes" "$min_free" "capacidad requerida" need
  available_bytes_for_path "$target" free_bytes
  if (( free_bytes < need )) || { (( require_positive == 1 )) && (( free_bytes == 0 )); }; then
    die "espacio insuficiente en $target: disponibles=${free_bytes} bytes, requeridos=${need} bytes; no se eliminaran releases protegidos"
  fi
  printf 'release-assets: capacidad ok (%s bytes requeridos, %s disponibles)\n' "$need" "$free_bytes" >&2
}

PREFLIGHT_ENTRIES=""
cleanup_preflight() {
  [[ -z "$PREFLIGHT_ENTRIES" ]] || rm -f -- "$PREFLIGHT_ENTRIES" 2>/dev/null || true
  PREFLIGHT_ENTRIES=""
}

cmd_capacity() {
  local store min_free source hash size relative dest new_bytes=0
  local -A seen_hash=() seen_size=()
  store="$(normalize_store "$1")"
  parse_nonneg_int "$2" "minimo de espacio libre" min_free
  shift 2
  [[ "$#" -gt 0 ]] || usage
  if [[ -e "$store/assets" || -L "$store/assets" ]]; then
    [[ -d "$store/assets" && ! -L "$store/assets" ]] ||
      die "asset store invalido o con directorios symlink: $store"
  fi
  PREFLIGHT_ENTRIES=""
  trap cleanup_preflight EXIT
  trap_cleanup_signals
  PREFLIGHT_ENTRIES="$(mktemp "${TMPDIR:-/tmp}/shifty-capacity.XXXXXX")" ||
    die "no pude crear inventario temporal de capacidad"
  for source in "$@"; do
    validate_source "$source" "$PREFLIGHT_ENTRIES"
  done
  while IFS=$'\t' read -r hash size relative; do
    valid_relative_path "$relative" || die "ruta de asset invalida: $relative"
    parse_nonneg_int "$size" "tamano de asset" size
    if [[ ${seen_hash[$relative]+present} ]]; then
      [[ "${seen_hash[$relative],,}" = "${hash,,}" && "${seen_size[$relative]}" = "$size" ]] ||
        die "colision de asset entre directorios fuente: $relative"
      continue
    fi
    seen_hash["$relative"]="$hash"
    seen_size["$relative"]="$size"
    dest="$store/assets/$relative"
    parent_is_safe "$store/assets" "$relative" || die "directorio de asset inseguro: $relative"
    if [[ -e "$dest" || -L "$dest" ]]; then
      check_existing_asset "$dest" "$hash" "$size" || die "colision de asset; no se sobreescribio: $relative"
    else
      safe_add "$new_bytes" "$size" "capacidad de payload nuevo" new_bytes
    fi
  done <"$PREFLIGHT_ENTRIES"
  check_capacity_budget "$store" "$new_bytes" "$min_free" 0
  cleanup_preflight
  clear_cleanup_signals
}

cmd_capacity_bytes() {
  local store min_free bytes total_bytes=0
  store="$(normalize_store "$1")"
  parse_nonneg_int "$2" "minimo de espacio libre" min_free
  shift 2
  [[ "$#" -gt 0 ]] || usage
  if [[ -e "$store/assets" || -L "$store/assets" ]]; then
    [[ -d "$store/assets" && ! -L "$store/assets" ]] ||
      die "asset store invalido o con directorios symlink: $store"
  fi
  for bytes in "$@"; do
    parse_nonneg_int "$bytes" "estimacion de bytes" bytes
    safe_add "$total_bytes" "$bytes" "capacidad de payload" total_bytes
  done
  check_capacity_budget "$store" "$total_bytes" "$min_free" 0
}

enforce_source_inventory() {
  local source_sha="$1" entries="$2" manifest release
  IMPORT_INVENTORY="$(mktemp "$STORE/.staging/inventory.XXXXXX")"
  IMPORT_CANDIDATE_INVENTORY="$(mktemp "$STORE/.staging/candidate.XXXXXX")"
  LC_ALL=C sort -- "$entries" >"$IMPORT_CANDIDATE_INVENTORY"
  for manifest in "$STORE"/.manifests/*.manifest "$STORE"/.manifests/.*.manifest; do
    [[ -e "$manifest" || -L "$manifest" ]] || continue
    [[ -f "$manifest" && ! -L "$manifest" ]] || die "invalid manifest in store: $manifest"
    release="${manifest##*/}"
    release="${release%.manifest}"
    valid_release "$release" || die "invalid manifest release: $manifest"
    verify_manifest "$STORE" "$release" "" "$manifest" ""
    [[ "$MANIFEST_SOURCE_SHA" != - ]] ||
      die "legacy manifest does not record a source SHA; cannot compare its inventory: $manifest"
    [[ "$MANIFEST_SOURCE_SHA" = "$source_sha" ]] || continue
    awk '/^files_begin$/ { in_files=1; next } in_files { print }' "$manifest" |
      LC_ALL=C sort >"$IMPORT_INVENTORY"
    cmp -s -- "$IMPORT_CANDIDATE_INVENTORY" "$IMPORT_INVENTORY" ||
      die "source SHA $source_sha already has a different complete asset inventory"
  done
}

cmd_import() {
  local store="$1" release="$2" image_id="$3" source
  local source_sha="${5:-}" oci_ref="${6:-}" min_free_arg min_free new_bytes=0
  local entries expected manifest relative hash size dest temp parent
  if [[ "$#" -ge 7 ]]; then
    min_free_arg="$7"
  elif [[ "${RELEASE_ASSET_MIN_FREE_BYTES+set}" ]]; then
    min_free_arg="$RELEASE_ASSET_MIN_FREE_BYTES"
  else
    min_free_arg="0"
  fi
  parse_nonneg_int "$min_free_arg" "minimo de espacio libre" min_free
  source="$(realpath -m -s -- "$4")"
  valid_release "$release" || die "release invalido: $release"
  valid_image_id "$image_id" || die "image identity invalida: $image_id"
  STORE="$(normalize_store "$store")"
  if ! mkdir -p -- "$STORE" 2>/dev/null || [[ ! -w "$STORE" ]]; then
    die "could not create or write the asset store: $STORE"
  fi
  acquire_store_lock
  prepare_store "$STORE"
  manifest="$STORE/.manifests/$release.manifest"
  if [[ -z "$source_sha" && "$release" =~ ^build-[a-f0-9]{64}$ ]]; then
    die "build release IDs are reserved; legacy import cannot register them"
  fi
  IMPORT_ENTRIES=""
  IMPORT_EXPECTED=""
  IMPORT_PUBLISHED=""
  IMPORT_TEMP=""
  IMPORT_INVENTORY=""
  IMPORT_CANDIDATE_INVENTORY=""
  IMPORT_CREATED_DIRS=""
  IMPORT_SUCCEEDED=0
  trap cleanup_import EXIT
  trap_cleanup_signals
  entries="$(mktemp "$STORE/.staging/entries.XXXXXX")"
  IMPORT_ENTRIES="$entries"
  expected="$(mktemp "$STORE/.staging/manifest.XXXXXX")"
  IMPORT_EXPECTED="$expected"
  IMPORT_PUBLISHED="$(mktemp "$STORE/.staging/published.XXXXXX")"
  IMPORT_CREATED_DIRS="$(mktemp "$STORE/.staging/dirs.XXXXXX")"
  validate_source "$source" "$entries"
  [[ -z "$source_sha" ]] || enforce_source_inventory "$source_sha" "$entries"
  if [[ -e "$manifest" || -L "$manifest" ]]; then
    verify_manifest "$STORE" "$release" "$image_id" "$manifest" "$oci_ref"
    write_manifest "$release" "$image_id" "$MANIFEST_TIMESTAMP" "$entries" "$expected" "$source_sha" "$oci_ref"
    cmp -s -- "$manifest" "$expected" ||
      die "release $release already exists with different assets; the immutable manifest was not overwritten"
    IMPORT_SUCCEEDED=1
    cleanup_import
    clear_cleanup_signals
    printf 'release-assets: %s ya estaba importado y verificado\n' "$release" >&2
    return 0
  fi

  # Validate every collision before publishing any new file. Existing assets
  # are never overwritten: identical bytes are shared; different bytes fail.
  while IFS=$'\t' read -r hash size relative; do
    valid_relative_path "$relative" || die "ruta de asset invalida: $relative"
    parent_is_safe "$STORE/assets" "$relative" || die "directorio de asset inseguro: $relative"
    dest="$STORE/assets/$relative"
    if [[ -e "$dest" || -L "$dest" ]]; then
      check_existing_asset "$dest" "$hash" "$size" || die "colision de asset; no se sobreescribio: $relative"
    else
      parse_nonneg_int "$size" "tamano de asset" size
      safe_add "$new_bytes" "$size" "capacidad de payload nuevo" new_bytes
    fi
  done <"$entries"

  # Check space under the import lock after identifying truly new payload and
  # before creating directories, copying files, or publishing the manifest.
  # Staging and public paths share one hardlinked file, so count payload once.
  check_capacity_budget "$STORE" "$new_bytes" "$min_free" 1

  while IFS=$'\t' read -r hash size relative; do
    dest="$STORE/assets/$relative"
    parent="${relative%/*}"
    if [[ "$parent" != "$relative" ]]; then
      local current="$STORE/assets" component
      local -a components=()
      local IFS=/
      read -r -a components <<<"$parent"
      for component in "${components[@]}"; do
        current="$current/$component"
        [[ ! -L "$current" ]] || die "directorio de asset symlink rechazado: $current"
        if [[ ! -d "$current" ]]; then
          mkdir -- "$current"
          printf '%s\n' "$current" >>"$IMPORT_CREATED_DIRS" || {
            rmdir -- "$current" 2>/dev/null || true
            die "no pude registrar directorio creado: $current"
          }
        fi
        chmod 0755 -- "$current"
      done
    fi
    if [[ ! -e "$dest" ]]; then
      temp="$(mktemp "$STORE/.staging/file.XXXXXX")"
      IMPORT_TEMP="$temp"
      printf '%s\t%s\n' "$temp" "$relative" >>"$IMPORT_PUBLISHED"
      [[ -f "$source/$relative" && ! -L "$source/$relative" ]] || die "asset no regular rechazado: $relative"
      dd if="$source/$relative" of="$temp" iflag=nonblock,nofollow count="$((size + 1))B" status=none
      [[ -f "$source/$relative" && ! -L "$source/$relative" ]] || die "asset no regular rechazado: $relative"
      [[ -f "$temp" && ! -L "$temp" ]] || die "asset no regular rechazado: $relative"
      chmod 0444 -- "$temp"
      check_existing_asset "$temp" "$hash" "$size" || die "asset cambio durante importacion: $relative"
      if ! ln -T -- "$temp" "$dest" 2>/dev/null; then
        check_existing_asset "$dest" "$hash" "$size" || die "no pude publicar asset sin reemplazar: $relative"
      fi
      # Keep the hard link in staging until verification finishes so failure
      # cleanup can identify exactly which destination this import created.
    fi
  done <"$entries"

  write_manifest "$release" "$image_id" "$(date +%s)" "$entries" "$expected" "$source_sha" "$oci_ref"
  chmod 0444 -- "$expected"
  # Readers need no lock: validate all assets before the immutable manifest is visible.
  verify_manifest "$STORE" "$release" "$image_id" "$expected" "$oci_ref"
  if ! ln -T -- "$expected" "$manifest" 2>/dev/null; then
    cmp -s -- "$manifest" "$expected" || die "manifest concurrente o incompatible para $release"
  fi
  IMPORT_SUCCEEDED=1
  cleanup_import
  clear_cleanup_signals
  printf 'release-assets: importado y verificado %s (%s)\n' "$release" "$image_id" >&2
}

cmd_import_build() {
  local store="$1" source_sha="$2" image_id="$3" oci_ref="$4" source="$5" release
  release="$(build_release_id "$source_sha" "$image_id" "$oci_ref")"
  if [[ "$#" -ge 6 ]]; then
    cmd_import "$store" "$release" "$image_id" "$source" "$source_sha" "$oci_ref" "$6"
  else
    cmd_import "$store" "$release" "$image_id" "$source" "$source_sha" "$oci_ref"
  fi
  printf '%s\n' "$release"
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
  capacity)
    [[ "$#" -ge 4 ]] || usage
    cmd_capacity "${@:2}"
    ;;
  capacity-bytes)
    [[ "$#" -ge 4 ]] || usage
    cmd_capacity_bytes "${@:2}"
    ;;
  import-build)
    [[ "$#" = 6 || "$#" = 7 ]] || usage
    cmd_import_build "${@:2}"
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
