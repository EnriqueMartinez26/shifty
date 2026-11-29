#!/usr/bin/env bash
# Deploy y rollback en el VPS (F0-03). Uso, desde el clon del servidor:
#
#   APP_VERSION=<sha> bash scripts/deploy.sh deploy   (o: make deploy APP_VERSION=<sha>)
#   bash scripts/deploy.sh rollback                    (o: make rollback)
#   bash scripts/deploy.sh edge                        (o: make deploy-edge)
#
# El VPS no tiene `make`: ahi se usa la forma con bash; make es solo un atajo
# donde este instalado.
#
# Secuencia del deploy (docs/DEPLOY_RUNBOOK.md):
#   1. Preflight: COMPOSE_FILE incluye docker-compose.prod.yml, Compose >=
#      2.24 (`!reset`), `docker compose config` valido, los servicios de
#      DEPLOY_SERVICES existen, la base corre, disco < 80 %, backup exitoso de
#      menos de 24 h, y Quality paso en main para APP_VERSION (API de GitHub,
#      con DEPLOY_GITHUB_TOKEN si el repo es privado; `workflow_dispatch` de
#      build-images.yml publica sin esa compuerta). El rollback no pregunta:
#      es el camino de emergencia.
#   2. `pull` de las imagenes de APP_VERSION y verificacion de que cada
#      `imagen:tag` quedo local (las construye CI:
#      .github/workflows/build-images.yml). El VPS NUNCA construye: todo `up`
#      lleva --no-build y --remove-orphans (un servicio renombrado, como
#      `redis` -> `redis_cache`/`redis_state`, dejaba vivo el contenedor viejo
#      con su puerto). `run` no tiene --no-build en ninguna version de
#      Compose (ver `migrar`).
#   3. MIGRA ANTES DE RECREAR, con el codigo viejo sirviendo:
#      `compose run --rm --no-deps backend alembic upgrade head`. Por eso las
#      migraciones son expand/contract (CLAUDE.md §3): el codigo viejo tiene
#      que funcionar contra el esquema nuevo.
#   4. Guarda en `.deploy/previous` la version que corre hoy, solo despues de
#      un pull y una migracion exitosos. En un redeploy del mismo sha previous
#      queda como estaba. Asi un fallo anterior al rollout preserva el destino
#      de rollback que ya existia.
#   5. Backend y frontend graduales (los dos servicios detras del borde):
#      levanta las replicas nuevas AL LADO de las viejas (`--no-recreate
#      --scale`), espera que esten sanas (`--wait`), deja que nginx las
#      resuelva (`resolve`), baja las viejas. Si las nuevas no quedan sanas se
#      descartan y las viejas siguen sirviendo. Primero el backend y despues el
#      frontend, que corre UNA replica y en el cambio tiene dos un momento
#      (2026-10-15: recrearlo dejaba la home en 502 en cada deploy). Bajada la
#      vieja, `nginx -t` + reload para que el borde la saque de sus peers en
#      el momento (si no, la tiene hasta 5 s mas).
#      DEPLOY_ROLLING=0: `up` directo (5-10 s de 502 mientras se recrean).
#   6. Resto de la app (workers, beat) con `up -d --no-deps`: nunca recrea
#      db/redis/rabbitmq ni el borde.
#   7. `nginx -t` + `nginx -s reload`. El borde (nginx) solo se RECARGA en un
#      deploy normal; se recrea unicamente con `edge` (make deploy-edge),
#      cuando cambio su imagen o su config. Ojo: el reload NO toma un
#      nginx.prod.conf nuevo despues de un `git pull` (bind mount de un
#      archivo: el contenedor sigue viendo el inodo viejo); eso pide `edge`.
#   8. Compuerta de 60 s: /api/ops/health/ready y la home responden, ningun
#      contenedor unhealthy, `rabbitmq-diagnostics alarms` sin alarmas, 5xx < 0,5 %
#      en el log de nginx de los ultimos 2 minutos. Si falla: rollback
#      automatico (sin migrar); en un redeploy del mismo sha, alerta sin
#      rollback (antes ya corria esa version).
#
# Rollback: APP_VERSION = .deploy/previous; pull, pasos 5 a 8, NUNCA migra.
# Si el pull falla sigue con las imagenes locales, pero solo si estan todas:
# si falta una, sale con 2 y alerta sin tocar nada.
#
# Edge: pull de nginx y recreacion SOLO si cambio el id de su imagen o la
# config montada (un bind mount de un archivo sigue viendo el inodo viejo
# cuando git lo reemplaza: hace falta recrear, no alcanza con reload).
# Antes de recrear prueba la config con `nginx -t` en un contenedor efimero:
# si falla, no recrea y el borde actual sigue sirviendo.
#
# Sin sudo ni docker.sock: el usuario que lo corre tiene que estar en el grupo
# docker. Las variables de abajo se pueden fijar en /etc/shifty/ops.env.
set -euo pipefail

# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

# Compose toma el proyecto, el .env y COMPOSE_FILE del directorio actual.
cd "$SHIFTY_DIR"

# Sin nginx: el borde se recarga, no se recrea (ver `edge`).
: "${DEPLOY_SERVICES:=backend celery_worker celery_worker_interactive celery_beat frontend}"
: "${DEPLOY_BACKEND_SERVICE:=backend}"
# Las mismas que `deploy.replicas` de docker-compose.prod.yml (contrato en
# test_compose_contract): en el pico corren el doble, viejas mas nuevas.
: "${DEPLOY_BACKEND_REPLICAS:=2}"
# La SPA estatica (nginx, 64M): una replica alcanza en estado estable. El
# deploy levanta la nueva al lado de la vieja y la vieja se baja despues.
: "${DEPLOY_FRONTEND_SERVICE:=frontend}"
: "${DEPLOY_FRONTEND_REPLICAS:=1}"
: "${DEPLOY_ROLLING:=1}"
: "${DEPLOY_WAIT_TIMEOUT:=180}"
# Lo que tarda nginx en re-resolver `backend` y `frontend` (resolver
# valid=5s, F0-01).
: "${DEPLOY_DNS_SETTLE:=6}"
: "${DEPLOY_STOP_TIMEOUT:=35}"
: "${DEPLOY_MIN_COMPOSE:=2.24.0}"
: "${DEPLOY_DISK_MAX_PERCENT:=80}"
: "${DEPLOY_BACKUP_MAX_AGE_HOURS:=24}"
: "${DEPLOY_SKIP_BACKUP_CHECK:=0}"
# Quality verde en main para el sha (preflight). Saltearlo (staging con una
# imagen de rama) deja una alerta.
: "${DEPLOY_SKIP_QUALITY_CHECK:=0}"
: "${DEPLOY_GITHUB_REPO:=EnriqueMartinez26/shifty}"
: "${DEPLOY_QUALITY_WORKFLOW:=quality.yml}"
# DEPLOY_GITHUB_TOKEN (opcional): solo lo usa quality_verde, por stdin de
# curl. common.sh lo des-exporta: no llega al entorno de docker/compose.
: "${DOMAIN:=}"
: "${DEPLOY_HEALTH_URL:=${DOMAIN:+https://$DOMAIN/api/ops/health/ready}}"
: "${DEPLOY_SMOKE_URLS:=${DOMAIN:+https://$DOMAIN/}}"
# 12 x 5 s = 60 s de compuerta; se tolera UN fallo suelto.
: "${DEPLOY_GATE_CHECKS:=12}"
: "${DEPLOY_GATE_INTERVAL:=5}"
: "${DEPLOY_GATE_MAX_FAILURES:=1}"
: "${DEPLOY_GATE_LOG_WINDOW:=2m}"
# 5xx: falla si supera 0,5 % Y hay al menos DEPLOY_GATE_MIN_5XX. Con poco
# trafico un 502 suelto no dispara un rollback.
: "${DEPLOY_GATE_MIN_5XX:=3}"
: "${DEPLOY_AUTO_ROLLBACK:=1}"
: "${DEPLOY_EDGE_SERVICE:=nginx}"
# Archivos que el borde monta por bind mount (relativos al clon).
: "${DEPLOY_EDGE_CONF_FILES:=nginx/nginx.prod.conf}"
: "${DEPLOY_PROD_COMPOSE:=docker-compose.prod.yml}"
: "${DEPLOY_EDGE_ASSET_TARGET:=/var/www/shifty-assets}"

estado_dir="$SHIFTY_DIR/.deploy"
lock="$estado_dir/lock"
release_dir="$estado_dir/releases"
release_tag=""
release_backend_digest=""
release_frontend_digest=""
release_nginx_digest=""
release_backend_image_id=""
release_frontend_image_id=""
release_run_id=""
release_run_attempt=""
RELEASE_SOURCE_SHA=""
RELEASE_ERROR=""
EDGE_MODE_ERROR=""
EDGE_DESIRED_MODE=""
EDGE_RUNTIME_MODE=""
EDGE_RUNTIME_ASSET_SOURCE=""
EDGE_CONFIGURED_ASSET_SOURCE=""
EDGE_RUNTIME_SOURCE_MISMATCH=0
EDGE_CONFIG_STORE_MISMATCH=0

digest_valido() {
  [[ "$1" =~ ^sha256:[0-9a-f]{64}$ ]]
}

nginx_image_ref_valido() {
  [[ "$1" =~ ^(ghcr\.io/enriquemartinez26/shifty-nginx|nginx|docker\.io/library/nginx|index\.docker\.io/library/nginx)@sha256:[0-9a-f]{64}$ ]]
}

release_tag_esperado() {
  printf 'sha-%s-%s-%s' "$1" "$2" "$3"
}

bootstrap_release_tag() {
  local sha="$1" hash
  shift
  hash="$(printf '%s\n' "$@" | sha256sum)" || return 1
  hash="${hash%% *}"
  [[ "$hash" =~ ^[0-9a-f]{64}$ ]] || return 1
  printf 'bootstrap-%s-%s' "$sha" "$hash"
}

# The Actions artifact is data, never shell code. Parse an exact key/value
# contract, reject duplicates/unknowns, then construct registry refs locally.
leer_release() {
  RELEASE_ERROR=""
  local archivo="$1" registro="${2:-0}" clave valor lineas=0
  local formato="" sha="" run_id="" run_attempt="" tag=""
  local backend="" frontend="" nginx="" nginx_image_ref="" backend_id="" frontend_id="" asset_id=""
  local bootstrap=0
  if [ ! -f "$archivo" ] || [ -L "$archivo" ]; then RELEASE_ERROR="release descriptor faltante o inseguro: $archivo"; return 1; fi
  if [ "$(wc -c <"$archivo")" -gt 4096 ]; then RELEASE_ERROR="release descriptor excede 4096 bytes"; return 1; fi
  while IFS='=' read -r clave valor || [ -n "$clave" ]; do
    lineas=$((lineas + 1))
    if ! [[ "$clave" =~ ^[a-z_]+$ && -n "$valor" && "$valor" != *$'\r'* ]]; then
      RELEASE_ERROR="release descriptor invalido en linea $lineas"
      return 1
    fi
    case "$clave" in
      format) [ -z "$formato" ] || { RELEASE_ERROR="release descriptor duplicado: format"; return 1; }; formato="$valor" ;;
      source_sha) [ -z "$sha" ] || { RELEASE_ERROR="release descriptor duplicado: source_sha"; return 1; }; sha="$valor" ;;
      run_id) [ -z "$run_id" ] || { RELEASE_ERROR="release descriptor duplicado: run_id"; return 1; }; run_id="$valor" ;;
      run_attempt) [ -z "$run_attempt" ] || { RELEASE_ERROR="release descriptor duplicado: run_attempt"; return 1; }; run_attempt="$valor" ;;
      release_tag) [ -z "$tag" ] || { RELEASE_ERROR="release descriptor duplicado: release_tag"; return 1; }; tag="$valor" ;;
      backend_digest) [ -z "$backend" ] || { RELEASE_ERROR="release descriptor duplicado: backend_digest"; return 1; }; backend="$valor" ;;
      frontend_digest) [ -z "$frontend" ] || { RELEASE_ERROR="release descriptor duplicado: frontend_digest"; return 1; }; frontend="$valor" ;;
      nginx_digest) [ -z "$nginx" ] || { RELEASE_ERROR="release descriptor duplicado: nginx_digest"; return 1; }; nginx="$valor" ;;
      nginx_image_ref) [ -z "$nginx_image_ref" ] || { RELEASE_ERROR="release descriptor duplicado: nginx_image_ref"; return 1; }; nginx_image_ref="$valor" ;;
      backend_image_id)
        [ "$registro" = 1 ] && [ -z "$backend_id" ] || { RELEASE_ERROR="release descriptor invalido: backend_image_id"; return 1; }
        backend_id="$valor" ;;
      frontend_image_id)
        [ "$registro" = 1 ] && [ -z "$frontend_id" ] || { RELEASE_ERROR="release descriptor invalido: frontend_image_id"; return 1; }
        frontend_id="$valor" ;;
      frontend_asset_release_id)
        [ "$registro" = 1 ] && [ -z "$asset_id" ] || { RELEASE_ERROR="release descriptor invalido: frontend_asset_release_id"; return 1; }
        asset_id="$valor" ;;
      *) RELEASE_ERROR="release descriptor contiene una clave desconocida: $clave"; return 1 ;;
    esac
  done <"$archivo"
  if [ "$formato" = shifty-release-bootstrap-v2 ] && [ "$registro" = 1 ]; then
    bootstrap=2
  elif [ "$formato" = shifty-release-bootstrap-v3 ] && [ "$registro" = 1 ]; then
    bootstrap=3
  elif [ "$formato" != shifty-release-v1 ]; then
    RELEASE_ERROR="release descriptor con formato no compatible"
    return 1
  fi
  if ! [[ "$sha" =~ ^[0-9a-f]{40}$ ]]; then RELEASE_ERROR="source_sha invalida en release descriptor"; return 1; fi
  if ! [[ "$run_id" =~ ^[0-9]+$ && "$run_attempt" =~ ^[0-9]+$ ]]; then
    RELEASE_ERROR="run_id/run_attempt invalidos en release descriptor"
    return 1
  fi
  if ! digest_valido "$backend" || ! digest_valido "$frontend"; then
    RELEASE_ERROR="release descriptor contiene un digest invalido"
    return 1
  fi
  if [ "$bootstrap" = 2 ]; then
    if [ "$lineas" != 11 ] || [ "$run_id" != 0 ] || [ "$run_attempt" != 0 ] ||
      ! digest_valido "$nginx" ||
      ! [[ "$backend_id" =~ ^sha256:[0-9a-f]{64}$ ]] ||
      ! [[ "$frontend_id" =~ ^sha256:[0-9a-f]{64}$ ]] ||
      ! [[ "$asset_id" =~ ^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,179}$ ]] ||
      [ "$asset_id" = .. ] || [ "$tag" != "$(bootstrap_release_tag "$sha" "$backend" "$frontend" "$nginx" "$backend_id" "$frontend_id" "$asset_id")" ]; then
      RELEASE_ERROR="registro bootstrap de release invalido o incompleto"
      return 1
    fi
  elif [ "$bootstrap" = 3 ]; then
    if [ "$lineas" != 12 ] || [ "$run_id" != 0 ] || [ "$run_attempt" != 0 ] ||
      ! digest_valido "$nginx" || ! nginx_image_ref_valido "$nginx_image_ref" ||
      [ "${nginx_image_ref##*@}" != "$nginx" ] ||
      ! [[ "$backend_id" =~ ^sha256:[0-9a-f]{64}$ ]] ||
      ! [[ "$frontend_id" =~ ^sha256:[0-9a-f]{64}$ ]] ||
      ! [[ "$asset_id" =~ ^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,179}$ ]] ||
      [ "$asset_id" = .. ] || [ "$tag" != "$(bootstrap_release_tag "$sha" "$backend" "$frontend" "$nginx_image_ref" "$backend_id" "$frontend_id" "$asset_id")" ]; then
      RELEASE_ERROR="registro bootstrap de release invalido o incompleto"
      return 1
    fi
  else
    if [ "$tag" != "$(release_tag_esperado "$sha" "$run_id" "$run_attempt")" ]; then
      RELEASE_ERROR="release_tag no corresponde con source_sha/run_id/run_attempt"
      return 1
    fi
    if ! digest_valido "$nginx"; then RELEASE_ERROR="release descriptor contiene un digest nginx invalido"; return 1; fi
    if [ "$registro" = 1 ]; then
      if [ "$lineas" != 11 ] || ! [[ "$backend_id" =~ ^sha256:[0-9a-f]{64}$ ]] ||
        ! [[ "$frontend_id" =~ ^sha256:[0-9a-f]{64}$ ]] ||
        ! [[ "$asset_id" =~ ^build-[0-9a-f]{64}$ ]]; then
        RELEASE_ERROR="registro de release incompleto o sin identidad de assets"
        return 1
      fi
      release_backend_image_id="$backend_id"
      release_frontend_image_id="$frontend_id"
      frontend_asset_release_id="$asset_id"
    else
      if [ "$lineas" != 8 ]; then RELEASE_ERROR="release descriptor debe tener exactamente 8 campos"; return 1; fi
    fi
  fi
  if [ "$bootstrap" != 0 ]; then
    release_backend_image_id="$backend_id"
    release_frontend_image_id="$frontend_id"
    frontend_asset_release_id="$asset_id"
  fi
  release_tag="$tag"
  release_run_id="$run_id"
  release_run_attempt="$run_attempt"
  release_backend_digest="$backend"
  release_frontend_digest="$frontend"
  release_nginx_digest="$nginx"
  RELEASE_SOURCE_SHA="$sha"
  frontend_asset_release_id="$asset_id"
  BACKEND_IMAGE_REF="ghcr.io/enriquemartinez26/shifty-backend@$backend"
  FRONTEND_IMAGE_REF="ghcr.io/enriquemartinez26/shifty-frontend@$frontend"
  export BACKEND_IMAGE_REF FRONTEND_IMAGE_REF
  if [ "$bootstrap" = 3 ]; then
    NGINX_IMAGE_REF="$nginx_image_ref"
    export NGINX_IMAGE_REF
  elif [ -n "$nginx" ]; then
    NGINX_IMAGE_REF="ghcr.io/enriquemartinez26/shifty-nginx@$nginx"
    export NGINX_IMAGE_REF
  else
    unset NGINX_IMAGE_REF
  fi
}

leer_release_guardado() {
  local id="$1" archivo="$release_dir/$1.env"
  if ! [[ "$id" =~ ^sha-[0-9a-f]{40}-[0-9]+-[0-9]+$ || "$id" =~ ^bootstrap-[0-9a-f]{40}-[0-9a-f]{64}$ ]]; then
    RELEASE_ERROR="release id invalido en marcador: $id"
    return 1
  fi
  leer_release "$archivo" 1 || return 1
  if [ "$release_tag" != "$id" ]; then RELEASE_ERROR="el registro local no coincide con .deploy/$id"; return 1; fi
}

ASSET_ERROR=""
frontend_asset_release_id=""

importar_assets_release() {
  ASSET_ERROR=""
  local sha="$1" image_id="$2" oci_ref="$3" store="${ASSET_STORE_PATH:-/var/lib/shifty/release-assets}"
  local staging container imported expected engine="$SHIFTY_DIR/scripts/release-assets.sh"
  expected="$(bash "$engine" release-id "$sha" "$image_id" "$oci_ref")" || { ASSET_ERROR="no se pudo derivar la identidad inmutable de los assets"; return 1; }
  [[ "$expected" =~ ^build-[0-9a-f]{64}$ ]] || { ASSET_ERROR="release-assets devolvio un ID invalido"; return 1; }
  store="$(bash "$engine" prepare "$store")" || { ASSET_ERROR="no se pudo preparar el store de assets"; return 1; }
  staging="$(mktemp -d "${TMPDIR:-/tmp}/shifty-assets.XXXXXX")" || { ASSET_ERROR="no se pudo crear staging temporal para assets"; return 1; }
  mkdir "$staging/assets" || { rm -rf -- "$staging"; ASSET_ERROR="no se pudo crear el staging de assets"; return 1; }
  if ! container="$(docker create --network none "$oci_ref")" || [ -z "$container" ]; then
    rm -rf -- "$staging"
    ASSET_ERROR="no se pudo crear un contenedor aislado para extraer los assets del frontend"
    return 1
  fi
  if ! docker cp "$container:/usr/share/nginx/html/assets/." "$staging/assets"; then
    docker rm -f "$container" >/dev/null 2>&1 || true
    rm -rf -- "$staging"
    ASSET_ERROR="no se pudieron extraer los assets del frontend fijado por digest"
    return 1
  fi
  if ! docker rm -f "$container" >/dev/null; then
    rm -rf -- "$staging"
    ASSET_ERROR="no se pudo limpiar el contenedor temporal de extraccion de assets"
    return 1
  fi
  if ! imported="$(bash "$engine" import-build "$store" "$sha" "$image_id" "$oci_ref" "$staging/assets")"; then
    rm -rf -- "$staging"
    ASSET_ERROR="release-assets rechazo o no pudo importar los assets del frontend"
    return 1
  fi
  rm -rf -- "$staging"
  [ "$imported" = "$expected" ] || { ASSET_ERROR="la identidad de assets cambio durante la importacion"; return 1; }
  frontend_asset_release_id="$imported"
}

verificar_assets_release() {
  ASSET_ERROR=""
  local release="$1" image_id="$2" oci_ref="$3" store="${ASSET_STORE_PATH:-/var/lib/shifty/release-assets}"
  local engine="$SHIFTY_DIR/scripts/release-assets.sh" identidad manifest_image manifest_ref
  [ -n "$release" ] || { ASSET_ERROR="el release no declara identidad de assets"; return 1; }
  identidad="$(bash "$engine" identity "$store" "$release")" || {
    ASSET_ERROR="no se pudo verificar el manifest y los hashes de assets para $release"
    return 1
  }
  manifest_image="$(printf '%s\n' "$identidad" | sed -n 's/^image=//p')"
  manifest_ref="$(printf '%s\n' "$identidad" | sed -n 's/^oci_ref=//p')"
  [ "$manifest_image" = "$image_id" ] || {
    ASSET_ERROR="el manifest de $release corresponde a otra imagen frontend"
    return 1
  }
  if [ "$manifest_ref" = "-" ]; then
    # Legacy v1 manifests have no OCI reference, but still bind assets to the
    # exact Docker image ID. New v2 records must verify the complete tuple.
    bash "$engine" verify "$store" "$release" "$image_id" >/dev/null || {
      ASSET_ERROR="no se pudo verificar el manifest y los hashes de assets para $release"
      return 1
    }
  else
    bash "$engine" verify "$store" "$release" "$image_id" "$oci_ref" >/dev/null || {
      ASSET_ERROR="no se pudo verificar el manifest y los hashes de assets para $release"
      return 1
    }
  fi
}


registrar_release() {
  local backend_id frontend_id backend_revision frontend_revision archivo temporal
  backend_id="$(docker image inspect -f '{{.Id}}' "$BACKEND_IMAGE_REF")" ||
    die "no pude leer el image ID del backend por digest"
  frontend_id="$(docker image inspect -f '{{.Id}}' "$FRONTEND_IMAGE_REF")" ||
    die "no pude leer el image ID del frontend por digest"
  [[ "$backend_id" =~ ^sha256:[0-9a-f]{64}$ && "$frontend_id" =~ ^sha256:[0-9a-f]{64}$ ]] ||
    die "Docker devolvio un image ID invalido para el release"
  backend_revision="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$BACKEND_IMAGE_REF")" ||
    die "no pude verificar la revision OCI del backend"
  frontend_revision="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$FRONTEND_IMAGE_REF")" ||
    die "no pude verificar la revision OCI del frontend"
  [ "$backend_revision" = "$RELEASE_SOURCE_SHA" ] && [ "$frontend_revision" = "$RELEASE_SOURCE_SHA" ] ||
    die "el source SHA del descriptor no coincide con las etiquetas OCI de las imagenes"
  [ "$(docker image inspect -f '{{index .Config.Labels "com.shifty.release-id"}}' "$BACKEND_IMAGE_REF")" = "$release_tag" ] &&
    [ "$(docker image inspect -f '{{index .Config.Labels "com.shifty.release-id"}}' "$FRONTEND_IMAGE_REF")" = "$release_tag" ] ||
    die "el release tag del descriptor no coincide con las etiquetas OCI de las imagenes"
  importar_assets_release "$RELEASE_SOURCE_SHA" "$frontend_id" "$FRONTEND_IMAGE_REF" ||
    die "deploy: $ASSET_ERROR; no se migrara ni recreara ningun servicio"

  mkdir -p "$release_dir" || die "no pude crear $release_dir"
  archivo="$release_dir/$release_tag.env"
  temporal="$(mktemp "$release_dir/.release.XXXXXX")" || die "no pude preparar el registro de release"
  if ! {
    printf 'format=shifty-release-v1\nsource_sha=%s\nrun_id=%s\nrun_attempt=%s\nrelease_tag=%s\n' \
      "$RELEASE_SOURCE_SHA" "$release_run_id" "$release_run_attempt" "$release_tag"
    printf 'backend_digest=%s\nfrontend_digest=%s\nnginx_digest=%s\n' \
      "$release_backend_digest" "$release_frontend_digest" "$release_nginx_digest"
    printf 'backend_image_id=%s\nfrontend_image_id=%s\nfrontend_asset_release_id=%s\n' \
      "$backend_id" "$frontend_id" "$frontend_asset_release_id"
  } >"$temporal"; then
    rm -f -- "$temporal"
    die "no pude escribir el registro de release"
  fi
  chmod 0600 "$temporal" || { rm -f -- "$temporal"; die "no pude proteger el registro de release"; }
  if [ -e "$archivo" ] || [ -L "$archivo" ]; then
    if ! cmp -s -- "$archivo" "$temporal"; then
      rm -f -- "$temporal"
      die "el registro inmutable del release ya existe con otra identidad: $release_tag"
    fi
    rm -f -- "$temporal"
  elif ! ln -T -- "$temporal" "$archivo" 2>/dev/null; then
    if ! cmp -s -- "$archivo" "$temporal"; then
      rm -f -- "$temporal"
      die "no pude publicar el registro inmutable del release: $release_tag"
    fi
    rm -f -- "$temporal"
  else
    rm -f -- "$temporal"
  fi
  release_backend_image_id="$backend_id"
  release_frontend_image_id="$frontend_id"
}

BOOTSTRAP_ERROR=""
BOOTSTRAP_IMAGE_ID=""
BOOTSTRAP_IMAGE_REF=""
BOOTSTRAP_IMAGE_DIGEST=""
BOOTSTRAP_BACKEND_IMAGE_ID=""
BOOTSTRAP_FRONTEND_IMAGE_ID=""
BOOTSTRAP_BACKEND_REF=""
BOOTSTRAP_FRONTEND_REF=""
BOOTSTRAP_BACKEND_DIGEST=""
BOOTSTRAP_FRONTEND_DIGEST=""
BOOTSTRAP_NGINX_REF=""
BOOTSTRAP_NGINX_DIGEST=""

capturar_identidad_servicio() {
  BOOTSTRAP_ERROR=""
  local servicio="$1" sha="$2" repository=""
  local ids id runtime_id container_ref image_id digests digest_ref="" service_image_id="" ref_tag
  case "$servicio" in
    backend|frontend) repository="ghcr.io/enriquemartinez26/shifty-$servicio" ;;
    nginx) ;;
    *) BOOTSTRAP_ERROR="servicio no soportado para bootstrap: $servicio"; return 1 ;;
  esac
  if ! ids="$(docker compose ps -q "$servicio")"; then
    BOOTSTRAP_ERROR="no se pudo enumerar los contenedores de $servicio"
    return 1
  fi
  [ -n "$ids" ] || { BOOTSTRAP_ERROR="no hay contenedores activos de $servicio para fijar el release anterior"; return 1; }
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    runtime_id="$(docker inspect -f '{{.Image}}' "$id")" || { BOOTSTRAP_ERROR="no se pudo identificar la imagen activa de $servicio ($id)"; return 1; }
    [[ "$runtime_id" =~ ^sha256:[0-9a-f]{64}$ ]] || { BOOTSTRAP_ERROR="image ID invalido en $servicio ($id)"; return 1; }
    container_ref="$(docker inspect -f '{{.Config.Image}}' "$id")" || { BOOTSTRAP_ERROR="no se pudo leer la referencia de configuracion de $servicio ($id)"; return 1; }
    if [ "$servicio" = nginx ]; then
      case "$container_ref" in
        ghcr.io/enriquemartinez26/shifty-nginx:*)
          repository="ghcr.io/enriquemartinez26/shifty-nginx"
          ref_tag="${container_ref##*:}"
          [[ "$ref_tag" =~ ^[0-9a-f]{40}$ ]] || { BOOTSTRAP_ERROR="nginx ($id) usa un tag SHA invalido: $container_ref"; return 1; } ;;
        ghcr.io/enriquemartinez26/shifty-nginx@sha256:*) repository="ghcr.io/enriquemartinez26/shifty-nginx" ;;
        nginx:*) repository="nginx" ;;
        docker.io/library/nginx:*) repository="docker.io/library/nginx" ;;
        index.docker.io/library/nginx:*) repository="index.docker.io/library/nginx" ;;
        nginx@sha256:*) repository="nginx" ;;
        docker.io/library/nginx@sha256:*) repository="docker.io/library/nginx" ;;
        index.docker.io/library/nginx@sha256:*) repository="index.docker.io/library/nginx" ;;
        *) BOOTSTRAP_ERROR="nginx ($id) usa una referencia de imagen no soportada: $container_ref"; return 1 ;;
      esac
    else
      [ "$container_ref" = "$repository:$sha" ] || { BOOTSTRAP_ERROR="$servicio ($id) usa $container_ref, no el tag SHA registrado $repository:$sha"; return 1; }
    fi
    image_id="$(docker image inspect -f '{{.Id}}' "$runtime_id")" || { BOOTSTRAP_ERROR="la imagen runtime de $servicio ($runtime_id) no esta disponible localmente"; return 1; }
    [ "$image_id" = "$runtime_id" ] || { BOOTSTRAP_ERROR="el image ID local de $servicio no coincide con el contenedor"; return 1; }
    digests="$(docker image inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$runtime_id")" || { BOOTSTRAP_ERROR="no se pudieron leer RepoDigests de $servicio ($runtime_id)"; return 1; }
    while IFS= read -r digest_ref; do
      if [ "$servicio" = nginx ] && [ "$repository" != "ghcr.io/enriquemartinez26/shifty-nginx" ]; then
        [[ "$digest_ref" =~ ^(nginx|docker\.io/library/nginx|index\.docker\.io/library/nginx)@sha256:[0-9a-f]{64}$ ]] && break
      else
        [[ "$digest_ref" =~ ^${repository//./\.}@sha256:[0-9a-f]{64}$ ]] && break
      fi
      digest_ref=""
    done <<<"$digests"
    if [ -z "$digest_ref" ]; then
      if [ "$servicio" = nginx ]; then
        BOOTSTRAP_ERROR="$servicio ($runtime_id) no conserva un RepoDigest OCI inmutable; no se usara su tag mutable"
      else
        BOOTSTRAP_ERROR="$servicio ($runtime_id) no conserva un RepoDigest GHCR inmutable; no se usara su tag mutable"
      fi
      return 1
    fi
    image_id="$(docker image inspect -f '{{.Id}}' "$digest_ref")" || { BOOTSTRAP_ERROR="RepoDigest de $servicio no se puede resolver localmente: $digest_ref"; return 1; }
    [ "$image_id" = "$runtime_id" ] || { BOOTSTRAP_ERROR="RepoDigest de $servicio resuelve otro image ID; no se fijara el tag republicado"; return 1; }
    if [ -n "$service_image_id" ] && [ "$service_image_id" != "$runtime_id" ]; then
      BOOTSTRAP_ERROR="las replicas activas de $servicio usan image IDs distintos; reconciliar el estado antes de desplegar"
      return 1
    fi
    service_image_id="$runtime_id"
  done <<<"$ids"
  BOOTSTRAP_IMAGE_ID="$service_image_id"
  BOOTSTRAP_IMAGE_REF="$digest_ref"
  BOOTSTRAP_IMAGE_DIGEST="${digest_ref##*@}"
  case "$servicio" in
    backend) BOOTSTRAP_BACKEND_IMAGE_ID="$service_image_id"; BOOTSTRAP_BACKEND_REF="$digest_ref"; BOOTSTRAP_BACKEND_DIGEST="$BOOTSTRAP_IMAGE_DIGEST" ;;
    frontend) BOOTSTRAP_FRONTEND_IMAGE_ID="$service_image_id"; BOOTSTRAP_FRONTEND_REF="$digest_ref"; BOOTSTRAP_FRONTEND_DIGEST="$BOOTSTRAP_IMAGE_DIGEST" ;;
    nginx) BOOTSTRAP_NGINX_REF="$digest_ref"; BOOTSTRAP_NGINX_DIGEST="$BOOTSTRAP_IMAGE_DIGEST" ;;
  esac
}

bootstrap_release_anterior() {
  BOOTSTRAP_ERROR=""
  local sha="$1" existing_assets="" asset_store="${ASSET_STORE_PATH:-/var/lib/shifty/release-assets}"
  local backend_target frontend_target nginx_target target_tag target_run_id target_run_attempt
  local target_backend_digest target_frontend_digest target_nginx_digest target_source_sha
  local target_asset_id target_backend_id target_frontend_id record temporary release_id
  target_tag="$release_tag"; target_run_id="$release_run_id"; target_run_attempt="$release_run_attempt"
  target_backend_digest="$release_backend_digest"; target_frontend_digest="$release_frontend_digest"
  target_nginx_digest="$release_nginx_digest"; target_source_sha="$RELEASE_SOURCE_SHA"
  target_asset_id="$frontend_asset_release_id"
  target_backend_id="${release_backend_image_id:-}"; target_frontend_id="${release_frontend_image_id:-}"
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { BOOTSTRAP_ERROR="solo se puede capturar una version previa identificada por SHA completo"; return 1; }
  [ "$(head -n 1 "$estado_dir/current" 2>/dev/null || true)" = "$sha" ] || { BOOTSTRAP_ERROR=".deploy/current cambio durante la captura del release anterior"; return 1; }
  capturar_identidad_servicio backend "$sha" || return 1
  capturar_identidad_servicio frontend "$sha" || return 1
  capturar_identidad_servicio nginx "$sha" || return 1
  backend_target="${BACKEND_IMAGE_REF:-}"
  frontend_target="${FRONTEND_IMAGE_REF:-}"
  nginx_target="${NGINX_IMAGE_REF:-}"
  FRONTEND_IMAGE_REF="$BOOTSTRAP_FRONTEND_REF"
  existing_assets="$(head -n 1 "$estado_dir/frontend-current" 2>/dev/null || true)"
  if [ -n "$existing_assets" ]; then
    if ! bash "$SHIFTY_DIR/scripts/release-assets.sh" verify "$asset_store" "$existing_assets" "$BOOTSTRAP_FRONTEND_IMAGE_ID" >/dev/null; then
      BOOTSTRAP_ERROR="el manifest frontend-current no verifica contra la imagen activa; no se alteraran sus assets"
      FRONTEND_IMAGE_REF="$frontend_target"
      return 1
    fi
    frontend_asset_release_id="$existing_assets"
  else
    importar_assets_release "$sha" "$BOOTSTRAP_FRONTEND_IMAGE_ID" "$BOOTSTRAP_FRONTEND_REF" || {
      BOOTSTRAP_ERROR="$ASSET_ERROR"
      FRONTEND_IMAGE_REF="$frontend_target"
      return 1
    }
  fi
  release_id="$(bootstrap_release_tag "$sha" "$BOOTSTRAP_BACKEND_DIGEST" "$BOOTSTRAP_FRONTEND_DIGEST" \
    "$BOOTSTRAP_NGINX_REF" "$BOOTSTRAP_BACKEND_IMAGE_ID" "$BOOTSTRAP_FRONTEND_IMAGE_ID" "$frontend_asset_release_id")" || {
    BOOTSTRAP_ERROR="no se pudo derivar la identidad del release previo"
    FRONTEND_IMAGE_REF="$frontend_target"
    return 1
  }
  record="$release_dir/$release_id.env"
  mkdir -p "$release_dir" || { BOOTSTRAP_ERROR="no se pudo crear $release_dir"; FRONTEND_IMAGE_REF="$frontend_target"; return 1; }
  temporary="$(mktemp "$release_dir/.bootstrap.XXXXXX")" || { BOOTSTRAP_ERROR="no se pudo preparar el registro bootstrap"; FRONTEND_IMAGE_REF="$frontend_target"; return 1; }
  if ! {
    printf 'format=shifty-release-bootstrap-v3\nsource_sha=%s\nrun_id=0\nrun_attempt=0\nrelease_tag=%s\n' "$sha" "$release_id"
    printf 'backend_digest=%s\nfrontend_digest=%s\nnginx_digest=%s\n' \
      "$BOOTSTRAP_BACKEND_DIGEST" "$BOOTSTRAP_FRONTEND_DIGEST" "$BOOTSTRAP_NGINX_DIGEST"
    printf 'nginx_image_ref=%s\n' "$BOOTSTRAP_NGINX_REF"
    printf 'backend_image_id=%s\nfrontend_image_id=%s\nfrontend_asset_release_id=%s\n' \
      "$BOOTSTRAP_BACKEND_IMAGE_ID" "$BOOTSTRAP_FRONTEND_IMAGE_ID" "$frontend_asset_release_id"
  } >"$temporary"; then
    rm -f -- "$temporary"
    BOOTSTRAP_ERROR="no se pudo escribir el registro bootstrap"
    FRONTEND_IMAGE_REF="$frontend_target"
    return 1
  fi
  chmod 0600 "$temporary" || { rm -f -- "$temporary"; BOOTSTRAP_ERROR="no se pudo proteger el registro bootstrap"; FRONTEND_IMAGE_REF="$frontend_target"; return 1; }
  if [ -e "$record" ] || [ -L "$record" ]; then
    cmp -s -- "$record" "$temporary" || { rm -f -- "$temporary"; BOOTSTRAP_ERROR="el registro bootstrap existente contiene otra identidad"; FRONTEND_IMAGE_REF="$frontend_target"; return 1; }
    rm -f -- "$temporary"
  elif ! ln -T -- "$temporary" "$record" 2>/dev/null; then
    if ! cmp -s -- "$record" "$temporary"; then rm -f -- "$temporary"; BOOTSTRAP_ERROR="no se pudo publicar el registro bootstrap"; FRONTEND_IMAGE_REF="$frontend_target"; return 1; fi
    rm -f -- "$temporary"
  else
    rm -f -- "$temporary"
  fi

  BACKEND_IMAGE_REF="$BOOTSTRAP_BACKEND_REF"
  FRONTEND_IMAGE_REF="$BOOTSTRAP_FRONTEND_REF"
  NGINX_IMAGE_REF="$BOOTSTRAP_NGINX_REF"
  if ! persistir_refs_compose; then
    BACKEND_IMAGE_REF="$backend_target"; FRONTEND_IMAGE_REF="$frontend_target"
    if [ -n "$nginx_target" ]; then NGINX_IMAGE_REF="$nginx_target"; else unset NGINX_IMAGE_REF; fi
    BOOTSTRAP_ERROR="no se pudieron persistir los pins exactos del release previo en .env"
    return 1
  fi
  BACKEND_IMAGE_REF="$backend_target"; FRONTEND_IMAGE_REF="$frontend_target"
  if [ -n "$nginx_target" ]; then NGINX_IMAGE_REF="$nginx_target"; else unset NGINX_IMAGE_REF; fi
  release_tag="$release_id"
  release_run_id=0
  release_run_attempt=0
  release_backend_digest="$BOOTSTRAP_BACKEND_DIGEST"
  release_frontend_digest="$BOOTSTRAP_FRONTEND_DIGEST"
  release_nginx_digest=""
  RELEASE_SOURCE_SHA="$sha"
  release_backend_image_id="$BOOTSTRAP_BACKEND_IMAGE_ID"
  release_frontend_image_id="$BOOTSTRAP_FRONTEND_IMAGE_ID"
  if ! escribir_marcador current-release "$release_id" || ! escribir_marcador frontend-current "$frontend_asset_release_id"; then
    BOOTSTRAP_ERROR="no se pudieron publicar los marcadores atomicos del release previo; no se modificaron servicios"
    return 1
  fi
  release_tag="$target_tag"; release_run_id="$target_run_id"; release_run_attempt="$target_run_attempt"
  release_backend_digest="$target_backend_digest"; release_frontend_digest="$target_frontend_digest"
  release_nginx_digest="$target_nginx_digest"; RELEASE_SOURCE_SHA="$target_source_sha"
  frontend_asset_release_id="$target_asset_id"
  release_backend_image_id="$target_backend_id"; release_frontend_image_id="$target_frontend_id"
  log "deploy: identidad previa capturada localmente para $sha ($release_id); rollback no depende del tag mutable"
}

persistir_refs_compose() {
  local archivo="$SHIFTY_DIR/.env" temporal modo compose overlay="${DEPLOY_RELEASE_COMPOSE:-docker-compose.release.yml}"
  local nginx_ref="${NGINX_IMAGE_REF:-}"
  [ -f "$archivo" ] && [ ! -L "$archivo" ] || return 1
  compose="$(compose_file_efectivo)" || return 1
  [ -n "$compose" ] || compose="docker-compose.yml:$DEPLOY_PROD_COMPOSE"
  case ":$compose:" in
    *":$overlay:"*) ;;
    *) compose="$compose:$overlay" ;;
  esac
  temporal="$(mktemp "$SHIFTY_DIR/.env.XXXXXX")" || return 1
  if [ -n "$nginx_ref" ]; then
    awk '!/^(BACKEND_IMAGE_REF|FRONTEND_IMAGE_REF|NGINX_IMAGE_REF|COMPOSE_FILE)=/' "$archivo" >"$temporal" || {
      rm -f -- "$temporal"
      return 1
    }
  else
    awk '!/^(BACKEND_IMAGE_REF|FRONTEND_IMAGE_REF|COMPOSE_FILE)=/' "$archivo" >"$temporal" || {
      rm -f -- "$temporal"
      return 1
    }
  fi
  if ! printf 'BACKEND_IMAGE_REF=%s\nFRONTEND_IMAGE_REF=%s\n' \
    "$BACKEND_IMAGE_REF" "$FRONTEND_IMAGE_REF" >>"$temporal"; then
    rm -f -- "$temporal"
    return 1
  fi
  if [ -n "$nginx_ref" ] && ! printf 'NGINX_IMAGE_REF=%s\n' "$nginx_ref" >>"$temporal"; then
    rm -f -- "$temporal"
    return 1
  fi
  if ! printf 'COMPOSE_FILE=%s\n' "$compose" >>"$temporal"; then
    rm -f -- "$temporal"
    return 1
  fi
  modo="$(stat -c '%a' -- "$archivo" 2>/dev/null || printf '600')"
  chmod "$modo" "$temporal" || { rm -f -- "$temporal"; return 1; }
  if mv -fT -- "$temporal" "$archivo"; then return 0; fi
  rm -f -- "$temporal"
  return 1
}

compose_service_image() {
  local service="$1"
  # `config --images` includes depends_on images, with no service-order contract.
  docker compose config --format json |
    python3 -c '
import json
import sys

service = sys.argv[1]
try:
    image = json.load(sys.stdin)["services"][service]["image"]
except (KeyError, TypeError, json.JSONDecodeError):
    raise SystemExit(1)
if not isinstance(image, str) or not image:
    raise SystemExit(1)
sys.stdout.write(image + "\n")
' "$service"
}

compose_asset_store_source() {
  docker compose config --format json |
    python3 -c '
import json
import sys

try:
    volumes = json.load(sys.stdin)["services"]["nginx"].get("volumes", [])
except (KeyError, TypeError, json.JSONDecodeError):
    raise SystemExit(1)
matches = [volume for volume in volumes if
           isinstance(volume, dict) and
           volume.get("type") == "bind" and
           volume.get("target") == "/var/www/shifty-assets"]
if len(matches) != 1 or not isinstance(matches[0].get("source"), str):
    raise SystemExit(1)
sys.stdout.write(matches[0]["source"] + "\n")
'
}

# The retention edge is one paired configuration: the Compose label/mount and
# the Nginx marker/direct route must either all be present or all be absent.
# Absence is a known legacy mode only when neither side declares retention.
modo_borde_config() {
  local compose_file="$DEPLOY_PROD_COMPOSE"
  local compose_marker=0 compose_mount=0 compose_read_only=0
  local nginx_marker=0 nginx_route=0 nginx_alias=0
  if [[ "$compose_file" != /* ]]; then compose_file="$SHIFTY_DIR/$compose_file"; fi
  if [ ! -f "$compose_file" ] || [ -L "$compose_file" ]; then
    EDGE_MODE_ERROR="no se puede leer la configuracion de Compose del borde: $compose_file"
    return 1
  fi
  grep -Fq 'com.shifty.edge-mode: retention-v1' "$compose_file" && compose_marker=1
  grep -Fq "target: $DEPLOY_EDGE_ASSET_TARGET" "$compose_file" && compose_mount=1
  grep -Fq 'read_only: true' "$compose_file" && compose_read_only=1
  # shellcheck disable=SC2086
  grep -Fq '# SHI_FTY_ASSETS_RETENTION_V1' $DEPLOY_EDGE_CONF_FILES && nginx_marker=1
  # shellcheck disable=SC2086
  grep -Fq 'location ^~ /assets/' $DEPLOY_EDGE_CONF_FILES && nginx_route=1
  # shellcheck disable=SC2086
  grep -Fq "alias $DEPLOY_EDGE_ASSET_TARGET/assets/;" $DEPLOY_EDGE_CONF_FILES && nginx_alias=1

  if [ "$compose_marker" = 1 ] && [ "$compose_mount" = 1 ] &&
    [ "$compose_read_only" = 1 ] && [ "$nginx_marker" = 1 ] &&
    [ "$nginx_route" = 1 ] && [ "$nginx_alias" = 1 ]; then
    EDGE_DESIRED_MODE=retention-v1
    return 0
  fi
  if [ "$compose_marker" = 0 ] && [ "$compose_mount" = 0 ] &&
    [ "$nginx_marker" = 0 ] && [ "$nginx_alias" = 0 ]; then
    EDGE_DESIRED_MODE=legacy-v1
    return 0
  fi
  EDGE_MODE_ERROR="pareja Nginx/Compose del borde incompleta o inconsistente"
  return 1
}

modo_borde_runtime() {
  local ids id info expected_store mount_details runtime_source runtime_read_only
  EDGE_RUNTIME_ASSET_SOURCE=""
  EDGE_RUNTIME_SOURCE_MISMATCH=0
  EDGE_CONFIG_STORE_MISMATCH=0
  expected_store="$(realpath -m -- "${ASSET_STORE_PATH:-/var/lib/shifty/release-assets}")" || {
    EDGE_MODE_ERROR="no se pudo normalizar ASSET_STORE_PATH"
    return 1
  }
  if [ "$EDGE_DESIRED_MODE" = retention-v1 ]; then
    local compose_store
    compose_store="$(compose_asset_store_source)" || {
      EDGE_MODE_ERROR="no se pudo resolver el bind del asset store desde Compose"
      EDGE_CONFIG_STORE_MISMATCH=1
      return 1
    }
    if [ "$compose_store" != "$expected_store" ]; then
      EDGE_MODE_ERROR="ASSET_STORE_PATH de los scripts no coincide con el bind efectivo de Compose; configure la misma ruta en /etc/shifty/ops.env"
      EDGE_CONFIG_STORE_MISMATCH=1
      return 1
    fi
  fi
  EDGE_CONFIGURED_ASSET_SOURCE="$expected_store"
  if ! ids="$(docker compose ps -q "$DEPLOY_EDGE_SERVICE")"; then
    EDGE_MODE_ERROR="no se pudo inspeccionar el contenedor del borde"
    return 1
  fi
  if [ -z "$ids" ]; then
    EDGE_RUNTIME_MODE=none
    return 0
  fi
  mapfile -t ids <<<"$ids"
  if [ "${#ids[@]}" != 1 ] || [ -z "${ids[0]}" ]; then
    EDGE_RUNTIME_MODE=inconsistent
    return 0
  fi
  info="$(docker inspect -f '{{if eq (index .Config.Labels "com.shifty.edge-mode") "retention-v1"}}retention-v1{{end}}|{{range .Mounts}}{{if eq .Destination "/var/www/shifty-assets"}}mounted:{{.Source}}:{{.RW}}{{end}}{{end}}' "${ids[0]}")" || {
    EDGE_MODE_ERROR="no se pudo verificar el label y el montaje efectivo del borde"
    return 1
  }
  case "$info" in
    '|') EDGE_RUNTIME_MODE=legacy-v1 ;;
    retention-v1\|mounted:*)
      mount_details="${info#retention-v1|mounted:}"
      runtime_read_only="${mount_details##*:}"
      runtime_source="${mount_details%:*}"
      EDGE_RUNTIME_ASSET_SOURCE="$runtime_source"
      if [ "$runtime_read_only" != false ]; then
        EDGE_RUNTIME_MODE=inconsistent
      elif [ "$runtime_source" = "$expected_store" ]; then
        EDGE_RUNTIME_MODE=retention-v1
      else
        EDGE_RUNTIME_MODE=inconsistent
        EDGE_RUNTIME_SOURCE_MISMATCH=1
      fi ;;
    *) EDGE_RUNTIME_MODE=inconsistent ;;
  esac
}

verificar_assets_store_borde() {
  local store="$1" manifest release marker app_release asset_release hay_manifests=0
  local engine="$SHIFTY_DIR/scripts/release-assets.sh"
  if [ ! -d "$store" ]; then
    EDGE_MODE_ERROR="el asset store configurado no existe: $store"
    return 1
  fi
  for manifest in "$store"/.manifests/*.manifest "$store"/.manifests/.*.manifest; do
    [ -f "$manifest" ] || continue
    [ ! -L "$manifest" ] || { EDGE_MODE_ERROR="manifest symlink rechazado en el asset store"; return 1; }
    hay_manifests=1
    release="${manifest##*/}"
    release="${release%.manifest}"
    if ! bash "$engine" verify "$store" "$release" >/dev/null 2>&1; then
      EDGE_MODE_ERROR="el asset store configurado no verifica el manifest $release"
      return 1
    fi
  done
  for marker in current previous; do
    app_release="$(head -n 1 "$estado_dir/$marker" 2>/dev/null || true)"
    asset_release="$(head -n 1 "$estado_dir/frontend-$marker" 2>/dev/null || true)"
    if [ -n "$app_release" ] && [ -z "$asset_release" ]; then
      EDGE_MODE_ERROR="falta .deploy/frontend-$marker; no se cambiará el asset store"
      return 1
    fi
    if [ -n "$asset_release" ] && [ ! -f "$store/.manifests/$asset_release.manifest" ]; then
      EDGE_MODE_ERROR="el asset store configurado no contiene el manifest activo $asset_release"
      return 1
    fi
  done
  if [ "$hay_manifests" = 0 ] &&
    { [ -e "$estado_dir/current" ] || [ -e "$estado_dir/previous" ]; }; then
    EDGE_MODE_ERROR="el asset store no tiene manifests aunque hay releases aplicados"
    return 1
  fi
}

verificar_migracion_assets_borde() {
  local source_store="$1" target_store="$2" manifest target_manifest release
  if [ -z "$source_store" ] || [ ! -d "$source_store" ]; then
    EDGE_MODE_ERROR="no se puede leer el asset store que usa el borde actual"
    return 1
  fi
  verificar_assets_store_borde "$source_store" || return 1
  [ -d "$target_store" ] || {
    EDGE_MODE_ERROR="ASSET_STORE_PATH nuevo no existe; copie y verifique el asset store completo antes de cambiar el borde"
    return 1
  }
  for manifest in "$source_store"/.manifests/*.manifest "$source_store"/.manifests/.*.manifest; do
    [ -f "$manifest" ] || continue
    release="${manifest##*/}"
    release="${release%.manifest}"
    target_manifest="$target_store/.manifests/$release.manifest"
    if [ ! -f "$target_manifest" ] || [ -L "$target_manifest" ] ||
      ! cmp -s -- "$manifest" "$target_manifest"; then
      EDGE_MODE_ERROR="el asset store nuevo no conserva el manifest $release; se mantiene el borde actual"
      return 1
    fi
  done
  verificar_assets_store_borde "$target_store" || {
    EDGE_MODE_ERROR="el asset store nuevo no verifica; se mantiene el borde actual ($EDGE_MODE_ERROR)"
    return 1
  }
}

hash_borde_config() {
  # shellcheck disable=SC2086
  cat $DEPLOY_EDGE_CONF_FILES | sha256sum | cut -d' ' -f1
}

verificar_borde_operativo() {
  local deseado runtime huella aplicada modo_aplicado hay_estado_app=0 marcador
  modo_borde_config || return 1
  deseado="$EDGE_DESIRED_MODE"
  modo_borde_runtime || return 1
  runtime="$EDGE_RUNTIME_MODE"
  huella="$(hash_borde_config)" || {
    EDGE_MODE_ERROR="no se pudo calcular la huella de la configuracion Nginx"
    return 1
  }
  aplicada="$(head -n 1 "$estado_dir/edge-conf.sha256" 2>/dev/null || true)"
  modo_aplicado="$(head -n 1 "$estado_dir/edge-mode" 2>/dev/null || true)"

  # A first deploy can follow the documented raw Compose bootstrap, which may
  # leave a valid edge running before deploy.sh has recorded its fingerprint.
  # Admit only an empty application/edge state, and only a live edge matching
  # the complete desired pair. Any prior marker makes the missing state stale.
  for marcador in current previous current-release previous-release frontend-current frontend-previous; do
    [ ! -e "$estado_dir/$marcador" ] || hay_estado_app=1
  done
  if [ "$hay_estado_app" = 0 ] &&
    [ ! -e "$estado_dir/edge-conf.sha256" ] &&
    [ ! -e "$estado_dir/edge-mode" ]; then
    if [ "$runtime" = none ]; then return 0; fi
    if { [ "$runtime" = legacy-v1 ] || [ "$runtime" = retention-v1 ]; } &&
      [ "$deseado" = "$runtime" ]; then
      return 0
    fi
  fi
  if [ "$deseado" = "$runtime" ] && [ "$huella" = "$aplicada" ]; then
    case "$deseado:$modo_aplicado" in
      legacy-v1:|legacy-v1:legacy-v1|retention-v1:retention-v1) return 0 ;;
    esac
  fi
  EDGE_MODE_ERROR="estado del borde no aplicado o inconsistente (deseado=$deseado, activo=$runtime, modo=$modo_aplicado, huella=$aplicada/$huella); ejecutar scripts/deploy.sh edge antes de deploy o rollback"
  return 1
}

# --- utilidades -------------------------------------------------------------

tomar_lock() {
  mkdir -p "$estado_dir"
  if ! mkdir "$lock" 2>/dev/null; then
    die "hay otro deploy en curso (lock $lock). Si no lo hay, borrar el directorio a mano."
  fi
  trap 'rm -rf -- "$lock"' EXIT
}

version_en_curso() {
  if [ -s "$estado_dir/current" ]; then
    head -n 1 "$estado_dir/current"
    return
  fi
  # Primer deploy con este script: solo un tag puede aportar el source SHA.
  local id imagen
  id="$(docker compose ps -q "$DEPLOY_BACKEND_SERVICE" | head -n 1)" || return 1
  [ -n "$id" ] || return 0
  imagen="$(docker inspect -f '{{.Config.Image}}' "$id")" || return 1
  case "$imagen" in
    *@sha256:*)
      log "deploy: la imagen activa esta fijada por digest, pero .deploy/current no existe; no se inferira el source SHA ni se guardara un rollback target sin verificar"
      return 0 ;;
    *:*) printf '%s\n' "${imagen##*:}" ;;
  esac
}

# Publish one complete marker or leave the previous contents in place.
escribir_marcador() {
  local destino="$estado_dir/$1" temporal
  temporal="$(mktemp "$destino.XXXXXX")" || return 1
  if printf '%s\n' "$2" >"$temporal" && mv -fT -- "$temporal" "$destino"; then
    return 0
  fi
  rm -f -- "$temporal"
  return 1
}

version_mayor_o_igual() {
  [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n 1)" = "$2" ]
}

# --- preflight --------------------------------------------------------------

# COMPOSE_FILE del entorno (gana, como en compose) o del .env del clon.
compose_file_efectivo() {
  if [ -n "${COMPOSE_FILE:-}" ]; then
    printf '%s\n' "$COMPOSE_FILE"
    return
  fi
  sed -n 's/^[[:space:]]*COMPOSE_FILE[[:space:]]*=[[:space:]]*//p' .env 2>/dev/null |
    tail -n 1 | tr -d '"'"'"'\r'
}

# Quality (quality.yml) tiene que haber pasado en un push a main para ESTE sha.
# build-images.yml solo publica despues de eso, salvo a mano
# (`workflow_dispatch`), que construye cualquier rama: sin esta pregunta, una
# imagen de un commit en rojo o de una rama sin mergear se podia desplegar.
# Con el repo privado la API contesta 404 sin token: DEPLOY_GITHUB_TOKEN
# (opcional, en /etc/shifty/ops.env; PAT fine-grained con solo "Actions: read"
# sobre este repo) va como `Authorization: Bearer` POR STDIN (`curl -K -`),
# nunca en argv, que cualquier usuario del host ve en `ps`. Sin token, la
# consulta anonima de siempre (60 por hora por IP, solo con repo publico).
# Falla cerrada: si GitHub no contesta, el deploy espera o se saltea a
# conciencia con DEPLOY_SKIP_QUALITY_CHECK=1.
quality_verde() {
  local version="${APP_VERSION:-}"
  # Va a una URL: solo lo que admite un tag de imagen.
  case "$version" in
    '' | *[!A-Za-z0-9_.-]*) die "preflight: APP_VERSION invalida (${version:-vacia}): tiene que ser el sha del commit" ;;
  esac
  if [ "$DEPLOY_SKIP_QUALITY_CHECK" = 1 ]; then
    alert "deploy: $version se despliega SIN verificar Quality (DEPLOY_SKIP_QUALITY_CHECK=1)" \
      "Solo para staging con una imagen de rama. En produccion, desplegar un sha de main con Quality verde."
    return 0
  fi
  local token="${DEPLOY_GITHUB_TOKEN:-}"
  # Va entre comillas en una linea de configuracion de curl: un caracter
  # fuera de los de un token de GitHub podria inyectar otra opcion. El
  # mensaje no lo repite.
  case "$token" in
    *[!A-Za-z0-9_]*) die "preflight: DEPLOY_GITHUB_TOKEN tiene caracteres que un token de GitHub no tiene (solo letras, digitos y _)" ;;
  esac
  local url respuesta
  # Sin `status=success` (ni `branch`/`event`): esos filtros salen de un indice
  # de GitHub que puede atrasarse horas. El 2026-11-23 la corrida 45080249904
  # (completed/success desde las 23:07 UTC) no aparecia con `status=success`
  # 4 h despues y el preflight frenaba un sha verde. Se piden todas las
  # corridas del sha y la identidad y el resultado se verifican aca.
  url="https://api.github.com/repos/$DEPLOY_GITHUB_REPO/actions/workflows/$DEPLOY_QUALITY_WORKFLOW/runs?head_sha=$version&exclude_pull_requests=true&per_page=100"
  if [ -n "$token" ]; then
    # printf es un builtin: el token no pasa por argv de ningun proceso.
    respuesta="$(printf 'header = "Authorization: Bearer %s"\n' "$token" |
      curl -fsS -m 15 -H 'Accept: application/vnd.github+json' -K - "$url")" ||
      die "preflight: no pude preguntarle a GitHub si Quality paso para $version (con DEPLOY_GITHUB_TOKEN: vencido o sin \"Actions: read\" sobre $DEPLOY_GITHUB_REPO?); reintentar, o DEPLOY_SKIP_QUALITY_CHECK=1 si se verifico a mano en Actions"
  elif ! respuesta="$(curl -fsS -m 15 -H 'Accept: application/vnd.github+json' "$url")"; then
    die "preflight: no pude preguntarle a GitHub si Quality paso para $version (repo privado sin DEPLOY_GITHUB_TOKEN?); reintentar, o DEPLOY_SKIP_QUALITY_CHECK=1 si se verifico a mano en Actions"
  fi
  local leidas total vistas
  leidas="$(printf '%s\n' "$respuesta" | corridas_de_quality)"
  total="$(printf '%s\n' "$leidas" | sed -n 's/^total \([0-9][0-9]*\)$/\1/p')"
  vistas="$(printf '%s\n' "$leidas" | sed -n 's/^vistas \([0-9][0-9]*\)$/\1/p')"
  if [ -z "$total" ] || [ -z "$vistas" ]; then
    die "preflight: respuesta inesperada de GitHub al buscar Quality para $version: ${respuesta:0:200}"
  fi
  # Mas corridas que las de una pagina: la ultima podria no estar entre las
  # vistas. No pasa con un sha (una corrida por push y sus reintentos).
  if [ "$total" -gt "$vistas" ]; then
    die "preflight: GitHub tiene $total corridas de Quality para $version y solo se leyeron $vistas; ver Actions > Quality"
  fi
  # La corrida de Quality (path exacto) de un push a main para ESTE sha (igual
  # caracter a caracter: GitHub da el sha completo de 40, asi que un sha corto
  # nunca coincide). Si hay varias, decide la mas nueva (id mayor): una verde
  # vieja no tapa una corrida posterior roja o en curso.
  local tipo id path sha rama evento estado conclusion
  local mejor=0 mejor_estado='' mejor_conclusion=''
  while IFS=$'\t' read -r tipo id path sha rama evento estado conclusion; do
    [ "$tipo" = corrida ] || continue
    [ "$path" = ".github/workflows/$DEPLOY_QUALITY_WORKFLOW" ] || continue
    [ "$sha" = "$version" ] || continue
    [ "$rama" = main ] || continue
    [ "$evento" = push ] || continue
    case "$id" in '' | *[!0-9]*) continue ;; esac
    if [ "$id" -gt "$mejor" ]; then
      mejor="$id" mejor_estado="$estado" mejor_conclusion="$conclusion"
    fi
  done <<<"$leidas"
  if [ "$mejor" = 0 ]; then
    die "preflight: Quality no paso en main para $version (no hay una corrida de un push a main para ese sha completo de 40 caracteres); ver Actions > Quality"
  fi
  if [ "$mejor_estado" != completed ] || [ "$mejor_conclusion" != success ]; then
    die "preflight: Quality no paso en main para $version: la corrida $mejor esta $mejor_estado/$mejor_conclusion; ver Actions > Quality"
  fi
  log "preflight: Quality verde en main para $version (corrida $mejor)"
}

# Lee la respuesta de GitHub (`.../runs`) por stdin e imprime:
#   total <total_count>
#   vistas <objetos de workflow_runs leidos>
#   corrida<TAB>id<TAB>path<TAB>head_sha<TAB>head_branch<TAB>event<TAB>status<TAB>conclusion
# Solo los campos directos de cada corrida: los anidados (repository.name,
# head_commit.message...) no se confunden con los de la corrida. Un campo que
# falta o viene vacio sale como `-`. Sin jq ni python3 garantizados en el host, awk (mawk en
# Ubuntu) recorre el JSON caracter a caracter respetando strings y escapes.
# Un JSON mal formado (llaves sin cerrar, string cortado, una coma de mas)
# imprime solo `error`, y quality_verde falla cerrada.
corridas_de_quality() {
  awk '
    function valor() {
      if (d == 0) { if (raiz) err = 1; raiz = 1; return }
      if (ty[d] == "{") { if (st[d] != "valor") err = 1 }
      else if (st[d] != "primero" && st[d] != "valor") err = 1
      st[d] = "coma"
    }
    function abrir(t) {
      if (d == 0 && t != "{") err = 1
      valor()
      if (d == 1 && t == "[" && k[1] == "workflow_runs") runs = 2
      d++
      ty[d] = t; st[d] = "primero"; k[d] = ""
      if (d == runs + 1 && t == "{") { split("", campo); vistas++ }
    }
    function cerrar(t) {
      if (d == 0 || (t == "}" && ty[d] != "{") || (t == "]" && ty[d] != "[") ||
          (st[d] != "primero" && st[d] != "coma")) { err = 1; return }
      if (d == runs + 1 && ty[d] == "{") {
        printf "corrida\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n", f("id"), f("path"),
          f("head_sha"), f("head_branch"), f("event"), f("status"), f("conclusion")
      }
      if (d == runs) runs = -10
      d--
    }
    # Nunca vacio: `read` con IFS de tabulador junta dos tabuladores seguidos.
    function f(nombre) { return (nombre in campo && campo[nombre] != "") ? campo[nombre] : "-" }
    function escalar(v, es_string) {
      if (d > 0 && ty[d] == "{" && (st[d] == "primero" || st[d] == "clave")) {
        if (!es_string) { err = 1; return }
        k[d] = v; st[d] = "dos_puntos"; return
      }
      valor()
      if (d == 1 && k[1] == "total_count" && !es_string) total = v
      if (d == runs + 1) campo[k[d]] = v
    }
    { buf = buf $0 "\n" }
    END {
      runs = -10; n = length(buf)
      for (i = 1; i <= n && !err; i++) {
        c = substr(buf, i, 1)
        if (c == "\"") {
          s = ""; i++
          while (i <= n && (c = substr(buf, i, 1)) != "\"") {
            if (c == "\\") { s = s c substr(buf, i + 1, 1); i += 2 }
            else { s = s c; i++ }
          }
          if (i > n) { err = 1; break }
          escalar(s, 1)
        } else if (c == "{" || c == "[") abrir(c)
        else if (c == "}" || c == "]") cerrar(c)
        else if (c == ":") {
          if (d == 0 || ty[d] != "{" || st[d] != "dos_puntos") err = 1
          else st[d] = "valor"
        } else if (c == ",") {
          if (d == 0 || st[d] != "coma") err = 1
          else st[d] = (ty[d] == "{") ? "clave" : "valor"
        } else if (c != " " && c != "\t" && c != "\r" && c != "\n") {
          s = ""
          while (i <= n && substr(buf, i, 1) ~ /[A-Za-z0-9.+-]/) { s = s substr(buf, i, 1); i++ }
          i--
          if (s !~ /^(true|false|null|-?[0-9]+([.][0-9]+)?([eE][+-]?[0-9]+)?)$/) err = 1
          else escalar(s, 0)
        }
      }
      if (err || d != 0 || !raiz || total !~ /^[0-9]+$/) { print "error"; exit }
      print "total " total
      print "vistas " (vistas + 0)
    }
  '
}

preflight() {
  local completo="$1"

  # El volumen pg_backups es un bind (docker-compose.prod.yml): si el
  # directorio del host no existe, `db` no puede recrearse.
  # mkdir + chmod aparte: si el chmod no se puede (otro dueno), el directorio
  # igual sirve y se avisa, en vez de frenar el deploy. 0750: el deploy corre
  # como `deploy` y lee last-success (docs/DEPLOY_RUNBOOK.md §1).
  if [ ! -d "$BACKUP_DIR" ]; then
    if ! mkdir -p "$BACKUP_DIR"; then
      log "ERROR: preflight: no se pudo crear $BACKUP_DIR (crearlo como root: install -d -o root -g deploy -m 0750 $BACKUP_DIR)"
      return 1
    fi
    chmod 0750 "$BACKUP_DIR" 2>/dev/null || log "preflight: no pude dejar $BACKUP_DIR en 0750"
    log "preflight: cree $BACKUP_DIR"
  fi

  local archivos
  archivos="$(compose_file_efectivo)" || archivos=""
  case ":$archivos:" in
    *":$DEPLOY_PROD_COMPOSE:"* | *"/$DEPLOY_PROD_COMPOSE:"*) ;;
    *)
      log "ERROR: preflight: COMPOSE_FILE (${archivos:-vacio}) no incluye $DEPLOY_PROD_COMPOSE; fijarlo en el .env del servidor (docs/DEPLOY_RUNBOOK.md §1)"
      return 1 ;;
  esac

  local version
  version="$(docker compose version --short 2>/dev/null || true)"
  version="${version#v}"
  if [ -z "$version" ] || ! version_mayor_o_igual "$version" "$DEPLOY_MIN_COMPOSE"; then
    log "ERROR: preflight: Docker Compose ${version:-?} < 2.24: no entiende \`!reset\` y publicaria los puertos internos (docs/RELEASE_CHECKLIST.md)"
    return 1
  fi
  if ! docker compose config -q; then
    log "ERROR: preflight: docker compose config no valida (COMPOSE_FILE en el .env del servidor?)"
    return 1
  fi

  local servicios s
  if ! servicios="$(docker compose config --services | tr '\n' ' ')"; then
    log "ERROR: preflight: no se pudieron listar los servicios de docker compose"
    return 1
  fi
  servicios=" $servicios "
  for s in $DEPLOY_SERVICES; do
    case "$servicios" in
      *" $s "*) ;;
      *)
        log "ERROR: preflight: el servicio $s no existe en el compose; ajustar DEPLOY_SERVICES"
        return 1 ;;
    esac
  done
  local base
  if ! base="$(docker compose ps -q db)" || [ -z "$base" ]; then
    log "ERROR: preflight: no se pudo confirmar que db esta corriendo; revisar docker compose ps -q db"
    return 1
  fi
  if [ -z "$DEPLOY_HEALTH_URL" ]; then
    log "ERROR: preflight: falta DOMAIN (o DEPLOY_HEALTH_URL) para la compuerta"
    return 1
  fi

  [ "$completo" = 1 ] || return 0

  local uso
  uso="$(disk_use_percent "$SHIFTY_DIR")"
  if [ "${uso:-100}" -ge "$DEPLOY_DISK_MAX_PERCENT" ]; then
    die "preflight: disco al ${uso} % (maximo $DEPLOY_DISK_MAX_PERCENT %); un pull puede llenarlo"
  fi

  if [ "$DEPLOY_SKIP_BACKUP_CHECK" != 1 ]; then
    local registro="$BACKUP_DIR/last-success" ultimo
    ultimo="$(awk 'NR == 1 { print $1 }' "$registro" 2>/dev/null || true)"
    case "$ultimo" in
      '' | *[!0-9]*) die "preflight: no hay backup exitoso registrado en $registro (scripts/backup.sh)" ;;
    esac
    if [ $(($(date +%s) - ultimo)) -ge $((DEPLOY_BACKUP_MAX_AGE_HOURS * 3600)) ]; then
      die "preflight: el ultimo backup exitoso tiene mas de ${DEPLOY_BACKUP_MAX_AGE_HOURS} h; correr scripts/backup.sh antes de migrar"
    fi
  fi
  quality_verde
  log "preflight: ok (compose $version, disco ${uso} %)"
}

# --- pasos ------------------------------------------------------------------

# Sin --no-build: `compose run` no lo tiene (solo `up`/`create`; Compose
# 5.5.1 frena con "unknown flag", 2026-10-02) y `--pull never` existe recien
# desde 2.33, por encima de DEPLOY_MIN_COMPOSE. Igual no construye ni baja
# nada: la vista de produccion no tiene `build` (`build: !reset null`,
# test_produccion_no_construye_ninguna_imagen) y `imagenes_locales` ya
# verifico que la imagen de la version esta en el host.
migrar() {
  log "migrando a head con el codigo viejo sirviendo"
  docker compose run --rm --no-deps -T "$DEPLOY_BACKEND_SERVICE" alembic upgrade head
}

# Las funciones de pasos devuelven su error con `|| return 1` explicito: se
# llaman dentro de `if` y `&&`, donde bash apaga `set -e` para todo su cuerpo.
recargar_nginx() {
  docker compose exec -T nginx nginx -t || return 1
  docker compose exec -T nginx nginx -s reload || return 1
}

# Replicas nuevas al lado de las viejas; las viejas se bajan solo cuando las
# nuevas estan sanas. Verificado con Compose v5.5: `--no-recreate --scale`
# crea las que faltan con la configuracion nueva y deja las existentes.
# Uso: servicio_gradual <servicio> <replicas nuevas>. El servicio no puede
# fijar container_name (un nombre fijo impide una segunda replica).
# Return 1 when the old replicas were not touched, 2 when state is uncertain.
servicio_gradual() {
  local servicio="$1" replicas="$2"
  if [ "$DEPLOY_ROLLING" != 1 ]; then
    log "$servicio: recreacion directa (DEPLOY_ROLLING=0): 5-10 s de 502"
    if ! docker compose up -d --no-deps --no-build --remove-orphans --wait --wait-timeout "$DEPLOY_WAIT_TIMEOUT" "$servicio"; then
      causa_servicio="fallo la recreacion directa de $servicio"
      return 2
    fi
    return 0
  fi

  local viejas=() detenidas=() todas=() nuevas=() id salida activas
  # Existing stopped containers can also be started by --no-recreate; never
  # count them as newly created replicas of the requested release.
  if ! salida="$(docker compose ps -aq "$servicio")"; then
    causa_servicio="docker compose ps -aq $servicio fallo antes de crear replicas"
    return 1
  fi
  if [ -n "$salida" ]; then
    mapfile -t viejas <<<"$salida"
    if ! activas="$(docker compose ps -q "$servicio")"; then
      causa_servicio="docker compose ps -q $servicio fallo antes de crear replicas"
      return 1
    fi
    for id in "${viejas[@]}"; do
      case " ${activas//$'\n'/ } " in *" $id "*) ;; *) detenidas+=("$id") ;; esac
    done
  fi
  local total=$((${#viejas[@]} + replicas))
  log "$servicio: ${#viejas[@]} replicas viejas, levanto $replicas nuevas"

  local fallo=0
  docker compose up -d --no-deps --no-build --remove-orphans --no-recreate --wait --wait-timeout "$DEPLOY_WAIT_TIMEOUT" \
    --scale "$servicio=$total" "$servicio" || fallo=1

  if ! salida="$(docker compose ps -aq "$servicio")"; then
    causa_servicio="docker compose ps -aq $servicio fallo despues de crear replicas"
    return 2
  fi
  if [ -n "$salida" ]; then
    mapfile -t todas <<<"$salida"
  fi
  for id in "${todas[@]}"; do
    case " ${viejas[*]} " in *" $id "*) ;; *) nuevas+=("$id") ;; esac
  done

  if [ "$fallo" = 1 ]; then
    if [ "${#nuevas[@]}" -gt 0 ]; then
      if ! docker rm -f "${nuevas[@]}" >/dev/null; then
        causa_servicio="no se pudieron quitar las replicas nuevas de $servicio (docker rm -f)"
        return 2
      fi
    fi
    # Compose may have restarted old containers despite --no-recreate.
    if [ "${#detenidas[@]}" -gt 0 ] &&
      ! docker stop -t "$DEPLOY_STOP_TIMEOUT" "${detenidas[@]}" >/dev/null; then
      causa_servicio="no se pudo restaurar el estado previo de las replicas detenidas de $servicio (docker stop)"
      return 2
    fi
    causa_servicio="el $servicio nuevo no quedo sano"
    log "$servicio: fallo la creacion o la espera de salud (${DEPLOY_WAIT_TIMEOUT} s); se descartaron las replicas nuevas y se conservo el estado previo de las viejas"
    log "$servicio: si el error dice container_name, el servicio no se puede escalar (DEPLOY_ROLLING=0)"
    return 1
  fi
  if [ "${#nuevas[@]}" -ne "$replicas" ]; then
    causa_servicio="$servicio: se esperaban $replicas replicas nuevas y se vieron ${#nuevas[@]}"
    return 2
  fi

  # nginx re-resuelve el servicio solo (`server backend:8000 resolve`,
  # `server frontend:3000 resolve` + `resolver 127.0.0.11 valid=5s`,
  # nginx/nginx.prod.conf): se espera que aprenda las IPs nuevas antes de
  # bajar las viejas. Un request que todavia va a una vieja que se apaga falla
  # al conectar y nginx lo reintenta en otra replica (`proxy_next_upstream`
  # por defecto: error timeout). El reload del final es por si cambio la
  # imagen o la config de nginx.
  if ! sleep "$DEPLOY_DNS_SETTLE"; then
    causa_servicio="fallo la espera DNS antes de quitar las replicas viejas de $servicio"
    return 2
  fi
  if [ "${#viejas[@]}" -gt 0 ]; then
    if ! docker stop -t "$DEPLOY_STOP_TIMEOUT" "${viejas[@]}" >/dev/null; then
      causa_servicio="docker stop fallo al detener las replicas viejas de $servicio"
      return 2
    fi
    if ! docker rm "${viejas[@]}" >/dev/null; then
      causa_servicio="docker rm fallo al quitar las replicas viejas de $servicio"
      return 2
    fi
  fi
  log "$servicio: ${#nuevas[@]} replicas nuevas sirviendo"
}

backend_gradual() {
  servicio_gradual "$DEPLOY_BACKEND_SERVICE" "$DEPLOY_BACKEND_REPLICAS"
}

# Solo si el frontend esta en DEPLOY_SERVICES (un staging sin SPA lo saca).
# Propagates the rollout error; an edge reload failure is also state-changing.
frontend_gradual() {
  case " $DEPLOY_SERVICES " in
    *" $DEPLOY_FRONTEND_SERVICE "*) ;;
    *) return 0 ;;
  esac
  servicio_gradual "$DEPLOY_FRONTEND_SERVICE" "$DEPLOY_FRONTEND_REPLICAS" || return $?
  # Revision del PR #188: borrada la replica vieja, nginx la sigue teniendo
  # como peer hasta re-resolver (valid=5s) y la mitad de las conexiones nuevas
  # iban a una IP que ya no existe. El reload re-resuelve `frontend` en el
  # momento; proxy_connect_timeout 2s (nginx.prod.conf) cubre los requests
  # que lleguen antes.
  if ! recargar_nginx; then
    causa_servicio="el borde no recargo despues de renovar el frontend"
    log "$DEPLOY_FRONTEND_SERVICE: nginx -t o reload fallo despues de bajar la replica vieja"
    return 2
  fi
}

resto_de_la_app() {
  local resto=() s
  for s in $DEPLOY_SERVICES; do
    [ "$s" = "$DEPLOY_BACKEND_SERVICE" ] || [ "$s" = "$DEPLOY_FRONTEND_SERVICE" ] || resto+=("$s")
  done
  [ "${#resto[@]}" -gt 0 ] || return 0
  docker compose up -d --no-deps --no-build --remove-orphans "${resto[@]}" || return 1
}

# Cada `imagen:tag` que va a correr tiene que estar local: sin esto, un pull
# a medias terminaba en un `up` que construia o que fallaba a mitad de camino.
imagenes_locales() {
  local imagen imagenes faltan=""
  # shellcheck disable=SC2086
  if ! imagenes="$(docker compose config --images $DEPLOY_SERVICES)" || [ -z "$imagenes" ]; then
    causa_imagenes="no se pudieron verificar las imagenes locales (docker compose config --images)"
    log "$causa_imagenes"
    return 1
  fi
  for imagen in $imagenes; do
    docker image inspect "$imagen" >/dev/null 2>&1 || faltan="$faltan $imagen"
  done
  if [ -n "$faltan" ]; then
    causa_imagenes="faltan imagenes locales:$faltan"
    log "$causa_imagenes"
    return 1
  fi
}

# --- compuerta --------------------------------------------------------------

# Las alarmas de RabbitMQ se leen con rabbitmq_sin_alarmas (lib/common.sh,
# compartida con el chequeo horario de scripts/checks.sh): cualquier salida
# que no sea la de "sin alarmas" de 3.13.7 cuenta como alarma y la compuerta
# falla cerrada.
compuerta() {
  local fallos=0 i url
  for ((i = 1; i <= DEPLOY_GATE_CHECKS; i++)); do
    for url in $DEPLOY_HEALTH_URL $DEPLOY_SMOKE_URLS; do
      if ! curl -fsS -o /dev/null -m 5 "$url"; then
        fallos=$((fallos + 1))
        log "compuerta: $url no respondio bien ($i/$DEPLOY_GATE_CHECKS)"
      fi
    done
    sleep "$DEPLOY_GATE_INTERVAL"
  done
  if [ "$fallos" -gt "$DEPLOY_GATE_MAX_FAILURES" ]; then
    log "compuerta: $fallos chequeos fallidos (maximo $DEPLOY_GATE_MAX_FAILURES)"
    return 1
  fi

  local ids enfermos
  if ! ids="$(docker compose ps -q | tr '\n' ' ')"; then
    log "compuerta: no se pudieron listar contenedores (docker compose ps -q)"
    return 1
  fi
  if [ -n "${ids// /}" ]; then
    # shellcheck disable=SC2086
    if ! enfermos="$(docker inspect -f '{{.Name}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' $ids |
      awk '$2 == "unhealthy" { sub("^/", "", $1); print $1 }' | tr '\n' ' ')"; then
      log "compuerta: no se pudo verificar la salud de los contenedores (docker inspect)"
      return 1
    fi
    if [ -n "${enfermos// /}" ]; then
      log "compuerta: contenedores unhealthy: $enfermos"
      return 1
    fi
  fi

  # Con la alarma de memoria o de disco activa, RabbitMQ bloquea a los
  # publicadores: el OTP y los jobs se quedan esperando aunque /ready conteste.
  local alarmas
  if ! alarmas="$(docker compose exec -T rabbitmq rabbitmq-diagnostics -q alarms --formatter json 2>&1)"; then
    log "compuerta: no se pudo consultar las alarmas de rabbitmq: $alarmas"
    return 1
  fi
  alarmas="$(printf '%s' "$alarmas" | tr -d '[:space:]')"
  if ! rabbitmq_sin_alarmas "$alarmas"; then
    log "compuerta: rabbitmq tiene alarmas activas (o una salida que no se entiende): $alarmas"
    return 1
  fi

  local lineas total errores
  lineas="$(docker compose logs --no-log-prefix --since "$DEPLOY_GATE_LOG_WINDOW" nginx 2>/dev/null || true)"
  total="$(printf '%s\n' "$lineas" | grep -c '"s":' || true)"
  errores="$(printf '%s\n' "$lineas" | grep -cE '"s":"?5[0-9]{2}' || true)"
  if [ "$errores" -ge "$DEPLOY_GATE_MIN_5XX" ] && [ $((errores * 1000)) -gt $((total * 5)) ]; then
    log "compuerta: 5xx $errores de $total en $DEPLOY_GATE_LOG_WINDOW (> 0,5 %)"
    return 1
  fi
  log "compuerta: ok ($fallos fallos sueltos, 5xx $errores/$total)"
}

# --- subcomandos ------------------------------------------------------------

# The caller owns the alert and provides the shell locals causa and estado.
# Status 1: old replicas untouched. Status 2: services or current may have changed.
aplicar_version() {
  local version="$1" causa_servicio="" codigo=0
  backend_gradual || codigo=$?
  if [ "$codigo" != 1 ]; then
    estado="No se actualizo .deploy/current; puede haber servicios de distintas versiones."
  fi
  if [ "$codigo" != 0 ]; then
    causa="$causa_servicio"
  elif ! frontend_gradual; then
    causa="$causa_servicio"
  elif ! resto_de_la_app; then
    causa="fallo la recreacion de los workers (docker compose up)"
  elif ! recargar_nginx; then
    causa="el borde no recargo (nginx -t o nginx -s reload)"
  elif ! escribir_marcador current "$version"; then
    causa="no se pudo escribir .deploy/current; revisar permisos y espacio en .deploy"
  elif [ -n "$release_tag" ] && ! escribir_marcador current-release "$release_tag"; then
    causa="no se pudo escribir .deploy/current-release; el SHA y la identidad exacta quedaron desalineados"
  elif [ -n "$frontend_asset_release_id" ] && ! escribir_marcador frontend-current "$frontend_asset_release_id"; then
    causa="no se pudo escribir .deploy/frontend-current; el frontend requiere reconciliar su identidad de assets"
  elif [ -n "$release_tag" ] && ! persistir_refs_compose; then
    causa="no se pudieron guardar las referencias exactas de imagen en .env; el estado requiere reparacion antes de usar Compose"
  else
    estado=".deploy/current registra $version, pero la salud de la version no fue confirmada."
    if compuerta; then
      return 0
    fi
    causa="fallo la compuerta"
  fi
  if [ "$codigo" = 1 ]; then
    return 1
  fi
  return 2
}

# Pull and apply the rollback target, without migrations or its own alerts.
desplegar_version() {
  local version="$1" causa_imagenes=""
  export APP_VERSION="$version"
  # shellcheck disable=SC2086
  docker compose pull $DEPLOY_SERVICES || log "rollback: pull fallo; sigo solo si las imagenes de $version estan locales"
  if ! imagenes_locales; then
    causa="$causa_imagenes"
    estado="$estado Revisar el acceso a GHCR y las imagenes del destino."
    return 2
  fi
  if [ -n "$release_tag" ]; then
    local backend_id frontend_id
    backend_id="$(docker image inspect -f '{{.Id}}' "$BACKEND_IMAGE_REF")" || {
      causa="no se pudo inspeccionar la imagen backend del release $release_tag"
      return 2
    }
    frontend_id="$(docker image inspect -f '{{.Id}}' "$FRONTEND_IMAGE_REF")" || {
      causa="no se pudo inspeccionar la imagen frontend del release $release_tag"
      return 2
    }
    if [ "$backend_id" != "$release_backend_image_id" ] || [ "$frontend_id" != "$release_frontend_image_id" ]; then
      causa="los digests de $release_tag ahora resuelven image IDs distintos a su registro local; no se tocaron servicios"
      return 2
    fi
    if ! verificar_assets_release "$frontend_asset_release_id" "$release_frontend_image_id" "$FRONTEND_IMAGE_REF"; then
      causa="$ASSET_ERROR"
      return 2
    fi
  fi
  aplicar_version "$version"
}

intentar_rollback() {
  local modo="$1" destino_release="${2:-}"
  # In manual mode, Compose needs the target before even running preflight.
  # Automatic rollback already has a target saved under the deploy's lock.
  if [ "$modo" = manual ]; then
    if ! destino="$(head -n 1 "$estado_dir/previous" 2>/dev/null)" || [ -z "$destino" ]; then
      causa="no hay version anterior legible en .deploy/previous"
      return 1
    fi
    destino_release="$(head -n 1 "$estado_dir/previous-release" 2>/dev/null || true)"
  fi
  case "$destino" in
    '' | *[!A-Za-z0-9_.-]*)
      causa="la version en .deploy/previous no es un tag valido"
      return 1 ;;
  esac
  if [ -n "$destino_release" ]; then
    leer_release_guardado "$destino_release" || { causa="$RELEASE_ERROR"; return 1; }
    if [ "$RELEASE_SOURCE_SHA" != "$destino" ]; then
      causa=".deploy/previous y .deploy/previous-release no corresponden; no se toco ningun servicio"
      return 1
    fi
  elif [[ "$destino" =~ ^[0-9a-f]{40}$ ]]; then
    causa="no hay un registro de imagen por digest para $destino; no se usara su tag SHA mutable"
    return 1
  else
    release_tag=""
    unset BACKEND_IMAGE_REF FRONTEND_IMAGE_REF NGINX_IMAGE_REF
  fi
  export APP_VERSION="$destino"
  if ! verificar_borde_operativo; then
    causa="$EDGE_MODE_ERROR"
    return 1
  fi
  if [ "$modo" = manual ] && ! preflight 0; then
    causa="fallo el preflight; revisar el error anterior antes de reintentar"
    return 1
  fi
  log "rollback a $destino (sin migrar)"
  desplegar_version "$destino" || return 2
}

cmd_rollback() {
  local destino="${2:-}" destino_release="${3:-}"
  local causa="" codigo=0
  local estado="No se modificaron los servicios ni los marcadores en este intento."
  intentar_rollback "$1" "$destino_release" || codigo=$?
  if [ "$codigo" = 0 ]; then
    log "rollback: ok, corre $destino"
    return 0
  fi
  if [ "$codigo" = 2 ]; then
    estado="$estado Intervenir a mano: APP_VERSION=$destino docker compose ps; APP_VERSION=$destino docker compose logs --tail 200 backend nginx."
  fi
  alert "deploy: el ROLLBACK ($1) fallo: $causa" "$estado"
  return "$codigo"
}

cmd_deploy() {
  [ -n "${APP_VERSION:-}" ] || die "falta APP_VERSION (el sha de la imagen construida por CI)"
  local nueva="$APP_VERSION"
  if [ -n "${DEPLOY_RELEASE_DESCRIPTOR:-}" ]; then
    leer_release "$DEPLOY_RELEASE_DESCRIPTOR" 0 || die "$RELEASE_ERROR"
    [ "$RELEASE_SOURCE_SHA" = "$nueva" ] || die "source_sha del release descriptor no coincide con APP_VERSION"
  elif [[ "$nueva" =~ ^[0-9a-f]{40}$ ]]; then
    die "deploy de un SHA completo requiere DEPLOY_RELEASE_DESCRIPTOR de build-images.yml; no se resolvera una etiqueta mutable"
  else
    release_tag=""
    unset BACKEND_IMAGE_REF FRONTEND_IMAGE_REF NGINX_IMAGE_REF
  fi
  tomar_lock
  verificar_borde_operativo || die "deploy: $EDGE_MODE_ERROR"
  preflight 1

  # Un redeploy del sha que ya corre (re-correr un deploy que salio bien) no
  # toca previous: pisarlo con ese mismo sha perdia el destino del rollback
  # (2026-10-12, produccion: previous paso de a203ee54 a 494f5072).
  local anterior redeploy=0 causa_imagenes="" anterior_release=""
  anterior="$(version_en_curso)" ||
    die "deploy: no se pudo identificar la version en curso; revisar .deploy/current y docker compose ps"
  if [[ "$anterior" =~ ^[0-9a-f]{40}$ ]] && [ ! -s "$estado_dir/current-release" ]; then
    bootstrap_release_anterior "$anterior" || die "deploy: no se pudo fijar el release en curso antes de cambiar servicios: $BOOTSTRAP_ERROR"
  fi
  anterior_release="$(head -n 1 "$estado_dir/current-release" 2>/dev/null || true)"
  if [ -n "$anterior" ] && [ "$anterior" = "$nueva" ] &&
    { [ -z "$release_tag" ] || [ "$release_tag" = "$anterior_release" ]; }; then
    redeploy=1
    log "deploy: redeploy de la misma version $nueva; previous sigue en $(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(ninguna)')"
  fi
  log "deploy: ${anterior:-(sin version previa)} -> $nueva"

  export APP_VERSION="$nueva"
  # shellcheck disable=SC2086
  docker compose pull $DEPLOY_SERVICES || die "deploy: pull de $nueva fallo (la imagen esta publicada en GHCR? docker login ghcr.io?)"
  imagenes_locales || die "deploy: $causa_imagenes; no se migra ni se recrea nada"
  if [ -n "$release_tag" ]; then registrar_release; fi
  migrar || die "deploy: fallo la migracion a head; revisar la salida de Alembic. No se recreo ningun servicio."

  # Keep the old rollback target on failures that precede the rollout.
  if [ -n "$anterior" ] && [ "$redeploy" = 0 ]; then
    escribir_marcador previous "$anterior" ||
      die "deploy: no se pudo escribir .deploy/previous; revisar permisos y espacio en .deploy. No se recreo ningun servicio."
    if [ -n "$anterior_release" ]; then
      escribir_marcador previous-release "$anterior_release" ||
        die "deploy: no se pudo guardar .deploy/previous-release; no se recreo ningun servicio."
      anterior_frontend="$(head -n 1 "$estado_dir/frontend-current" 2>/dev/null || true)"
      if [ -n "$anterior_frontend" ]; then
        escribir_marcador frontend-previous "$anterior_frontend" ||
          die "deploy: no se pudo guardar .deploy/frontend-previous; no se recreo ningun servicio."
      fi
    elif [[ "$anterior" =~ ^[0-9a-f]{40}$ ]]; then
      die "deploy: el release actual $anterior no tiene registro exacto por digest; capturar su identidad antes de cambiar servicios"
    fi
  fi

  local causa="" codigo=0
  local estado="Se conservo el estado previo de las replicas viejas y no se actualizo .deploy/current. La migracion ya corrio (expand/contract)."
  aplicar_version "$nueva" || codigo=$?
  if [ "$codigo" = 0 ]; then
    log "deploy: ok, corre $nueva"
    return 0
  fi
  if [ "$codigo" = 1 ]; then
    alert "deploy $nueva: $causa" "$estado"
    return 1
  fi
  if [ "$redeploy" = 1 ]; then
    alert "deploy $nueva: $causa en un redeploy de la misma version; sin rollback automatico" \
      "$estado Revisar el entorno (docs/DEPLOY_RUNBOOK.md); si el codigo es el problema, bash scripts/deploy.sh rollback (o make rollback) vuelve a $(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(sin previous)')."
    return 1
  fi
  if [ "$DEPLOY_AUTO_ROLLBACK" != 1 ] || [ -z "$anterior" ]; then
    alert "deploy $nueva: $causa; sin rollback automatico" "$estado Ver docs/DEPLOY_RUNBOOK.md."
    log "deploy: sin rollback automatico (DEPLOY_AUTO_ROLLBACK=$DEPLOY_AUTO_ROLLBACK, previa=${anterior:-ninguna})"
    return 1
  fi
  alert "deploy $nueva: $causa, rollback a $anterior" "$estado Ver docs/DEPLOY_RUNBOOK.md."
  if cmd_rollback automatico "$anterior" "$anterior_release"; then
    return 1
  fi
  return 2
}

# Resolve the existing release contract before Compose can pull a mutable alias.
# Edge recovery never publishes application success markers or rewrites records.
resolver_release_borde() {
  [[ "$APP_VERSION" =~ ^[0-9a-f]{40}$ ]] || return 0
  local actual id archivo candidato="" total=0 descriptor_tuple="" compose overlay
  actual="$(head -n 1 "$estado_dir/current" 2>/dev/null || true)"
  id="$(head -n 1 "$estado_dir/current-release" 2>/dev/null || true)"
  [ -z "$actual" ] || [ "$actual" = "$APP_VERSION" ] ||
    die "edge: APP_VERSION no coincide con .deploy/current"
  [ -z "$id" ] || [ "$actual" = "$APP_VERSION" ] ||
    die "edge: current-release sin un current correspondiente"
  if [ -n "${DEPLOY_RELEASE_DESCRIPTOR:-}" ]; then
    leer_release "$DEPLOY_RELEASE_DESCRIPTOR" 0 || die "edge: $RELEASE_ERROR"
    [ "$RELEASE_SOURCE_SHA" = "$APP_VERSION" ] || die "edge: source_sha del descriptor no coincide con APP_VERSION"
    [ -z "$id" ] || [ "$id" = "$release_tag" ] || die "edge: descriptor y current-release no corresponden"
    id="$release_tag"
    descriptor_tuple="$release_backend_digest|$release_frontend_digest|$NGINX_IMAGE_REF"
  fi
  if [ -z "$id" ]; then
    for archivo in "$release_dir/sha-$APP_VERSION-"*.env "$release_dir/bootstrap-$APP_VERSION-"*.env; do
      [ -e "$archivo" ] || [ -L "$archivo" ] || continue
      candidato="${archivo##*/}"
      leer_release_guardado "${candidato%.env}" || die "edge: $RELEASE_ERROR"
      [ "$RELEASE_SOURCE_SHA" = "$APP_VERSION" ] || die "edge: registro y APP_VERSION no corresponden"
      id="$release_tag"
      total=$((total + 1))
    done
    if [ "$total" = 0 ] && [ "$actual" = "$APP_VERSION" ] &&
      [ ! -e "$estado_dir/frontend-current" ] && [ ! -L "$estado_dir/frontend-current" ]; then
      # A pre-retention host has no release record. Capture only the running
      # edge's verified RepoDigest, never bootstrap application success state.
      modo_borde_config || die "edge: $EDGE_MODE_ERROR"
      modo_borde_runtime || die "edge: $EDGE_MODE_ERROR"
      [ "$EDGE_DESIRED_MODE" = legacy-v1 ] && [ "$EDGE_RUNTIME_MODE" = legacy-v1 ] ||
        die "edge: solo un borde legacy verificado admite captura sin registro"
      capturar_identidad_servicio nginx "$APP_VERSION" || die "edge: $BOOTSTRAP_ERROR"
      export NGINX_IMAGE_REF="$BOOTSTRAP_NGINX_REF"
    else
      [ "$total" = 1 ] || die "edge: se requiere un registro unico por digest para $APP_VERSION; use DEPLOY_RELEASE_DESCRIPTOR para seleccionar el intento guardado; no se usara el tag SHA mutable"
    fi
  fi
  if [ -n "$id" ]; then
    leer_release_guardado "$id" || die "edge: $RELEASE_ERROR"
    [ "$RELEASE_SOURCE_SHA" = "$APP_VERSION" ] || die "edge: registro y APP_VERSION no corresponden"
    if [ -n "$descriptor_tuple" ]; then
      [ "$descriptor_tuple" = "$release_backend_digest|$release_frontend_digest|$NGINX_IMAGE_REF" ] ||
        die "edge: descriptor y registro guardado contienen identidades distintas"
    fi
  fi
  # The release overlay also preserves exact pins when the legacy Compose pair
  # has a fixed official Nginx image instead of interpolating NGINX_IMAGE_REF.
  compose="$(compose_file_efectivo)" || die "edge: no pude leer COMPOSE_FILE"
  [ -n "$compose" ] || compose="docker-compose.yml:$DEPLOY_PROD_COMPOSE"
  overlay="${DEPLOY_RELEASE_COMPOSE:-docker-compose.release.yml}"
  case ":$compose:" in
    *":$overlay:"*) ;;
    *) compose="$compose:$overlay" ;;
  esac
  export COMPOSE_FILE="$compose"
}

# El borde: se recarga en cada deploy; se RECREA solo si cambio su imagen o
# la config que monta. Recrearlo corta todo el trafico un instante.
cmd_edge() {
  tomar_lock
  usar_version_en_curso
  [ -n "${APP_VERSION:-}" ] || die "edge: no hay version en curso (.deploy/current); hacer un deploy primero"
  resolver_release_borde
  local servicio="$DEPLOY_EDGE_SERVICE" imagen deseada corriendo id huella anterior
  local modo_deseado modo_runtime modo_aplicado recrea=0
  modo_borde_config || die "edge: $EDGE_MODE_ERROR; restaurar una pareja completa de Compose y Nginx"
  modo_deseado="$EDGE_DESIRED_MODE"
  if modo_borde_runtime; then modo_runtime="$EDGE_RUNTIME_MODE"; else modo_runtime=unknown; fi
  [ "$EDGE_CONFIG_STORE_MISMATCH" != 1 ] || die "edge: $EDGE_MODE_ERROR; no se recreará el borde con stores divergentes"
  if [ "$modo_deseado" = retention-v1 ] && [ "$modo_runtime" != retention-v1 ]; then
    if [ "$EDGE_RUNTIME_SOURCE_MISMATCH" = 1 ]; then
      verificar_migracion_assets_borde "$EDGE_RUNTIME_ASSET_SOURCE" "$EDGE_CONFIGURED_ASSET_SOURCE" ||
        die "edge: $EDGE_MODE_ERROR; restaure ASSET_STORE_PATH anterior o copie y verifique el asset store completo antes de reintentar"
    else
      verificar_assets_store_borde "$EDGE_CONFIGURED_ASSET_SOURCE" ||
        die "edge: $EDGE_MODE_ERROR; no se cambiará el borde hasta que current y previous tengan manifests verificados"
    fi
  fi
  imagen="$(compose_service_image "$servicio")" || die "edge: no pude resolver la imagen efectiva del servicio $servicio"
  if [[ "$APP_VERSION" =~ ^[0-9a-f]{40}$ ]] && [ "$imagen" != "$NGINX_IMAGE_REF" ]; then
    die "edge: Compose no conserva la imagen Nginx verificada por digest; no se recreara el borde"
  fi
  docker compose pull "$servicio" || die "edge: pull de $servicio fallo"
  deseada="$(docker image inspect -f '{{.Id}}' "$imagen")" || die "edge: falta la imagen $imagen"
  id="$(docker compose ps -q "$servicio" | head -n 1)"
  corriendo=""
  [ -z "$id" ] || corriendo="$(docker inspect -f '{{.Image}}' "$id")"
  # shellcheck disable=SC2086
  huella="$(hash_borde_config)" || die "edge: no pude calcular la huella de la configuracion Nginx"
  anterior="$(cat "$estado_dir/edge-conf.sha256" 2>/dev/null || true)"
  modo_aplicado="$(head -n 1 "$estado_dir/edge-mode" 2>/dev/null || true)"

  [ "$deseada" = "$corriendo" ] || recrea=1
  [ "$huella" = "$anterior" ] || recrea=1
  [ "$modo_deseado" = "$modo_runtime" ] || recrea=1
  if [ "$modo_deseado" = retention-v1 ]; then
    [ "$modo_aplicado" = retention-v1 ] || recrea=1
  elif [ -n "$modo_aplicado" ] && [ "$modo_aplicado" != legacy-v1 ]; then
    recrea=1
  fi

  if [ "$recrea" = 1 ]; then
    # nginx -t ANTES de recrear, en un contenedor efimero con la misma imagen
    # y los mismos montajes (2026-11-25): una config invalida deja el borde
    # actual sirviendo, no un borde nuevo que no arranca. `run` no publica los
    # puertos del servicio ni usa su container_name. Sin registrar la huella,
    # el proximo `edge` vuelve a intentarlo.
    docker compose run --rm --no-deps -T "$servicio" nginx -t ||
      die "edge: la config nueva no pasa nginx -t; no se recrea y el borde actual sigue sirviendo"
    log "edge: recreo $servicio (modo ${modo_runtime:-desconocido} -> $modo_deseado, imagen ${corriendo:-ninguna} -> $deseada, config ${anterior:-sin registro} -> $huella)"
    docker compose up -d --no-deps --no-build --remove-orphans --force-recreate --wait \
      --wait-timeout "$DEPLOY_WAIT_TIMEOUT" "$servicio" ||
      die "edge: $servicio no quedo sano despues de recrearlo"
  else
    log "edge: sin cambios de imagen ni de config, solo reload"
  fi
  recargar_nginx || die "edge: nginx -t o reload fallo"
  escribir_marcador edge-mode "$modo_deseado" || die "edge: no se pudo registrar el modo aplicado"
  escribir_marcador edge-conf.sha256 "$huella" || die "edge: no se pudo registrar la huella aplicada"
  log "edge: ok"
}

case "${1:-deploy}" in
  deploy) cmd_deploy ;;
  edge) cmd_edge ;;
  rollback)
    tomar_lock
    cmd_rollback manual
    ;;
  preflight) preflight 1 ;;
  *) die "uso: $0 [deploy|rollback|edge|preflight]" ;;
esac
