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
#   2. Determina la version que corre hoy, sin cambiar aun los marcadores.
#   3. `pull` de las imagenes de APP_VERSION y verificacion de que cada
#      `imagen:tag` quedo local (las construye CI:
#      .github/workflows/build-images.yml). El VPS NUNCA construye: todo `up`
#      lleva --no-build y --remove-orphans (un servicio renombrado, como
#      `redis` -> `redis_cache`/`redis_state`, dejaba vivo el contenedor viejo
#      con su puerto). `run` no tiene --no-build en ninguna version de
#      Compose (ver `migrar`).
#   4. MIGRA ANTES DE RECREAR, con el codigo viejo sirviendo:
#      `compose run --rm --no-deps backend alembic upgrade head`. Por eso las
#      migraciones son expand/contract (CLAUDE.md §3): el codigo viejo tiene
#      que funcionar contra el esquema nuevo.
#   5. Publica la version anterior en .deploy/previous, salvo en un redeploy
#      del mismo sha: solo despues del pull, la verificacion de imagenes y la
#      migracion, pero antes de tocar servicios.
#   6. Backend y frontend graduales (los dos servicios detras del borde):
#      levanta las replicas nuevas AL LADO de las viejas (`--no-recreate
#      --scale`), espera que esten sanas (`--wait`), deja que nginx las
#      resuelva (`resolve`), baja las viejas. Si las nuevas no quedan sanas se
#      descartan y las viejas siguen sirviendo. Primero el backend y despues el
#      frontend, que corre UNA replica y en el cambio tiene dos un momento
#      (2026-10-15: recrearlo dejaba la home en 502 en cada deploy). Bajada la
#      vieja, `nginx -t` + reload para que el borde la saque de sus peers en
#      el momento (si no, la tiene hasta 5 s mas).
#      DEPLOY_ROLLING=0: `up` directo (5-10 s de 502 mientras se recrean).
#   7. Resto de la app (workers, beat) con `up -d --no-deps`: nunca recrea
#      db/redis/rabbitmq ni el borde.
#   8. `nginx -t` + `nginx -s reload`. El borde (nginx) solo se RECARGA en un
#      deploy normal; se recrea unicamente con `edge` (make deploy-edge),
#      cuando cambio su imagen o su config. Ojo: el reload NO toma un
#      nginx.prod.conf nuevo despues de un `git pull` (bind mount de un
#      archivo: el contenedor sigue viendo el inodo viejo); eso pide `edge`.
#   9. Publica .deploy/current.
#  10. Compuerta de 60 s: /api/ops/health/ready y la home responden, ningun
#      contenedor unhealthy, `rabbitmq-diagnostics alarms` sin alarmas, 5xx < 0,5 %
#      en el log de nginx de los ultimos 2 minutos. Si falla: rollback
#      automatico (sin migrar); en un redeploy del mismo sha, alerta sin
#      rollback (antes ya corria esa version).
#
# Rollback: APP_VERSION = .deploy/previous; preflight, pull, pasos 6 a 10,
# NUNCA migra. Una imagen previa solo se restaura si ref e identidad local
# coinciden; ante mezcla/ambiguedad se reporta estado y se escala, sin adivinar.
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

estado_dir="$SHIFTY_DIR/.deploy"
lock="$estado_dir/lock"
DEPLOY_GATE_FAILURE=""
# Causa de un paso posterior al rollout (recarga del borde, resto de la app).
# Se reinicia en cada intento para no mezclar la del deploy con la del rollback.
DEPLOY_STEP_FAILURE=""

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
  # Primer deploy con este script: el tag de la imagen del backend que corre.
  local id imagen
  if ! id="$(docker compose ps -q "$DEPLOY_BACKEND_SERVICE" | head -n 1)"; then
    log "deploy: no se pudo identificar la version en curso: docker compose ps fallo"
    return 1
  fi
  [ -n "$id" ] || return 0
  if ! imagen="$(docker inspect -f '{{.Config.Image}}' "$id")"; then
    log "deploy: no se pudo identificar la version en curso: docker inspect fallo"
    return 1
  fi
  local referencia version
  referencia="${imagen%%@*}"
  referencia="${referencia##*/}"
  case "$referencia" in
    *:*) version="${referencia##*:}" ;;
    *)
      log "deploy: no se pudo identificar la version en curso: docker inspect no devolvio una imagen con tag"
      return 1
      ;;
  esac
  if [ -z "$version" ]; then
    log "deploy: no se pudo identificar la version en curso: docker inspect no devolvio una imagen con tag"
    return 1
  fi
  printf '%s\n' "$version"
}

# Devuelve el tag común de las replicas actuales de un servicio. En un primer
# deploy puede faltar .deploy/current; inferirlo por servicio evita tomar como
# versión previa del frontend la versión nueva del backend ya renovado.
version_de_replicas() {
  local id imagen imagen_id version="" imagen_comun="" imagen_id_comun=""
  for id in "$@"; do
    imagen="$(docker inspect -f '{{.Config.Image}}' "$id" 2>/dev/null)" || return 1
    imagen_id="$(docker inspect -f '{{.Image}}' "$id" 2>/dev/null)" || return 1
    [ -n "$imagen_id" ] || return 1
    if [ -z "$imagen_comun" ]; then
      imagen_comun="$imagen"
      imagen_id_comun="$imagen_id"
    elif [ "$imagen_comun" != "$imagen" ] || [ "$imagen_id_comun" != "$imagen_id" ]; then
      return 1
    fi
    local etiqueta="${imagen%%@*}"
    case "$etiqueta" in *:*) etiqueta="${etiqueta##*:}" ;; *) return 1 ;; esac
    if [ -z "$version" ]; then
      version="$etiqueta"
    elif [ "$version" != "$etiqueta" ]; then
      return 1
    fi
  done
  [ -n "$version" ] || return 1
  DEPLOY_REPLICAS_IMAGE_REF="$imagen_comun"
  DEPLOY_REPLICAS_IMAGE_ID="$imagen_id_comun"
  DEPLOY_REPLICAS_VERSION="$version"
}

# Publica cada marcador mediante rename en el mismo filesystem. Si falla el
# temporal o mv, el contenido previo del archivo de estado queda intacto.
publicar_marcador() {
  local nombre="$1" valor="$2" temporal destino
  DEPLOY_MARKER_FAILURE=""
  destino="$estado_dir/$nombre"
  if ! temporal="$(mktemp "$estado_dir/.${nombre}.XXXXXX")"; then
    DEPLOY_MARKER_FAILURE="no se pudo crear el temporal para $nombre"
    return 1
  fi
  if ! printf '%s\n' "$valor" >"$temporal"; then
    rm -f -- "$temporal"
    DEPLOY_MARKER_FAILURE="no se pudo escribir el temporal para $nombre"
    return 1
  fi
  if ! mv -f "$temporal" "$destino"; then
    rm -f -- "$temporal"
    DEPLOY_MARKER_FAILURE="no se pudo reemplazar el marcador $nombre"
    return 1
  fi
  return 0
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
    mkdir -p "$BACKUP_DIR" ||
      die "preflight: no se pudo crear $BACKUP_DIR (crearlo como root: install -d -o root -g deploy -m 0750 $BACKUP_DIR)"
    chmod 0750 "$BACKUP_DIR" 2>/dev/null || log "preflight: no pude dejar $BACKUP_DIR en 0750"
    log "preflight: cree $BACKUP_DIR"
  fi

  local archivos
  archivos="$(compose_file_efectivo)"
  case ":$archivos:" in
    *":$DEPLOY_PROD_COMPOSE:"* | *"/$DEPLOY_PROD_COMPOSE:"*) ;;
    *) die "preflight: COMPOSE_FILE (${archivos:-vacio}) no incluye $DEPLOY_PROD_COMPOSE; fijarlo en el .env del servidor (docs/DEPLOY_RUNBOOK.md §1)" ;;
  esac

  local version
  version="$(docker compose version --short 2>/dev/null || true)"
  version="${version#v}"
  if [ -z "$version" ] || ! version_mayor_o_igual "$version" "$DEPLOY_MIN_COMPOSE"; then
    die "preflight: Docker Compose ${version:-?} < 2.24: no entiende \`!reset\` y publicaria los puertos internos (docs/RELEASE_CHECKLIST.md)"
  fi
  docker compose config -q || die "preflight: docker compose config no valida (COMPOSE_FILE en el .env del servidor?)"

  local servicios s
  if ! servicios="$(docker compose config --services | tr '\n' ' ')"; then
    die "preflight: no se pudieron listar los servicios de docker compose"
  fi
  servicios=" $servicios "
  for s in $DEPLOY_SERVICES; do
    case "$servicios" in
      *" $s "*) ;;
      *) die "preflight: el servicio $s no existe en el compose; ajustar DEPLOY_SERVICES" ;;
    esac
  done
  local base
  if ! base="$(docker compose ps -q db)"; then
    die "preflight: no se pudo confirmar que db esta corriendo; revisar docker compose ps -q db"
  fi
  if [ -z "$base" ]; then
    die "preflight: la base (servicio db) no esta corriendo; el deploy no la levanta (--no-deps)"
  fi
  [ -n "$DEPLOY_HEALTH_URL" ] || die "preflight: falta DOMAIN (o DEPLOY_HEALTH_URL) para la compuerta"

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

# La recarga final del deploy y del rollback: deja la causa para la alerta.
recargar_borde() {
  recargar_nginx && return 0
  DEPLOY_STEP_FAILURE="nginx -t o reload del borde fallo despues de renovar los servicios"
  log "$DEPLOY_STEP_FAILURE"
  return 1
}

# Replicas nuevas al lado de las viejas; las viejas se bajan solo cuando las
# nuevas estan sanas. Verificado con Compose v5.5: `--no-recreate --scale`
# crea las que faltan con la configuracion nueva y deja las existentes.
# Uso: servicio_gradual <servicio> <replicas nuevas>. El servicio no puede
# fijar container_name (un nombre fijo impide una segunda replica).
servicio_gradual() {
  local servicio="$1" replicas="$2"
  DEPLOY_ROLLOUT_FAILURE=""
  DEPLOY_ROLLOUT_RECOVERY_FAILURE=""
  if [ "$DEPLOY_ROLLING" != 1 ]; then
    log "$servicio: recreacion directa (DEPLOY_ROLLING=0): 5-10 s de 502"
    docker compose up -d --no-deps --no-build --remove-orphans --wait --wait-timeout "$DEPLOY_WAIT_TIMEOUT" "$servicio" || return 1
    return 0
  fi

  local existentes=() viejas=() detenidas=() todas=() nuevas=() id
  mapfile -t existentes < <(docker compose ps --all -q "$servicio")
  mapfile -t viejas < <(docker compose ps -q "$servicio")
  for id in "${existentes[@]}"; do
    case " ${viejas[*]} " in *" $id "*) ;; *) detenidas+=("$id") ;; esac
  done
  local total=$((${#existentes[@]} + replicas))
  local version_previa="" imagen_previa="" imagen_id_previa=""
  if [ "${#existentes[@]}" -gt 0 ] && version_de_replicas "${existentes[@]}"; then
    version_previa="$DEPLOY_REPLICAS_VERSION"
    imagen_previa="$DEPLOY_REPLICAS_IMAGE_REF"
    imagen_id_previa="$DEPLOY_REPLICAS_IMAGE_ID"
  fi
  log "$servicio: ${#existentes[@]} replicas previas (${#viejas[@]} activas, ${#detenidas[@]} detenidas), levanto $replicas nuevas"

  local fallo=0
  docker compose up -d --no-deps --no-build --remove-orphans --no-recreate --wait --wait-timeout "$DEPLOY_WAIT_TIMEOUT" \
    --scale "$servicio=$total" "$servicio" || fallo=1

  mapfile -t todas < <(docker compose ps --all -q "$servicio")
  for id in "${todas[@]}"; do
    case " ${existentes[*]} " in *" $id "*) ;; *) nuevas+=("$id") ;; esac
  done

  if [ "$fallo" = 0 ] && [ "${#nuevas[@]}" -ne "$replicas" ]; then
    DEPLOY_ROLLOUT_FAILURE="$servicio: Compose dejo ${#nuevas[@]} replicas nuevas; se esperaban $replicas"
    fallo=1
  fi

  if [ "$fallo" = 1 ]; then
    local salida_limpieza="" recuperacion="" estado_observado=""
    if [ "${#nuevas[@]}" -gt 0 ]; then
      if ! salida_limpieza="$(docker rm -f "${nuevas[@]}" 2>&1)"; then
        if [ -n "$version_previa" ] && restaurar_servicio_con_compose "$servicio" "$version_previa" "${#existentes[@]}" "$imagen_previa" "$imagen_id_previa"; then
          recuperacion="; replicas previas restauradas con Compose a $version_previa (${#existentes[@]} replicas), imagen e identidad local verificadas, sanas"
        elif [ -n "$version_previa" ]; then
          local detalle_compose="$DEPLOY_ROLLOUT_RECOVERY_FAILURE"
          estado_observado="$(describir_estado_servicio "$servicio")"
          recuperacion="; Compose no pudo restaurar $servicio a $version_previa (${detalle_compose:-sin detalle}); estado observado: $estado_observado"
        else
          estado_observado="$(describir_estado_servicio "$servicio")"
          recuperacion="; destino previo ambiguo, no se eligio un tag automaticamente; estado observado: $estado_observado; emitir escalacion operativa y no declarar recuperacion"
        fi
        DEPLOY_ROLLOUT_FAILURE="$servicio: las replicas nuevas no quedaron sanas y falló su limpieza (${nuevas[*]})${salida_limpieza:+: $salida_limpieza}$recuperacion"
      fi
    fi
    if [ -z "$DEPLOY_ROLLOUT_FAILURE" ]; then
      DEPLOY_ROLLOUT_FAILURE="$servicio: las replicas nuevas no quedaron sanas en ${DEPLOY_WAIT_TIMEOUT} s; se descartaron y siguen las viejas"
    fi
    if [ "${#existentes[@]}" -gt 0 ] && [ -z "$version_previa" ] && [ -z "$recuperacion" ]; then
      estado_observado="$(describir_estado_servicio "$servicio")"
      recuperacion="; destino previo ambiguo, no se eligio un tag automaticamente; estado observado: $estado_observado; escalar intervención operativa"
      DEPLOY_ROLLOUT_FAILURE="$DEPLOY_ROLLOUT_FAILURE$recuperacion"
    fi
    if [ "${#detenidas[@]}" -gt 0 ] && [ -z "$recuperacion" ]; then
      local salida_stop=""
      if ! salida_stop="$(docker stop -t "$DEPLOY_STOP_TIMEOUT" "${detenidas[@]}" 2>&1)"; then
        estado_observado="$(describir_estado_servicio "$servicio")"
        DEPLOY_ROLLOUT_FAILURE="$DEPLOY_ROLLOUT_FAILURE; no se pudo devolver replicas previamente detenidas a su estado: ${salida_stop:-sin detalle}; estado observado: $estado_observado"
      fi
    fi
    log "$DEPLOY_ROLLOUT_FAILURE"
    log "$servicio: si el error dice container_name, el servicio no se puede escalar (DEPLOY_ROLLING=0)"
    return 1
  fi

  # nginx re-resuelve el servicio solo (`server backend:8000 resolve`,
  # `server frontend:3000 resolve` + `resolver 127.0.0.11 valid=5s`,
  # nginx/nginx.prod.conf): se espera que aprenda las IPs nuevas antes de
  # bajar las viejas. Un request que todavia va a una vieja que se apaga falla
  # al conectar y nginx lo reintenta en otra replica (`proxy_next_upstream`
  # por defecto: error timeout). El reload del final es por si cambio la
  # imagen o la config de nginx.
  sleep "$DEPLOY_DNS_SETTLE"
  if [ "${#existentes[@]}" -gt 0 ]; then
    local fase_fallo="" salida_fallo=""
    if ! salida_fallo="$(docker stop -t "$DEPLOY_STOP_TIMEOUT" "${existentes[@]}" 2>&1)"; then
      fase_fallo="detener replicas anteriores (${existentes[*]})${salida_fallo:+: $salida_fallo}"
    fi
    if [ -z "$fase_fallo" ]; then
      if ! salida_fallo="$(docker rm "${existentes[@]}" 2>&1)"; then
        fase_fallo="limpiar replicas anteriores (${existentes[*]})${salida_fallo:+: $salida_fallo}"
      fi
    fi
    if [ -n "$fase_fallo" ]; then
      local recuperacion=""
      if [ -z "$version_previa" ]; then
        local estado_observado=""
        estado_observado="$(describir_estado_servicio "$servicio")"
        recuperacion="; destino previo ambiguo, no se eligio un tag automaticamente; no se pudo verificar una imagen e identidad previas homogéneas; estado observado: $estado_observado; escalar intervención operativa"
      elif restaurar_servicio_con_compose "$servicio" "$version_previa" "${#existentes[@]}" "$imagen_previa" "$imagen_id_previa"; then
        recuperacion="; replicas anteriores restauradas con Compose a $version_previa (${#existentes[@]} replicas), imagen e identidad local verificadas y sanas"
      else
        local detalle_compose="$DEPLOY_ROLLOUT_RECOVERY_FAILURE" estado_observado=""
        estado_observado="$(describir_estado_servicio "$servicio")"
        recuperacion="; Compose no pudo restaurar $servicio a $version_previa (${#existentes[@]} replicas esperadas; ${detalle_compose:-sin detalle}); estado observado: $estado_observado; escalar intervención operativa"
      fi
      DEPLOY_ROLLOUT_FAILURE="$servicio: falló $fase_fallo$recuperacion"
      log "$DEPLOY_ROLLOUT_FAILURE"
      return 1
    fi
  fi
  log "$servicio: ${#nuevas[@]} replicas nuevas sirviendo"
}

# Si `docker rm` ya eliminó parte de las replicas viejas antes de fallar, los
# IDs perdidos no se pueden iniciar. Solo se reconcilia con Compose si las
# replicas previas compartían referencia e identidad local de imagen y el tag
# todavía resuelve a esa identidad; un tag no es una identidad inmutable.
restaurar_servicio_con_compose() {
  local servicio="$1" version="$2" replicas="$3" imagen_previa="$4" imagen_id_previa="$5"
  local salida ids_salida imagen_esperada imagen_id_esperada id estado imagen imagen_id
  local ids=()
  if [ -z "$version" ] || [ "$replicas" -lt 1 ]; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="no hay versión previa o réplicas para restaurar con Compose"
    return 1
  fi
  if ! imagen_esperada="$(APP_VERSION="$version" docker compose config --images "$servicio" 2>&1)"; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="no se pudo consultar la imagen esperada de $servicio (${imagen_esperada:-sin detalle})"
    return 1
  fi
  imagen_esperada="$(printf '%s\n' "$imagen_esperada" | head -n 1)"
  if [ "$imagen_esperada" != "$imagen_previa" ]; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="Compose configuraría $imagen_esperada; el destino previo observado era $imagen_previa"
    return 1
  fi
  if ! imagen_id_esperada="$(docker image inspect -f '{{.Id}}' "$imagen_esperada" 2>&1)"; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="la imagen previa $imagen_esperada no está disponible localmente (${imagen_id_esperada:-sin detalle})"
    return 1
  fi
  if [ "$imagen_id_esperada" != "$imagen_id_previa" ]; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="el tag $imagen_esperada ahora apunta a $imagen_id_esperada; el destino previo observado usaba $imagen_id_previa"
    return 1
  fi
  if ! salida="$(APP_VERSION="$version" docker compose up -d --no-deps --no-build --wait --wait-timeout "$DEPLOY_WAIT_TIMEOUT" --scale "$servicio=$replicas" "$servicio" 2>&1)"; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="Compose no pudo restaurar $servicio a $version (${salida:-sin detalle})"
    return 1
  fi
  if ! ids_salida="$(APP_VERSION="$version" docker compose ps --all -q "$servicio" 2>&1)"; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="no se pudieron verificar las replicas de $servicio después de Compose (${ids_salida:-sin detalle})"
    return 1
  fi
  while IFS= read -r id; do
    [ -z "$id" ] || ids+=("$id")
  done <<< "$ids_salida"
  if [ "${#ids[@]}" -ne "$replicas" ]; then
    DEPLOY_ROLLOUT_RECOVERY_FAILURE="Compose dejó ${#ids[@]} replicas de $servicio; se esperaban $replicas"
    return 1
  fi
  for id in "${ids[@]}"; do
    estado="$(docker inspect -f '{{.State.Running}}' "$id" 2>/dev/null)" || estado="desconocido"
    if [ "$estado" != true ]; then
      DEPLOY_ROLLOUT_RECOVERY_FAILURE="la replica $id de $servicio no quedó activa después de Compose"
      return 1
    fi
    imagen="$(docker inspect -f '{{.Config.Image}}' "$id" 2>/dev/null)" || imagen="desconocida"
    if [ "$imagen" != "$imagen_esperada" ]; then
      DEPLOY_ROLLOUT_RECOVERY_FAILURE="la replica $id de $servicio usa $imagen; se esperaba $imagen_esperada"
      return 1
    fi
    imagen_id="$(docker inspect -f '{{.Image}}' "$id" 2>/dev/null)" || imagen_id="desconocida"
    if [ "$imagen_id" != "$imagen_id_previa" ]; then
      DEPLOY_ROLLOUT_RECOVERY_FAILURE="la replica $id de $servicio usa la identidad $imagen_id; se esperaba la identidad local previa $imagen_id_previa"
      return 1
    fi
    estado="$(docker inspect -f '{{.State.Health.Status}}' "$id" 2>/dev/null)" || estado="no disponible"
    if [ "$estado" != healthy ]; then
      DEPLOY_ROLLOUT_RECOVERY_FAILURE="la replica $id de $servicio no quedó sana después de Compose (health=$estado)"
      return 1
    fi
  done
  DEPLOY_ROLLOUT_RECOVERY_FAILURE=""
  return 0
}

# Informa el estado remoto observado tras un fallo de Compose; un up puede
# haber mutado solo parte del servicio antes de devolver un error.
describir_estado_servicio() {
  local servicio="$1" ids_salida id estado imagen imagen_id salud
  local ids=() detalles=()
  if ! ids_salida="$(docker compose ps --all -q "$servicio" 2>&1)"; then
    printf 'no verificable: compose ps falló (%s)' "${ids_salida:-sin detalle}"
    return 0
  fi
  while IFS= read -r id; do
    [ -z "$id" ] || ids+=("$id")
  done <<< "$ids_salida"
  for id in "${ids[@]}"; do
    estado="$(docker inspect -f '{{.State.Running}}' "$id" 2>/dev/null)" || estado=desconocido
    imagen="$(docker inspect -f '{{.Config.Image}}' "$id" 2>/dev/null)" || imagen=desconocida
    imagen_id="$(docker inspect -f '{{.Image}}' "$id" 2>/dev/null)" || imagen_id=desconocida
    salud="$(docker inspect -f '{{.State.Health.Status}}' "$id" 2>/dev/null)" || salud="no disponible"
    detalles+=("${id}[running=$estado,image=$imagen,image_id=$imagen_id,health=$salud]")
  done
  printf '%s' "${detalles[*]:-sin contenedores listados}"
}

backend_gradual() {
  servicio_gradual "$DEPLOY_BACKEND_SERVICE" "$DEPLOY_BACKEND_REPLICAS"
}

# Solo si el frontend esta en DEPLOY_SERVICES (un staging sin SPA lo saca).
# Devuelve 1 si la replica nueva no quedo sana (sigue la vieja) y 2 si el
# borde no recargo despues de bajar la vieja.
frontend_gradual() {
  case " $DEPLOY_SERVICES " in
    *" $DEPLOY_FRONTEND_SERVICE "*) ;;
    *) return 0 ;;
  esac
  servicio_gradual "$DEPLOY_FRONTEND_SERVICE" "$DEPLOY_FRONTEND_REPLICAS" || return 1
  # Revision del PR #188: borrada la replica vieja, nginx la sigue teniendo
  # como peer hasta re-resolver (valid=5s) y la mitad de las conexiones nuevas
  # iban a una IP que ya no existe. El reload re-resuelve `frontend` en el
  # momento; proxy_connect_timeout 2s (nginx.prod.conf) cubre los requests
  # que lleguen antes.
  if ! recargar_nginx; then
    DEPLOY_STEP_FAILURE="$DEPLOY_FRONTEND_SERVICE: nginx -t o reload fallo despues de bajar la replica vieja"
    log "$DEPLOY_STEP_FAILURE"
    return 2
  fi
}

resto_de_la_app() {
  local resto=() s
  for s in $DEPLOY_SERVICES; do
    [ "$s" = "$DEPLOY_BACKEND_SERVICE" ] || [ "$s" = "$DEPLOY_FRONTEND_SERVICE" ] || resto+=("$s")
  done
  [ "${#resto[@]}" -gt 0 ] || return 0
  if ! docker compose up -d --no-deps --no-build --remove-orphans "${resto[@]}"; then
    DEPLOY_STEP_FAILURE="resto de la app: docker compose up fallo (${resto[*]})"
    log "$DEPLOY_STEP_FAILURE"
    return 1
  fi
}

# Cada `imagen:tag` que va a correr tiene que estar local: sin esto, un pull
# a medias terminaba en un `up` que construia o que fallaba a mitad de camino.
imagenes_locales() {
  local imagen faltan="" imagenes
  DEPLOY_IMAGE_FAILURE=""
  # shellcheck disable=SC2086
  if ! imagenes="$(docker compose config --images $DEPLOY_SERVICES)"; then
    DEPLOY_IMAGE_FAILURE="no se pudieron enumerar imagenes de Compose (docker compose config --images)"
    log "deploy: $DEPLOY_IMAGE_FAILURE"
    return 1
  fi
  if [[ -z "${imagenes//[[:space:]]/}" ]]; then
    DEPLOY_IMAGE_FAILURE="Compose devolvio una lista de imagenes vacia (docker compose config --images)"
    log "deploy: $DEPLOY_IMAGE_FAILURE"
    return 1
  fi
  while IFS= read -r imagen; do
    [ -n "$imagen" ] || continue
    docker image inspect "$imagen" >/dev/null 2>&1 || faltan="$faltan $imagen"
  done <<< "$imagenes"
  if [ -n "$faltan" ]; then
    DEPLOY_IMAGE_FAILURE="faltan imagenes locales:$faltan"
    log "$DEPLOY_IMAGE_FAILURE"
    return 1
  fi
}

# --- compuerta --------------------------------------------------------------

# Las alarmas de RabbitMQ se leen con rabbitmq_sin_alarmas (lib/common.sh,
# compartida con el chequeo horario de scripts/checks.sh): cualquier salida
# que no sea la de "sin alarmas" de 3.13.7 cuenta como alarma y la compuerta
# falla cerrada.
compuerta() {
  local fallos=0 i url url_path curl_exit primer_fallo=""
  DEPLOY_GATE_FAILURE=""
  for ((i = 1; i <= DEPLOY_GATE_CHECKS; i++)); do
    for url in $DEPLOY_HEALTH_URL $DEPLOY_SMOKE_URLS; do
      if curl -fsS -o /dev/null -m 5 "$url"; then
        :
      else
        curl_exit=$?
        fallos=$((fallos + 1))
        # Alertas y logs nunca incluyen el host, userinfo, query ni fragmento.
        url_path="${url%%\?*}"
        url_path="${url_path%%\#*}"
        if [[ "$url_path" == *"://"* ]]; then
          url_path="${url_path#*://}"
          url_path="${url_path##*@}"
        fi
        if [[ "$url_path" == */* ]]; then
          url_path="/${url_path#*/}"
        else
          url_path="/"
        fi
        [ -n "$primer_fallo" ] || primer_fallo="$url_path (curl exit $curl_exit)"
        log "compuerta: $url_path no respondio bien (curl exit $curl_exit; $i/$DEPLOY_GATE_CHECKS)"
      fi
    done
    sleep "$DEPLOY_GATE_INTERVAL"
  done
  if [ "$fallos" -gt "$DEPLOY_GATE_MAX_FAILURES" ]; then
    DEPLOY_GATE_FAILURE="compuerta HTTP: $fallos chequeos fallidos (maximo $DEPLOY_GATE_MAX_FAILURES); ruta fallida: $primer_fallo"
    log "compuerta: $DEPLOY_GATE_FAILURE"
    return 1
  fi

  local ids enfermos
  ids="$(docker compose ps -q | tr '\n' ' ')"
  if [ -n "${ids// /}" ]; then
    # shellcheck disable=SC2086
    enfermos="$(docker inspect -f '{{.Name}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' $ids |
      awk '$2 == "unhealthy" { sub("^/", "", $1); print $1 }' | tr '\n' ' ')"
    if [ -n "${enfermos// /}" ]; then
      DEPLOY_GATE_FAILURE="contenedores unhealthy: $enfermos"
      log "compuerta: $DEPLOY_GATE_FAILURE"
      return 1
    fi
  fi

  # Con la alarma de memoria o de disco activa, RabbitMQ bloquea a los
  # publicadores: el OTP y los jobs se quedan esperando aunque /ready conteste.
  local alarmas
  if ! alarmas="$(docker compose exec -T rabbitmq rabbitmq-diagnostics -q alarms --formatter json 2>&1)"; then
    DEPLOY_GATE_FAILURE="no se pudieron consultar las alarmas de rabbitmq"
    log "compuerta: no se pudo consultar las alarmas de rabbitmq: $alarmas"
    return 1
  fi
  alarmas="$(printf '%s' "$alarmas" | tr -d '[:space:]')"
  if ! rabbitmq_sin_alarmas "$alarmas"; then
    DEPLOY_GATE_FAILURE="rabbitmq tiene alarmas activas o una salida que no se entiende"
    log "compuerta: rabbitmq tiene alarmas activas (o una salida que no se entiende): $alarmas"
    return 1
  fi

  local lineas total errores
  lineas="$(docker compose logs --no-log-prefix --since "$DEPLOY_GATE_LOG_WINDOW" nginx 2>/dev/null || true)"
  total="$(printf '%s\n' "$lineas" | grep -c '"s":' || true)"
  errores="$(printf '%s\n' "$lineas" | grep -cE '"s":"?5[0-9]{2}' || true)"
  if [ "$errores" -ge "$DEPLOY_GATE_MIN_5XX" ] && [ $((errores * 1000)) -gt $((total * 5)) ]; then
    DEPLOY_GATE_FAILURE="5xx $errores de $total en $DEPLOY_GATE_LOG_WINDOW (> 0,5 %)"
    log "compuerta: $DEPLOY_GATE_FAILURE"
    return 1
  fi
  log "compuerta: ok ($fallos fallos sueltos, 5xx $errores/$total)"
}

# --- subcomandos ------------------------------------------------------------

# pull + backend + resto + reload + compuerta, sin migrar.
desplegar_version() {
  local version="$1" etiqueta="$2"
  DEPLOY_MARKER_FAILURE=""
  DEPLOY_ROLLOUT_FAILURE=""
  DEPLOY_GATE_FAILURE=""
  DEPLOY_STEP_FAILURE=""
  export APP_VERSION="$version"
  # shellcheck disable=SC2086
  docker compose pull $DEPLOY_SERVICES || log "$etiqueta: pull fallo; sigo solo si las imagenes de $version estan locales"
  if ! imagenes_locales; then
    local estado_backend="" estado_frontend="" marcador_current marcador_previous
    marcador_current="$(head -n 1 "$estado_dir/current" 2>/dev/null || echo '(ninguno)')"
    marcador_previous="$(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(ninguno)')"
    estado_backend="$(describir_estado_servicio "$DEPLOY_BACKEND_SERVICE")"
    estado_frontend="$(describir_estado_servicio "$DEPLOY_FRONTEND_SERVICE")"
    alert "deploy: $etiqueta a $version imposible, ${DEPLOY_IMAGE_FAILURE:-faltan imagenes locales}" \
      "Sin pull y sin las imagenes en el host no hay a que volver. No se modificaron contenedores. Marcadores: current=$marcador_current; previous=$marcador_previous. Estado observado: $DEPLOY_BACKEND_SERVICE={$estado_backend}; $DEPLOY_FRONTEND_SERVICE={$estado_frontend}. Escalar intervención operativa; no ejecutar retención."
    return 2
  fi
  backend_gradual || return 1
  frontend_gradual || return 1
  resto_de_la_app || return 1
  recargar_borde || return 1
  if ! publicar_marcador current "$version"; then
    log "$etiqueta: $DEPLOY_MARKER_FAILURE; el marcador anterior queda intacto"
    return 1
  fi
  compuerta
}

cmd_rollback() {
  local modo="${1:-manual}" anterior
  anterior="$(head -n 1 "$estado_dir/previous" 2>/dev/null || true)"
  [ -n "$anterior" ] || die "rollback: no hay version anterior en $estado_dir/previous"
  log "rollback a $anterior (sin migrar)"
  local codigo=0
  desplegar_version "$anterior" "rollback $modo" || codigo=$?
  if [ "$codigo" = 0 ]; then
    log "rollback: ok, corre $anterior"
    return 0
  fi
  [ "$codigo" = 2 ] && return 2
  local motivo="${DEPLOY_MARKER_FAILURE:-${DEPLOY_ROLLOUT_FAILURE:-${DEPLOY_STEP_FAILURE:-${DEPLOY_GATE_FAILURE:-falló el rollout o la compuerta del rollback}}}}"
  local marcador_current marcador_previous estado_backend estado_frontend
  marcador_current="$(head -n 1 "$estado_dir/current" 2>/dev/null || echo '(ninguno)')"
  marcador_previous="$(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(ninguno)')"
  estado_backend="$(describir_estado_servicio "$DEPLOY_BACKEND_SERVICE")"
  estado_frontend="$(describir_estado_servicio "$DEPLOY_FRONTEND_SERVICE")"
  alert "deploy: el ROLLBACK a $anterior no pudo completarse" \
    "Origen: rollback $modo. Motivo: $motivo. Marcadores: current=$marcador_current; previous=$marcador_previous. Estado observado: $DEPLOY_BACKEND_SERVICE={$estado_backend}; $DEPLOY_FRONTEND_SERVICE={$estado_frontend}. Escalar antes de reintentar; no ejecutar retención. Intervenir a mano: docker compose ps; docker compose logs --tail 200 backend nginx"
  return 2
}

cmd_deploy() {
  [ -n "${APP_VERSION:-}" ] || die "falta APP_VERSION (el sha de la imagen construida por CI)"
  local nueva="$APP_VERSION"
  tomar_lock
  preflight 1

  # Un redeploy del sha que ya corre (re-correr un deploy que salio bien) no
  # toca previous: pisarlo con ese mismo sha perdia el destino del rollback
  # (2026-10-12, produccion: previous paso de a203ee54 a 494f5072).
  local anterior redeploy=0
  anterior="$(version_en_curso)" || die "deploy: no se pudo identificar la version en curso; no se inicia el deploy"
  if [ -n "$anterior" ] && [ "$anterior" = "$nueva" ]; then
    redeploy=1
    log "deploy: redeploy de la misma version $nueva; previous sigue en $(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(ninguna)')"
  fi
  log "deploy: ${anterior:-(sin version previa)} -> $nueva"

  export APP_VERSION="$nueva"
  # shellcheck disable=SC2086
  docker compose pull $DEPLOY_SERVICES || die "deploy: pull de $nueva fallo (la imagen esta publicada en GHCR? docker login ghcr.io?)"
  imagenes_locales || die "deploy: despues del pull no se pudieron validar las imagenes de $nueva (${DEPLOY_IMAGE_FAILURE:-fallo desconocido}); no se migra ni se recrea nada"
  migrar
  if [ "$redeploy" = 0 ] && [ -n "$anterior" ]; then
    publicar_marcador previous "$anterior" || die "deploy: $DEPLOY_MARKER_FAILURE; no se modificaron los servicios"
  fi

  if ! backend_gradual; then
    local detalle_backend="${DEPLOY_ROLLOUT_FAILURE:-el backend nuevo no quedo sano}"
    local marcador_current marcador_previous
    marcador_current="$(head -n 1 "$estado_dir/current" 2>/dev/null || echo '(ninguno)')"
    marcador_previous="$(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(ninguno)')"
    alert "deploy $nueva: $detalle_backend" "El deploy se interrumpió antes de publicar el marcador current. Versión previa: ${anterior:-ninguna}. Marcadores: current=$marcador_current; previous=$marcador_previous. La migración ya corrió (expand/contract). Verificar docker compose ps y los logs del servicio; si el destino es ambiguo, escalar sin elegir una imagen arbitraria."
    exit 1
  fi
  # Un frontend nuevo que no queda sano cae aca: siguen la SPA vieja y el
  # backend nuevo, y el rollback vuelve a dejar las dos en la version anterior.
  # La alerta nombra la causa real (revision del PR #188: decia "compuerta").
  local causa="fallo la compuerta" codigo_front=0
  frontend_gradual || codigo_front=$?
  case "$codigo_front" in
    0)
      if resto_de_la_app && recargar_borde; then
        if ! publicar_marcador current "$nueva"; then
          causa="$DEPLOY_MARKER_FAILURE; la versión nueva ya quedó aplicada y se intentará rollback"
        elif compuerta; then
          log "deploy: ok, corre $nueva"
          return 0
        else
          causa="${DEPLOY_GATE_FAILURE:-fallo la compuerta}"
        fi
      else
        causa="${DEPLOY_STEP_FAILURE:-fallo el resto de la app o la recarga del borde}"
      fi
      ;;
    2) causa="${DEPLOY_STEP_FAILURE:-$DEPLOY_FRONTEND_SERVICE: nginx -t o reload fallo despues de bajar la replica vieja}" ;;
    *) causa="${DEPLOY_ROLLOUT_FAILURE:-el frontend nuevo no quedo sano}" ;;
  esac

  # En un redeploy, antes ya corria esta misma version: no hay estado al que
  # volver. Ir a previous seria cambiar de version sin que nadie lo pidiera, y
  # un sha que ya paso la compuerta y ahora falla apunta al entorno (rabbitmq,
  # base, disco), no al codigo. Se avisa y previous queda intacto.
  if [ "$redeploy" = 1 ]; then
    alert "deploy $nueva: $causa en un redeploy de la misma version; sin rollback automatico" \
      "Sigue corriendo $nueva, como antes. Revisar el entorno (docs/DEPLOY_RUNBOOK.md); si el codigo es el problema, bash scripts/deploy.sh rollback (o make rollback) vuelve a $(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(sin previous)')."
    exit 1
  fi
  alert "deploy $nueva: $causa, rollback a ${anterior:-?}" "Ver docs/DEPLOY_RUNBOOK.md"
  if [ "$DEPLOY_AUTO_ROLLBACK" != 1 ] || [ -z "$anterior" ]; then
    log "deploy: sin rollback automatico (DEPLOY_AUTO_ROLLBACK=$DEPLOY_AUTO_ROLLBACK, previa=${anterior:-ninguna})"
    exit 1
  fi
  local codigo=0
  cmd_rollback automatico || codigo=$?
  exit $((codigo == 0 ? 1 : codigo))
}

# El borde: se recarga en cada deploy; se RECREA solo si cambio su imagen o
# la config que monta. Recrearlo corta todo el trafico un instante.
cmd_edge() {
  tomar_lock
  usar_version_en_curso
  [ -n "${APP_VERSION:-}" ] || die "edge: no hay version en curso (.deploy/current); hacer un deploy primero"
  local servicio="$DEPLOY_EDGE_SERVICE" imagen deseada corriendo id huella anterior
  docker compose pull "$servicio" || die "edge: pull de $servicio fallo"
  imagen="$(docker compose config --images "$servicio" | head -n 1)"
  deseada="$(docker image inspect -f '{{.Id}}' "$imagen")" || die "edge: falta la imagen $imagen"
  id="$(docker compose ps -q "$servicio" | head -n 1)"
  corriendo=""
  [ -z "$id" ] || corriendo="$(docker inspect -f '{{.Image}}' "$id")"
  # shellcheck disable=SC2086
  huella="$(cat $DEPLOY_EDGE_CONF_FILES | sha256sum | cut -d' ' -f1)"
  anterior="$(cat "$estado_dir/edge-conf.sha256" 2>/dev/null || true)"

  if [ "$deseada" != "$corriendo" ] || [ "$huella" != "$anterior" ]; then
    # nginx -t ANTES de recrear, en un contenedor efimero con la misma imagen
    # y los mismos montajes (2026-11-25): una config invalida deja el borde
    # actual sirviendo, no un borde nuevo que no arranca. `run` no publica los
    # puertos del servicio ni usa su container_name. Sin registrar la huella,
    # el proximo `edge` vuelve a intentarlo.
    docker compose run --rm --no-deps -T "$servicio" nginx -t ||
      die "edge: la config nueva no pasa nginx -t; no se recrea y el borde actual sigue sirviendo"
    log "edge: recreo $servicio (imagen ${corriendo:-ninguna} -> $deseada, config ${anterior:-sin registro} -> $huella)"
    docker compose up -d --no-deps --no-build --remove-orphans --force-recreate --wait \
      --wait-timeout "$DEPLOY_WAIT_TIMEOUT" "$servicio" ||
      die "edge: $servicio no quedo sano despues de recrearlo"
  else
    log "edge: sin cambios de imagen ni de config, solo reload"
  fi
  recargar_nginx || die "edge: nginx -t o reload fallo"
  printf '%s\n' "$huella" >"$estado_dir/edge-conf.sha256"
  log "edge: ok"
}

case "${1:-deploy}" in
  deploy) cmd_deploy ;;
  edge) cmd_edge ;;
  rollback)
    tomar_lock
    # El compose de produccion exige APP_VERSION hasta para `config`: el
    # preflight ya corre con la version a la que se vuelve.
    APP_VERSION="$(head -n 1 "$estado_dir/previous" 2>/dev/null || true)"
    if [ -z "$APP_VERSION" ]; then
      alert "deploy: ROLLBACK manual sin destino previo" \
        "No hay version anterior en $estado_dir/previous (falta, esta vacio o su primera linea esta en blanco). No se eligio otra version y no se modificaron contenedores ni marcadores (current=$(head -n 1 "$estado_dir/current" 2>/dev/null || echo '(ninguno)')). Escalar antes de reintentar; no ejecutar retención."
      exit 2
    fi
    export APP_VERSION
    preflight_fallido=0
    if [[ ! "$APP_VERSION" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]]; then
      salida_preflight="ERROR: rollback: .deploy/previous no contiene un tag valido de imagen"
      preflight_fallido=1
    elif salida_preflight="$( (trap - EXIT; preflight 0) 2>&1)"; then
      [ -z "$salida_preflight" ] || printf '%s\n' "$salida_preflight" >&2
    else
      preflight_fallido=1
    fi
    if [ "$preflight_fallido" = 1 ]; then
      estado_backend="$(describir_estado_servicio "$DEPLOY_BACKEND_SERVICE")"
      estado_frontend="$(describir_estado_servicio "$DEPLOY_FRONTEND_SERVICE")"
      alert "deploy: ROLLBACK manual detenido por preflight" \
        "Motivo: ${salida_preflight:-preflight falló sin detalle}. Marcadores sin cambios: current=$(head -n 1 "$estado_dir/current" 2>/dev/null || echo '(ninguno)'); previous=$(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(ninguno)'). No se modificaron contenedores. Estado observado: $DEPLOY_BACKEND_SERVICE={$estado_backend}; $DEPLOY_FRONTEND_SERVICE={$estado_frontend}. Revisar el runbook y escalar antes de reintentar; no ejecutar retención."
      exit 2
    fi
    cmd_rollback manual
    ;;
  preflight) preflight 1 ;;
  *) die "uso: $0 [deploy|rollback|edge|preflight]" ;;
esac
