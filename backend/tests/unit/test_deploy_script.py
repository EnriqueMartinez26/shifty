"""scripts/deploy.sh: deploy y rollback en el VPS (F0-03, 2026-09-24).

Antes: imagenes sin version construidas en el mismo servidor (sin rollback) y
migraciones que corrian con el codigo nuevo ya arriba (R11-02, R11-03). Se
corre el script REAL con un `docker` falso (tests/unit/host_falso.py) y se
afirma sobre el orden de las llamadas: preflight antes de tocar nada, migrar
con el codigo viejo sirviendo, backend nuevo al lado del viejo, compuerta y
rollback sin migrar.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.host_falso import (
    BASH,
    REPO_ROOT,
    Host,
    _backup_fresco,
    _hay,
    _indice,
    _ultimo_indice,
    corrida_de_quality,
    crear_host,
    escribir_corridas_de_quality,
    fail_marker_publish,
    flags_rechazados_por_compose,
)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return crear_host(tmp_path)


def _preparar_deploy(host: Host, actual: str = "v1") -> None:
    (host.repo / ".deploy").mkdir(exist_ok=True)
    (host.repo / ".deploy" / "current").write_text(f"{actual}\n", encoding="utf-8")
    (host.repo / "nginx").mkdir(exist_ok=True)
    nginx_conf = host.repo / "nginx" / "nginx.prod.conf"
    nginx_conf.write_text("server {}\n", encoding="utf-8")
    (host.repo / "docker-compose.prod.yml").write_text(
        "services:\n  nginx:\n    image: nginx:1.30.7-alpine\n"
        "    volumes:\n      - ./nginx/nginx.prod.conf:/etc/nginx/conf.d/default.conf:ro\n",
        encoding="utf-8",
        newline="\n",
    )
    (host.repo / ".deploy" / "edge-conf.sha256").write_text(
        hashlib.sha256(nginx_conf.read_bytes()).hexdigest() + "\n", encoding="utf-8"
    )
    # Compatibilidad con edge legacy aplicado por el script previo a U3, que
    # guardaba la huella pero todavía no el marcador explícito de modo.
    (host.fake / "edge_mode").write_text("legacy\n", encoding="utf-8")
    host.env["FAKE_EDGE_DESIRED_MODE"] = "legacy"
    # Las dos replicas de produccion (docker-compose.prod.yml, VPS de 8 GB).
    (host.fake / "backend_ids").write_text(
        "old1\nold2\n", encoding="utf-8", newline="\n"
    )
    # La SPA corre una sola replica.
    (host.fake / "frontend_ids").write_text(
        "front-old1\n", encoding="utf-8", newline="\n"
    )
    _backup_fresco(host)
    # El .env del servidor: compose lo lee del directorio del proyecto.
    (host.repo / ".env").write_text(
        "COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml\n", encoding="utf-8"
    )


_BASE_DEPLOY = {
    "DOMAIN": "shifty.example.com",
    "DEPLOY_GATE_CHECKS": "2",
    "DEPLOY_GATE_INTERVAL": "0",
}


def test_deploy_exige_app_version(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr("deploy.sh", "deploy", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "APP_VERSION" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


@pytest.mark.parametrize(
    ("extra", "motivo"),
    [
        ({"FAKE_COMPOSE_VERSION": "2.23.3"}, "2.24"),
        ({"FAKE_CONFIG_EXIT": "1"}, "config"),
        ({"FAKE_DISK_USE": "85"}, "disco"),
        ({"FAKE_DB_DOWN": "1"}, "db"),
        ({"FAKE_SERVICES": "db backend nginx"}, "celery_worker"),
    ],
    ids=[
        "compose-viejo",
        "config-invalido",
        "disco-lleno",
        "db-caida",
        "servicio-que-falta",
    ],
)
def test_el_preflight_frena_antes_de_tocar_nada(
    host: Host, extra: dict[str, str], motivo: str
) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY, **extra
    )

    assert resultado.returncode != 0
    assert motivo in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


def test_el_preflight_exige_un_backup_de_menos_de_24_horas(host: Host) -> None:
    _preparar_deploy(host)
    _backup_fresco(host, horas=30)

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "backup" in resultado.stderr.lower()
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


def test_el_preflight_sin_registro_de_backup_frena(host: Host) -> None:
    _preparar_deploy(host)
    (host.backups / "last-success").unlink()

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


def test_deploy_migra_con_el_codigo_viejo_sirviendo_y_despues_recrea(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    llamadas = host.llamadas()
    pull = _indice(
        llamadas, r"compose pull backend .*celery_worker_interactive .*frontend$"
    )
    verifica = _indice(llamadas, r"docker image inspect ghcr.io/x/shifty-backend:v2$")
    migra = _indice(
        llamadas,
        r"compose run --rm --no-deps -T backend alembic upgrade head$",
    )
    backend = _indice(
        llamadas, r"compose up -d --no-deps --no-build .*--scale backend=4 backend"
    )
    frontend = _indice(
        llamadas, r"compose up -d --no-deps --no-build .*--scale frontend=2 frontend$"
    )
    # El borde NO se recrea en un deploy normal (solo `make deploy-edge`).
    resto = _indice(
        llamadas,
        r"compose up -d --no-deps --no-build --remove-orphans "
        r"celery_worker celery_worker_interactive celery_beat$",
    )
    reload = _ultimo_indice(llamadas, r"compose exec -T nginx nginx -s reload")
    assert pull < verifica < migra < backend < frontend < resto < reload
    assert not _hay(llamadas, r"compose (pull|up) .*\bnginx\b")
    # Rolling: las viejas se bajan despues de que las nuevas estan sanas.
    assert _indice(llamadas, r"docker stop .*old1") > backend
    assert _hay(llamadas, r"docker rm old1 old2$")
    # La compuerta pego contra la ruta real de la API.
    assert _hay(llamadas, r"curl .*https://shifty.example.com/api/ops/health/ready")
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"
    assert not (host.repo / ".deploy" / "lock").exists()


def test_una_migracion_fallida_no_recrea_nada(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_MIGRATE_EXIT="1", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert not _hay(host.llamadas(), r"compose up")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert not (host.repo / ".deploy" / "lock").exists()


def test_backend_nuevo_que_no_queda_sano_se_descarta_y_quedan_los_viejos(
    host: Host,
) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_UP_BACKEND_EXIT="1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    llamadas = host.llamadas()
    assert _hay(llamadas, r"docker rm -f .*new4-v2")
    assert not _hay(llamadas, r"docker stop .*old1")
    assert not _hay(llamadas, r"compose up -d --no-deps celery_worker ")
    ids = (host.fake / "backend_ids").read_text().split()
    assert ids == ["old1", "old2"]


def test_compuerta_fallida_vuelve_a_la_version_anterior_sin_migrar(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_CURL_EXIT="22", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert "rollback" in resultado.stderr.lower()
    llamadas = host.llamadas()
    assert sum(bool(re.search(r"alembic upgrade", ll)) for ll in llamadas) == 1
    # Segunda ronda de backend con la version anterior.
    assert _hay(llamadas, r"compose up .*--scale backend=\d+ backend")
    ids = (host.fake / "backend_ids").read_text().split()
    assert ids and all(i.endswith("-v1") for i in ids), ids
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


# --- redeploy del mismo sha (2026-10-12, produccion) ---------------------------
# Correr otra vez `make deploy` con el sha que ya corria pisaba
# .deploy/previous con ese mismo sha: el log decia
# `deploy: 494f5072... -> 494f5072...` y previous paso de a203ee54 a 494f5072.
# El destino del rollback se perdia y `make rollback` "volvia" a lo que ya
# corria.


def _con_previous(host: Host, actual: str, previa: str) -> None:
    _preparar_deploy(host, actual=actual)
    (host.repo / ".deploy" / "previous").write_text(f"{previa}\n", encoding="utf-8")


def test_redeploy_del_mismo_sha_conserva_el_destino_del_rollback(
    host: Host,
) -> None:
    _con_previous(host, actual="v2", previa="v1")

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"
    assert "redeploy de la misma version" in resultado.stderr


def test_deploy_de_otra_version_guarda_la_que_corria_como_previous(
    host: Host,
) -> None:
    _con_previous(host, actual="v2", previa="v1")

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v3", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v2"
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v3"
    assert "redeploy" not in resultado.stderr


def test_compuerta_fallida_en_un_redeploy_no_hace_rollback_y_conserva_previous(
    host: Host,
) -> None:
    """Antes del redeploy ya corria esta misma version: no hay a que volver.
    Ir a previous cambiaria de version sin que nadie lo pidiera, y una
    compuerta que falla con un sha que ya la paso apunta al entorno."""
    _con_previous(host, actual="v2", previa="v1")

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_CURL_EXIT="22", **_BASE_DEPLOY
    )

    assert resultado.returncode == 1
    assert "ALERTA: deploy v2: fallo la compuerta en un redeploy" in resultado.stderr
    assert "make rollback" in resultado.stderr
    llamadas = host.llamadas()
    # Una sola ronda de backend: ni rollback a v2 ni a v1.
    rondas = [ll for ll in llamadas if re.search(r"compose up .*--scale backend=", ll)]
    assert len(rondas) == 1, rondas
    assert not _hay(llamadas, r"shifty-backend:v1")
    ids = (host.fake / "backend_ids").read_text().split()
    assert ids and all(i.endswith("-v2") for i in ids), ids
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"


def test_compuerta_con_5xx_sobre_el_umbral_hace_rollback(host: Host) -> None:
    _preparar_deploy(host, actual="v1")
    lineas = ['{"m":"GET","u":"/x","s":200,"rt":"0.010"}'] * 100
    lineas += ['{"m":"GET","u":"/x","s":502,"rt":"0.010"}'] * 3
    (host.fake / "nginx.log").write_text("\n".join(lineas) + "\n", encoding="utf-8")

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "5xx" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_pocos_5xx_con_poco_trafico_no_disparan_rollback(host: Host) -> None:
    _preparar_deploy(host, actual="v1")
    lineas = ['{"m":"GET","u":"/x","s":200,"rt":"0.010"}'] * 50
    lineas += ['{"m":"GET","u":"/x","s":"502","rt":"0.010"}']
    (host.fake / "nginx.log").write_text("\n".join(lineas) + "\n", encoding="utf-8")

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr


def test_un_contenedor_unhealthy_hace_fallar_la_compuerta(host: Host) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_HEALTH="unhealthy",
        FAKE_UP_BACKEND_EXIT="0",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "unhealthy" in resultado.stderr


def test_rollback_usa_la_version_previa_y_nunca_migra(host: Host) -> None:
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    llamadas = host.llamadas()
    assert not _hay(llamadas, r"alembic")
    assert _hay(llamadas, r"compose up .*--scale backend=4 backend")
    assert _hay(llamadas, r"compose exec -T nginx nginx -s reload")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_rollback_sin_version_previa_falla_claro(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "previous" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose up")


@pytest.mark.parametrize("command", ["deploy", "rollback"])
def test_un_deploy_en_curso_frena_otro(host: Host, command: str) -> None:
    _preparar_deploy(host)
    (host.repo / ".deploy" / "lock").mkdir()

    resultado = host.correr("deploy.sh", command, APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "lock" in resultado.stderr
    assert not _alerts(resultado.stderr)
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert (host.repo / ".deploy" / "lock").exists(), "borro el lock de otro deploy"


def test_rollback_funciona_aunque_compose_exija_app_version(host: Host) -> None:
    """docker-compose.prod.yml usa ${APP_VERSION:?}: el preflight del rollback
    corre `compose config` y tiene que tener ya la version anterior."""
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr(
        "deploy.sh", "rollback", FAKE_EXIGE_VERSION="1", **_BASE_DEPLOY
    )

    assert resultado.returncode == 0, resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_deploy_sin_app_version_no_toma_la_que_corre(host: Host) -> None:
    """La version en curso (.deploy/current) sirve a los crons, nunca para
    que un `make deploy` sin APP_VERSION redespliegue en silencio."""
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh", "deploy", FAKE_EXIGE_VERSION="1", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert "APP_VERSION" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


# --- revision 2026-09-24: cwd, COMPOSE_FILE, nunca construir, borde aparte ----


def test_deploy_habla_con_compose_desde_el_clon_aunque_se_llame_de_otro_lado(
    host: Host,
) -> None:
    """Compose toma el proyecto, el .env y COMPOSE_FILE del directorio actual:
    corrido desde otro lado hablaria con otro proyecto (o con ninguno)."""
    _preparar_deploy(host, actual="v1")
    otro = host.raiz / "otro-directorio"
    otro.mkdir()

    resultado = host.correr_desde(
        otro, "deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY
    )

    assert resultado.returncode == 0, resultado.stderr
    cwd = (host.fake / "cwd").read_text(encoding="utf-8").strip()
    assert Path(cwd).resolve() == host.repo.resolve()


@pytest.mark.parametrize(
    "contenido",
    ["", "COMPOSE_FILE=docker-compose.yml\n"],
    ids=["sin-compose-file", "sin-override-de-prod"],
)
def test_el_preflight_exige_el_compose_de_produccion(
    host: Host, contenido: str
) -> None:
    """Sin docker-compose.prod.yml el deploy levantaria el compose de
    desarrollo: puertos publicados, entorno de dev, imagenes `:dev`."""
    _preparar_deploy(host)
    (host.repo / ".env").write_text(contenido, encoding="utf-8")

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "docker-compose.prod.yml" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


def test_compose_file_del_entorno_le_gana_al_env(host: Host) -> None:
    _preparar_deploy(host)
    (host.repo / ".env").write_text("", encoding="utf-8")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        COMPOSE_FILE="docker-compose.yml:docker-compose.prod.yml",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr


def test_ningun_up_ni_run_construye_imagenes(host: Host) -> None:
    """El VPS nunca construye: sin --no-build, una imagen que falta se
    construiria desde el arbol del clon y correria codigo sin version. `run`
    no tiene --no-build (2026-10-02): no lleva --build y lo que le impide
    construir es la vista de produccion sin `build`
    (test_compose_contract::test_produccion_no_construye_ninguna_imagen)."""
    _preparar_deploy(host, actual="v1")

    host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_CURL_EXIT="22", **_BASE_DEPLOY
    )

    llamadas = [ll for ll in host.llamadas() if re.search(r"compose (up|run) ", ll)]
    assert llamadas
    for llamada in llamadas:
        if " run " in llamada:
            assert "--build" not in llamada.split(), llamada
            continue
        assert "--no-build" in llamada, llamada
        # `redis` paso a `redis_cache`/`redis_state`: sin esto el contenedor
        # viejo sigue vivo y retiene el 6379.
        if " up " in llamada:
            assert "--remove-orphans" in llamada, llamada


def test_pull_fallido_frena_el_deploy_antes_de_migrar(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_PULL_EXIT="1", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert "pull" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (run|up)")


def test_una_imagen_que_no_quedo_local_frena_el_deploy(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_MISSING_TAG="v2", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert "ghcr.io/x/shifty-backend:v2" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (run|up)")


def test_rollback_con_pull_fallido_usa_las_imagenes_locales_si_estan(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr("deploy.sh", "rollback", FAKE_PULL_EXIT="1", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_rollback_sin_la_imagen_previa_falla_con_alerta_y_no_toca_nada(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr(
        "deploy.sh",
        "rollback",
        FAKE_PULL_EXIT="1",
        FAKE_MISSING_TAG="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 2
    assert resultado.stderr.count("ALERTA:") == 1
    assert "shifty-backend:v1" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose up")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"


# --- Rollback failure routing and marker consistency ------------------------


def _alerts(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "ALERTA:" in line]


def _assert_release_state(host: Host, *, current: str, previous: str) -> None:
    state = host.repo / ".deploy"
    assert (state / "current").read_text(encoding="utf-8").strip() == current
    assert (state / "previous").read_text(encoding="utf-8").strip() == previous
    assert not (state / "lock").exists()
    assert sorted(path.name for path in state.iterdir()) == [
        "current",
        "edge-conf.sha256",
        "previous",
    ]


@pytest.mark.parametrize(
    ("extra", "code", "phase", "backend_changed", "frontend_changed"),
    [
        ({"FAKE_CONFIG_EXIT": "1"}, 1, "preflight", False, False),
        ({"FAKE_CONFIG_IMAGES_FAIL_ON": "v1"}, 2, "imagenes locales", False, False),
        (
            {"FAKE_PS_BACKEND_FAIL_ON": "v1"},
            2,
            "docker compose ps -aq backend",
            False,
            False,
        ),
        ({"FAKE_UP_WORKERS_FAIL_ON": "v1"}, 2, "workers", True, True),
        ({"FAKE_NGINX_EXIT": "1"}, 2, "el borde no recargo", True, True),
        ({"FAKE_HEALTH_CURL_FAIL_ON": "v1"}, 2, "fallo la compuerta", True, True),
    ],
    ids=["preflight", "images", "backend-ps", "workers", "edge-reload", "gate"],
)
def test_manual_rollback_reports_the_failing_phase_once(
    host: Host,
    extra: dict[str, str],
    code: int,
    phase: str,
    backend_changed: bool,
    frontend_changed: bool,
) -> None:
    _con_previous(host, actual="v2", previa="v1")

    result = host.correr(
        "deploy.sh",
        "rollback",
        ALERT_WEBHOOK_URL="https://hook",
        **_BASE_DEPLOY,
        **extra,
    )

    assert result.returncode == code, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == 1, alerts
    assert "ROLLBACK" in alerts[0] and phase in alerts[0], alerts
    assert sum(ll.endswith("https://hook") for ll in host.llamadas()) == 1
    assert "rollback: ok" not in result.stderr
    assert not _hay(host.llamadas(), r"alembic")
    _assert_release_state(
        host, current="v1" if phase == "fallo la compuerta" else "v2", previous="v1"
    )
    backend = (host.fake / "backend_ids").read_text().split()
    frontend = (host.fake / "frontend_ids").read_text().split()
    assert backend == (["new3-v1", "new4-v1"] if backend_changed else ["old1", "old2"])
    assert frontend == (["front-new2-v1"] if frontend_changed else ["front-old1"])


def test_rollback_does_not_mistake_restarted_old_replicas_for_target(
    host: Host,
) -> None:
    _con_previous(host, actual="v2", previa="v1")
    (host.fake / "backend_ids").write_text(
        "old1\nold2\nstale1-v3\nstale2-v3\n", encoding="utf-8", newline="\n"
    )
    (host.fake / "stopped_backend_ids").write_text(
        "stale1-v3\nstale2-v3\n", encoding="utf-8", newline="\n"
    )

    result = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert result.returncode == 0, result.stderr
    assert not _alerts(result.stderr)
    _assert_release_state(host, current="v1", previous="v1")
    assert (host.fake / "backend_ids").read_text().split() == ["new5-v1", "new6-v1"]
    assert _hay(host.llamadas(), r"docker rm old1 old2 stale1-v3 stale2-v3$")
    assert not _hay(host.llamadas(), r"alembic")


def test_failed_rollback_restores_stopped_backend_replica_state(host: Host) -> None:
    _con_previous(host, actual="v2", previa="v1")
    (host.fake / "backend_ids").write_text(
        "old1\nold2\nstale1-v3\n", encoding="utf-8", newline="\n"
    )
    stopped = host.fake / "stopped_backend_ids"
    stopped.write_text("stale1-v3\n", encoding="utf-8", newline="\n")

    result = host.correr(
        "deploy.sh", "rollback", FAKE_UP_BACKEND_EXIT="1", **_BASE_DEPLOY
    )

    assert result.returncode == 2, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == 1 and "backend" in alerts[0], alerts
    assert (host.fake / "backend_ids").read_text().split() == [
        "old1",
        "old2",
        "stale1-v3",
    ]
    assert stopped.read_text().split() == ["stale1-v3"]
    assert _hay(host.llamadas(), r"docker stop -t \d+ stale1-v3$")
    _assert_release_state(host, current="v2", previous="v1")


def test_manual_rollback_preserves_current_on_failed_atomic_publish(host: Host) -> None:
    _con_previous(host, actual="v2", previa="v1")
    fail_marker_publish(host, "current", "v1")

    result = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert result.returncode == 2, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == 1 and "current" in alerts[0], alerts
    assert "docker compose ps" in alerts[0]
    assert not _hay(host.llamadas(), r"/api/ops/health/ready")
    backend_ids = (host.fake / "backend_ids").read_text().split()
    assert len(backend_ids) == 2 and all(
        re.fullmatch(r"new\d+-v1", container_id) for container_id in backend_ids
    ), backend_ids
    frontend_ids = (host.fake / "frontend_ids").read_text().split()
    assert len(frontend_ids) == 1 and re.fullmatch(
        r"front-new\d+-v1", frontend_ids[0]
    ), frontend_ids
    _assert_release_state(host, current="v2", previous="v1")


def test_manual_rollback_reports_failed_replica_cleanup(host: Host) -> None:
    _con_previous(host, actual="v2", previa="v1")
    state = host.repo / ".deploy"
    before = {name: (state / name).read_bytes() for name in ("current", "previous")}
    docker = host.raiz / "bin" / "docker"
    original = docker.read_text(encoding="utf-8")
    assert "  rm)\n" in original
    docker.write_text(
        original.replace("  rm)\n", "  rm)\n    exit 1\n"),
        encoding="utf-8",
        newline="\n",
    )

    result = host.correr(
        "deploy.sh", "rollback", FAKE_UP_BACKEND_EXIT="1", **_BASE_DEPLOY
    )

    assert result.returncode == 2, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == 1, alerts
    assert "docker rm -f" in alerts[0], alerts
    assert "puede haber servicios de distintas versiones" in alerts[0], alerts
    assert {name: (state / name).read_bytes() for name in before} == before
    assert not (state / "lock").exists()


def test_failed_rollback_reports_failed_stopped_replica_restoration(
    host: Host,
) -> None:
    _con_previous(host, actual="v2", previa="v1")
    (host.fake / "backend_ids").write_text(
        "old1\nold2\nstale1-v3\n", encoding="utf-8", newline="\n"
    )
    (host.fake / "stopped_backend_ids").write_text(
        "stale1-v3\n", encoding="utf-8", newline="\n"
    )
    state = host.repo / ".deploy"
    before = {name: (state / name).read_bytes() for name in ("current", "previous")}

    result = host.correr(
        "deploy.sh",
        "rollback",
        FAKE_UP_BACKEND_EXIT="1",
        FAKE_STOP_FAIL_ON="v1",
        **_BASE_DEPLOY,
    )

    assert result.returncode == 2, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == 1, alerts
    assert "replicas detenidas" in alerts[0] and "docker stop" in alerts[0]
    assert "puede haber servicios de distintas versiones" in alerts[0]
    assert {name: (state / name).read_bytes() for name in before} == before
    assert not (state / "lock").exists()


@pytest.mark.parametrize(
    "fail_on", ["", "v1", "v2"], ids=["restored", "rollback", "deploy"]
)
def test_automatic_rollback_accounts_for_marker_changes(
    host: Host, fail_on: str
) -> None:
    _con_previous(host, actual="v1", previa="v0")
    if fail_on:
        fail_marker_publish(host, "current", fail_on)

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_HEALTH_CURL_FAIL_ON="v2",
        ALERT_WEBHOOK_URL="https://hook",
        **_BASE_DEPLOY,
    )

    expected_code = 2 if fail_on == "v1" else 1
    assert result.returncode == expected_code, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == expected_code, alerts
    assert "deploy v2" in alerts[0]
    assert ("current" if fail_on == "v2" else "fallo la compuerta") in alerts[0]
    if fail_on == "v1":
        assert "ROLLBACK" in alerts[1] and "current" in alerts[1]
    else:
        assert "rollback: ok, corre v1" in result.stderr
    assert sum(ll.endswith("https://hook") for ll in host.llamadas()) == expected_code
    assert sum("alembic upgrade" in ll for ll in host.llamadas()) == 1
    _assert_release_state(
        host, current="v2" if fail_on == "v1" else "v1", previous="v1"
    )
    backend_ids = (host.fake / "backend_ids").read_text().split()
    assert len(backend_ids) == 2 and all(
        re.fullmatch(r"new\d+-v1", container_id) for container_id in backend_ids
    ), backend_ids
    frontend_ids = (host.fake / "frontend_ids").read_text().split()
    assert len(frontend_ids) == 1 and re.fullmatch(
        r"front-new\d+-v1", frontend_ids[0]
    ), frontend_ids


def test_automatic_rollback_missing_image_has_one_terminal_alert(host: Host) -> None:
    _con_previous(host, actual="v1", previa="v0")

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_HEALTH_CURL_FAIL_ON="v2",
        FAKE_MISSING_TAG="v1",
        ALERT_WEBHOOK_URL="https://hook",
        **_BASE_DEPLOY,
    )

    assert result.returncode == 2, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == 2, alerts
    assert "deploy v2" in alerts[0] and "fallo la compuerta" in alerts[0]
    assert "ROLLBACK" in alerts[1] and "faltan imagenes locales" in alerts[1]
    assert sum(ll.endswith("https://hook") for ll in host.llamadas()) == 2
    assert "shifty-backend:v1" in result.stderr
    assert (host.fake / "backend_ids").read_text().split() == ["new3-v2", "new4-v2"]
    assert (host.fake / "frontend_ids").read_text().split() == ["front-new2-v2"]
    _assert_release_state(host, current="v2", previous="v1")


def test_deploy_recovers_when_backend_removal_could_have_changed_state(
    host: Host,
) -> None:
    _con_previous(host, actual="v1", previa="v0")

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_STOP_FAIL_ON="v2",
        **_BASE_DEPLOY,
    )

    assert result.returncode == 1, result.stderr
    alerts = _alerts(result.stderr)
    assert len(alerts) == 1 and "backend" in alerts[0], alerts
    assert "docker stop" in alerts[0]
    assert "puede haber servicios de distintas versiones" in alerts[0]
    assert "rollback: ok, corre v1" in result.stderr
    assert (host.fake / "backend_ids").read_text().split() == ["new5-v1", "new6-v1"]
    assert (host.fake / "frontend_ids").read_text().split() == ["front-new2-v1"]
    _assert_release_state(host, current="v1", previous="v1")


@pytest.mark.parametrize(
    ("extra", "phase"),
    [
        ({"FAKE_PULL_EXIT": "1"}, "pull"),
        ({"FAKE_MIGRATE_EXIT": "1"}, "migracion"),
        ({"FAKE_PREVIOUS_WRITE": "1"}, "previous"),
    ],
    ids=["pull", "migration", "marker"],
)
def test_deploy_failure_before_rollout_preserves_the_rollback_target(
    host: Host, extra: dict[str, str], phase: str
) -> None:
    _con_previous(host, actual="v1", previa="v0")
    if phase == "previous":
        fail_marker_publish(host, "previous", "v2")

    result = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY, **extra
    )

    assert result.returncode == 1, result.stderr
    assert phase in result.stderr
    assert not _hay(host.llamadas(), r"compose up")
    _assert_release_state(host, current="v1", previous="v0")


# --- frontend sin corte (2026-10-15, produccion) -----------------------------
#
# El frontend tenia container_name y el deploy lo RECREABA: entre que bajaba
# el contenedor viejo y nginx aprendia la IP del nuevo, la home daba 502. Log
# del deploy de 2026-10-15 23:49 UTC:
#   ✔ shifty_frontend Started
#   curl: (22) The requested URL returned error: 502
#   compuerta: https://shifty-ar.tech/ no respondio bien (1/12)
# Ahora se renueva como el backend: la replica nueva al lado de la vieja, sana
# antes de bajar la vieja, con el tiempo de DNS de nginx en el medio.


def _llamadas_de_un_deploy_ok(host: Host, **extra: str) -> list[str]:
    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", **{**_BASE_DEPLOY, **extra}
    )
    assert resultado.returncode == 0, resultado.stderr
    return host.llamadas()


def test_el_frontend_nuevo_esta_sano_antes_de_bajar_el_viejo(host: Host) -> None:
    _preparar_deploy(host, actual="v1")

    llamadas = _llamadas_de_un_deploy_ok(host)

    # Las replicas viejas del backend ya se bajaron: en el pico de memoria no
    # se suman las dos tandas.
    backend_viejo_fuera = _indice(llamadas, r"docker rm old1 old2$")
    front_nuevo = _indice(
        llamadas,
        r"compose up -d --no-deps --no-build --remove-orphans --no-recreate "
        r"--wait --wait-timeout 180 --scale frontend=2 frontend$",
    )
    # nginx re-resuelve `frontend` (resolve, valid=5s) antes de bajar la vieja.
    para_viejo = _indice(llamadas, r"docker stop -t 35 front-old1$")
    dns = _ultimo_indice(llamadas[:para_viejo], r"^sleep 6$")
    borra_viejo = _indice(llamadas, r"docker rm front-old1$")
    # Revision del PR #188: apenas se borra la vieja, el borde recarga y la
    # saca de sus peers (si no, la tiene hasta 5 s mas y la mitad de las
    # conexiones nuevas van a una IP que ya no existe). Antes que los workers.
    despues = llamadas[borra_viejo:]
    prueba = borra_viejo + _indice(despues, r"^docker compose exec -T nginx nginx -t$")
    recarga = borra_viejo + _indice(
        despues, r"^docker compose exec -T nginx nginx -s reload$"
    )
    resto = _indice(llamadas, r"compose up .* celery_beat$")
    assert backend_viejo_fuera < front_nuevo < dns < para_viejo < borra_viejo
    assert borra_viejo < prueba < recarga < resto, llamadas[borra_viejo : resto + 1]
    assert recarga == borra_viejo + 2, "el reload va justo despues de borrar la vieja"
    # El frontend nunca se recrea en el lugar: ningun `up` lo nombra sin
    # --no-recreate --scale (eso bajaba el viejo antes de tener el nuevo).
    for llamada in llamadas:
        if re.search(r"compose up .*\bfrontend\b", llamada):
            assert "--no-recreate" in llamada, llamada
            assert "--scale frontend=" in llamada, llamada
    ids = (host.fake / "frontend_ids").read_text().split()
    assert ids == ["front-new2-v2"], ids


def test_el_frontend_corre_una_sola_replica_despues_de_cada_deploy(
    host: Host,
) -> None:
    """Dos replicas solo durante el cambio: en estado estable alcanza una."""
    _preparar_deploy(host, actual="v1")

    _llamadas_de_un_deploy_ok(host)
    segundo = host.correr("deploy.sh", "deploy", APP_VERSION="v3", **_BASE_DEPLOY)

    assert segundo.returncode == 0, segundo.stderr
    assert _hay(host.llamadas(), r"docker stop -t 35 front-new2-v2$")
    ids = (host.fake / "frontend_ids").read_text().split()
    assert len(ids) == 1 and re.fullmatch(r"front-new\d+-v3", ids[0]), ids


def test_un_frontend_nuevo_que_no_queda_sano_se_descarta_y_hace_rollback(
    host: Host,
) -> None:
    """La SPA vieja nunca se baja sin una nueva sana. El backend ya es el
    nuevo: el rollback deja las dos piezas en la version anterior, tambien sin
    corte."""
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_UP_FRONTEND_FALLA_EN="v2",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1, resultado.stderr
    # La alerta nombra la causa real, no la compuerta (revision del PR #188).
    assert (
        "ALERTA: deploy v2: el frontend nuevo no quedo sano, rollback a v1"
        in resultado.stderr
    )
    assert "fallo la compuerta" not in resultado.stderr
    llamadas = host.llamadas()
    descarta = _indice(llamadas, r"docker rm -f front-new2-v2$")
    rondas = [
        i
        for i, ll in enumerate(llamadas)
        if re.search(r"compose up .*--scale frontend=2 frontend$", ll)
    ]
    assert len(rondas) == 2, rondas
    # La vieja (v1) sigue sirviendo hasta que la del rollback esta sana.
    para_viejo = _indice(llamadas, r"docker stop -t 35 front-old1$")
    assert rondas[0] < descarta < rondas[1] < para_viejo
    assert sum(bool(re.search(r"alembic upgrade", ll)) for ll in llamadas) == 1
    frontend_ids = (host.fake / "frontend_ids").read_text().split()
    assert len(frontend_ids) == 1 and re.fullmatch(
        r"front-new\d+-v1", frontend_ids[0]
    ), frontend_ids
    ids = (host.fake / "backend_ids").read_text().split()
    assert ids and all(i.endswith("-v1") for i in ids), ids
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_un_borde_que_no_recarga_tras_el_frontend_lo_dice_en_la_alerta(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_NGINX_EXIT="1", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert (
        "ALERTA: deploy v2: el borde no recargo despues de renovar el frontend, "
        "rollback a v1" in resultado.stderr
    )
    assert "nginx -t o reload fallo despues de bajar la replica vieja" in (
        resultado.stderr
    )


def test_rollback_renueva_el_frontend_sin_corte(host: Host) -> None:
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    llamadas = host.llamadas()
    nuevo = _indice(
        llamadas, r"compose up .*--no-recreate .*--scale frontend=2 frontend$"
    )
    assert nuevo < _indice(llamadas, r"docker stop -t 35 front-old1$")
    assert (host.fake / "frontend_ids").read_text().split() == ["front-new2-v1"]


def test_sin_rolling_el_frontend_se_recrea_directo(host: Host) -> None:
    """DEPLOY_ROLLING=0 es la salida de emergencia si escalar falla: `up`
    directo, con el corte de antes."""
    _preparar_deploy(host, actual="v1")

    llamadas = _llamadas_de_un_deploy_ok(host, DEPLOY_ROLLING="0")

    assert _hay(
        llamadas,
        r"compose up -d --no-deps --no-build --remove-orphans --wait "
        r"--wait-timeout 180 frontend$",
    )
    assert not _hay(llamadas, r"--scale")


def test_un_deploy_sin_frontend_en_la_lista_no_lo_toca(host: Host) -> None:
    _preparar_deploy(host, actual="v1")

    llamadas = _llamadas_de_un_deploy_ok(
        host,
        DEPLOY_SERVICES="backend celery_worker celery_worker_interactive celery_beat",
    )

    assert not _hay(llamadas, r"\bfrontend\b")


# --- make deploy-edge: el borde se recrea solo si cambio --------------------


def _preparar_borde(host: Host, conf: str = "server {}\n") -> Path:
    _preparar_deploy(host, actual="v2")
    archivo = host.repo / "nginx" / "nginx.prod.conf"
    archivo.write_text(conf, encoding="utf-8")
    return archivo


def _activar_retencion_borde(host: Host) -> None:
    asset_store = host.env.get("ASSET_STORE_PATH", "/var/lib/shifty/release-assets")
    compose = host.repo / "docker-compose.prod.yml"
    compose.write_text(
        "services:\n"
        "  nginx:\n"
        "    image: nginx:1.30.7-alpine\n"
        "    # SHI_FTY_ASSETS_RETENTION_V1\n"
        "    labels:\n      com.shifty.edge-mode: retention-v1\n"
        "    volumes:\n"
        "      - ./nginx/nginx.prod.conf:/etc/nginx/conf.d/default.conf:ro\n"
        "      - ./nginx/certs:/etc/nginx/certs:ro\n"
        "      - ./nginx/acme:/var/www/acme:ro\n"
        "      - type: bind\n"
        f"        source: {asset_store}\n"
        "        target: /var/www/shifty-assets\n"
        "        read_only: true\n"
        "        bind:\n          create_host_path: false\n",
        encoding="utf-8",
        newline="\n",
    )
    (host.repo / "nginx" / "nginx.prod.conf").write_text(
        "# SHI_FTY_ASSETS_RETENTION_V1\n"
        "server {\n"
        "  location ^~ /assets/ {\n"
        "    alias /var/www/shifty-assets/assets/;\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
        newline="\n",
    )
    host.env["FAKE_EDGE_DESIRED_MODE"] = "retention-v1"
    host.env["FAKE_EDGE_MOUNT_SOURCE"] = asset_store


def test_deploy_edge_sin_cambios_solo_recarga(host: Host) -> None:
    _preparar_borde(host)
    primero = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    assert primero.returncode == 0, primero.stderr
    (host.fake / "calls").unlink()

    resultado = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    llamadas = host.llamadas()
    assert not _hay(llamadas, r"--force-recreate")
    assert _hay(llamadas, r"compose exec -T nginx nginx -t")
    assert _hay(llamadas, r"compose exec -T nginx nginx -s reload")
    assert "docker image inspect -f {{.Id}} nginx:1.30.7-alpine" in llamadas
    assert not (host.repo / ".deploy" / "releases").exists()


def _importar_release_assets(
    store: Path, source: Path, source_sha: str, image_id: str
) -> str:
    oci_ref = f"ghcr.io/enriquemartinez26/shifty-frontend@{image_id}"
    bash = BASH or shutil.which("bash")
    assert bash is not None, "bash is required for release asset integration tests"
    resultado = subprocess.run(
        [
            bash,
            str(REPO_ROOT / "scripts" / "release-assets.sh"),
            "import-build",
            store.as_posix(),
            source_sha,
            image_id,
            oci_ref,
            source.as_posix(),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert resultado.returncode == 0, resultado.stderr
    assert isinstance(resultado.stdout, str)
    return resultado.stdout.strip()


def _preparar_asset_store_borde(host: Host, store: Path) -> tuple[str, str, str]:
    current_source = host.fake / "assets-current"
    previous_source = host.fake / "assets-previous"
    current_source.mkdir()
    previous_source.mkdir()
    current_asset = "app.0123456789abcdef.js"
    previous_asset = "app.fedcba9876543210.js"
    (current_source / current_asset).write_text(
        "window.release='current';\n", encoding="utf-8"
    )
    (previous_source / previous_asset).write_text(
        "window.release='previous';\n", encoding="utf-8"
    )
    current_release = _importar_release_assets(
        store, current_source, "a" * 40, "sha256:" + "c" * 64
    )
    previous_release = _importar_release_assets(
        store, previous_source, "b" * 40, "sha256:" + "d" * 64
    )
    state = host.repo / ".deploy"
    (state / "frontend-current").write_text(current_release + "\n", encoding="utf-8")
    (state / "frontend-previous").write_text(previous_release + "\n", encoding="utf-8")
    (state / "previous").write_text("v1\n", encoding="utf-8")
    host.env["ASSET_STORE_PATH"] = store.as_posix()
    return current_asset, current_release, previous_release


@pytest.mark.parametrize(
    ("copy_store", "corrupt_copy", "should_recreate"),
    [(False, False, False), (True, True, False), (True, False, True)],
    ids=["missing-copy", "incomplete-copy", "verified-copy"],
)
def test_deploy_edge_requiere_copia_verificada_antes_de_cambiar_store(
    host: Host, copy_store: bool, corrupt_copy: bool, should_recreate: bool
) -> None:
    _preparar_borde(host)
    old_store = host.raiz / "asset-store-old"
    new_store = host.raiz / "asset-store-new"
    current_asset, _, _ = _preparar_asset_store_borde(host, old_store)
    _activar_retencion_borde(host)
    inicial = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    assert inicial.returncode == 0, inicial.stderr
    huella_antes = (host.repo / ".deploy" / "edge-conf.sha256").read_text(
        encoding="utf-8"
    )

    if copy_store:
        shutil.copytree(old_store, new_store)
    if corrupt_copy:
        copied_asset = new_store / "assets" / current_asset
        copied_asset.chmod(0o644)
        copied_asset.unlink()
    host.env["ASSET_STORE_PATH"] = new_store.as_posix()
    (host.fake / "calls").unlink()
    resultado = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert (resultado.returncode == 0) is should_recreate, resultado.stderr
    llamadas = host.llamadas()
    if should_recreate:
        assert _hay(llamadas, r"--force-recreate .*nginx$")
        assert (host.fake / "edge_mount_source").read_text(
            encoding="utf-8"
        ).strip() == (new_store.resolve().as_posix())
        assert _hay(llamadas, r"nginx -s reload")
    else:
        assert (
            "manifest" in resultado.stderr.lower()
            or "asset store" in resultado.stderr.lower()
        )
        assert not _hay(llamadas, r"--force-recreate .*nginx$")
        assert (host.repo / ".deploy" / "edge-conf.sha256").read_text(
            encoding="utf-8"
        ) == huella_antes
        assert (host.fake / "edge_mount_source").read_text(
            encoding="utf-8"
        ).strip() == (old_store.resolve().as_posix())
        current_before = (host.repo / ".deploy" / "current").read_text(encoding="utf-8")
        previous_before = (host.repo / ".deploy" / "previous").read_text(
            encoding="utf-8"
        )
        deploy = host.correr("deploy.sh", "deploy", APP_VERSION="v3", **_BASE_DEPLOY)
        assert deploy.returncode != 0
        assert not _hay(host.llamadas(), r"alembic upgrade")
        rollback = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)
        assert rollback.returncode != 0
        assert (host.repo / ".deploy" / "current").read_text(
            encoding="utf-8"
        ) == current_before
        assert (host.repo / ".deploy" / "previous").read_text(
            encoding="utf-8"
        ) == previous_before


def test_deploy_edge_rechaza_asset_store_distinto_entre_scripts_y_compose(
    host: Host,
) -> None:
    _preparar_borde(host)
    store = host.raiz / "asset-store"
    _preparar_asset_store_borde(host, store)
    _activar_retencion_borde(host)
    inicial = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    assert inicial.returncode == 0, inicial.stderr

    host.env["FAKE_COMPOSE_ASSET_STORE_PATH"] = "/var/lib/shifty/compose-only-assets"
    (host.fake / "calls").unlink()
    resultado = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "no coincide" in resultado.stderr.lower()
    assert not _hay(host.llamadas(), r"--force-recreate .*nginx$")
    assert (host.fake / "edge_mount_source").read_text(encoding="utf-8").strip() == (
        store.resolve().as_posix()
    )


def test_deploy_edge_usa_la_imagen_del_servicio_y_no_la_de_su_dependencia(
    host: Host,
) -> None:
    _preparar_borde(host)
    imagen_edge = "ghcr.io/enriquemartinez26/shifty-nginx:edge-test"

    resultado = host.correr(
        "deploy.sh",
        "edge",
        FAKE_CONFIG_IMAGES_DEPENDENCY_FIRST="1",
        FAKE_NGINX_IMAGE=imagen_edge,
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    llamadas = host.llamadas()
    assert _hay(llamadas, r"docker compose config --format json$")
    assert _hay(
        llamadas,
        rf"docker image inspect -f \{{\{{\.Id\}}\}} {re.escape(imagen_edge)}$",
    )
    assert not _hay(llamadas, r"docker image inspect .*shifty-backend")


def test_deploy_edge_recrea_si_cambio_la_config(host: Host) -> None:
    archivo = _preparar_borde(host)
    host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    archivo.write_text("server { listen 443; }\n", encoding="utf-8")
    (host.fake / "calls").unlink()

    resultado = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert _hay(
        host.llamadas(),
        r"compose up -d --no-deps --no-build --remove-orphans --force-recreate .*nginx$",
    )


def test_deploy_edge_recrea_si_cambio_la_imagen(host: Host) -> None:
    _preparar_borde(host)
    host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    (host.fake / "calls").unlink()

    resultado = host.correr(
        "deploy.sh", "edge", FAKE_IMAGE_ID="sha256:nueva", **_BASE_DEPLOY
    )

    assert resultado.returncode == 0, resultado.stderr
    llamadas = host.llamadas()
    assert _hay(llamadas, r"compose pull nginx")
    assert _hay(llamadas, r"--force-recreate .*nginx$")


# 2026-11-25: `nginx -t` corria recien dentro del borde recreado. Una config
# invalida dejaba un borde nuevo que no arrancaba y el sitio caido hasta el
# rollback. Ahora se prueba antes, en un contenedor efimero con la misma imagen
# y los mismos montajes, mientras el borde actual sigue sirviendo.
_NGINX_T_EFIMERO = r"compose run --rm --no-deps -T nginx nginx -t$"


def test_deploy_edge_prueba_la_config_nueva_antes_de_recrear(host: Host) -> None:
    archivo = _preparar_borde(host)
    host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    archivo.write_text("server { listen 443; }\n", encoding="utf-8")
    (host.fake / "calls").unlink()

    resultado = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    llamadas = host.llamadas()
    prueba = next(i for i, c in enumerate(llamadas) if re.search(_NGINX_T_EFIMERO, c))
    recrea = next(i for i, c in enumerate(llamadas) if "--force-recreate" in c)
    assert prueba < recrea, llamadas


def test_deploy_edge_no_recrea_si_la_config_nueva_no_pasa_nginx_t(host: Host) -> None:
    archivo = _preparar_borde(host)
    host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    huella = (host.repo / ".deploy" / "edge-conf.sha256").read_text(encoding="utf-8")
    archivo.write_text("server { esto_no_es_una_directiva; }\n", encoding="utf-8")
    (host.fake / "calls").unlink()

    resultado = host.correr(
        "deploy.sh", "edge", FAKE_EDGE_NGINX_T_EXIT="1", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert "no pasa nginx -t" in resultado.stdout + resultado.stderr
    llamadas = host.llamadas()
    assert _hay(llamadas, _NGINX_T_EFIMERO)
    assert not _hay(llamadas, r"--force-recreate")
    assert not _hay(llamadas, r"nginx -s reload")
    # Sin registrar la huella nueva: el proximo `edge` vuelve a intentarlo.
    assert (host.repo / ".deploy" / "edge-conf.sha256").read_text(
        encoding="utf-8"
    ) == huella


def test_deploy_edge_sin_cambios_no_levanta_el_contenedor_de_prueba(host: Host) -> None:
    _preparar_borde(host)
    host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    (host.fake / "calls").unlink()

    resultado = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert not _hay(host.llamadas(), _NGINX_T_EFIMERO)


def test_deploy_frena_si_el_estado_deseado_del_edge_no_fue_aplicado(host: Host) -> None:
    _preparar_deploy(host, actual="v1")
    (host.repo / "nginx" / "nginx.prod.conf").write_text(
        "server { # cambio aun no aplicado\n}\n", encoding="utf-8"
    )
    (host.fake / "calls").unlink(missing_ok=True)

    result = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert result.returncode != 0
    assert "edge" in result.stdout.lower() + result.stderr.lower()
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert (host.repo / ".deploy" / "current").read_text(encoding="utf-8") == "v1\n"


def test_edge_repara_retorno_a_configuracion_legacy_y_luego_admite_deploy(
    host: Host,
) -> None:
    archivo = _preparar_borde(host)
    (host.fake / "edge_mode").write_text("retention-v1\n", encoding="utf-8")
    (host.repo / ".deploy" / "edge-mode").write_text("retention-v1\n", encoding="utf-8")
    (host.repo / ".deploy" / "edge-conf.sha256").write_text(
        "0" * 64 + "\n", encoding="utf-8"
    )
    (host.fake / "calls").unlink(missing_ok=True)

    edge = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert edge.returncode == 0, edge.stderr
    assert _hay(host.llamadas(), r"--force-recreate .*nginx$")
    assert (host.fake / "edge_mode").read_text(encoding="utf-8") == "legacy\n"
    assert (host.repo / ".deploy" / "edge-mode").read_text(encoding="utf-8") == (
        "legacy-v1\n"
    )
    assert (host.repo / ".deploy" / "edge-conf.sha256").read_text(
        encoding="utf-8"
    ) == hashlib.sha256(archivo.read_bytes()).hexdigest() + "\n"

    deploy = host.correr("deploy.sh", "deploy", APP_VERSION="v3", **_BASE_DEPLOY)

    assert deploy.returncode == 0, deploy.stderr


def test_primer_deploy_admite_borde_retention_preiniciado_sin_marcadores(
    host: Host,
) -> None:
    _preparar_borde(host)
    _activar_retencion_borde(host)
    state = host.repo / ".deploy"
    for marker in (
        "current",
        "previous",
        "current-release",
        "previous-release",
        "frontend-current",
        "frontend-previous",
        "edge-conf.sha256",
        "edge-mode",
    ):
        (state / marker).unlink(missing_ok=True)
    (host.fake / "backend_ids").unlink(missing_ok=True)
    (host.fake / "frontend_ids").unlink(missing_ok=True)
    (host.fake / "edge_mode").write_text("retention-v1\n", encoding="utf-8")

    deploy = host.correr("deploy.sh", "deploy", APP_VERSION="v1", **_BASE_DEPLOY)

    assert deploy.returncode == 0, deploy.stderr
    assert (state / "current").read_text(encoding="utf-8").strip() == "v1"
    assert not (state / "edge-mode").exists()

    edge = host.correr("deploy.sh", "edge", APP_VERSION="v1", **_BASE_DEPLOY)

    assert edge.returncode == 0, edge.stderr
    assert (state / "edge-mode").read_text(encoding="utf-8") == "retention-v1\n"
    assert (state / "edge-conf.sha256").is_file()


def test_primer_deploy_frena_si_el_borde_preiniciado_no_coincide(host: Host) -> None:
    _preparar_borde(host)
    _activar_retencion_borde(host)
    state = host.repo / ".deploy"
    for marker in (
        "current",
        "previous",
        "current-release",
        "previous-release",
        "frontend-current",
        "frontend-previous",
        "edge-conf.sha256",
        "edge-mode",
    ):
        (state / marker).unlink(missing_ok=True)
    (host.fake / "backend_ids").unlink(missing_ok=True)
    (host.fake / "frontend_ids").unlink(missing_ok=True)
    (host.fake / "edge_mode").write_text("legacy\n", encoding="utf-8")

    result = host.correr("deploy.sh", "deploy", APP_VERSION="v1", **_BASE_DEPLOY)

    assert result.returncode != 0
    assert "inconsistente" in result.stdout.lower() + result.stderr.lower()
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert not (state / "current").exists()


def test_edge_activa_retencion_solo_con_pareja_completa_y_la_valida_para_deploy(
    host: Host,
) -> None:
    _preparar_borde(host)
    _preparar_asset_store_borde(host, host.raiz / "asset-store")
    _activar_retencion_borde(host)
    (host.fake / "calls").unlink(missing_ok=True)

    edge = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert edge.returncode == 0, edge.stderr
    assert (host.fake / "edge_mode").read_text(encoding="utf-8") == "retention-v1\n"
    assert (host.repo / ".deploy" / "edge-mode").read_text(encoding="utf-8") == (
        "retention-v1\n"
    )

    deploy = host.correr("deploy.sh", "deploy", APP_VERSION="v3", **_BASE_DEPLOY)

    assert deploy.returncode == 0, deploy.stderr


def test_deploy_rechaza_descriptor_de_otra_fuente_antes_de_tocar_el_host(
    host: Host,
) -> None:
    source_sha = "a" * 40
    descriptor_sha = "b" * 40
    _preparar_deploy(host, actual=source_sha)
    descriptor = host.repo / "release.env"
    descriptor.write_text(
        "format=shifty-release-v1\n"
        "source_sha=" + descriptor_sha + "\n"
        "run_id=123\nrun_attempt=1\n"
        "release_tag=sha-" + descriptor_sha + "-123-1\n"
        "backend_digest=sha256:" + "1" * 64 + "\n"
        "frontend_digest=sha256:" + "2" * 64 + "\n"
        "nginx_digest=sha256:" + "3" * 64 + "\n",
        encoding="utf-8",
        newline="\n",
    )
    previous = host.repo / ".deploy" / "previous"
    current = host.repo / ".deploy" / "current"
    current_before = current.read_text(encoding="utf-8")
    assert not previous.exists()

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_sha,
        DEPLOY_RELEASE_DESCRIPTOR=descriptor.as_posix(),
        **_BASE_DEPLOY,
    )

    assert result.returncode != 0
    assert "source_sha" in result.stderr + result.stdout
    assert not _hay(host.llamadas(), r"compose pull")
    assert not _hay(host.llamadas(), r"alembic upgrade")
    assert current.read_text(encoding="utf-8") == current_before
    assert not previous.exists()


def test_deploy_registra_ids_y_digests_inmutables_del_release(host: Host) -> None:
    source_sha = "a" * 40
    release_tag = f"sha-{source_sha}-123-1"
    backend_digest = "sha256:" + "1" * 64
    frontend_digest = "sha256:" + "2" * 64
    nginx_digest = "sha256:" + "3" * 64
    _preparar_deploy(host, actual=source_sha)
    (host.repo / ".deploy" / "current").unlink()
    descriptor = host.repo / "release.env"
    descriptor.write_text(
        "format=shifty-release-v1\n"
        f"source_sha={source_sha}\nrun_id=123\nrun_attempt=1\n"
        f"release_tag={release_tag}\nbackend_digest={backend_digest}\n"
        f"frontend_digest={frontend_digest}\nnginx_digest={nginx_digest}\n",
        encoding="utf-8",
        newline="\n",
    )
    host.env.update(FAKE_SOURCE_SHA=source_sha, FAKE_RELEASE_TAG=release_tag)
    asset_source = host.fake / "frontend-assets"
    asset_source.mkdir()
    (asset_source / "app.0123456789abcdef.js").write_text(
        "window.release = 'v1';\n", encoding="utf-8"
    )
    host.env.update(
        ASSET_STORE_PATH=(host.raiz / "release-assets").as_posix(),
        FAKE_ASSET_SOURCE=asset_source.as_posix(),
    )

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_sha,
        DEPLOY_RELEASE_DESCRIPTOR=descriptor.as_posix(),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        **_BASE_DEPLOY,
    )

    assert result.returncode == 0, result.stderr
    calls = host.llamadas()
    assert _hay(calls, re.escape(f"shifty-backend@{backend_digest}"))
    assert _hay(calls, re.escape(f"shifty-frontend@{frontend_digest}"))
    assert not _hay(calls, re.escape(f"shifty-backend:{source_sha}"))
    assert (host.repo / ".deploy" / "current").read_text(encoding="utf-8") == (
        source_sha + "\n"
    )
    assert (host.repo / ".deploy" / "current-release").read_text(
        encoding="utf-8"
    ) == release_tag + "\n"
    record = (host.repo / ".deploy" / "releases" / f"{release_tag}.env").read_text(
        encoding="utf-8"
    )
    assert f"backend_digest={backend_digest}\n" in record
    assert f"frontend_digest={frontend_digest}\n" in record
    assert "backend_image_id=sha256:" in record
    assert "frontend_image_id=sha256:" in record
    asset_release_id = (
        "build-"
        + hashlib.sha256(
            f"{source_sha}\nsha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\n"
            f"ghcr.io/enriquemartinez26/shifty-frontend@{frontend_digest}\n".encode()
        ).hexdigest()
    )
    assert f"frontend_asset_release_id={asset_release_id}\n" in record
    assert (host.repo / ".deploy" / "frontend-current").read_text(encoding="utf-8") == (
        asset_release_id + "\n"
    )
    assert (host.repo / ".env").read_text(encoding="utf-8").count(
        "NGINX_IMAGE_REF="
    ) == 1
    assert (
        f"BACKEND_IMAGE_REF=ghcr.io/enriquemartinez26/shifty-backend@{backend_digest}"
        in (host.repo / ".env").read_text(encoding="utf-8")
    )
    env = (host.repo / ".env").read_text(encoding="utf-8")
    assert (
        f"FRONTEND_IMAGE_REF=ghcr.io/enriquemartinez26/shifty-frontend@{frontend_digest}"
        in env
    )
    assert (
        f"NGINX_IMAGE_REF=ghcr.io/enriquemartinez26/shifty-nginx@{nginx_digest}" in env
    )
    assert (
        "COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml:docker-compose.release.yml"
        in env
    )


@pytest.mark.parametrize("nginx_digest_available", [True, False])
def test_republicacion_mismo_sha_preserva_la_identidad_local_anterior(
    host: Host, nginx_digest_available: bool
) -> None:
    source_sha = "a" * 40
    release_tag = f"sha-{source_sha}-456-2"
    backend_digest = "sha256:" + "5" * 64
    frontend_digest = "sha256:" + "6" * 64
    nginx_digest = "sha256:" + "7" * 64
    backend_id = "sha256:" + "c" * 64
    frontend_id = "sha256:" + "d" * 64
    nginx_id = "sha256:" + "e" * 64
    _preparar_deploy(host, actual=source_sha)
    descriptor = host.repo / "release.env"
    descriptor.write_text(
        "format=shifty-release-v1\n"
        f"source_sha={source_sha}\nrun_id=456\nrun_attempt=2\n"
        f"release_tag={release_tag}\nbackend_digest={backend_digest}\n"
        f"frontend_digest={frontend_digest}\nnginx_digest={nginx_digest}\n",
        encoding="utf-8",
        newline="\n",
    )
    asset_source = host.fake / "frontend-assets"
    asset_source.mkdir()
    (asset_source / "app.0123456789abcdef.js").write_text(
        "window.release = 'same-assets';\n", encoding="utf-8"
    )
    old_backend_ref = f"ghcr.io/enriquemartinez26/shifty-backend@sha256:{'1' * 64}"
    old_frontend_ref = f"ghcr.io/enriquemartinez26/shifty-frontend@sha256:{'2' * 64}"
    old_nginx_digest = "sha256:" + "8" * 64
    old_nginx_ref = f"ghcr.io/enriquemartinez26/shifty-nginx@{old_nginx_digest}"
    host.env.update(
        FAKE_SOURCE_SHA=source_sha,
        FAKE_RELEASE_TAG=release_tag,
        FAKE_RUNNING_VERSION=source_sha,
        FAKE_RUNNING_BACKEND_IMAGE_ID=backend_id,
        FAKE_RUNNING_FRONTEND_IMAGE_ID=frontend_id,
        FAKE_RUNNING_NGINX_IMAGE_ID=nginx_id,
        FAKE_BACKEND_REPO_DIGESTS=old_backend_ref,
        FAKE_FRONTEND_REPO_DIGESTS=old_frontend_ref,
        FAKE_NGINX_REPO_DIGESTS=old_nginx_ref if nginx_digest_available else "",
        FAKE_BOOTSTRAP_BACKEND_REF=old_backend_ref,
        FAKE_BOOTSTRAP_FRONTEND_REF=old_frontend_ref,
        FAKE_ASSET_SOURCE=asset_source.as_posix(),
        ASSET_STORE_PATH=(host.raiz / "release-assets").as_posix(),
    )

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_sha,
        DEPLOY_RELEASE_DESCRIPTOR=descriptor.as_posix(),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        **_BASE_DEPLOY,
    )

    if not nginx_digest_available:
        assert result.returncode != 0
        assert "no conserva un RepoDigest OCI inmutable" in result.stderr
        assert not _hay(host.llamadas(), r"alembic upgrade")
        assert not _hay(host.llamadas(), r"compose up .*backend")
        assert (host.repo / ".deploy" / "current").read_text(encoding="utf-8") == (
            source_sha + "\n"
        )
        assert not (host.repo / ".deploy" / "previous-release").exists()
        return

    assert result.returncode == 0, result.stderr
    previous_release = (
        (host.repo / ".deploy" / "previous-release").read_text(encoding="utf-8").strip()
    )
    assert previous_release.startswith(f"bootstrap-{source_sha}-")
    record = (host.repo / ".deploy" / "releases" / f"{previous_release}.env").read_text(
        encoding="utf-8"
    )
    assert f"backend_digest={old_backend_ref.rsplit('@', 1)[1]}\n" in record
    assert f"frontend_digest={old_frontend_ref.rsplit('@', 1)[1]}\n" in record
    assert f"nginx_digest={old_nginx_digest}\n" in record
    assert f"nginx_image_ref={old_nginx_ref}\n" in record
    assert f"backend_image_id={backend_id}\n" in record
    assert f"frontend_image_id={frontend_id}\n" in record
    assert (
        f"NGINX_IMAGE_REF=ghcr.io/enriquemartinez26/shifty-nginx@{nginx_digest}\n"
        in (host.repo / ".env").read_text(encoding="utf-8")
    )
    assert (host.repo / ".deploy" / "frontend-previous").exists()
    assert _hay(host.llamadas(), re.escape(old_backend_ref))
    assert _hay(host.llamadas(), re.escape(old_frontend_ref))

    calls_before_rollback = len(host.llamadas())
    host.env["FAKE_MISSING_TAG"] = source_sha
    rollback = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert rollback.returncode == 0, rollback.stderr
    rollback_calls = host.llamadas()[calls_before_rollback:]
    assert _hay(rollback_calls, re.escape(old_backend_ref))
    assert _hay(rollback_calls, re.escape(old_frontend_ref))
    nginx_refs = (
        (host.fake / "compose_nginx_refs").read_text(encoding="utf-8").splitlines()
    )
    assert nginx_refs[-1] == old_nginx_ref
    assert f"NGINX_IMAGE_REF={old_nginx_ref}\n" in (host.repo / ".env").read_text(
        encoding="utf-8"
    )
    assert not _hay(rollback_calls, re.escape(f"shifty-backend:{source_sha}"))
    assert not _hay(rollback_calls, r"alembic upgrade")
    assert (host.repo / ".deploy" / "current-release").read_text(
        encoding="utf-8"
    ).strip() == previous_release


def test_bootstrap_con_nginx_oficial_legacy_persiste_su_digest_real(host: Host) -> None:
    source_sha = "a" * 40
    release_tag = f"sha-{source_sha}-901-1"
    backend_digest = "sha256:" + "5" * 64
    frontend_digest = "sha256:" + "6" * 64
    nginx_digest = "sha256:" + "7" * 64
    backend_id = "sha256:" + "c" * 64
    frontend_id = "sha256:" + "d" * 64
    nginx_id = "sha256:" + "e" * 64
    _preparar_deploy(host, actual=source_sha)
    descriptor = host.repo / "release.env"
    descriptor.write_text(
        "format=shifty-release-v1\n"
        f"source_sha={source_sha}\nrun_id=901\nrun_attempt=1\n"
        f"release_tag={release_tag}\nbackend_digest={backend_digest}\n"
        f"frontend_digest={frontend_digest}\nnginx_digest={nginx_digest}\n",
        encoding="utf-8",
        newline="\n",
    )
    asset_source = host.fake / "frontend-assets"
    asset_source.mkdir()
    (asset_source / "app.0123456789abcdef.js").write_text(
        "window.release = 'legacy';\n", encoding="utf-8"
    )
    old_backend_ref = f"ghcr.io/enriquemartinez26/shifty-backend@sha256:{'1' * 64}"
    old_frontend_ref = f"ghcr.io/enriquemartinez26/shifty-frontend@sha256:{'2' * 64}"
    old_nginx_ref = f"nginx@sha256:{'8' * 64}"
    host.env.update(
        FAKE_SOURCE_SHA=source_sha,
        FAKE_RELEASE_TAG=release_tag,
        FAKE_RUNNING_VERSION=source_sha,
        FAKE_RUNNING_NGINX_CONFIG_IMAGE="nginx:1.30.7-alpine",
        FAKE_RUNNING_BACKEND_IMAGE_ID=backend_id,
        FAKE_RUNNING_FRONTEND_IMAGE_ID=frontend_id,
        FAKE_RUNNING_NGINX_IMAGE_ID=nginx_id,
        FAKE_BACKEND_REPO_DIGESTS=old_backend_ref,
        FAKE_FRONTEND_REPO_DIGESTS=old_frontend_ref,
        FAKE_NGINX_REPO_DIGESTS=old_nginx_ref,
        FAKE_BOOTSTRAP_BACKEND_REF=old_backend_ref,
        FAKE_BOOTSTRAP_FRONTEND_REF=old_frontend_ref,
        FAKE_ASSET_SOURCE=asset_source.as_posix(),
        ASSET_STORE_PATH=(host.raiz / "release-assets").as_posix(),
    )

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_sha,
        DEPLOY_RELEASE_DESCRIPTOR=descriptor.as_posix(),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        **_BASE_DEPLOY,
    )

    assert result.returncode == 0, result.stderr
    previous_release = (
        (host.repo / ".deploy" / "previous-release").read_text(encoding="utf-8").strip()
    )
    record = (host.repo / ".deploy" / "releases" / f"{previous_release}.env").read_text(
        encoding="utf-8"
    )
    assert f"nginx_image_ref={old_nginx_ref}\n" in record
    assert f"nginx_digest={old_nginx_ref.rsplit('@', 1)[1]}\n" in record

    host.env["FAKE_MISSING_TAG"] = source_sha
    rollback = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert rollback.returncode == 0, rollback.stderr
    nginx_refs = (
        (host.fake / "compose_nginx_refs").read_text(encoding="utf-8").splitlines()
    )
    assert nginx_refs[-1] == old_nginx_ref
    assert f"NGINX_IMAGE_REF={old_nginx_ref}\n" in (host.repo / ".env").read_text(
        encoding="utf-8"
    )

    edge_start = len(host.llamadas())
    edge = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    assert edge.returncode == 0, edge.stderr
    assert (
        f"docker image inspect -f {{{{.Id}}}} {old_nginx_ref}"
        in host.llamadas()[edge_start:]
    )
    assert (host.fake / "compose_nginx_refs").read_text().splitlines()[
        -1
    ] == old_nginx_ref


def test_mismo_sha_con_assets_distintos_falla_sin_sobrescribir_ni_migrar(
    host: Host,
) -> None:
    source_sha = "a" * 40
    release_tag = f"sha-{source_sha}-789-1"
    backend_digest = "sha256:" + "5" * 64
    frontend_digest = "sha256:" + "6" * 64
    nginx_digest = "sha256:" + "7" * 64
    backend_id = "sha256:" + "c" * 64
    frontend_id = "sha256:" + "d" * 64
    nginx_id = "sha256:" + "e" * 64
    _preparar_deploy(host, actual=source_sha)
    descriptor = host.repo / "release.env"
    descriptor.write_text(
        "format=shifty-release-v1\n"
        f"source_sha={source_sha}\nrun_id=789\nrun_attempt=1\n"
        f"release_tag={release_tag}\nbackend_digest={backend_digest}\n"
        f"frontend_digest={frontend_digest}\nnginx_digest={nginx_digest}\n",
        encoding="utf-8",
        newline="\n",
    )
    old_assets = host.fake / "old-assets"
    new_assets = host.fake / "new-assets"
    old_assets.mkdir()
    new_assets.mkdir()
    asset_name = "app.0123456789abcdef.js"
    (old_assets / asset_name).write_text("window.release = 'old';\n", encoding="utf-8")
    (new_assets / asset_name).write_text("window.release = 'new';\n", encoding="utf-8")
    old_backend_ref = f"ghcr.io/enriquemartinez26/shifty-backend@sha256:{'1' * 64}"
    old_frontend_ref = f"ghcr.io/enriquemartinez26/shifty-frontend@sha256:{'2' * 64}"
    old_nginx_ref = f"ghcr.io/enriquemartinez26/shifty-nginx@sha256:{'8' * 64}"
    host.env.update(
        FAKE_SOURCE_SHA=source_sha,
        FAKE_RELEASE_TAG=release_tag,
        FAKE_RUNNING_VERSION=source_sha,
        FAKE_RUNNING_BACKEND_IMAGE_ID=backend_id,
        FAKE_RUNNING_FRONTEND_IMAGE_ID=frontend_id,
        FAKE_RUNNING_NGINX_IMAGE_ID=nginx_id,
        FAKE_BACKEND_REPO_DIGESTS=old_backend_ref,
        FAKE_FRONTEND_REPO_DIGESTS=old_frontend_ref,
        FAKE_NGINX_REPO_DIGESTS=old_nginx_ref,
        FAKE_BOOTSTRAP_BACKEND_REF=old_backend_ref,
        FAKE_BOOTSTRAP_FRONTEND_REF=old_frontend_ref,
        FAKE_ASSET_SOURCE_BOOTSTRAP=old_assets.as_posix(),
        FAKE_ASSET_SOURCE=new_assets.as_posix(),
        ASSET_STORE_PATH=(host.raiz / "release-assets").as_posix(),
    )

    result = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_sha,
        DEPLOY_RELEASE_DESCRIPTOR=descriptor.as_posix(),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        **_BASE_DEPLOY,
    )

    assert result.returncode != 0
    assert "assets" in result.stderr.lower()
    calls = host.llamadas()
    assert not _hay(calls, r"alembic upgrade")
    assert not _hay(calls, r"compose up")
    current_release = (
        (host.repo / ".deploy" / "current-release").read_text(encoding="utf-8").strip()
    )
    assert current_release.startswith(f"bootstrap-{source_sha}-")
    asset_release = (
        (host.repo / ".deploy" / "frontend-current").read_text(encoding="utf-8").strip()
    )
    asset_path = host.raiz / "release-assets" / "assets" / asset_name
    manifest_path = (
        host.raiz / "release-assets" / ".manifests" / f"{asset_release}.manifest"
    )
    assert asset_path.read_text(encoding="utf-8") == "window.release = 'old';\n"
    assert (host.repo / ".deploy" / "current").read_text(
        encoding="utf-8"
    ).strip() == source_sha
    assert not (host.repo / ".deploy" / "previous").exists()
    assert manifest_path.is_file()
    manifest = manifest_path.read_text(encoding="utf-8")
    assert manifest.startswith("shifty-assets-v2\n")
    assert f"release={asset_release}\n" in manifest
    assert f"image={frontend_id}\n" in manifest
    assert hashlib.sha256(asset_path.read_bytes()).hexdigest() in manifest


def test_edge_falla_cerrado_si_solo_un_archivo_declara_retencion(
    host: Host,
) -> None:
    archivo = _preparar_borde(host)
    archivo.write_text(
        "# SHI_FTY_ASSETS_RETENTION_V1\nserver { listen 443; }\n",
        encoding="utf-8",
    )
    (host.fake / "calls").unlink(missing_ok=True)

    result = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)

    assert result.returncode != 0
    assert "inconsistente" in result.stdout.lower() + result.stderr.lower()
    assert not _hay(host.llamadas(), r"--force-recreate")
    assert not _hay(host.llamadas(), r"nginx -s reload")
    assert not (host.repo / ".deploy" / "edge-mode").exists()


# --- ronda final: BACKUP_DIR, huerfanos y alarmas de RabbitMQ -----------------


def test_el_preflight_crea_backup_dir_si_falta(host: Host) -> None:
    """El volumen pg_backups es un bind: si el directorio del host no existe,
    `db` no arranca. El preflight lo crea (0750) antes de tocar nada."""
    _preparar_deploy(host, actual="v1")
    faltante = host.raiz / "no-existe" / "backups"

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        BACKUP_DIR=faltante.as_posix(),
        DEPLOY_SKIP_BACKUP_CHECK="1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert faltante.is_dir()


def test_una_alarma_de_rabbitmq_hace_fallar_la_compuerta(host: Host) -> None:
    """Con la alarma de memoria activa RabbitMQ BLOQUEA a los publicadores:
    un deploy que la dispara no es sano aunque /ready conteste."""
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RABBIT_ALARMS='[{"type":"resource_alarm","resource":"memory"}]',
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "alarm" in resultado.stderr
    assert _hay(host.llamadas(), r"compose exec -T rabbitmq rabbitmq-diagnostics")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


# 2026-10-08, primer deploy real: RabbitMQ 3.13.7 contesta
# `rabbitmq-diagnostics -q alarms --formatter json` con un OBJETO, no con una
# lista. La compuerta solo aceptaba vacio o `[]` y fallo con
# "rabbitmq tiene alarmas activas: {"alarms":[],"node":"rabbit@rabbitmq",
# "result":"ok"}": todo deploy terminaba en rollback.
#
# Las dos formas que imprime 3.13.7 salen de
# deps/rabbitmq_cli/lib/rabbitmq/cli/diagnostics/commands/alarms_command.ex
# (tag v3.13.7): sin alarmas, `{"alarms":[],"node":...,"result":"ok"}`; CON
# alarmas, otro objeto SIN clave `alarms` (`local`, `global`, `message`) y
# `result` igual a "ok", con exit 0. Nunca imprime vacio ni `[]` con
# `--formatter json`: esas dos salidas ya no cuentan como "sin alarmas".
_SIN_ALARMAS_3_13 = '{"alarms":[],"node":"rabbit@rabbitmq","result":"ok"}'
_ALARMA_DE_MEMORIA_3_13 = (
    '{"global":[],"local":["Memory alarm on node rabbit@rabbitmq"],'
    '"message":"Node rabbit@rabbitmq reported alarms","result":"ok"}'
)


@pytest.mark.parametrize(
    "salida",
    [
        _SIN_ALARMAS_3_13,
        '{\n  "alarms": [ ],\n  "node": "rabbit@rabbitmq",\n  "result": "ok"\n}',
        '{"result":"ok","alarms":[],"node":"rabbit@rabbitmq"}',
    ],
    ids=["objeto-3.13", "objeto-indentado", "otro-orden"],
)
def test_rabbitmq_sin_alarmas_pasa_la_compuerta(host: Host, salida: str) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RABBIT_ALARMS=salida,
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert "alarmas activas" not in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"


@pytest.mark.parametrize(
    "salida",
    [
        _ALARMA_DE_MEMORIA_3_13,
        (
            '{"global":["Free disk space alarm on node rabbit@otro"],"local":[],'
            '"message":"Node rabbit@rabbitmq reported alarms","result":"ok"}'
        ),
        # `alarms` vacia no alcanza: cualquier clave fuera de alarms, node y
        # result (aca `global`) es una forma que la compuerta no conoce.
        '{"alarms":[],"global":["Memory alarm on node rabbit@otro"],"result":"ok"}',
        '{"alarms":[],"node":"rabbit@rabbitmq","result":"ok","local":[]}',
        '{"alarms":[{"resource":"memory"}],"node":"rabbit@rabbitmq","result":"ok"}',
        '[{"type":"resource_alarm","resource":"disk"}]',
        # Dos claves `alarms` (una vacia): no se adivina cual vale.
        '{"alarms":[],"alarms":[{"resource":"memory"}],"result":"ok"}',
        '{"alarms":[],"alarms":[],"node":"rabbit@rabbitmq","result":"ok"}',
        '{"node":"rabbit@rabbitmq","result":"ok"}',
        '{"alarms":[],"node":"rabbit@rabbitmq","result":"error"}',
        "[]",
        "",
        "Error: unable to perform an operation on node 'rabbit@rabbitmq'",
        'basura {"alarms":[]} basura',
    ],
    ids=[
        "real-3.13-alarma-local",
        "real-3.13-alarma-global",
        "alarms-vacia-y-global",
        "alarms-vacia-y-local",
        "alarms-con-alarma",
        "lista-con-alarma",
        "alarms-duplicada",
        "alarms-vacia-duplicada",
        "sin-clave-alarms",
        "result-error",
        "lista-vacia",
        "vacio",
        "texto",
        "basura-alrededor",
    ],
)
def test_rabbitmq_con_alarmas_o_ilegible_hace_fallar_la_compuerta(
    host: Host, salida: str
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RABBIT_ALARMS=salida,
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "rabbitmq tiene alarmas activas" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_la_compuerta_conoce_la_version_de_rabbitmq_que_corre() -> None:
    """rabbitmq_sin_alarmas solo entiende el JSON de 3.13.7. Subir la imagen
    obliga a releer alarms_command.ex del tag nuevo y ajustar la compuerta:
    con otra forma, todo deploy fallaria (cerrado, pero fallaria)."""
    for archivo in ("docker-compose.yml", "docker-compose.prod.yml"):
        texto = (REPO_ROOT / archivo).read_text(encoding="utf-8")
        tags = re.findall(r"^\s*image:\s*rabbitmq:(\S+)", texto, re.MULTILINE)
        assert tags, archivo
        for tag in tags:
            assert tag.startswith("3.13.7-"), f"{archivo}: rabbitmq:{tag}"


# --- flags de compose (2026-10-02) ------------------------------------------
#
# `migrar` corria `compose run --rm --no-deps --no-build ...`: `run` no tiene
# `--no-build` en ninguna version (Compose 5.5.1: "unknown flag: --no-build"),
# asi que el primer deploy real moria al migrar. El `docker` falso validaba
# nada y el test afirmaba ese string. host_falso valida ahora cada llamada a
# compose contra los flags de Compose 2.24 (la minima de DEPLOY_MIN_COMPOSE).


@pytest.mark.parametrize(
    ("argumentos", "rechazados"),
    [
        (
            "run --rm --no-deps --no-build -T backend alembic upgrade head",
            ["run --no-build"],
        ),
        # `--pull` de `run` existe recien desde Compose 2.33.0.
        ("run --rm --pull never -T backend alembic upgrade head", ["run --pull"]),
        ("run --rm --no-deps -T backend alembic upgrade head --no-build", []),
        (
            "up -d --no-deps --no-build --remove-orphans --wait --wait-timeout 180 --scale backend=6 backend",
            [],
        ),
        ("exec -T db sh -c --no-build", []),
        ("logs --no-log-prefix --since 2m nginx", []),
        ("config --images backend frontend", []),
        ("up -d --sin-esto backend", ["up --sin-esto"]),
        ("ps -qz", ["ps -z"]),
    ],
)
def test_el_docker_falso_rechaza_flags_que_compose_2_24_no_entiende(
    argumentos: str, rechazados: list[str]
) -> None:
    assert flags_rechazados_por_compose(argumentos.split()) == rechazados


def test_la_migracion_no_pasa_flags_que_compose_run_rechaza(host: Host) -> None:
    """Sin el validador, este deploy pasaba con el `docker` falso y moria en el
    VPS: `docker compose run` no entiende `--no-build`."""
    _preparar_deploy(host, actual="v1")

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    migra = [ll for ll in host.llamadas() if "alembic upgrade head" in ll]
    assert migra == [
        "docker compose run --rm --no-deps -T backend alembic upgrade head"
    ], migra


# --- Quality verde para la version (2026-10-03) ------------------------------
#
# build-images.yml publica solo despues de un Quality verde en main, pero
# `workflow_dispatch` reconstruye a mano cualquier rama sin esa compuerta. El
# preflight le vuelve a preguntar a GitHub si Quality paso en main para ESE sha
# antes de migrar.

SHA = "0123456789abcdef0123456789abcdef01234567"


def _release_descriptor(host: Host, source_sha: str = SHA) -> dict[str, str]:
    run_id = "987654"
    run_attempt = "1"
    release_tag = f"sha-{source_sha}-{run_id}-{run_attempt}"
    descriptor = host.repo / "release.env"
    descriptor.write_text(
        "format=shifty-release-v1\n"
        f"source_sha={source_sha}\nrun_id={run_id}\nrun_attempt={run_attempt}\n"
        f"release_tag={release_tag}\n"
        f"backend_digest=sha256:{'1' * 64}\n"
        f"frontend_digest=sha256:{'2' * 64}\n"
        f"nginx_digest=sha256:{'3' * 64}\n",
        encoding="utf-8",
        newline="\n",
    )
    asset_source = host.fake / "frontend-assets"
    asset_source.mkdir(exist_ok=True)
    (asset_source / "app.0123456789abcdef.js").write_text(
        "window.release = 'quality-fixture';\n", encoding="utf-8"
    )
    host.env.update(
        FAKE_SOURCE_SHA=source_sha,
        FAKE_RELEASE_TAG=release_tag,
        FAKE_ASSET_SOURCE=asset_source.as_posix(),
        ASSET_STORE_PATH=(host.raiz / "release-assets").as_posix(),
    )
    return {"DEPLOY_RELEASE_DESCRIPTOR": descriptor.as_posix()}


def test_rollback_conserva_el_destino_inmutable_y_no_hace_toggle(host: Host) -> None:
    source_v1 = "a" * 40
    source_v2 = "b" * 40
    _preparar_deploy(host, actual=source_v1)
    (host.repo / ".deploy" / "current").unlink()

    deploy_v1 = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_v1,
        **_release_descriptor(host, source_v1),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        **_BASE_DEPLOY,
    )
    assert deploy_v1.returncode == 0, deploy_v1.stderr
    release_v1 = (
        (host.repo / ".deploy" / "current-release").read_text(encoding="utf-8").strip()
    )
    assets_v1 = (
        (host.repo / ".deploy" / "frontend-current").read_text(encoding="utf-8").strip()
    )

    deploy_v2 = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_v2,
        **_release_descriptor(host, source_v2),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        **_BASE_DEPLOY,
    )
    assert deploy_v2.returncode == 0, deploy_v2.stderr
    release_v2 = (
        (host.repo / ".deploy" / "current-release").read_text(encoding="utf-8").strip()
    )
    assets_v2 = (
        (host.repo / ".deploy" / "frontend-current").read_text(encoding="utf-8").strip()
    )
    assert (host.repo / ".deploy" / "previous").read_text(
        encoding="utf-8"
    ).strip() == source_v1
    assert (host.repo / ".deploy" / "previous-release").read_text(
        encoding="utf-8"
    ).strip() == release_v1
    assert (host.repo / ".deploy" / "frontend-previous").read_text(
        encoding="utf-8"
    ).strip() == assets_v1

    rollback = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert rollback.returncode == 0, rollback.stderr
    assert (host.repo / ".deploy" / "current").read_text(
        encoding="utf-8"
    ).strip() == source_v1
    assert (host.repo / ".deploy" / "previous").read_text(
        encoding="utf-8"
    ).strip() == source_v1
    assert (host.repo / ".deploy" / "current-release").read_text(
        encoding="utf-8"
    ).strip() == release_v1
    assert (host.repo / ".deploy" / "previous-release").read_text(
        encoding="utf-8"
    ).strip() == release_v1
    assert (host.repo / ".deploy" / "frontend-current").read_text(
        encoding="utf-8"
    ).strip() == assets_v1
    assert (host.repo / ".deploy" / "frontend-previous").read_text(
        encoding="utf-8"
    ).strip() == assets_v1

    rollback_again = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert rollback_again.returncode == 0, rollback_again.stderr
    assert (host.repo / ".deploy" / "current").read_text(
        encoding="utf-8"
    ).strip() == source_v1
    assert (host.repo / ".deploy" / "previous").read_text(
        encoding="utf-8"
    ).strip() == source_v1
    assert (host.repo / ".deploy" / "current-release").read_text(
        encoding="utf-8"
    ).strip() == release_v1
    assert (host.repo / ".deploy" / "previous-release").read_text(
        encoding="utf-8"
    ).strip() == release_v1
    assert release_v2 != release_v1
    assert assets_v2 != assets_v1


def test_deploy_de_sha_sin_descriptor_frena_antes_de_quality_y_mutaciones(
    host: Host,
) -> None:
    _preparar_deploy(host)

    result = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

    assert result.returncode != 0
    assert "requiere DEPLOY_RELEASE_DESCRIPTOR" in result.stderr
    assert not _consultas_a_github(host)
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert (host.repo / ".deploy" / "current").read_text(encoding="utf-8") == "v1\n"
    assert not (host.repo / ".deploy" / "previous").exists()


def _consultas_a_github(host: Host) -> list[str]:
    # Llamadas de curl a la API de GitHub (el host esta anclado: CodeQL marca
    # un `"api.github.com" in url` como saneamiento de URL incompleto).
    return [
        ll
        for ll in host.llamadas()
        if re.search(r"^curl .*https://api\.github\.com/", ll)
    ]


def test_deploy_pregunta_si_quality_paso_en_main_para_ese_sha(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    consultas = _consultas_a_github(host)
    assert len(consultas) == 1, consultas
    url = consultas[0]
    assert (
        "https://api.github.com/repos/EnriqueMartinez26/shifty/actions/workflows/quality.yml/runs?"
        in url
    )
    assert f"head_sha={SHA}" in url
    # Los filtros de GitHub por estado, rama o evento salen de un indice que se
    # atrasa (2026-11-23): se verifican en la respuesta, no en la consulta.
    for filtro in ("status=", "branch=", "event="):
        assert filtro not in url, filtro
    llamadas = host.llamadas()
    assert _indice(llamadas, r"api\.github\.com") < _indice(llamadas, r"compose pull")
    assert "Quality verde en main" in resultado.stderr


@pytest.mark.parametrize(
    ("extra", "verdes", "motivo"),
    [
        ({}, 0, "Quality no paso en main"),
        ({"FAKE_GH_EXIT": "22"}, 1, "no pude preguntarle a GitHub"),
    ],
    ids=["sin-quality-verde", "github-no-responde"],
)
def test_deploy_frena_sin_un_quality_verde_antes_de_tocar_nada(
    host: Host, extra: dict[str, str], verdes: int, motivo: str
) -> None:
    _preparar_deploy(host)
    escribir_corridas_de_quality(host.fake / "gh_runs", verdes=verdes)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
        **extra,
    )

    assert resultado.returncode != 0
    assert motivo in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_una_respuesta_de_github_ilegible_frena(host: Host) -> None:
    _preparar_deploy(host)
    (host.fake / "gh_runs").write_text('{"message": "API rate limit exceeded"}\n')

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "respuesta inesperada de GitHub" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


# --- Quality sin el indice de `status=success` (2026-11-23) -------------------
#
# El preflight de 9c984669 freno con "Quality no paso en main": la corrida
# 45080249904 estaba completed/success desde las 23:07 UTC, pero la API con
# `status=success` (o `completed`) no la devolvia 4 h despues; sin ese filtro
# si. Ahora se piden las corridas del sha y se verifica cada campo en la
# respuesta, fallando cerrado ante cualquier duda.


def test_una_corrida_verde_que_el_filtro_de_status_no_mostraba_pasa(
    host: Host,
) -> None:
    """El caso de produccion: la respuesta trae la corrida real (sin el filtro
    que la escondia) y el deploy sigue."""
    _preparar_deploy(host)
    escribir_corridas_de_quality(
        host.fake / "gh_runs",
        corridas=[corrida_de_quality(id=45080249904, head_sha=SHA)],
    )

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert "status=" not in _consultas_a_github(host)[0]
    assert f"Quality verde en main para {SHA} (corrida 45080249904)" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == SHA


OTRO_SHA = "fedcba9876543210fedcba9876543210fedcba98"


@pytest.mark.parametrize(
    ("corridas", "version", "motivo"),
    [
        ([corrida_de_quality(conclusion="failure")], SHA, "esta completed/failure"),
        ([corrida_de_quality(conclusion="cancelled")], SHA, "esta completed/cancelled"),
        (
            [corrida_de_quality(status="in_progress", conclusion=None)],
            SHA,
            "esta in_progress/null",
        ),
        (
            [corrida_de_quality(status="queued", conclusion="")],
            SHA,
            "esta queued/-",
        ),
        (
            [corrida_de_quality(path=".github/workflows/security-scan.yml")],
            SHA,
            "no hay una corrida de un push a main",
        ),
        ([corrida_de_quality(head_sha=OTRO_SHA)], SHA, "no hay una corrida"),
        ([corrida_de_quality(head_sha=SHA)], SHA[:12], "no hay una corrida"),
        ([corrida_de_quality(head_branch="feat/x")], SHA, "no hay una corrida"),
        ([corrida_de_quality(event="workflow_dispatch")], SHA, "no hay una corrida"),
        ([corrida_de_quality(event="pull_request")], SHA, "no hay una corrida"),
        (
            # La verde vieja no tapa un reintento posterior en rojo.
            [
                corrida_de_quality(id=20, conclusion="failure"),
                corrida_de_quality(id=10),
            ],
            SHA,
            "la corrida 20 esta completed/failure",
        ),
        (
            # El orden de la respuesta no decide: decide el id mas nuevo.
            [
                corrida_de_quality(id=10),
                corrida_de_quality(id=20, status="in_progress", conclusion=None),
            ],
            SHA,
            "la corrida 20 esta in_progress/null",
        ),
        (
            # Lo verde esta solo en objetos anidados, no en la corrida.
            [
                corrida_de_quality(
                    status="in_progress",
                    conclusion=None,
                    head_commit={"status": "completed", "conclusion": "success"},
                    repository={"path": ".github/workflows/quality.yml"},
                )
            ],
            SHA,
            "esta in_progress/null",
        ),
    ],
    ids=[
        "fallida",
        "cancelada",
        "en-curso",
        "encolada-conclusion-vacia",
        "otro-workflow",
        "otro-sha",
        "sha-corto",
        "otra-rama",
        "a-mano",
        "pull-request",
        "reintento-rojo-mas-nuevo",
        "reintento-en-curso-mas-nuevo",
        "verde-solo-en-anidados",
    ],
)
def test_quality_frena_si_la_corrida_del_sha_no_es_un_verde_de_main(
    host: Host, corridas: list[dict[str, object]], version: str, motivo: str
) -> None:
    _preparar_deploy(host)
    escribir_corridas_de_quality(host.fake / "gh_runs", corridas=corridas)

    release = (
        _release_descriptor(host, version)
        if re.fullmatch(r"[0-9a-f]{40}", version)
        else {}
    )
    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION=version, **release, **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert "Quality no paso en main" in resultado.stderr
    assert motivo in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_un_reintento_verde_mas_nuevo_que_uno_rojo_pasa(host: Host) -> None:
    _preparar_deploy(host)
    escribir_corridas_de_quality(
        host.fake / "gh_runs",
        corridas=[
            corrida_de_quality(id=10, conclusion="failure"),
            corrida_de_quality(id=20),
        ],
    )

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert "(corrida 20)" in resultado.stderr


def test_mas_corridas_que_las_de_una_pagina_frena(host: Host) -> None:
    """Si la ultima corrida pudo quedar en otra pagina, no se adivina."""
    _preparar_deploy(host)
    escribir_corridas_de_quality(
        host.fake / "gh_runs", corridas=[corrida_de_quality()], total=101
    )

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "solo se leyeron 1" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


@pytest.mark.parametrize(
    "cuerpo",
    [
        '{"total_count": 1, "workflow_runs": [{"id": 1, "status": "completed"',
        '{"total_count": 1, "workflow_runs": [{"id": 1,}]}',
        '{"total_count": 1, "workflow_runs": [{"id": 1, "path": "a\\"}]}',
        '{"total_count": "1", "workflow_runs": []}',
        '[{"total_count": 1}]',
        "<html>502 Bad Gateway</html>",
        "",
    ],
    ids=[
        "cortada",
        "coma-de-mas",
        "string-sin-cerrar",
        "total-como-string",
        "raiz-no-objeto",
        "html",
        "vacia",
    ],
)
def test_una_respuesta_de_github_malformada_frena(host: Host, cuerpo: str) -> None:
    _preparar_deploy(host)
    (host.fake / "gh_runs").write_text(cuerpo + "\n", encoding="utf-8", newline="\n")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "respuesta inesperada de GitHub" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


def test_una_version_con_caracteres_raros_no_llega_a_la_url(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION=f"{SHA}&branch=x", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0
    assert "APP_VERSION" in resultado.stderr
    assert not _consultas_a_github(host)
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


def test_saltear_la_verificacion_de_quality_avisa(host: Host) -> None:
    """Para staging con una imagen de rama (workflow_dispatch): se puede, pero
    queda una alerta."""
    _preparar_deploy(host)
    escribir_corridas_de_quality(host.fake / "gh_runs", verdes=0)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        ALERT_WEBHOOK_URL="https://hook",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert not _consultas_a_github(host)
    assert "ALERTA: deploy: " in resultado.stderr
    assert "SIN verificar Quality" in resultado.stderr


def test_rollback_no_le_pregunta_a_github(host: Host) -> None:
    """El rollback es el camino de emergencia: con GitHub caido tiene que
    poder volver a la version anterior."""
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr("deploy.sh", "rollback", FAKE_GH_EXIT="22", **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert not _consultas_a_github(host)


# --- repo privado (2026-10-08) -----------------------------------------------
#
# El repo paso a privado y la API de GitHub contesta 404 sin token: el primer
# deploy real solo salio con DEPLOY_SKIP_QUALITY_CHECK=1, que avisa "Solo para
# staging". DEPLOY_GITHUB_TOKEN (opcional, en /etc/shifty/ops.env) viaja como
# `Authorization: Bearer` por stdin (`curl -K -`): nunca en argv, que cualquier
# usuario del host ve en `ps`.

TOKEN = "github_pat_11ABCDEFG0123456789_abcdefXYZ"


def test_con_token_la_consulta_a_github_va_autenticada_sin_token_en_argv(
    host: Host,
) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        DEPLOY_GITHUB_TOKEN=TOKEN,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    consultas = _consultas_a_github(host)
    assert len(consultas) == 1, consultas
    configuracion = (host.fake / "curl_config").read_text(encoding="utf-8")
    assert f'header = "Authorization: Bearer {TOKEN}"' in configuracion
    assert TOKEN not in "\n".join(host.llamadas())
    assert TOKEN not in resultado.stderr
    assert TOKEN not in resultado.stdout


def test_el_token_de_github_se_toma_de_ops_env(host: Host) -> None:
    _preparar_deploy(host)
    ops_env = host.raiz / "ops.env"
    ops_env.write_text(f"DEPLOY_GITHUB_TOKEN={TOKEN}\n", encoding="utf-8")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        SHIFTY_OPS_ENV=ops_env.as_posix(),
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    configuracion = (host.fake / "curl_config").read_text(encoding="utf-8")
    assert f"Authorization: Bearer {TOKEN}" in configuracion
    assert TOKEN not in "\n".join(host.llamadas())


def test_sin_token_la_consulta_a_github_sigue_anonima(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    consultas = _consultas_a_github(host)
    assert len(consultas) == 1, consultas
    assert " -K " not in consultas[0]
    assert "Authorization" not in "\n".join(host.llamadas())
    assert not (host.fake / "curl_config").exists()


@pytest.mark.parametrize(
    "token",
    [f'{TOKEN}"\nurl = "https://evil.example', f"{TOKEN} x", f"{TOKEN}\\"],
    ids=["comillas-y-salto", "espacio", "barra"],
)
def test_un_token_con_caracteres_raros_frena_sin_mostrarlo(
    host: Host, token: str
) -> None:
    """El token va dentro de una linea de configuracion de curl: un caracter
    fuera de [A-Za-z0-9_] podria inyectar otras opciones."""
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        DEPLOY_GITHUB_TOKEN=token,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "DEPLOY_GITHUB_TOKEN" in resultado.stderr
    assert TOKEN not in resultado.stderr
    assert not _consultas_a_github(host)
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


# --- ops.env ilegible (2026-10-08) -------------------------------------------
#
# deploy.sh corre como `deploy`; el runbook decia /etc/shifty/ops.env root 600.
# common.sh lo salteaba EN SILENCIO (`[ -r ]`) y el deploy seguia sin DOMAIN,
# sin alertas y sin token. Un ops.env que existe y no se puede leer avisa.


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="Windows y root leen un archivo en modo 000",
)
def test_un_ops_env_ilegible_avisa_en_vez_de_saltearse_en_silencio(
    host: Host,
) -> None:
    _preparar_deploy(host)
    ops_env = host.raiz / "ops.env"
    ops_env.write_text("DOMAIN=shifty.example.com\n", encoding="utf-8")
    ops_env.chmod(0)
    try:
        resultado = host.correr(
            "deploy.sh",
            "preflight",
            APP_VERSION=SHA,
            SHIFTY_OPS_ENV=ops_env.as_posix(),
            **_BASE_DEPLOY,
        )
    finally:
        ops_env.chmod(0o600)

    assert f"{ops_env.as_posix()} existe pero no se puede leer" in resultado.stderr


def test_sin_ops_env_no_hay_aviso(host: Host) -> None:
    """El aviso es para un archivo ilegible, no para uno que no existe (el
    staging o un host sin ops.env siguen con sus defaults)."""
    _preparar_deploy(host)

    resultado = host.correr("deploy.sh", "preflight", APP_VERSION=SHA, **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert "no se puede leer" not in resultado.stderr


# --- revision del PR #135 (2026-10-08) ---------------------------------------


def test_github_que_rechaza_el_token_frena_sin_mostrarlo(host: Host) -> None:
    """Token vencido o sin "Actions: read": curl -f sale con 22. Falla cerrada
    con un mensaje que apunta al token, sin imprimirlo."""
    _preparar_deploy(host)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        DEPLOY_GITHUB_TOKEN=TOKEN,
        FAKE_GH_EXIT="22",
        **_release_descriptor(host),
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0
    assert "no pude preguntarle a GitHub" in resultado.stderr
    assert "DEPLOY_GITHUB_TOKEN" in resultado.stderr
    assert TOKEN not in resultado.stderr
    assert TOKEN not in resultado.stdout
    assert TOKEN not in "\n".join(host.llamadas())
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


@pytest.mark.parametrize("origen", ["entorno", "ops.env"])
def test_el_token_de_github_no_llega_a_docker(host: Host, origen: str) -> None:
    """common.sh carga ops.env con `set -a`: sin `export -n`, el token viajaba
    en el entorno de cada `docker compose` (y de lo que este lance)."""
    _preparar_deploy(host)
    extra = {"DEPLOY_GITHUB_TOKEN": TOKEN}
    if origen == "ops.env":
        ops_env = host.raiz / "ops.env"
        ops_env.write_text(f"DEPLOY_GITHUB_TOKEN={TOKEN}\n", encoding="utf-8")
        extra = {"SHIFTY_OPS_ENV": ops_env.as_posix()}

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **_release_descriptor(host),
        **_BASE_DEPLOY,
        **extra,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert _hay(host.llamadas(), r"compose pull")
    assert "Authorization: Bearer" in (host.fake / "curl_config").read_text(
        encoding="utf-8"
    )
    assert not (host.fake / "docker_ve_el_token").exists(), (
        host.fake / "docker_ve_el_token"
    ).read_text(encoding="utf-8")


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="Windows y root entran a un directorio en modo 000",
)
def test_un_directorio_de_ops_env_sin_permiso_avisa(host: Host) -> None:
    """Con /etc/shifty root 0700 (el runbook viejo) el usuario deploy ni
    siquiera ve si ops.env existe: `[ -e ]` da falso y el aviso del archivo
    ilegible no salia."""
    _preparar_deploy(host)
    directorio = host.raiz / "etc-shifty"
    directorio.mkdir()
    ops_env = directorio / "ops.env"
    ops_env.write_text("DOMAIN=shifty.example.com\n", encoding="utf-8")
    directorio.chmod(0)
    try:
        resultado = host.correr(
            "deploy.sh",
            "preflight",
            APP_VERSION=SHA,
            SHIFTY_OPS_ENV=ops_env.as_posix(),
            **_BASE_DEPLOY,
        )
    finally:
        directorio.chmod(0o755)

    assert f"no puedo entrar a {directorio.as_posix()}" in resultado.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Windows no tiene bits de grupo")
def test_el_preflight_crea_backup_dir_legible_para_el_grupo(host: Host) -> None:
    """deploy.sh corre como `deploy` y el runbook pide root:deploy 0750: el
    directorio que crea el propio script queda igual (antes, 0700)."""
    _preparar_deploy(host, actual="v1")
    faltante = host.raiz / "no-existe" / "backups"

    resultado = host.correr(
        "deploy.sh",
        "preflight",
        APP_VERSION=SHA,
        BACKUP_DIR=faltante.as_posix(),
        DEPLOY_SKIP_BACKUP_CHECK="1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    assert faltante.stat().st_mode & 0o777 == 0o750


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="Windows y root escriben en un directorio de solo lectura",
)
def test_backup_dir_que_no_se_puede_crear_sugiere_root_deploy_0750(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")
    padre = host.raiz / "solo-lectura"
    padre.mkdir()
    padre.chmod(0o555)
    try:
        resultado = host.correr(
            "deploy.sh",
            "preflight",
            APP_VERSION=SHA,
            BACKUP_DIR=(padre / "backups").as_posix(),
            **_BASE_DEPLOY,
        )
    finally:
        padre.chmod(0o755)

    assert resultado.returncode != 0
    assert "install -d -o root -g deploy -m 0750" in resultado.stderr


def test_runbook_primer_deploy_pasa_el_descriptor_obligatorio() -> None:
    runbook = (REPO_ROOT / "docs" / "DEPLOY_RUNBOOK.md").read_text(encoding="utf-8")
    bootstrap = runbook.split("### First deploy on an empty host", 1)[1].split(
        "## 2. Images (CI)", 1
    )[0]
    deploy_step = next(
        line
        for line in bootstrap.splitlines()
        if re.match(r"\d+\.\s+\*\*Deploy\*\*:", line)
    )

    assert "DEPLOY_RELEASE_DESCRIPTOR=" in deploy_step
    assert "bash scripts/deploy.sh deploy" in deploy_step


def test_runbook_prepara_store_antes_de_iniciar_nginx_en_host_vacio() -> None:
    runbook = (REPO_ROOT / "docs" / "DEPLOY_RUNBOOK.md").read_text(encoding="utf-8")
    bootstrap = runbook.split("### First deploy on an empty host", 1)[1].split(
        "## 2. Images (CI)", 1
    )[0]
    steps = bootstrap.splitlines()
    prepare_index = next(
        index
        for index, line in enumerate(steps)
        if "scripts/release-assets.sh prepare" in line
    )
    edge_index = next(
        index for index, line in enumerate(steps) if "**The edge, alone**" in line
    )

    assert prepare_index < edge_index


def test_primer_deploy_fallido_no_convierte_el_digest_en_previous(host: Host) -> None:
    source_v1 = "a" * 40
    source_v2 = "b" * 40
    _preparar_borde(host)
    release_v1 = _release_descriptor(host, source_v1)
    _activar_retencion_borde(host)
    state = host.repo / ".deploy"
    for marker in (
        "current",
        "previous",
        "current-release",
        "previous-release",
        "frontend-current",
        "frontend-previous",
        "edge-conf.sha256",
        "edge-mode",
    ):
        (state / marker).unlink(missing_ok=True)
    (host.fake / "backend_ids").unlink(missing_ok=True)
    (host.fake / "frontend_ids").unlink(missing_ok=True)
    (host.fake / "edge_mode").write_text("retention-v1\n", encoding="utf-8")
    store = host.env["ASSET_STORE_PATH"]
    prepare_store = host.correr("release-assets.sh", "prepare", store)
    assert prepare_store.returncode == 0, prepare_store.stderr

    failed_first_deploy = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_v1,
        **release_v1,
        DEPLOY_SKIP_QUALITY_CHECK="1",
        FAKE_NGINX_EXIT="1",
        **_BASE_DEPLOY,
    )
    assert failed_first_deploy.returncode != 0
    assert not (state / "current").exists()
    assert not (state / "previous").exists()

    edge_recovery = host.correr(
        "deploy.sh", "edge", APP_VERSION=source_v1, **_BASE_DEPLOY
    )
    assert edge_recovery.returncode == 0, edge_recovery.stderr
    assert not (state / "current").exists()

    digest = "sha256:" + "9" * 64
    host.env["FAKE_RUNNING_BACKEND_CONFIG_IMAGE"] = (
        f"ghcr.io/enriquemartinez26/shifty-backend@{digest}"
    )
    next_deploy = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=source_v2,
        **_release_descriptor(host, source_v2),
        DEPLOY_SKIP_QUALITY_CHECK="1",
        **_BASE_DEPLOY,
    )

    assert next_deploy.returncode == 0, next_deploy.stderr
    assert "no se inferira el source SHA" in next_deploy.stderr
    assert (state / "current").read_text(encoding="utf-8").strip() == source_v2
    assert not (state / "previous").exists()
    assert not (state / "previous-release").exists()


@pytest.fixture
def failed_first_release(host: Host) -> tuple[Host, dict[str, str], Path]:
    _preparar_borde(host)
    descriptor = _release_descriptor(host, SHA)
    _activar_retencion_borde(host)
    state = host.repo / ".deploy"
    for marker in (
        "current",
        "previous",
        "current-release",
        "previous-release",
        "frontend-current",
        "frontend-previous",
        "edge-conf.sha256",
        "edge-mode",
    ):
        (state / marker).unlink(missing_ok=True)
    for service in ("backend_ids", "frontend_ids"):
        (host.fake / service).unlink(missing_ok=True)
    (host.fake / "edge_mode").write_text("retention-v1\n", encoding="utf-8")
    prepare = host.correr("release-assets.sh", "prepare", host.env["ASSET_STORE_PATH"])
    assert prepare.returncode == 0, prepare.stderr
    failed = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION=SHA,
        **descriptor,
        DEPLOY_SKIP_QUALITY_CHECK="1",
        FAKE_NGINX_EXIT="1",
        **_BASE_DEPLOY,
    )
    assert failed.returncode != 0
    assert not (state / "current").exists()
    assert "NGINX_IMAGE_REF=" not in (host.repo / ".env").read_text()
    records = list((state / "releases").glob("*.env"))
    assert len(records) == 1
    return host, descriptor, records[0]


@pytest.mark.parametrize("selection", ["saved", "descriptor", "current-marker"])
def test_edge_recovery_uses_saved_digest_before_current(
    failed_first_release: tuple[Host, dict[str, str], Path],
    selection: str,
) -> None:
    host, descriptor, record = failed_first_release
    state = host.repo / ".deploy"
    if selection == "current-marker":
        (state / "current").write_text(SHA + "\n", encoding="utf-8")
        (state / "current-release").write_text(record.stem + "\n", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    env_before = (host.repo / ".env").read_bytes()
    record_before = record.read_bytes()
    start = len(host.llamadas())
    mutable = f"ghcr.io/enriquemartinez26/shifty-nginx:{SHA}"
    expected = "ghcr.io/enriquemartinez26/shifty-nginx@sha256:" + "3" * 64
    extra = descriptor if selection == "descriptor" else {}
    if selection == "descriptor":
        other = record.with_name(record.name.replace("987654", "987655"))
        other.write_text(
            record.read_text().replace("987654", "987655"), encoding="utf-8"
        )
    result = host.correr(
        "deploy.sh",
        "edge",
        APP_VERSION=SHA,
        FAKE_NGINX_IMAGE=mutable,
        **extra,
        **_BASE_DEPLOY,
    )
    assert result.returncode == 0, result.stderr
    calls = host.llamadas()[start:]
    assert f"docker image inspect -f {{{{.Id}}}} {expected}" in calls
    assert not any(mutable in call for call in calls)
    assert _hay(calls, r"--force-recreate")
    assert (host.fake / "compose_nginx_refs").read_text().splitlines()[-1] == expected
    assert record.read_bytes() == record_before
    assert (host.repo / ".env").read_bytes() == env_before
    for name, content in before.items():
        assert (state / name).read_bytes() == content
    if selection != "current-marker":
        assert not (state / "current").exists()
        assert not (state / "current-release").exists()
    assert (state / "edge-mode").read_text().strip() == "retention-v1"


@pytest.mark.parametrize(
    "problem", ["ambiguous", "invalid", "mismatch", "missing", "descriptor-mismatch"]
)
def test_edge_recovery_rejects_unverifiable_saved_identity(
    failed_first_release: tuple[Host, dict[str, str], Path],
    problem: str,
) -> None:
    host, descriptor, record = failed_first_release
    state = host.repo / ".deploy"
    extra = {}
    if problem == "descriptor-mismatch":
        path = Path(descriptor["DEPLOY_RELEASE_DESCRIPTOR"])
        path.write_text(path.read_text().replace("3" * 64, "4" * 64), encoding="utf-8")
        extra = descriptor
    elif problem == "ambiguous":
        other = record.with_name(record.name.replace("987654", "987655"))
        other.write_text(
            record.read_text().replace("987654", "987655"), encoding="utf-8"
        )
    elif problem == "invalid":
        record.write_text(
            record.read_text() + "nginx_digest=invalid\n", encoding="utf-8"
        )
    elif problem == "mismatch":
        (state / "current").write_text(SHA + "\n", encoding="utf-8")
        (state / "current-release").write_text(
            f"sha-{'b' * 40}-987654-1\n",
            encoding="utf-8",
        )
    else:
        record.unlink()
    before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    env_before = (host.repo / ".env").read_bytes()
    start = len(host.llamadas())
    result = host.correr("deploy.sh", "edge", APP_VERSION=SHA, **extra, **_BASE_DEPLOY)
    assert result.returncode != 0, result.stderr
    assert "edge:" in result.stderr
    assert not _hay(host.llamadas()[start:], r"compose (pull|run|up|exec)")
    assert (host.repo / ".env").read_bytes() == env_before
    assert {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()} == before


@pytest.mark.parametrize("has_digest", [True, False])
def test_edge_legacy_full_sha_captures_only_running_nginx_identity(
    host: Host,
    has_digest: bool,
) -> None:
    _preparar_borde(host)
    state = host.repo / ".deploy"
    (state / "current").write_text(SHA + "\n", encoding="utf-8")
    expected = "nginx@sha256:" + "8" * 64
    host.env.update(
        FAKE_RUNNING_NGINX_CONFIG_IMAGE="nginx:1.30.7-alpine",
        FAKE_RUNNING_NGINX_IMAGE_ID="sha256:" + "e" * 64,
        FAKE_NGINX_REPO_DIGESTS=expected if has_digest else "",
    )
    before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    env_before = (host.repo / ".env").read_bytes()
    result = host.correr("deploy.sh", "edge", **_BASE_DEPLOY)
    if has_digest:
        assert result.returncode == 0, result.stderr
        assert f"docker image inspect -f {{{{.Id}}}} {expected}" in host.llamadas()
        assert (host.fake / "compose_nginx_refs").read_text().splitlines()[
            -1
        ] == expected
    else:
        assert result.returncode != 0
        assert not _hay(host.llamadas(), r"compose (pull|run|up|exec)")
    assert (host.repo / ".env").read_bytes() == env_before
    assert not (state / "releases").exists()
    for name, content in before.items():
        if name not in {"edge-conf.sha256", "edge-mode"}:
            assert (state / name).read_bytes() == content
    assert not (state / "current-release").exists()


def test_edge_recovery_checks_effective_digest_before_pull(
    failed_first_release: tuple[Host, dict[str, str], Path],
) -> None:
    host, _, record = failed_first_release
    docker = host.raiz / "bin" / "docker"
    docker.write_text(
        docker.read_text().replace(
            "${NGINX_IMAGE_REF:-", "${IGNORED_NGINX_IMAGE_REF:-"
        ),
        encoding="utf-8",
        newline="\n",
    )
    start = len(host.llamadas())
    before = record.read_bytes()
    result = host.correr(
        "deploy.sh",
        "edge",
        APP_VERSION=SHA,
        FAKE_NGINX_IMAGE=f"ghcr.io/enriquemartinez26/shifty-nginx:{SHA}",
        **_BASE_DEPLOY,
    )
    assert result.returncode != 0
    assert "Compose no conserva" in result.stderr
    assert not _hay(host.llamadas()[start:], r"compose (pull|run|up|exec)")
    assert record.read_bytes() == before
    assert not (host.repo / ".deploy" / "current").exists()
