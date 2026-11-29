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

estado_dir="$SHIFTY_DIR/.deploy"
lock="$estado_dir/lock"

DEPLOY_FAILURE_CAUSE=""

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
  id="$(docker compose ps -q "$DEPLOY_BACKEND_SERVICE" | head -n 1)" || return 1
  [ -n "$id" ] || return 0
  imagen="$(docker inspect -f '{{.Config.Image}}' "$id")" || return 1
  case "$imagen" in *:*) printf '%s\n' "${imagen##*:}" ;; esac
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

# Return failures to the caller without bypassing its alert ownership.
fallo_preflight() {
  DEPLOY_FAILURE_CAUSE="$*"
  log "ERROR: $*"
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
      fallo_preflight "preflight: no se pudo crear $BACKUP_DIR (crearlo como root: install -d -o root -g deploy -m 0750 $BACKUP_DIR)"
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
      fallo_preflight "preflight: COMPOSE_FILE (${archivos:-vacio}) no incluye $DEPLOY_PROD_COMPOSE; fijarlo en el .env del servidor (docs/DEPLOY_RUNBOOK.md §1)"
      return 1 ;;
  esac

  local version
  version="$(docker compose version --short 2>/dev/null || true)"
  version="${version#v}"
  if [ -z "$version" ] || ! version_mayor_o_igual "$version" "$DEPLOY_MIN_COMPOSE"; then
    fallo_preflight "preflight: Docker Compose ${version:-?} < 2.24: no entiende \`!reset\` y publicaria los puertos internos (docs/RELEASE_CHECKLIST.md)"
    return 1
  fi
  if ! docker compose config -q; then
    fallo_preflight "preflight: docker compose config no valida (COMPOSE_FILE en el .env del servidor?)"
    return 1
  fi

  local servicios s
  if ! servicios="$(docker compose config --services | tr '\n' ' ')"; then
    fallo_preflight "preflight: no se pudieron listar los servicios de docker compose"
    return 1
  fi
  servicios=" $servicios "
  for s in $DEPLOY_SERVICES; do
    case "$servicios" in
      *" $s "*) ;;
      *)
        fallo_preflight "preflight: el servicio $s no existe en el compose; ajustar DEPLOY_SERVICES"
        return 1 ;;
    esac
  done
  local base
  if ! base="$(docker compose ps -q db)"; then
    fallo_preflight "preflight: no se pudo confirmar que db esta corriendo; revisar docker compose ps -q db"
    return 1
  fi
  if [ -z "$base" ]; then
    fallo_preflight "preflight: la base (servicio db) no esta corriendo; el deploy no la levanta (--no-deps)"
    return 1
  fi
  if [ -z "$DEPLOY_HEALTH_URL" ]; then
    fallo_preflight "preflight: falta DOMAIN (o DEPLOY_HEALTH_URL) para la compuerta"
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
servicio_gradual() {
  local servicio="$1" replicas="$2"
  if [ "$DEPLOY_ROLLING" != 1 ]; then
    log "$servicio: recreacion directa (DEPLOY_ROLLING=0): 5-10 s de 502"
    docker compose up -d --no-deps --no-build --remove-orphans --wait --wait-timeout "$DEPLOY_WAIT_TIMEOUT" "$servicio" || return 1
    return 0
  fi

  local viejas=() todas=() nuevas=() id
  mapfile -t viejas < <(docker compose ps -q "$servicio")
  local total=$((${#viejas[@]} + replicas))
  log "$servicio: ${#viejas[@]} replicas viejas, levanto $replicas nuevas"

  local fallo=0
  docker compose up -d --no-deps --no-build --remove-orphans --no-recreate --wait --wait-timeout "$DEPLOY_WAIT_TIMEOUT" \
    --scale "$servicio=$total" "$servicio" || fallo=1

  mapfile -t todas < <(docker compose ps -q "$servicio")
  for id in "${todas[@]}"; do
    case " ${viejas[*]} " in *" $id "*) ;; *) nuevas+=("$id") ;; esac
  done

  if [ "$fallo" = 1 ]; then
    if [ "${#nuevas[@]}" -gt 0 ]; then
      docker rm -f "${nuevas[@]}" >/dev/null || true
    fi
    log "$servicio: las replicas nuevas no quedaron sanas en ${DEPLOY_WAIT_TIMEOUT} s; se descartaron y siguen las viejas"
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
  if [ "${#viejas[@]}" -gt 0 ]; then
    docker stop -t "$DEPLOY_STOP_TIMEOUT" "${viejas[@]}" >/dev/null || return 1
    docker rm "${viejas[@]}" >/dev/null || return 1
  fi
  log "$servicio: ${#nuevas[@]} replicas nuevas sirviendo"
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
    DEPLOY_FAILURE_CAUSE="$DEPLOY_FRONTEND_SERVICE: nginx -t o reload fallo despues de bajar la replica vieja"
    log "$DEPLOY_FAILURE_CAUSE"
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
    DEPLOY_FAILURE_CAUSE="no se pudieron verificar las imagenes locales (docker compose config --images)"
    log "$DEPLOY_FAILURE_CAUSE"
    return 1
  fi
  for imagen in $imagenes; do
    docker image inspect "$imagen" >/dev/null 2>&1 || faltan="$faltan $imagen"
  done
  if [ -n "$faltan" ]; then
    DEPLOY_FAILURE_CAUSE="faltan imagenes locales:$faltan"
    log "$DEPLOY_FAILURE_CAUSE"
    return 1
  fi
}

# --- compuerta --------------------------------------------------------------

# Las alarmas de RabbitMQ se leen con rabbitmq_sin_alarmas (lib/common.sh,
# compartida con el chequeo horario de scripts/checks.sh): cualquier salida
# que no sea la de "sin alarmas" de 3.13.7 cuenta como alarma y la compuerta
# falla cerrada.
compuerta() {
  local fallos=0 i url primera_url_fallida=""
  for ((i = 1; i <= DEPLOY_GATE_CHECKS; i++)); do
    for url in $DEPLOY_HEALTH_URL $DEPLOY_SMOKE_URLS; do
      if ! curl -fsS -o /dev/null -m 5 "$url"; then
        fallos=$((fallos + 1))
        [ -n "$primera_url_fallida" ] || primera_url_fallida="$url"
        log "compuerta: $url no respondio bien ($i/$DEPLOY_GATE_CHECKS)"
      fi
    done
    sleep "$DEPLOY_GATE_INTERVAL"
  done
  if [ "$fallos" -gt "$DEPLOY_GATE_MAX_FAILURES" ]; then
    DEPLOY_FAILURE_CAUSE="compuerta: $fallos chequeos fallidos (maximo $DEPLOY_GATE_MAX_FAILURES); primera URL fallida: $primera_url_fallida"
    log "$DEPLOY_FAILURE_CAUSE"
    return 1
  fi

  local ids enfermos
  ids="$(docker compose ps -q | tr '\n' ' ')"
  if [ -n "${ids// /}" ]; then
    # shellcheck disable=SC2086
    enfermos="$(docker inspect -f '{{.Name}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' $ids |
      awk '$2 == "unhealthy" { sub("^/", "", $1); print $1 }' | tr '\n' ' ')"
    if [ -n "${enfermos// /}" ]; then
      DEPLOY_FAILURE_CAUSE="compuerta: contenedores unhealthy: $enfermos"
      log "$DEPLOY_FAILURE_CAUSE"
      return 1
    fi
  fi

  # Con la alarma de memoria o de disco activa, RabbitMQ bloquea a los
  # publicadores: el OTP y los jobs se quedan esperando aunque /ready conteste.
  local alarmas
  if ! alarmas="$(docker compose exec -T rabbitmq rabbitmq-diagnostics -q alarms --formatter json 2>&1)"; then
    DEPLOY_FAILURE_CAUSE="compuerta: no se pudo consultar las alarmas de rabbitmq: $alarmas"
    log "$DEPLOY_FAILURE_CAUSE"
    return 1
  fi
  alarmas="$(printf '%s' "$alarmas" | tr -d '[:space:]')"
  if ! rabbitmq_sin_alarmas "$alarmas"; then
    DEPLOY_FAILURE_CAUSE="compuerta: rabbitmq tiene alarmas activas (o una salida que no se entiende): $alarmas"
    log "$DEPLOY_FAILURE_CAUSE"
    return 1
  fi

  local lineas total errores
  lineas="$(docker compose logs --no-log-prefix --since "$DEPLOY_GATE_LOG_WINDOW" nginx 2>/dev/null || true)"
  total="$(printf '%s\n' "$lineas" | grep -c '"s":' || true)"
  errores="$(printf '%s\n' "$lineas" | grep -cE '"s":"?5[0-9]{2}' || true)"
  if [ "$errores" -ge "$DEPLOY_GATE_MIN_5XX" ] && [ $((errores * 1000)) -gt $((total * 5)) ]; then
    DEPLOY_FAILURE_CAUSE="compuerta: 5xx $errores de $total en $DEPLOY_GATE_LOG_WINDOW (> 0,5 %)"
    log "$DEPLOY_FAILURE_CAUSE"
    return 1
  fi
  log "compuerta: ok ($fallos fallos sueltos, 5xx $errores/$total)"
}

# --- subcomandos ------------------------------------------------------------

# pull + backend + resto + reload + compuerta, sin migrar.
desplegar_version() {
  local version="$1" etiqueta="$2"
  DEPLOY_FAILURE_CAUSE=""
  export APP_VERSION="$version"
  # shellcheck disable=SC2086
  docker compose pull $DEPLOY_SERVICES || log "$etiqueta: pull fallo; sigo solo si las imagenes de $version estan locales"
  if ! imagenes_locales; then
    alert "deploy: $etiqueta a $version imposible, faltan imagenes locales" \
      "Sin pull y sin las imagenes en el host no hay a que volver. No se toco nada."
    return 2
  fi
  backend_gradual || { DEPLOY_FAILURE_CAUSE="backend rollout fallo"; return 1; }
  frontend_gradual || { [ -n "$DEPLOY_FAILURE_CAUSE" ] || DEPLOY_FAILURE_CAUSE="frontend rollout fallo"; return 1; }
  resto_de_la_app || { DEPLOY_FAILURE_CAUSE="fallo la recreacion de los workers"; return 1; }
  recargar_nginx || { DEPLOY_FAILURE_CAUSE="el borde no recargo (nginx -t o nginx -s reload)"; return 1; }
  escribir_marcador current "$version" || { DEPLOY_FAILURE_CAUSE="no se pudo escribir .deploy/current"; return 1; }
  compuerta || { [ -n "$DEPLOY_FAILURE_CAUSE" ] || DEPLOY_FAILURE_CAUSE="fallo la compuerta"; return 1; }
}

# Only the manual entry point runs preflight; automatic rollback already has
# a target saved by deploy under the lock and retains its existing alert owner.
preparar_rollback() {
  if ! APP_VERSION="$(head -n 1 "$estado_dir/previous" 2>/dev/null)" || [ -z "$APP_VERSION" ]; then
    DEPLOY_FAILURE_CAUSE="rollback: no hay version anterior legible en $estado_dir/previous"
    return 1
  fi
  case "$APP_VERSION" in
    *[!A-Za-z0-9_.-]*)
      DEPLOY_FAILURE_CAUSE="rollback: la version en .deploy/previous no es un tag valido"
      return 1 ;;
  esac
  export APP_VERSION
  preflight 0 || return 1
}

cmd_rollback() {
  local anterior
  anterior="$(head -n 1 "$estado_dir/previous" 2>/dev/null || true)"
  [ -n "$anterior" ] || die "rollback: no hay version anterior en $estado_dir/previous"
  log "rollback a $anterior (sin migrar)"
  local codigo=0
  desplegar_version "$anterior" rollback || codigo=$?
  if [ "$codigo" = 0 ]; then
    log "rollback: ok, corre $anterior"
    return 0
  fi
  [ "$codigo" = 2 ] && return 2
  alert "deploy: el ROLLBACK a $anterior fallo: ${DEPLOY_FAILURE_CAUSE:-causa no identificada}" \
    "Intervenir a mano: docker compose ps; docker compose logs --tail 200 backend nginx"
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
  anterior="$(version_en_curso)" ||
    die "deploy: no se pudo identificar la version en curso; revisar .deploy/current y docker compose ps"
  if [ -n "$anterior" ] && [ "$anterior" = "$nueva" ]; then
    redeploy=1
    log "deploy: redeploy de la misma version $nueva; previous sigue en $(head -n 1 "$estado_dir/previous" 2>/dev/null || echo '(ninguna)')"
  fi
  log "deploy: ${anterior:-(sin version previa)} -> $nueva"

  export APP_VERSION="$nueva"
  # shellcheck disable=SC2086
  docker compose pull $DEPLOY_SERVICES || die "deploy: pull de $nueva fallo (la imagen esta publicada en GHCR? docker login ghcr.io?)"
  imagenes_locales || die "deploy: $DEPLOY_FAILURE_CAUSE; no se migra ni se recrea nada"
  migrar || die "deploy: fallo la migracion a head; revisar la salida de Alembic. No se recreo ningun servicio."

  # Un fallo antes del rollout conserva el destino de rollback que ya existia.
  if [ -n "$anterior" ] && [ "$redeploy" = 0 ]; then
    escribir_marcador previous "$anterior" ||
      die "deploy: no se pudo escribir .deploy/previous; revisar permisos y espacio en .deploy. No se recreo ningun servicio."
  fi

  if ! backend_gradual; then
    alert "deploy $nueva: el backend nuevo no quedo sano" "Siguen sirviendo las replicas de ${anterior:-antes}. La migracion ya corrio (expand/contract)."
    exit 1
  fi
  # Un frontend nuevo que no queda sano cae aca: siguen la SPA vieja y el
  # backend nuevo, y el rollback vuelve a dejar las dos en la version anterior.
  # La alerta nombra la causa real (revision del PR #188: decia "compuerta").
  local causa="fallo la compuerta" codigo_front=0
  frontend_gradual || codigo_front=$?
  case "$codigo_front" in
    0)
      if resto_de_la_app && recargar_nginx && escribir_marcador current "$nueva" && compuerta; then
        log "deploy: ok, corre $nueva"
        return 0
      fi
      ;;
    2) causa="el borde no recargo despues de renovar el frontend" ;;
    *) causa="el frontend nuevo no quedo sano" ;;
  esac
  if [ -n "$DEPLOY_FAILURE_CAUSE" ]; then
    causa="$DEPLOY_FAILURE_CAUSE"
  fi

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
  cmd_rollback || codigo=$?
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
    if ! preparar_rollback; then
      alert "deploy: el ROLLBACK manual fallo: $DEPLOY_FAILURE_CAUSE" \
        "No se modificaron los servicios ni los marcadores en este intento. Corregir la precondicion indicada antes de reintentar."
      exit 1
    fi
    cmd_rollback
    ;;
  preflight) preflight 1 ;;
  *) die "uso: $0 [deploy|rollback|edge|preflight]" ;;
esac
