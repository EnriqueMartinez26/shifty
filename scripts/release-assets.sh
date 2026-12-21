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
  cleanup-plan STORE CURRENT_ID PREVIOUS_ID AGE_SECONDS KEEP_MIN [PROTECTED_ID ...]
  cleanup-apply STORE CURRENT_ID PREVIOUS_ID AGE_SECONDS KEEP_MIN [PROTECTED_ID ...]

SOURCE_SHA is a full Git SHA; IMAGE_ID is the Docker config ID.
OCI_REF must be an explicit registry/repository@sha256:digest, never a tag.
For v2, verify requires both IMAGE_ID and OCI_REF, or neither for integrity only.
identity prints verified manifest fields. Neither command publishes assets.
capacity and capacity-bytes are advisory read-only preflights; they do not
reserve space. import-build checks capacity under the store lock using
MIN_FREE_BYTES or RELEASE_ASSET_MIN_FREE_BYTES (default 0) before copying new
payload or publishing the manifest, records an immutable source-SHA inventory
digest in .sources/, and prints its release ID.
cleanup-plan is strictly read-only: it never creates, locks, or writes to the
store, and fails closed on pre-.sources/ stores without implicit migration.
cleanup-apply acquires the import lock, recalculates the validated plan from
scratch, and deletes only eligible manifests, unreferenced assets, and stale
staging entries.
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
  [[ ! -L "$requested/assets" && ! -L "$requested/.manifests" && ! -L "$requested/.staging" && ! -L "$requested/.sources" ]] ||
    die "asset store contiene un directorio de primer nivel symlink"
  if [[ -e "$requested/.sources" && ! -d "$requested/.sources" ]]; then
    die "asset store invalido: .sources no es un directorio"
  fi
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
    ! -L "$STORE/assets" && ! -L "$STORE/.manifests" && ! -L "$STORE/.sources" ]] ||
    die "asset store invalido o con directorios symlink: $STORE"
  if [[ -e "$STORE/.sources" && ! -d "$STORE/.sources" ]]; then
    die "asset store invalido: .sources no es un directorio"
  fi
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
  if (( IMPORT_SUCCEEDED == 0 )); then
    if [[ -n "$IMPORT_SOURCE_TEMP" && -n "$IMPORT_SOURCE_RECORD" &&
      -f "$IMPORT_SOURCE_TEMP" && -f "$IMPORT_SOURCE_RECORD" &&
      ! -L "$IMPORT_SOURCE_RECORD" && "$IMPORT_SOURCE_TEMP" -ef "$IMPORT_SOURCE_RECORD" ]]; then
      rm -f -- "$IMPORT_SOURCE_RECORD" || true
    fi
  fi
  [[ -z "$IMPORT_SOURCE_TEMP" ]] || rm -f -- "$IMPORT_SOURCE_TEMP" 2>/dev/null || true
  if (( IMPORT_SUCCEEDED == 0 )); then
    if [[ -n "$IMPORT_CREATED_SOURCES_DIR" && -d "$IMPORT_CREATED_SOURCES_DIR" &&
      ! -L "$IMPORT_CREATED_SOURCES_DIR" ]]; then
      rmdir -- "$IMPORT_CREATED_SOURCES_DIR" 2>/dev/null || true
    fi
  fi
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

verify_source_inventory_record() {
  local record="$1" expected_sha="$2" mode magic rec_sha inv_sha extra
  [[ -f "$record" && ! -L "$record" ]] || die "invalid source inventory record: $record"
  mode="$(stat -c '%a' -- "$record" 2>/dev/null || true)"
  [[ "$mode" =~ ^[0-7]+$ ]] || die "could not verify source inventory mode: $record"
  (( (8#$mode & 0222) == 0 )) || die "writable source inventory record rejected: $record"
  # shellcheck disable=SC2094 # manifest_field assigns shell variables, not the record.
  {
    IFS= read -r magic || die "truncated source inventory record: $record"
    manifest_field source_sha rec_sha "$record"
    manifest_field inventory_sha256 inv_sha "$record"
    if IFS= read -r extra || [[ -n "${extra:-}" ]]; then
      die "unexpected extra content in source inventory record: $record"
    fi
  } <"$record"
  [[ "$magic" = "shifty-source-inventory-v1" &&
    "$rec_sha" = "$expected_sha" &&
    "$inv_sha" =~ ^[a-f0-9]{64}$ ]] ||
    die "invalid source inventory record: $record"
  SOURCE_RECORD_INVENTORY_SHA256="$inv_sha"
}

manifest_inventory_digest() {
  local manifest="$1" _out_var="$2" _inv_digest
  _inv_digest="$(awk '/^files_begin$/ { in_files=1; next } in_files { print }' "$manifest" |
    LC_ALL=C sort | sha256sum)" || die "could not digest manifest inventory: $manifest"
  _inv_digest="${_inv_digest%% *}"
  [[ "$_inv_digest" =~ ^[a-f0-9]{64}$ ]] || die "invalid inventory digest for $manifest"
  printf -v "$_out_var" '%s' "$_inv_digest"
}

enforce_source_inventory() {
  local source_sha="$1" entries="$2" manifest release candidate_digest record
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
  if [[ -e "$STORE/.sources" || -L "$STORE/.sources" ]]; then
    [[ -d "$STORE/.sources" && ! -L "$STORE/.sources" ]] ||
      die "invalid .sources directory in store: $STORE/.sources"
    record="$STORE/.sources/$source_sha.inventory"
    if [[ -e "$record" || -L "$record" ]]; then
      verify_source_inventory_record "$record" "$source_sha"
      candidate_digest="$(sha256sum <"$IMPORT_CANDIDATE_INVENTORY")" ||
        die "could not digest candidate inventory for $source_sha"
      candidate_digest="${candidate_digest%% *}"
      [[ "$candidate_digest" = "$SOURCE_RECORD_INVENTORY_SHA256" ]] ||
        die "source SHA $source_sha already has a different complete asset inventory"
    fi
  fi
}

CLEANUP_TMP=""
cleanup_gc_tmp() {
  [[ -z "$CLEANUP_TMP" ]] || rm -rf -- "$CLEANUP_TMP" 2>/dev/null || true
  CLEANUP_TMP=""
}

enumerate_sorted_nul() {
  local dir="$1" out_file="$2" raw
  shift 2
  raw="$(mktemp "$CLEANUP_TMP/enum.XXXXXX")" || die "cleanup: could not create enumeration temp file"
  if ! find -P "$dir" "$@" -print0 >"$raw"; then
    die "cleanup: incomplete inventory enumeration in $dir"
  fi
  LC_ALL=C sort -z "$raw" >"$out_file" || die "cleanup: could not sort inventory for $dir"
}

compute_cleanup_plan() {
  local store="$1" current="$2" previous="$3" age_raw="$4" keep_raw="$5"
  shift 5
  local age_seconds keep_min now cutoff prot prot_line
  local -a raw_prot=()
  local manifests_nul sources_nul assets_nul staging_nul staging_stale_nul
  local path name release sha digest rel_path kept_list
  local -a explicit_protected=()
  local -A verified_sha=() verified_ts=() keep_set=() kept_assets=()
  local -A existing_sources=() stale_staging_set=() seen_sources=()

  [[ -n "$current" ]] || die "cleanup: active release ID is required"
  valid_release "$current" || die "cleanup: invalid active release ID: $current"
  [[ -z "$previous" ]] || valid_release "$previous" ||
    die "cleanup: invalid previous release ID: $previous"
  parse_nonneg_int "$age_raw" "cleanup age seconds" age_seconds
  parse_nonneg_int "$keep_raw" "cleanup keep min" keep_min
  (( age_seconds >= 1209600 && keep_min >= 3 )) ||
    die "cleanup requires at least 14 days (1209600s) and 3 releases; nothing deleted"

  for prot in "$@"; do
    valid_release "$prot" || die "cleanup: invalid protected release ID: $prot"
    explicit_protected+=("$prot")
  done
  if [[ -n "${DEPLOY_ASSET_PROTECTED_RELEASES:-}" ]]; then
    while IFS= read -r prot_line || [[ -n "$prot_line" ]]; do
      raw_prot=()
      read -r -a raw_prot <<<"$prot_line"
      for prot in "${raw_prot[@]}"; do
        valid_release "$prot" || die "cleanup: invalid protected release ID: $prot"
        explicit_protected+=("$prot")
      done
    done <<<"$DEPLOY_ASSET_PROTECTED_RELEASES"
  fi

  manifests_nul="$CLEANUP_TMP/manifests.nul"
  enumerate_sorted_nul "$store/.manifests" "$manifests_nul" -mindepth 1 -maxdepth 1
  while IFS= read -r -d '' path; do
    name="${path##*/}"
    [[ -f "$path" && ! -L "$path" ]] || die "cleanup: invalid entry in .manifests: $name"
    [[ "$name" == *.manifest ]] || die "cleanup: unexpected file in .manifests: $name"
    release="${name%.manifest}"
    valid_release "$release" || die "cleanup: invalid manifest release ID: $release"
    verify_manifest "$store" "$release" "" "$path" ""
    [[ "$MANIFEST_SOURCE_SHA" != - ]] ||
      die "cleanup: legacy v1 manifest has no recorded source SHA: $release"
    verified_sha["$release"]="$MANIFEST_SOURCE_SHA"
    verified_ts["$release"]="$MANIFEST_TIMESTAMP"
  done <"$manifests_nul"

  [[ ${verified_sha[$current]+present} ]] ||
    die "cleanup: active release manifest missing: $current"
  [[ -z "$previous" || ${verified_sha[$previous]+present} ]] ||
    die "cleanup: previous release manifest missing: $previous"
  for prot in "${explicit_protected[@]}"; do
    [[ ${verified_sha[$prot]+present} ]] ||
      die "cleanup: protected release manifest missing: $prot"
  done

  # Pre-.sources/ stores fail closed rather than guessing or implicitly migrating.
  [[ -d "$store/.sources" && ! -L "$store/.sources" ]] ||
    die "cleanup: missing .sources inventory directory; refusing implicit migration"
  sources_nul="$CLEANUP_TMP/sources.nul"
  enumerate_sorted_nul "$store/.sources" "$sources_nul" -mindepth 1 -maxdepth 1
  while IFS= read -r -d '' path; do
    name="${path##*/}"
    [[ -f "$path" && ! -L "$path" ]] || die "cleanup: invalid entry in .sources: $name"
    [[ "$name" =~ ^([a-f0-9]{40})\.inventory$ ]] ||
      die "cleanup: unexpected file in .sources: $name"
    sha="${BASH_REMATCH[1]}"
    verify_source_inventory_record "$path" "$sha"
    existing_sources["$sha"]="$SOURCE_RECORD_INVENTORY_SHA256"
  done <"$sources_nul"

  assets_nul="$CLEANUP_TMP/assets.nul"
  enumerate_sorted_nul "$store/assets" "$assets_nul" -mindepth 1
  : >"$CLEANUP_TMP/asset_files.nul"
  while IFS= read -r -d '' path; do
    rel_path="${path#"$store/assets"/}"
    [[ ! -L "$path" ]] || die "cleanup: symlink in assets rejected: $rel_path"
    if [[ -d "$path" ]]; then
      valid_relative_path "$rel_path" || die "cleanup: invalid asset directory path: $rel_path"
    elif [[ -f "$path" ]]; then
      valid_relative_path "$rel_path" || die "cleanup: invalid asset path: $rel_path"
      printf '%s\0' "$rel_path" >>"$CLEANUP_TMP/asset_files.nul"
    else
      die "cleanup: non-regular entry in assets rejected: $rel_path"
    fi
  done <"$assets_nul"

  : >"$CLEANUP_TMP/prune_staging_files.nul"
  : >"$CLEANUP_TMP/prune_staging_dirs.nul"
  if [[ -e "$store/.staging" || -L "$store/.staging" ]]; then
    [[ -d "$store/.staging" && ! -L "$store/.staging" ]] ||
      die "cleanup: invalid .staging directory in store"
    staging_nul="$CLEANUP_TMP/staging.nul"
    staging_stale_nul="$CLEANUP_TMP/staging_stale.nul"
    enumerate_sorted_nul "$store/.staging" "$staging_nul" -mindepth 1 -maxdepth 1
    enumerate_sorted_nul "$store/.staging" "$staging_stale_nul" \
      -mindepth 1 -maxdepth 1 -name 'shifty-assets.*' -mmin +60
    while IFS= read -r -d '' path; do
      stale_staging_set["$path"]=1
    done <"$staging_stale_nul"
    while IFS= read -r -d '' path; do
      name="${path##*/}"
      [[ ! -L "$path" ]] || die "cleanup: symlink in .staging rejected: $name"
      case "$name" in
        shifty-assets.*)
          if [[ ${stale_staging_set[$path]+present} ]]; then
            if [[ -d "$path" ]]; then
              printf '%s\0' "$path" >>"$CLEANUP_TMP/prune_staging_dirs.nul"
            elif [[ -f "$path" ]]; then
              printf '%s\0' "$path" >>"$CLEANUP_TMP/prune_staging_files.nul"
            fi
          fi
          ;;
        *)
          if [[ -f "$path" ]]; then
            printf '%s\0' "$path" >>"$CLEANUP_TMP/prune_staging_files.nul"
          fi
          ;;
      esac
    done <"$staging_nul"
  fi

  now="$(date +%s)"
  if (( age_seconds >= now )); then
    cutoff=0
  else
    cutoff=$((now - age_seconds))
  fi

  : >"$CLEANUP_TMP/inventory.tsv"
  for release in "${!verified_sha[@]}"; do
    printf '%s\t%s\n' "${verified_ts[$release]}" "$release" >>"$CLEANUP_TMP/inventory.tsv"
  done
  LC_ALL=C sort -t $'\t' -k1,1nr -k2,2 "$CLEANUP_TMP/inventory.tsv" >"$CLEANUP_TMP/ordered.tsv"

  local recent_count=0
  keep_set["$current"]=1
  [[ -z "$previous" ]] || keep_set["$previous"]=1
  for prot in "${explicit_protected[@]}"; do
    keep_set["$prot"]=1
  done
  while IFS=$'\t' read -r ts release; do
    [[ -n "$release" ]] || continue
    if (( recent_count < keep_min )); then
      keep_set["$release"]=1
      recent_count=$((recent_count + 1))
    fi
    if (( ts > cutoff )); then
      keep_set["$release"]=1
    fi
  done <"$CLEANUP_TMP/ordered.tsv"

  : >"$CLEANUP_TMP/keep_releases"
  : >"$CLEANUP_TMP/prune_releases"
  while IFS=$'\t' read -r _ release; do
    [[ -n "$release" ]] || continue
    sha="${verified_sha[$release]}"
    manifest_inventory_digest "$store/.manifests/$release.manifest" digest
    [[ ${existing_sources[$sha]+present} ]] ||
      die "cleanup: missing .sources inventory record for source SHA $sha ($release); refusing implicit migration"
    [[ "${existing_sources[$sha]}" = "$digest" ]] ||
      die "cleanup: source SHA $sha record conflicts with manifest $release"
    if [[ ${seen_sources[$sha]+present} ]]; then
      [[ "${seen_sources[$sha]}" = "$digest" ]] ||
        die "cleanup: conflicting manifests for source SHA $sha"
    else
      seen_sources["$sha"]="$digest"
    fi
    if [[ ${keep_set[$release]+present} ]]; then
      printf '%s\n' "$release" >>"$CLEANUP_TMP/keep_releases"
      kept_list="$CLEANUP_TMP/kept_paths"
      if ! awk -F '\t' '/^files_begin$/ { in_files=1; next } in_files && NF == 3 { print $3 }' \
        "$store/.manifests/$release.manifest" >"$kept_list"; then
        die "cleanup: could not read kept manifest entries: $release"
      fi
      while IFS= read -r rel_path; do
        [[ -n "$rel_path" ]] || continue
        kept_assets["$rel_path"]=1
      done <"$kept_list"
    else
      printf '%s\n' "$release" >>"$CLEANUP_TMP/prune_releases"
    fi
  done <"$CLEANUP_TMP/ordered.tsv"

  : >"$CLEANUP_TMP/prune_assets"
  while IFS= read -r -d '' rel_path; do
    if [[ ! ${kept_assets[$rel_path]+present} ]]; then
      printf '%s\n' "$rel_path" >>"$CLEANUP_TMP/prune_assets"
    fi
  done <"$CLEANUP_TMP/asset_files.nul"
}

cmd_cleanup_plan() {
  local line
  resolve_manifest_store "$1"
  shift
  CLEANUP_TMP=""
  trap cleanup_gc_tmp EXIT
  trap_cleanup_signals
  CLEANUP_TMP="$(mktemp -d "${TMPDIR:-/tmp}/shifty-cleanup.XXXXXX")" ||
    die "cleanup: could not create temp directory"
  compute_cleanup_plan "$STORE" "$@"
  while IFS= read -r line; do
    printf 'keep_release=%s\n' "$line"
  done <"$CLEANUP_TMP/keep_releases"
  while IFS= read -r line; do
    printf 'prune_release=%s\n' "$line"
  done <"$CLEANUP_TMP/prune_releases"
  while IFS= read -r line; do
    printf 'prune_asset=%s\n' "$line"
  done <"$CLEANUP_TMP/prune_assets"
  while IFS= read -r -d '' line; do
    printf 'prune_staging=%q\n' "${line#"$STORE/.staging"/}"
  done <"$CLEANUP_TMP/prune_staging_files.nul"
  while IFS= read -r -d '' line; do
    printf 'prune_staging=%q\n' "${line#"$STORE/.staging"/}"
  done <"$CLEANUP_TMP/prune_staging_dirs.nul"
  cleanup_gc_tmp
  clear_cleanup_signals
}

cmd_cleanup_apply() {
  local store release rel_path target base removed_rel=0 removed_assets=0
  store="$(normalize_store "$1")"
  shift
  [[ -d "$store" && ! -L "$store" && -w "$store" ]] ||
    die "cleanup: asset store invalido o no escribible: $store"
  STORE="$store"
  acquire_store_lock
  resolve_manifest_store "$STORE"
  CLEANUP_TMP=""
  trap cleanup_gc_tmp EXIT
  trap_cleanup_signals
  CLEANUP_TMP="$(mktemp -d "${TMPDIR:-/tmp}/shifty-cleanup.XXXXXX")" ||
    die "cleanup: could not create temp directory"
  compute_cleanup_plan "$STORE" "$@"

  # Delete manifests first, then unreferenced assets, empty dirs, and stale
  # staging entries. Every .sources/ digest was already verified under lock.
  while IFS= read -r release; do
    [[ -n "$release" ]] || continue
    target="$STORE/.manifests/$release.manifest"
    [[ -f "$target" && ! -L "$target" ]] ||
      die "cleanup: manifest changed before removal: $release"
    rm -f -- "$target"
    removed_rel=$((removed_rel + 1))
  done <"$CLEANUP_TMP/prune_releases"

  while IFS= read -r rel_path; do
    [[ -n "$rel_path" ]] || continue
    valid_relative_path "$rel_path" || die "cleanup: invalid asset path: $rel_path"
    target="$STORE/assets/$rel_path"
    [[ -f "$target" && ! -L "$target" ]] ||
      die "cleanup: asset changed before removal: $rel_path"
    rm -f -- "$target"
    removed_assets=$((removed_assets + 1))
  done <"$CLEANUP_TMP/prune_assets"

  if ! find -P "$STORE/assets" -mindepth 1 -depth -type d -empty -delete; then
    die "cleanup: could not prune empty directories in assets"
  fi

  while IFS= read -r -d '' target; do
    [[ "$target" == "$STORE/.staging/"* ]] || die "cleanup: unsafe staging target"
    base="${target#"$STORE/.staging"/}"
    [[ -n "$base" && "$base" != */* && "$base" != . && "$base" != .. ]] ||
      die "cleanup: unsafe staging target: $base"
    [[ -f "$target" && ! -L "$target" ]] || continue
    rm -f -- "$target"
  done <"$CLEANUP_TMP/prune_staging_files.nul"
  while IFS= read -r -d '' target; do
    [[ "$target" == "$STORE/.staging/"* ]] || die "cleanup: unsafe staging target"
    base="${target#"$STORE/.staging"/}"
    [[ -n "$base" && "$base" != */* && "$base" != . && "$base" != .. ]] ||
      die "cleanup: unsafe staging target: $base"
    [[ -d "$target" && ! -L "$target" ]] || continue
    rm -rf -- "$target"
  done <"$CLEANUP_TMP/prune_staging_dirs.nul"

  cleanup_gc_tmp
  clear_cleanup_signals
  printf 'release-assets: cleanup removed %s releases and %s assets\n' \
    "$removed_rel" "$removed_assets" >&2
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
  IMPORT_SOURCE_TEMP=""
  IMPORT_SOURCE_RECORD=""
  IMPORT_CREATED_SOURCES_DIR=""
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
  if [[ -n "$source_sha" ]]; then
    local source_digest rec_dest temp_rec
    source_digest="$(sha256sum <"$IMPORT_CANDIDATE_INVENTORY")" ||
      die "could not digest candidate inventory for $source_sha"
    source_digest="${source_digest%% *}"
    [[ "$source_digest" =~ ^[a-f0-9]{64}$ ]] ||
      die "invalid candidate inventory digest for $source_sha"
    [[ ! -L "$STORE/.sources" ]] || die "asset store .sources symlink rejected"
    if [[ ! -d "$STORE/.sources" ]]; then
      [[ ! -e "$STORE/.sources" ]] || die "asset store .sources is not a directory"
      mkdir -- "$STORE/.sources"
      chmod 0700 -- "$STORE/.sources"
      IMPORT_CREATED_SOURCES_DIR="$STORE/.sources"
    fi
    rec_dest="$STORE/.sources/$source_sha.inventory"
    if [[ -e "$rec_dest" || -L "$rec_dest" ]]; then
      verify_source_inventory_record "$rec_dest" "$source_sha"
      [[ "$SOURCE_RECORD_INVENTORY_SHA256" = "$source_digest" ]] ||
        die "source SHA $source_sha already has a different complete asset inventory"
    else
      temp_rec="$(mktemp "$STORE/.staging/source.XXXXXX")"
      IMPORT_SOURCE_TEMP="$temp_rec"
      {
        printf 'shifty-source-inventory-v1\nsource_sha=%s\ninventory_sha256=%s\n' \
          "$source_sha" "$source_digest"
      } >"$temp_rec"
      chmod 0444 -- "$temp_rec"
      verify_source_inventory_record "$temp_rec" "$source_sha"
      if ln -T -- "$temp_rec" "$rec_dest" 2>/dev/null; then
        # Keep staging hardlink until manifest publication succeeds so rollback
        # removes only a source record created by this attempt.
        IMPORT_SOURCE_RECORD="$rec_dest"
      else
        verify_source_inventory_record "$rec_dest" "$source_sha"
        [[ "$SOURCE_RECORD_INVENTORY_SHA256" = "$source_digest" ]] ||
          die "source SHA $source_sha already has a different complete asset inventory"
      fi
    fi
  fi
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
  cleanup-plan)
    [[ "$#" -ge 6 ]] || usage
    cmd_cleanup_plan "${@:2}"
    ;;
  cleanup-apply)
    [[ "$#" -ge 6 ]] || usage
    cmd_cleanup_apply "${@:2}"
    ;;
  *) usage ;;
esac
