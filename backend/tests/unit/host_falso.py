"""Host falso para probar los scripts de operacion (scripts/*.sh, Fase 0).

2026-09-24. Hasta aca no habia backup programado (el drill mensual nunca
corrio), ni rollback (imagenes sin version), ni quien reiniciara un contenedor
`unhealthy` (`restart: always` no actua sobre eso), ni quien mirara el reloj,
el certificado o el disco (R11-02, R11-03, R11-05, R11-17, R11-20).

Los scripts corren en el VPS, pero su logica se prueba aca: cada test levanta
el script REAL con `bash` y un PATH con binarios falsos (`docker`, `curl`,
`rclone`, `df`, `timedatectl`, `openssl`, `sleep`, `sshd`, `ufw`, `apt-config`,
`fail2ban-client`, `msmtp`) que anotan cada llamada en
un archivo. Se afirma sobre el ORDEN y la presencia de esas llamadas: migrar
antes de recrear, no migrar en el rollback, no pasar de 3 reinicios por hora,
no marcar exito si la copia fuera del host fallo.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
DEPLOY = REPO_ROOT / "deploy"


def _bash() -> str | None:
    """El bash de Git en Windows (no el de WSL en System32); el del sistema en
    Linux."""
    sh = shutil.which("sh")
    if sh:
        hermano = Path(sh).with_name("bash.exe" if os.name == "nt" else "bash")
        if hermano.exists():
            return str(hermano)
    return shutil.which("bash")


BASH = _bash()
requiere_bash = pytest.mark.skipif(BASH is None, reason="hace falta bash")


# --- binarios falsos --------------------------------------------------------
#
# Los falsos anotan sus argumentos con `printf '%s\n'`, nunca con `echo`: en
# Linux `/bin/sh` es dash, cuyo `echo` interpreta `\n` y compania. El JSON de
# una alerta lleva `\n` escapado; con `echo` la llamada a curl quedaba partida
# en dos lineas de `calls` y el test del guard fallaba solo en CI (2026-09-26).
# En Git Bash `sh` es bash, que no interpreta: por eso pasaba en Windows.

_DOCKER = r"""#!/bin/sh
printf '%s\n' "docker $*" >> "$FAKE_DIR/calls"
[ "$1" != compose ] || printf '%s\n' "${NGINX_IMAGE_REF:-}" >> "$FAKE_DIR/compose_nginx_refs"
# FAKE_DOCKER_CUELGA=<subcomando>: el daemon no contesta (13/11: dockerd colgado
# con "context deadline exceeded"). Duerme con el sleep real, no con el falso.
if [ -n "${FAKE_DOCKER_CUELGA:-}" ] && [ "$1" = "$FAKE_DOCKER_CUELGA" ]; then
  exec "$FAKE_SLEEP_REAL" 30
fi
# El token de GitHub no tiene por que llegar a docker/compose: se anota si un
# `docker` lo hereda en el entorno.
[ -z "${DEPLOY_GITHUB_TOKEN:-}" ] || printf '%s\n' "docker $1 $2" >> "$FAKE_DIR/docker_ve_el_token"
ids_backend="$FAKE_DIR/backend_ids"
# El frontend tambien se renueva por replicas (2026-10-15): sus ids aparte.
ids_frontend="$FAKE_DIR/frontend_ids"
if [ "$1" = compose ]; then
  # docker-compose.prod.yml interpola ${APP_VERSION:?...}: sin la variable,
  # TODO comando de compose falla, no solo `up`.
  if [ -n "${FAKE_EXIGE_VERSION:-}" ] && [ -z "${APP_VERSION:-}" ]; then
    echo 'required variable APP_VERSION is missing a value' >&2
    exit 15
  fi
  # Directorio desde el que se hablo con compose (el proyecto sale de ahi).
  (pwd -W 2>/dev/null || pwd) > "$FAKE_DIR/cwd"
  shift
  case "$1" in
    version) echo "${FAKE_COMPOSE_VERSION:-2.29.1}"; exit 0 ;;
    config)
      if [ "$2" = --services ]; then
        for s in ${FAKE_SERVICES:-db redis_cache redis_state rabbitmq backend celery_worker celery_worker_interactive celery_beat frontend nginx}; do echo "$s"; done
        exit 0
      fi
      if [ "$2" = --format ] && [ "$3" = json ]; then
        imagen="${NGINX_IMAGE_REF:-${FAKE_NGINX_IMAGE:-nginx:1.30.7-alpine}}"
        if [ "${FAKE_EDGE_DESIRED_MODE:-legacy}" = retention-v1 ]; then
          source="$(realpath -m -- "${FAKE_COMPOSE_ASSET_STORE_PATH:-${ASSET_STORE_PATH:-/var/lib/shifty/release-assets}}")"
          printf '{"services":{"nginx":{"image":"%s","volumes":[{"type":"bind","source":"%s","target":"/var/www/shifty-assets","read_only":true}]}}}\n' "$imagen" "$source"
        else
          printf '{"services":{"nginx":{"image":"%s"}}}\n' "$imagen"
        fi
        exit 0
      fi
      if [ "$2" = --images ]; then
        [ -z "${FAKE_CONFIG_IMAGES_FAIL_ON:-}" ] || [ "${FAKE_CONFIG_IMAGES_FAIL_ON}" != "${APP_VERSION:-}" ] || exit 1
        shift 2
        for s in "$@"; do
          case "$s" in
            nginx)
              if [ "${FAKE_CONFIG_IMAGES_DEPENDENCY_FIRST:-0}" = 1 ]; then
                echo "${FAKE_CONFIG_DEPENDENCY_IMAGE:-ghcr.io/x/shifty-backend:$APP_VERSION}"
              fi
              echo "${NGINX_IMAGE_REF:-${FAKE_NGINX_IMAGE:-nginx:1.30.7-alpine}}" ;;
            backend|celery_worker|celery_worker_interactive|celery_beat)
              echo "${BACKEND_IMAGE_REF:-ghcr.io/x/shifty-backend:$APP_VERSION}" ;;
            frontend) echo "${FRONTEND_IMAGE_REF:-ghcr.io/x/shifty-frontend:$APP_VERSION}" ;;
            *) echo "ghcr.io/x/shifty-$s:$APP_VERSION" ;;
          esac
        done
        exit 0
      fi
      exit "${FAKE_CONFIG_EXIT:-0}" ;;
    ps)
      case "$*" in
        *" backend"*)
          [ -z "${FAKE_PS_BACKEND_FAIL_ON:-}" ] || [ "${FAKE_PS_BACKEND_FAIL_ON}" != "$APP_VERSION" ] || exit 1
          if [ "$2" = -q ] && [ -f "$FAKE_DIR/stopped_backend_ids" ]; then
            grep -vxFf "$FAKE_DIR/stopped_backend_ids" "$ids_backend" 2>/dev/null
          else
            cat "$ids_backend" 2>/dev/null
          fi
          exit 0 ;;
        *" frontend"*) cat "$ids_frontend" 2>/dev/null; exit 0 ;;
        *" db"*) [ -n "${FAKE_DB_DOWN:-}" ] || echo dbid; exit 0 ;;
        *" nginx"*)
          [ "${FAKE_NGINX_ABSENT:-0}" = 1 ] || echo nginxid
          exit 0 ;;
        *) echo dbid; cat "$ids_backend" "$ids_frontend" 2>/dev/null; echo nginxid; exit 0 ;;
      esac ;;
    pull) exit "${FAKE_PULL_EXIT:-0}" ;;
    run)
      # deploy.sh edge prueba la config nueva en un contenedor efimero.
      case "$*" in *" nginx nginx -t") exit "${FAKE_EDGE_NGINX_T_EXIT:-0}" ;; esac
      exit "${FAKE_MIGRATE_EXIT:-0}" ;;
    up)
      escala=$(printf '%s\n' "$*" | sed -n 's/.*--scale backend=\([0-9]*\).*/\1/p')
      if [ -n "$escala" ]; then
        # Compose may start existing stopped containers with their old image.
        rm -f "$FAKE_DIR/stopped_backend_ids"
        actuales=$(grep -c . "$ids_backend" 2>/dev/null || true)
        n=$(cat "$FAKE_DIR/backend_counter" 2>/dev/null || printf '%s' "${actuales:-0}")
        case "$n" in ''|*[!0-9]*) n=${actuales:-0} ;; esac
        [ "$n" -ge "${actuales:-0}" ] || n=${actuales:-0}
        while [ "${actuales:-0}" -lt "$escala" ]; do
          n=$((n + 1)); actuales=$((actuales + 1)); echo "new$n-$APP_VERSION" >> "$ids_backend"
        done
        printf '%s\n' "$n" > "$FAKE_DIR/backend_counter"
        exit "${FAKE_UP_BACKEND_EXIT:-0}"
      fi
      # Frontend: las replicas nuevas se llaman front-new<n>-<version>.
      # FAKE_UP_FRONTEND_FALLA_EN=<version>: el `up` de esa version no queda
      # sano (las crea igual, como compose cuando --wait vence).
      escala=$(printf '%s\n' "$*" | sed -n 's/.*--scale frontend=\([0-9]*\).*/\1/p')
      if [ -n "$escala" ]; then
        actuales=$(grep -c . "$ids_frontend" 2>/dev/null || true)
        n=$(cat "$FAKE_DIR/frontend_counter" 2>/dev/null || printf '%s' "${actuales:-0}")
        case "$n" in ''|*[!0-9]*) n=${actuales:-0} ;; esac
        [ "$n" -ge "${actuales:-0}" ] || n=${actuales:-0}
        while [ "${actuales:-0}" -lt "$escala" ]; do
          n=$((n + 1)); actuales=$((actuales + 1)); echo "front-new$n-$APP_VERSION" >> "$ids_frontend"
        done
        printf '%s\n' "$n" > "$FAKE_DIR/frontend_counter"
        [ "${FAKE_UP_FRONTEND_FALLA_EN:-}" != "$APP_VERSION" ] || exit 1
        exit 0
      fi
      case "$*" in
        *" celery_worker "*)
          [ -z "${FAKE_UP_WORKERS_FAIL_ON:-}" ] || [ "${FAKE_UP_WORKERS_FAIL_ON}" != "$APP_VERSION" ] || exit 1 ;;
      esac
      case "$*" in
        *"--force-recreate"*" nginx"*)
          printf '%s\n' "${FAKE_EDGE_DESIRED_MODE:-legacy}" > "$FAKE_DIR/edge_mode"
          if [ "${FAKE_EDGE_DESIRED_MODE:-legacy}" = retention-v1 ]; then
            realpath -m -- "${ASSET_STORE_PATH:-/var/lib/shifty/release-assets}" > "$FAKE_DIR/edge_mount_source"
          else
            rm -f "$FAKE_DIR/edge_mount_source"
          fi ;;
      esac
      exit "${FAKE_UP_EXIT:-0}" ;;
    exec)
      if [ "$3" = db ]; then
        case "$*" in
          *pg_dumpall*)
            # Los globales salen por stdout; backup.sh los redirige al host.
            echo "CREATE ROLE shifty_app;"
            echo "ALTER ROLE shifty_app SET statement_timeout TO '30s';"
            exit "${FAKE_PG_DUMPALL_EXIT:-0}" ;;
        esac
        # pg_dump escribe en /backups del contenedor = BACKUP_DIR del host.
        for ultimo in "$@"; do :; done
        destino="$BACKUP_DIR${ultimo#/backups}"
        mkdir -p "$destino"
        echo toc > "$destino/toc.dat"
        exit "${FAKE_PG_DUMP_EXIT:-0}"
      fi
      if [ "$3" = redis_state ]; then
        # redis-cli INFO memory; checks.sh lee used_memory y maxmemory.
        cat "$FAKE_DIR/redis_info" 2>/dev/null
        exit "${FAKE_REDIS_EXIT:-0}"
      fi
      if [ "$3" = rabbitmq ]; then
        # FAKE_RABBIT_CUELGA=1: el CLI de RabbitMQ no contesta (nodo trabado o
        # daemon de docker lento). Duerme con el sleep real.
        if [ -n "${FAKE_RABBIT_CUELGA:-}" ]; then
          exec "$FAKE_SLEEP_REAL" 30
        fi
        # Por defecto, lo que imprime RabbitMQ 3.13.7 sin alarmas. Sin `:`:
        # FAKE_RABBIT_ALARMS='' es una salida vacia de verdad.
        sin_alarmas='{"alarms":[],"node":"rabbit@rabbitmq","result":"ok"}'
        printf '%s
' "${FAKE_RABBIT_ALARMS-$sin_alarmas}"
        exit "${FAKE_RABBIT_EXIT:-0}"
      fi
      exit "${FAKE_NGINX_EXIT:-0}" ;;
    logs) cat "$FAKE_DIR/nginx.log" 2>/dev/null; exit 0 ;;
    *) exit 0 ;;
  esac
fi
case "$1" in
  # FAKE_PS_EXIT: `docker ps` que falla sin colgarse (daemon caido: "Cannot
  # connect to the Docker daemon").
  ps) for id in ${FAKE_UNHEALTHY_IDS:-}; do echo "$id"; done; exit "${FAKE_PS_EXIT:-0}" ;;
  image)
    # docker image inspect [-f FORMATO] IMAGEN
    for imagen in "$@"; do :; done
    if [ -n "${FAKE_MISSING_TAG:-}" ] && [ "${imagen##*:}" = "$FAKE_MISSING_TAG" ]; then
      echo "Error: No such image: $imagen" >&2
      exit 1
    fi
    if [ -n "${FAKE_MISSING_REF:-}" ] && [ "$imagen" = "$FAKE_MISSING_REF" ]; then
      echo "Error: No such image: $imagen" >&2
      exit 1
    fi
    case "$*" in
      *org.opencontainers.image.revision*) echo "${FAKE_SOURCE_SHA:-}" ;;
      *com.shifty.release-id*) echo "${FAKE_RELEASE_TAG:-}" ;;
      *RepoDigests*)
        case "$imagen" in
          "${FAKE_RUNNING_BACKEND_IMAGE_ID:-}") printf '%s\n' "${FAKE_BACKEND_REPO_DIGESTS:-}" ;;
          "${FAKE_RUNNING_FRONTEND_IMAGE_ID:-}") printf '%s\n' "${FAKE_FRONTEND_REPO_DIGESTS:-}" ;;
          "${FAKE_RUNNING_NGINX_IMAGE_ID:-}") printf '%s\n' "${FAKE_NGINX_REPO_DIGESTS:-}" ;;
          *shifty-backend*) printf '%s\n' "${FAKE_BACKEND_REPO_DIGESTS:-}" ;;
          *shifty-frontend*) printf '%s\n' "${FAKE_FRONTEND_REPO_DIGESTS:-}" ;;
          *shifty-nginx*) printf '%s\n' "${FAKE_NGINX_REPO_DIGESTS:-}" ;;
          *) echo "${FAKE_REPO_DIGESTS:-}" ;;
        esac ;;
      *.Id*)
        case "$imagen" in
          "${FAKE_RUNNING_BACKEND_IMAGE_ID:-}") echo "$imagen" ;;
          "${FAKE_RUNNING_FRONTEND_IMAGE_ID:-}") echo "$imagen" ;;
          "${FAKE_RUNNING_NGINX_IMAGE_ID:-}") echo "$imagen" ;;
          "${FAKE_BOOTSTRAP_BACKEND_REF:-}") echo "${FAKE_RUNNING_BACKEND_IMAGE_ID:-sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}" ;;
          "${FAKE_BOOTSTRAP_FRONTEND_REF:-}") echo "${FAKE_RUNNING_FRONTEND_IMAGE_ID:-sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" ;;
          *shifty-backend*) echo "${FAKE_BACKEND_IMAGE_ID:-sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}" ;;
          *shifty-frontend*) echo "${FAKE_FRONTEND_IMAGE_ID:-sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" ;;
          *nginx@sha256:*) echo "${FAKE_RUNNING_NGINX_IMAGE_ID:-sha256:igual}" ;;
          *shifty-nginx*) echo "${FAKE_RUNNING_NGINX_IMAGE_ID:-${FAKE_NGINX_IMAGE_ID:-${FAKE_IMAGE_ID:-sha256:igual}}}" ;;
          *) echo "${FAKE_IMAGE_ID:-sha256:igual}" ;;
        esac ;;
    esac ;;
  create)
    for imagen in "$@"; do :; done
    if [ -n "${FAKE_BOOTSTRAP_FRONTEND_REF:-}" ] && [ "$imagen" = "$FAKE_BOOTSTRAP_FRONTEND_REF" ]; then
      echo "${FAKE_BOOTSTRAP_ASSET_CONTAINER:-legacy-asset-container}"
    else
      echo "${FAKE_ASSET_CONTAINER:-asset-container}"
    fi
    exit 0 ;;
  cp)
    [ "${FAKE_DOCKER_CP_EXIT:-0}" = 0 ] || exit "$FAKE_DOCKER_CP_EXIT"
    destino="$3"
    mkdir -p "$destino"
    case "$2" in
      legacy-asset-container:*) origen="${FAKE_ASSET_SOURCE_BOOTSTRAP:-$FAKE_ASSET_SOURCE}" ;;
      *) origen="$FAKE_ASSET_SOURCE" ;;
    esac
    cp -R "$origen/." "$destino/"
    exit 0 ;;
  inspect)
    formato="$3"; shift 3
    for id in "$@"; do
      # Servicio por convencion de nombre: shifty-<servicio>-<n>.
      svc="${id%-[0-9]*}"; svc="${svc#shifty-}"
      case "$formato" in
        *com.shifty.edge-mode*)
          modo=$(cat "$FAKE_DIR/edge_mode" 2>/dev/null || printf 'unknown')
          case "$modo" in
            retention-v1)
              source=$(cat "$FAKE_DIR/edge_mount_source" 2>/dev/null || printf '%s' "${FAKE_EDGE_MOUNT_SOURCE:-/var/lib/shifty/release-assets}")
              echo "retention-v1|mounted:$source:false" ;;
            legacy) echo '|' ;;
            *) echo 'invalid|true' ;;
          esac ;;
        *Config.Image*)
          case "$id" in nginxid)
            if [ -n "${FAKE_RUNNING_NGINX_CONFIG_IMAGE:-}" ]; then
              echo "$FAKE_RUNNING_NGINX_CONFIG_IMAGE"
            elif [ -n "${FAKE_RUNNING_VERSION:-}" ]; then
              echo "ghcr.io/enriquemartinez26/shifty-nginx:$FAKE_RUNNING_VERSION"
            else
              echo "ghcr.io/x/shifty-nginx:"
            fi ;;
            front*|*frontend*) if [ -n "${FAKE_RUNNING_VERSION:-}" ]; then echo "ghcr.io/enriquemartinez26/shifty-frontend:$FAKE_RUNNING_VERSION"; else echo "ghcr.io/x/shifty-frontend:"; fi ;;
            *) if [ -n "${FAKE_RUNNING_BACKEND_CONFIG_IMAGE:-}" ]; then echo "$FAKE_RUNNING_BACKEND_CONFIG_IMAGE"; elif [ -n "${FAKE_RUNNING_VERSION:-}" ]; then echo "ghcr.io/enriquemartinez26/shifty-backend:$FAKE_RUNNING_VERSION"; else echo "ghcr.io/x/shifty-backend:"; fi ;;
          esac ;;
        *compose.service*) echo "/$id $svc" ;;
        *Health*) echo "/$id ${FAKE_HEALTH:-healthy}" ;;
        *.Image*)
          case "$id" in nginxid) cat "$FAKE_DIR/nginx_image_id" 2>/dev/null || echo "${FAKE_RUNNING_NGINX_IMAGE_ID:-sha256:igual}" ;;
            front*|*frontend*) echo "${FAKE_RUNNING_FRONTEND_IMAGE_ID:-sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" ;;
            *) echo "${FAKE_RUNNING_BACKEND_IMAGE_ID:-${FAKE_RUNNING_IMAGE_ID:-sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}}" ;; esac ;;
        *) echo "/$id" ;;
      esac
    done
    # FAKE_INSPECT_EXIT: `docker inspect` que falla sin colgarse.
    exit "${FAKE_INSPECT_EXIT:-0}" ;;
  stop)
    [ -z "${APP_VERSION:-}" ] || [ "${FAKE_STOP_FAIL_ON:-}" != "$APP_VERSION" ] || exit 1
    shift 3
    for id in "$@"; do
      if grep -qxF "$id" "$ids_backend" 2>/dev/null; then
        printf '%s\n' "$id" >> "$FAKE_DIR/stopped_backend_ids"
      fi
    done ;;
  rm)
    shift
    for id in "$@"; do
      [ "$id" = -f ] && continue
      for ids in "$ids_backend" "$ids_frontend"; do
        [ -f "$ids" ] || continue
        grep -v -x "$id" "$ids" > "$ids.tmp" 2>/dev/null || true
        mv "$ids.tmp" "$ids"
      done
    done ;;
  # FAKE_RESTART_FALLA=<nombre>: solo el restart de ese contenedor falla (13/11:
  # dockerd devolvia "context deadline exceeded").
  restart)
    [ "${FAKE_RESTART_FALLA:-}" != "$2" ] || exit 1
    exit "${FAKE_RESTART_EXIT:-0}" ;;
  stats) printf 'shifty-backend-1\t1.5%%\t120MiB / 512MiB\t%s\t1kB / 2kB\t0B / 0B\t12\n' "${FAKE_MEM_PERC:-23.4%}" ;;
esac
exit 0
"""

_REGISTRA = r"""#!/bin/sh
printf '%s\n' "{nombre} $*" >> "$FAKE_DIR/calls"
exit "${{{variable}:-0}}"
"""

# curl: la API de GitHub (deploy.sh pregunta si Quality paso para el sha)
# contesta lo que diga gh_runs, con su propio codigo de salida; el resto
# (compuerta, alertas) sale con FAKE_CURL_EXIT, como siempre. En gh_runs,
# `__SHA__` se reemplaza por el `head_sha` de la URL (la corrida del sha que se
# pidio). Lo que curl lee por stdin con `-K -` (cabeceras con secretos, fuera
# de argv) queda en curl_config.
_CURL = r"""#!/bin/sh
printf '%s\n' "curl $*" >> "$FAKE_DIR/calls"
case " $* " in
  *" -K - "* | *" --config - "*) cat >> "$FAKE_DIR/curl_config" ;;
esac
case "$*" in
  *api.github.com/*/actions/workflows/*)
    sha="$(printf '%s\n' "$*" | sed -n 's/.*head_sha=\([A-Za-z0-9_.-]*\).*/\1/p')"
    [ -f "$FAKE_DIR/gh_runs" ] && sed "s/__SHA__/$sha/g" "$FAKE_DIR/gh_runs"
    exit "${FAKE_GH_EXIT:-0}" ;;
  *shifty.example.com/*)
    if [ -n "${FAKE_HEALTH_CURL_FAIL_ON:-}" ] && [ "$APP_VERSION" = "$FAKE_HEALTH_CURL_FAIL_ON" ]; then
      exit 22
    fi ;;
esac
exit "${FAKE_CURL_EXIT:-0}"
"""

# msmtp: anota la llamada y guarda cada mail (cabeceras y cuerpo que llegan por
# stdin) en `mails`, separados por una linea `=====`. Nunca sale un mail real.
_MSMTP = r"""#!/bin/sh
printf '%s\n' "msmtp $*" >> "$FAKE_DIR/calls"
cat >> "$FAKE_DIR/mails"
printf '=====\n' >> "$FAKE_DIR/mails"
exit "${FAKE_MSMTP_EXIT:-0}"
"""

# Endurecimiento del host (scripts/host-hardening-check.sh). Cada falso
# devuelve el archivo homonimo de FAKE_DIR; crear_host deja el host sano.
_DESDE_ARCHIVO = r"""#!/bin/sh
printf '%s\n' "{nombre} $*" >> "$FAKE_DIR/calls"
cat "$FAKE_DIR/{archivo}" 2>/dev/null
exit "${{{variable}:-0}}"
"""

_SSHD = r"""#!/bin/sh
printf '%s\n' "sshd $*" >> "$FAKE_DIR/calls"
case "$*" in
  *"-C user=deploy,"*) cat "$FAKE_DIR/sshd_T_deploy" ;;
  *) cat "$FAKE_DIR/sshd_T" ;;
esac
exit "${FAKE_SSHD_EXIT:-0}"
"""

# `sshd -T` (minusculas, como lo imprime OpenSSH) del host endurecido.
SSHD_SANO = (
    "port 22\n"
    "permitrootlogin no\n"
    "pubkeyauthentication yes\n"
    "passwordauthentication no\n"
    "kbdinteractiveauthentication no\n"
)
# /etc/ssh/sshd_config de Ubuntu 24.04 (lo relevante): incluye los drop-ins
# antes de sus propias lineas y trae el ejemplo de Match comentado. Ubuntu
# escribe la ruta absoluta; aca va relativa (sshd la resuelve contra el
# directorio del archivo) porque en Windows la ruta del test es `C:/...`.
SSHD_CONFIG_SANO = (
    "Include sshd_config.d/*.conf\n"
    "KbdInteractiveAuthentication no\n"
    "UsePAM yes\n"
    "Subsystem sftp /usr/lib/openssh/sftp-server\n"
    "# Example of overriding settings on a per-user basis\n"
    "#Match User anoncvs\n"
    "#\tX11Forwarding no\n"
    "#\tPasswordAuthentication yes\n"
)
# Los drop-ins del runbook (00) y el de cloud-init (50, gana el 00).
SSHD_DROPINS_SANOS = {
    "00-shifty-hardening.conf": (
        "PubkeyAuthentication yes\n"
        "PasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\n"
        "PermitRootLogin no\n"
    ),
    "50-cloud-init.conf": "PasswordAuthentication yes\n",
}
# `ufw status verbose` con solo 22, 80 y 443 abiertos.
UFW_SANO = (
    "Status: active\n"
    "Logging: on (low)\n"
    "Default: deny (incoming), allow (outgoing), disabled (routed)\n"
    "New profiles: skip\n"
    "\n"
    "To                         Action      From\n"
    "--                         ------      ----\n"
    "22/tcp                     ALLOW IN    Anywhere\n"
    "80/tcp                     ALLOW IN    Anywhere\n"
    "443/tcp                    ALLOW IN    Anywhere\n"
    "22/tcp (v6)                ALLOW IN    Anywhere (v6)\n"
    "80/tcp (v6)                ALLOW IN    Anywhere (v6)\n"
    "443/tcp (v6)               ALLOW IN    Anywhere (v6)\n"
)
# `apt-config dump` (lo relevante) de un Ubuntu con unattended-upgrades de
# fabrica: solo el bolsillo de la version y los de seguridad.
APT_SANO = (
    'APT::Periodic::Update-Package-Lists "1";\n'
    'APT::Periodic::Unattended-Upgrade "1";\n'
    'Unattended-Upgrade::Allowed-Origins "";\n'
    'Unattended-Upgrade::Allowed-Origins:: "${distro_id}:${distro_codename}";\n'
    'Unattended-Upgrade::Allowed-Origins:: "${distro_id}:${distro_codename}-security";\n'
    'Unattended-Upgrade::Allowed-Origins:: "${distro_id}ESMApps:${distro_codename}-apps-security";\n'
    'Unattended-Upgrade::Automatic-Reboot "false";\n'
)


def escribir_redis_info(ruta: Path, *, usada: int, maxima: int = 48 * 1048576) -> None:
    """Lo que devuelve `redis-cli INFO memory` (lineas con CRLF, como Redis).
    Por defecto, el maxmemory de redis_state (48mb)."""
    ruta.write_bytes(
        (
            "# Memory\r\n"
            f"used_memory:{usada}\r\n"
            f"used_memory_human:{usada / 1048576:.2f}M\r\n"
            f"maxmemory:{maxima}\r\n"
            f"maxmemory_human:{maxima / 1048576:.2f}M\r\n"
            "maxmemory_policy:noeviction\r\n"
        ).encode()
    )


def corrida_de_quality(**cambios: object) -> dict[str, object]:
    """Una corrida de `GET .../actions/workflows/quality.yml/runs`, con los
    campos que mira deploy.sh y objetos anidados como los reales (repository
    tiene su propio `name`, head_commit un mensaje con llaves y comillas). Por
    defecto: Quality de un push a main, terminada en verde, para el sha que se
    pidio (`__SHA__`, ver _CURL)."""
    corrida: dict[str, object] = {
        "id": 45080249904,
        "name": "Quality",
        "head_branch": "main",
        "head_sha": "__SHA__",
        "path": ".github/workflows/quality.yml",
        "event": "push",
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
        "pull_requests": [],
        "head_commit": {
            "id": "__SHA__",
            "message": 'Merge "x" {status: "completed", conclusion: "failure"} \\ [y]',
        },
        "repository": {"id": 1, "name": "shifty", "full_name": "o/shifty"},
    }
    corrida.update(cambios)
    return corrida


def escribir_corridas_de_quality(
    ruta: Path,
    *,
    verdes: int = 0,
    corridas: list[dict[str, object]] | None = None,
    total: int | None = None,
) -> None:
    """Respuesta de la API de GitHub a la busqueda de corridas de Quality de
    un sha, indentada como la devuelve api.github.com. `verdes` corridas por
    defecto (corrida_de_quality) o la lista `corridas`; `total_count` es la
    cantidad de corridas salvo que se pase `total`."""
    lista = (
        corridas
        if corridas is not None
        else [corrida_de_quality(id=45080249904 + i) for i in range(verdes)]
    )
    cuerpo = {
        "total_count": len(lista) if total is None else total,
        "workflow_runs": lista,
    }
    ruta.write_text(json.dumps(cuerpo, indent=2) + "\n", encoding="utf-8", newline="\n")


# date: la hora UTC (HH:MM) que ve la ventana del modo sin estado de alert()
# sale de FAKE_HORA_UTC; todo lo demas lo contesta el date real.
_DATE = r"""#!/bin/sh
if [ "$*" = "-u +%H:%M" ] && [ -n "${FAKE_HORA_UTC:-}" ]; then
  printf '%s\n' "$FAKE_HORA_UTC"
  exit 0
fi
exec "$FAKE_DATE_REAL" "$@"
"""


def con_hora_utc(host: Host) -> None:
    """Pone un `date` falso delante del PATH del host: cada corrida elige la
    hora UTC con FAKE_HORA_UTC=HH:MM. Solo para los tests que la necesitan:
    un sh por cada `date` (cada linea de log) es lento en Git Bash."""
    assert BASH is not None
    herramientas = str(Path(BASH).parent)
    date_real = shutil.which("date", path=herramientas) or shutil.which("date")
    assert date_real, "hace falta el date de coreutils"
    directorio = host.raiz / "hora"
    directorio.mkdir()
    _ejecutable(directorio / "date", _DATE)
    host.env["FAKE_DATE_REAL"] = Path(date_real).as_posix()
    host.env["PATH"] = os.pathsep.join([str(directorio), host.env["PATH"]])


# touch: no puede CREAR un archivo cuya ruta matchee el patron glob
# FAKE_TOUCH_SIN_ESPACIO (inodos agotados o ENOSPC: el directorio pasa `[ -w ]`
# y no admite archivos nuevos); uno que ya existe se actualiza. alert() crea con
# touch la prueba de escritura y los sellos del silencio.
_TOUCH = r"""#!/bin/sh
for ultimo in "$@"; do :; done
if [ -n "${FAKE_TOUCH_SIN_ESPACIO:-}" ] && [ ! -e "$ultimo" ]; then
  case "$ultimo" in
    $FAKE_TOUCH_SIN_ESPACIO)
      printf "touch: cannot touch '%s': No space left on device\n" "$ultimo" >&2
      exit 1 ;;
  esac
fi
exec "$FAKE_TOUCH_REAL" "$@"
"""


def sin_espacio_para_crear(host: Host, patron: str) -> None:
    """Pone un `touch` falso delante del PATH del host: no crea los archivos que
    matcheen `patron` (glob). Solo para los tests que lo necesitan."""
    assert BASH is not None
    herramientas = str(Path(BASH).parent)
    touch_real = shutil.which("touch", path=herramientas) or shutil.which("touch")
    assert touch_real, "hace falta el touch de coreutils"
    directorio = host.raiz / "sin-espacio"
    directorio.mkdir()
    _ejecutable(directorio / "touch", _TOUCH)
    host.env["FAKE_TOUCH_REAL"] = Path(touch_real).as_posix()
    host.env["FAKE_TOUCH_SIN_ESPACIO"] = patron
    host.env["PATH"] = os.pathsep.join([str(directorio), host.env["PATH"]])


_DF = r"""#!/bin/sh
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/sda1 100 50 50 ${FAKE_DISK_USE:-42}% /"
"""

_TIMEDATECTL = r"""#!/bin/sh
echo "${FAKE_NTP:-yes}"
"""

_OPENSSL = r"""#!/bin/sh
case "$1" in
  s_client) cat > /dev/null; echo "-----BEGIN CERTIFICATE-----" ;;
  x509) cat > /dev/null; [ -n "${FAKE_CERT_END:-}" ] && echo "notAfter=$FAKE_CERT_END" ;;
esac
exit 0
"""


# --- flags que entiende Compose ---------------------------------------------
#
# 2026-10-02: `scripts/deploy.sh` migraba con `compose run ... --no-build`, un
# flag que `docker compose run` no tuvo nunca (solo `up`/`create`): Compose
# 5.5.1 frena con "unknown flag: --no-build" y el deploy muere al migrar. El
# `docker` falso aceptaba cualquier cosa y el test afirmaba ese mismo string,
# asi que no podia verlo. Ahora cada llamada a compose que hacen los scripts
# se valida contra los flags de la version MINIMA soportada (Compose 2.24.0,
# DEPLOY_MIN_COMPOSE): lo que entienda la minima lo entienden las siguientes.
# Fuente: docker/compose v2.24.0, cmd/compose/{up,create,run,exec,config,ps,
# pull,logs,version}.go. Un flag nuevo en un script va aca solo si existe en
# esa version (`--pull` de `run` aparecio recien en 2.33.0).
#
# Por subcomando: (flags booleanos, flags con valor). Largo y corto, sin guion.
_GLOBALES: tuple[set[str], set[str]] = ({"dry-run"}, set())
_FLAGS_COMPOSE_2_24: dict[str, tuple[set[str], set[str]]] = {
    "up": (
        {
            "detach",
            "d",
            "build",
            "no-build",
            "remove-orphans",
            "no-color",
            "no-log-prefix",
            "force-recreate",
            "no-recreate",
            "no-start",
            "abort-on-container-exit",
            "timestamps",
            "no-deps",
            "always-recreate-deps",
            "renew-anon-volumes",
            "V",
            "quiet-pull",
            "attach-dependencies",
            "wait",
        },
        {
            "pull",
            "scale",
            "exit-code-from",
            "timeout",
            "t",
            "attach",
            "no-attach",
            "wait-timeout",
        },
    ),
    "run": (
        {
            "detach",
            "d",
            "rm",
            "no-TTY",
            "T",
            "no-deps",
            "use-aliases",
            "service-ports",
            "P",
            "quiet-pull",
            "build",
            "remove-orphans",
            "interactive",
            "i",
            "tty",
            "t",
        },
        {
            "env",
            "e",
            "label",
            "l",
            "name",
            "user",
            "u",
            "workdir",
            "w",
            "entrypoint",
            "cap-add",
            "cap-drop",
            "volume",
            "v",
            "publish",
            "p",
        },
    ),
    "exec": (
        {"detach", "d", "privileged", "no-TTY", "T", "interactive", "i", "tty", "t"},
        {"env", "e", "index", "user", "u", "workdir", "w"},
    ),
    "config": (
        {
            "resolve-image-digests",
            "quiet",
            "q",
            "no-interpolate",
            "no-normalize",
            "no-path-resolution",
            "no-consistency",
            "services",
            "volumes",
            "profiles",
            "images",
        },
        {"format", "hash", "output", "o"},
    ),
    "ps": (
        {"quiet", "q", "services", "orphans", "all", "a", "no-trunc"},
        {"format", "filter", "status"},
    ),
    "pull": (
        {
            "quiet",
            "q",
            "include-deps",
            "parallel",
            "no-parallel",
            "ignore-pull-failures",
            "ignore-buildable",
        },
        {"policy"},
    ),
    "logs": (
        {"follow", "f", "no-color", "no-log-prefix", "timestamps", "t"},
        {"index", "since", "until", "tail", "n"},
    ),
    "version": ({"short"}, {"format", "f"}),
}
# `run` y `exec` cortan los flags en el primer argumento suelto (el servicio):
# lo que sigue es el comando del contenedor. El resto los acepta en cualquier
# lugar (por defecto cobra intercala flags y argumentos).
_SIN_INTERCALAR = {"run", "exec"}


def flags_rechazados_por_compose(argumentos: list[str]) -> list[str]:
    """Los flags de `docker compose <argumentos>` que Compose 2.24 rechaza.

    `argumentos` empieza en el subcomando (sin `docker compose`). Un
    subcomando que los scripts no usan no se valida."""
    if not argumentos or argumentos[0] not in _FLAGS_COMPOSE_2_24:
        return []
    subcomando, resto = argumentos[0], argumentos[1:]
    booleanos = _FLAGS_COMPOSE_2_24[subcomando][0] | _GLOBALES[0]
    con_valor = _FLAGS_COMPOSE_2_24[subcomando][1] | _GLOBALES[1]
    rechazados: list[str] = []
    i = 0
    while i < len(resto):
        arg = resto[i]
        i += 1
        if arg == "--":
            break
        if not arg.startswith("-") or arg == "-":
            if subcomando in _SIN_INTERCALAR:
                break
            continue
        if arg.startswith("--"):
            nombre, igual, _ = arg[2:].partition("=")
            if nombre in con_valor:
                i += 0 if igual else 1
            elif nombre not in booleanos:
                rechazados.append(f"{subcomando} --{nombre}")
            continue
        # Cortos, quiza juntos (`-dT`); uno con valor se come el resto.
        cortos = arg[1:]
        for j, letra in enumerate(cortos):
            if letra in con_valor:
                i += 0 if cortos[j + 1 :] else 1
                break
            if letra not in booleanos:
                rechazados.append(f"{subcomando} -{letra}")
    return rechazados


def _llamadas_con_flags_invalidos(llamadas: list[str]) -> list[str]:
    malas = []
    for llamada in llamadas:
        partes = llamada.split()
        if partes[:2] == ["docker", "compose"]:
            rechazados = flags_rechazados_por_compose(partes[2:])
            if rechazados:
                malas.append(f"{llamada}  <- {', '.join(rechazados)}")
    return malas


@dataclass
class Host:
    raiz: Path
    fake: Path
    repo: Path
    state: Path
    backups: Path
    env: dict[str, str]

    def llamadas(self) -> list[str]:
        archivo = self.fake / "calls"
        if not archivo.exists():
            return []
        return archivo.read_text(encoding="utf-8").splitlines()

    def mails(self) -> list[str]:
        """Los mails que le llegaron al msmtp falso, en orden."""
        archivo = self.fake / "mails"
        if not archivo.exists():
            return []
        texto = archivo.read_text(encoding="utf-8")
        return [m for m in texto.split("=====\n") if m.strip()]

    def alertar(self, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        """`alert <args>` de scripts/lib/common.sh en un proceso bash nuevo,
        estricto como los scripts que la usan."""
        assert BASH is not None
        common = (SCRIPTS / "lib" / "common.sh").as_posix()
        return subprocess.run(
            [BASH, "-c", 'set -euo pipefail; . "$0"; alert "$@"', common, *args],
            cwd=self.repo,
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def correr(
        self, script: str, *args: str, **extra: str
    ) -> subprocess.CompletedProcess[str]:
        return self.correr_desde(self.repo, script, *args, **extra)

    def correr_desde(
        self, cwd: Path, script: str, *args: str, **extra: str
    ) -> subprocess.CompletedProcess[str]:
        """Como `correr`, pero con otro directorio actual.

        Falla si el script le paso a compose un flag que Compose 2.24 no
        entiende: el `docker` falso lo aceptaria y el real no."""
        assert BASH is not None
        resultado = subprocess.run(
            [BASH, str(SCRIPTS / script), *args],
            cwd=cwd,
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        malas = _llamadas_con_flags_invalidos(self.llamadas())
        assert not malas, "flags que `docker compose` 2.24 no acepta:\n" + "\n".join(
            malas
        )
        return resultado


def _ejecutable(ruta: Path, contenido: str) -> None:
    ruta.write_text(contenido, encoding="utf-8", newline="\n")
    ruta.chmod(0o755)


_MV = r"""#!/bin/sh
for dest do :; done
case "$dest" in
  */.deploy/"$FAKE_MARKER_FAIL_NAME")
    if [ "${FAKE_MARKER_FAIL_ON:-}" = "$APP_VERSION" ]; then
      printf '%s\n' 'simulated failure publishing deploy marker' >&2
      exit 1
    fi ;;
esac
exec "$FAKE_MV_REAL" "$@"
"""


def fail_marker_publish(host: Host, marker: str, version: str) -> None:
    """Fail only the final rename of one marker, on the requested version."""
    assert BASH is not None
    mv = shutil.which("mv", path=str(Path(BASH).parent)) or shutil.which("mv")
    assert mv, "mv from coreutils is required"
    _ejecutable(host.raiz / "bin" / "mv", _MV)
    host.env.update(
        FAKE_MV_REAL=Path(mv).as_posix(),
        FAKE_MARKER_FAIL_NAME=marker,
        FAKE_MARKER_FAIL_ON=version,
    )


def escribir_meminfo(
    ruta: Path,
    *,
    total_mib: int = 7936,
    disponible_mib: int = 2048,
    swap_mib: int = 2048,
    swap_libre_mib: int = 2048,
) -> None:
    """Un /proc/meminfo con los campos que lee checks.sh (en kB, como el
    kernel). Por defecto, el VPS de 8 GB sano: 2 GiB disponibles y swap sin
    usar."""
    ruta.write_text(
        f"MemTotal:       {total_mib * 1024} kB\n"
        f"MemFree:        {disponible_mib * 512} kB\n"
        f"MemAvailable:   {disponible_mib * 1024} kB\n"
        f"SwapTotal:      {swap_mib * 1024} kB\n"
        f"SwapFree:       {swap_libre_mib * 1024} kB\n",
        encoding="utf-8",
        newline="\n",
    )


def crear_host(tmp_path: Path) -> Host:
    """Arma el host falso; cada archivo de tests lo expone como fixture `host`."""
    if BASH is None:
        pytest.skip("hace falta bash")
    fake = tmp_path / "fake"
    bin_dir = tmp_path / "bin"
    repo = tmp_path / "repo"
    state = tmp_path / "state"
    backups = tmp_path / "backups"
    for d in (fake, bin_dir, repo, state, backups):
        d.mkdir()
    (repo / "scripts").mkdir()
    shutil.copy2(SCRIPTS / "release-assets.sh", repo / "scripts" / "release-assets.sh")
    _ejecutable(bin_dir / "docker", _DOCKER)
    _ejecutable(bin_dir / "curl", _CURL)
    _ejecutable(bin_dir / "python3", '#!/bin/sh\nexec python "$@"\n')
    for nombre, variable in (
        ("rclone", "FAKE_RCLONE_EXIT"),
        ("sleep", "FAKE_SLEEP_EXIT"),
        ("logger", "FAKE_LOGGER_EXIT"),
    ):
        _ejecutable(
            bin_dir / nombre, _REGISTRA.format(nombre=nombre, variable=variable)
        )
    _ejecutable(bin_dir / "msmtp", _MSMTP)
    _ejecutable(bin_dir / "df", _DF)
    _ejecutable(bin_dir / "timedatectl", _TIMEDATECTL)
    _ejecutable(bin_dir / "openssl", _OPENSSL)
    # checks.sh lee la memoria del host de aca, no del /proc/meminfo de la
    # maquina que corre los tests: un runner con poca memoria libre no puede
    # volver rojo un test.
    escribir_meminfo(fake / "meminfo")
    (fake / "os-release").write_text(
        "ID=ubuntu\nVERSION_CODENAME=noble\n", encoding="utf-8", newline="\n"
    )
    for nombre, archivo, variable, contenido in (
        ("ufw", "ufw_status", "FAKE_UFW_EXIT", UFW_SANO),
        ("apt-config", "apt_config", "FAKE_APT_EXIT", APT_SANO),
        ("fail2ban-client", "fail2ban", "FAKE_FAIL2BAN_EXIT", ""),
    ):
        _ejecutable(
            bin_dir / nombre,
            _DESDE_ARCHIVO.format(nombre=nombre, archivo=archivo, variable=variable),
        )
        (fake / archivo).write_text(contenido, encoding="utf-8", newline="\n")
    _ejecutable(bin_dir / "sshd", _SSHD)
    for nombre in ("sshd_T", "sshd_T_deploy"):
        (fake / nombre).write_text(SSHD_SANO, encoding="utf-8", newline="\n")
    dropins = fake / "sshd_config.d"
    dropins.mkdir()
    for nombre, contenido in SSHD_DROPINS_SANOS.items():
        (dropins / nombre).write_text(contenido, encoding="utf-8", newline="\n")
    (fake / "sshd_config").write_text(SSHD_CONFIG_SANO, encoding="utf-8", newline="\n")
    # redis_state al 20 % de sus 48 MB.
    escribir_redis_info(fake / "redis_info", usada=10 * 1048576)
    # El sha que se despliega paso Quality en main.
    escribir_corridas_de_quality(fake / "gh_runs", verdes=1)
    # La carga que lee el guard: la de un host tranquilo, salvo que el test la
    # cambie (la del runner no puede decidir si el guard reinicia).
    (fake / "loadavg").write_text(
        "0.10 0.20 0.30 1/200 4242\n", encoding="utf-8", newline="\n"
    )
    # Git Bash en Windows: /usr/bin (find, sort, sha256sum de GNU) antes que
    # System32, donde `find` es otro programa.
    herramientas = str(Path(BASH).parent)
    sleep_real = shutil.which("sleep", path=herramientas) or shutil.which("sleep")
    assert sleep_real, "hace falta el sleep de coreutils"
    rutas = [str(bin_dir), herramientas, os.environ.get("PATH", "")]
    # Git Bash no trae flock (util-linux) y sin flock el guard no reinicia
    # (modo observacion, revision del 2026-11-15). En Windows, al final del
    # PATH, un falso que siempre da el lock: los tests de reinicio prueban lo
    # de siempre. La exclusividad real la prueban en Linux los tests con
    # _requiere("flock").
    if not (shutil.which("flock", path=herramientas) or shutil.which("flock")):
        flock_falso = tmp_path / "flock-falso"
        flock_falso.mkdir()
        _ejecutable(flock_falso / "flock", "#!/bin/sh\nexit 0\n")
        rutas.append(str(flock_falso))
    env = {
        **os.environ,
        "PATH": os.pathsep.join(rutas),
        "FAKE_DIR": fake.as_posix(),
        "SHIFTY_OPS_ENV": (tmp_path / "no-existe.env").as_posix(),
        "SHIFTY_DIR": repo.as_posix(),
        "SHIFTY_STATE_DIR": state.as_posix(),
        # El respaldo en tmpfs (/run/shifty en el host): nunca el del runner.
        "SHIFTY_RUN_DIR": (tmp_path / "run").as_posix(),
        "BACKUP_DIR": backups.as_posix(),
        "COMPOSE_PROJECT_NAME": "shifty",
        "HOST_MEMINFO": (fake / "meminfo").as_posix(),
        # El runner puede tener su propio /var/run/reboot-required.
        "HARDENING_REBOOT_FLAG": (fake / "reboot-required").as_posix(),
        "HARDENING_OS_RELEASE": (fake / "os-release").as_posix(),
        "HARDENING_SSHD_CONFIG": (fake / "sshd_config").as_posix(),
        "GUARD_LOADAVG_FILE": (fake / "loadavg").as_posix(),
        "FAKE_SLEEP_REAL": Path(sleep_real).as_posix(),
    }
    for variable in (
        "APP_VERSION",
        "DOMAIN",
        "ALERT_WEBHOOK_URL",
        "ALERT_EMAIL",
        "ALERT_EMAIL_MAX_PER_DAY",
        "ALERT_EMAIL_RESERVED_PER_DAY",
        "ALERT_STATELESS_EVERY_HOURS",
        "COMPOSE_FILE",
        "DEPLOY_SKIP_QUALITY_CHECK",
    ):
        env.pop(variable, None)
    return Host(tmp_path, fake, repo, state, backups, env)


def _indice(llamadas: list[str], patron: str) -> int:
    for i, llamada in enumerate(llamadas):
        if re.search(patron, llamada):
            return i
    raise AssertionError(
        f"no hubo llamada que matchee {patron!r}:\n" + "\n".join(llamadas)
    )


def _ultimo_indice(llamadas: list[str], patron: str) -> int:
    return len(llamadas) - 1 - _indice(list(reversed(llamadas)), patron)


def _hay(llamadas: list[str], patron: str) -> bool:
    return any(re.search(patron, llamada) for llamada in llamadas)


def _backup_fresco(host: Host, horas: float = 1) -> None:
    host.backups.mkdir(exist_ok=True)
    epoch = int(time.time() - horas * 3600)
    (host.backups / "last-success").write_text(f"{epoch} prueba\n", encoding="utf-8")


def _lineas_de_cron(nombre: str) -> list[str]:
    texto = (DEPLOY / "cron" / nombre).read_text(encoding="utf-8")
    assert "\r" not in texto
    assert texto.endswith("\n"), "cron ignora la ultima linea sin salto"
    return [
        linea
        for linea in texto.splitlines()
        if linea.strip() and not linea.startswith("#") and "=" not in linea.split()[0]
    ]
