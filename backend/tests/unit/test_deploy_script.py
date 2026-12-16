"""scripts/deploy.sh: deploy y rollback en el VPS (F0-03, 2026-09-24).

Antes: imagenes sin version construidas en el mismo servidor (sin rollback) y
migraciones que corrian con el codigo nuevo ya arriba (R11-02, R11-03). Se
corre el script REAL con un `docker` falso (tests/unit/host_falso.py) y se
afirma sobre el orden de las llamadas: preflight antes de tocar nada, migrar
con el codigo viejo sirviendo, backend nuevo al lado del viejo, compuerta y
rollback sin migrar.
"""

from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    flags_rechazados_por_compose,
)


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return crear_host(tmp_path)


def _preparar_deploy(host: Host, actual: str = "v1") -> None:
    (host.repo / ".deploy").mkdir(exist_ok=True)
    (host.repo / ".deploy" / "current").write_text(f"{actual}\n", encoding="utf-8")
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


def test_fallo_parcial_al_detener_replicas_restaura_el_servicio_anterior(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_STOP_FAIL_ID="old2",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    llamadas = host.llamadas()
    assert _hay(llamadas, r"compose up .*--scale backend=2 backend$")
    assert "imagen e identidad local verificadas y sanas" in resultado.stderr
    assert (host.fake / "stopped_ids").read_text().split() == []
    assert (host.fake / "backend_ids").read_text().split() == [
        "restored-backend1-v1",
        "restored-backend2-v1",
    ]
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert resultado.stderr.count("ALERTA:") == 1
    assert "injected stop failure for old2" in resultado.stderr
    assert "Marcadores: current=v1; previous=v1" in resultado.stderr


def test_fallo_parcial_de_compose_reporta_el_estado_observado(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_STOP_FAIL_ID="old2",
        FAKE_RESTORE_UP_PARTIAL="1",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert resultado.stderr.count("ALERTA:") == 1
    assert "injected stop failure for old2" in resultado.stderr
    assert "Compose no pudo restaurar backend a v1" in resultado.stderr
    assert (
        "estado observado: restored-backend1-v1[running=true,"
        "image=ghcr.io/x/shifty-backend:v1,image_id=sha256:igual,health=healthy]"
        in resultado.stderr
    )
    assert "las replicas nuevas quedan" not in resultado.stderr
    assert (host.fake / "backend_ids").read_text().split() == ["restored-backend1-v1"]


def test_fallo_al_limpiar_replicas_expone_la_restauracion_incompleta(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RM_FAIL_ID="old2",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert resultado.stderr.count("ALERTA:") == 1
    assert "injected rm failure for old2" in resultado.stderr
    assert (
        "replicas anteriores restauradas con Compose a v1 (2 replicas)"
        in resultado.stderr
    )
    ids_backend = (host.fake / "backend_ids").read_text().split()
    assert ids_backend == ["restored-backend1-v1", "restored-backend2-v1"]
    assert (host.fake / "stopped_ids").read_text().split() == []


def test_fallo_de_compose_tras_borrado_parcial_reporta_replicas_reales(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RM_FAIL_ID="old2",
        FAKE_RESTORE_UP_EXIT="1",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert "injected rm failure for old2" in resultado.stderr
    assert "Compose no pudo restaurar backend a v1" in resultado.stderr
    assert "estado observado:" in resultado.stderr
    assert "old2[running=false" in resultado.stderr
    assert "new3-v2[running=true" in resultado.stderr
    assert "las replicas nuevas quedan" not in resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 1
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    ids_backend = (host.fake / "backend_ids").read_text().split()
    assert "old2" in ids_backend
    assert any(container_id.endswith("-v2") for container_id in ids_backend)


def test_replicas_no_sanas_no_se_declaran_restauradas(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RM_FAIL_ID="old2",
        FAKE_HEALTH="unhealthy",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert "injected rm failure for old2" in resultado.stderr
    assert "health=unhealthy" in resultado.stderr
    assert "sanas y verificadas" not in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.fake / "backend_ids").read_text().split() == [
        "restored-backend1-v1",
        "restored-backend2-v1",
    ]
    assert (host.fake / "stopped_ids").read_text().split() == []


def test_el_frontend_expone_el_error_detallado_del_rollout(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        DEPLOY_SERVICES="frontend",
        DEPLOY_AUTO_ROLLBACK="0",
        FAKE_STOP_FAIL_ID="front-old1",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert resultado.stderr.count("ALERTA:") == 1
    assert "injected stop failure for front-old1" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.fake / "frontend_ids").read_text().split() == ["restored-frontend1-v1"]
    assert (host.fake / "stopped_ids").read_text().split() == []


def test_primer_deploy_sin_marcador_restauracion_usa_la_imagen_previa_del_frontend(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")
    (host.repo / ".deploy" / "current").unlink()
    (host.repo / ".deploy" / "previous").unlink(missing_ok=True)

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        DEPLOY_SERVICES="backend frontend",
        DEPLOY_AUTO_ROLLBACK="0",
        FAKE_RM_FAIL_ID="front-old1",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert "injected rm failure for front-old1" in resultado.stderr
    assert (
        "replicas anteriores restauradas con Compose a v1 (1 replicas)"
        in resultado.stderr
    )
    assert not (host.repo / ".deploy" / "current").exists()
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert (host.fake / "frontend_ids").read_text().split() == ["restored-frontend1-v1"]
    assert all(
        container_id.endswith("-v2")
        for container_id in (host.fake / "backend_ids").read_text().split()
    )


def test_fallo_de_limpieza_de_replicas_nuevas_no_oculta_el_fallo_de_arranque(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_UP_BACKEND_EXIT="1",
        FAKE_RM_FAIL_ID="new4-v2",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert resultado.stderr.count("ALERTA:") == 1
    assert "no quedaron sanas" in resultado.stderr
    assert "new4-v2" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert (host.fake / "backend_ids").read_text().split() == [
        "old1",
        "old2",
        "new4-v2",
    ]
    assert not (host.fake / "stopped_ids").exists()


def test_rollback_manual_con_fallo_parcial_restaura_la_version_en_curso(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr(
        "deploy.sh",
        "rollback",
        FAKE_STOP_FAIL_ID="old2",
        FAKE_RUNNING_VERSION="v2",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 2
    assert resultado.stderr.count("ALERTA:") == 1
    assert "injected stop failure for old2" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert (host.fake / "stopped_ids").read_text().split() == []


def test_manual_rollback_post_mutation_failure_reports_restored_observed_state(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v2")
    (host.repo / ".deploy" / "previous").write_text("v1\n", encoding="utf-8")

    resultado = host.correr(
        "deploy.sh",
        "rollback",
        FAKE_RM_FAIL_AFTER_ID="old1",
        FAKE_RUNNING_VERSION="v2",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 2, resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 1
    assert "Origen: rollback manual" in resultado.stderr
    assert "injected rm failure after removing old1" in resultado.stderr
    assert "restauradas con Compose a v2 (2 replicas)" in resultado.stderr
    assert "Marcadores: current=v2; previous=v1" in resultado.stderr
    assert "Estado observado:" in resultado.stderr
    assert (host.fake / "backend_ids").read_text().splitlines() == [
        "restored-backend1-v2",
        "restored-backend2-v2",
    ]
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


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
    assert "ALERTA: deploy v2: compuerta HTTP:" in resultado.stderr
    assert "chequeos fallidos" in resultado.stderr
    assert "/api/ops/health/ready" in resultado.stderr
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
    alertas = resultado.stderr.split("ALERTA:")[1:]
    assert any("5xx 3 de 103" in alerta for alerta in alertas), alertas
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
    alertas = resultado.stderr.split("ALERTA:")[1:]
    assert any("contenedores unhealthy:" in alerta for alerta in alertas), alertas


def test_manual_rollback_alerta_causa_health_check_sin_secretos(host: Host) -> None:
    _con_previous(host, actual="v2", previa="v1")
    health_url = (
        "https://synthetic-user:synthetic-pass@health.example.com/"
        "api/ops/health/ready?token=synthetic-query#synthetic-fragment"
    )

    resultado = host.correr(
        "deploy.sh",
        "rollback",
        DEPLOY_HEALTH_URL=health_url,
        FAKE_CURL_EXIT="22",
        **_BASE_DEPLOY,
    )

    alertas = re.findall(r"ALERTA:[^\r\n]*", resultado.stderr)
    assert resultado.returncode == 2, resultado.stderr
    assert len(alertas) == 1, alertas
    assert "chequeos fallidos" in alertas[0].lower()
    assert "/api/ops/health/ready" in alertas[0]
    assert "curl exit 22" in alertas[0]
    for secreto in (
        "synthetic-user",
        "synthetic-pass",
        "synthetic-query",
        "synthetic-fragment",
    ):
        assert secreto not in alertas[0]
        assert secreto not in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")
    assert not (host.repo / ".deploy" / "lock").exists()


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


def test_un_deploy_en_curso_frena_otro(host: Host) -> None:
    _preparar_deploy(host)
    (host.repo / ".deploy" / "lock").mkdir()

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "lock" in resultado.stderr
    assert (host.repo / ".deploy" / "lock").exists(), "borro el lock de otro deploy"


def test_concurrent_deploy_does_not_mutate_while_first_holds_lock(host: Host) -> None:
    _con_previous(host, actual="v1", previa="v0")
    state = host.repo / ".deploy"
    markers_before = {
        name: (state / name).read_bytes() for name in ("current", "previous")
    }
    containers_before = {
        name: (host.fake / name).read_bytes()
        for name in ("backend_ids", "frontend_ids")
    }
    ready = host.fake / "deploy_lock_ready"
    release = host.fake / "release_first_deploy"
    first = subprocess.Popen(
        [str(BASH), str(REPO_ROOT / "scripts" / "deploy.sh"), "deploy"],
        cwd=host.repo,
        env={
            **host.env,
            **_BASE_DEPLOY,
            "APP_VERSION": "v2",
            "FAKE_BLOCK_CONFIG": "1",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while (
            not ready.exists() and first.poll() is None and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        if not ready.exists():
            if first.poll() is None:
                first.terminate()
            stdout, stderr = first.communicate(timeout=10)
            raise AssertionError(
                "first deploy did not reach the post-lock preflight barrier; "
                f"exit={first.returncode}; stdout={stdout}; stderr={stderr}"
            )
        assert (state / "lock").is_dir()
        calls_while_held = (host.fake / "calls").read_bytes()

        second = host.correr("deploy.sh", "deploy", APP_VERSION="v3", **_BASE_DEPLOY)

        assert second.returncode != 0, second.stderr
        assert "lock" in second.stderr
        assert "ALERTA:" not in second.stderr
        assert (host.fake / "calls").read_bytes() == calls_while_held
        assert {
            name: (state / name).read_bytes() for name in markers_before
        } == markers_before
        assert {
            name: (host.fake / name).read_bytes() for name in containers_before
        } == containers_before
        assert (state / "lock").is_dir(), (
            "second deploy removed the first deploy's lock"
        )
        assert not _hay(host.llamadas(), r"purge_expired_data|retention")
    finally:
        release.touch()
        if first.poll() is None:
            try:
                first.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                first.terminate()
                first.communicate(timeout=10)
                raise
    stdout, stderr = first.communicate(timeout=10)
    assert first.returncode == 0, f"{stdout}\n{stderr}"


def test_compose_failure_restores_previously_stopped_replicas(host: Host) -> None:
    _con_previous(host, actual="v1", previa="v0")
    backend_ids = host.fake / "backend_ids"
    backend_ids.write_text("old1\nold2\n", encoding="utf-8", newline="\n")
    stopped_ids = host.fake / "stopped_ids"
    stopped_ids.write_text("old2\n", encoding="utf-8", newline="\n")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_UP_BACKEND_EXIT="1",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1, resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 1
    assert backend_ids.read_text(encoding="utf-8").splitlines() == ["old1", "old2"]
    assert stopped_ids.read_text(encoding="utf-8").splitlines() == ["old2"]
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert _hay(host.llamadas(), r"docker stop -t \d+ old2$")
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


def test_partial_old_replica_cleanup_with_mixed_images_escalates_without_guessing(
    host: Host,
) -> None:
    _con_previous(host, actual="v1", previa="v0")
    backend_ids = host.fake / "backend_ids"
    backend_ids.write_text("old1-v1\nold2-v3\n", encoding="utf-8", newline="\n")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RM_FAIL_AFTER_ID="old1-v1",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0, resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 1, resultado.stderr
    assert "injected rm failure after removing old1-v1" in resultado.stderr
    assert "estado observado:" in resultado.stderr
    assert "old2-v3[running=false" in resultado.stderr
    assert "image_id=sha256:igual" in resultado.stderr
    assert "new" in resultado.stderr and "-v2[running=true" in resultado.stderr
    assert "no se eligio un tag automaticamente" in resultado.stderr
    assert (
        "escalar" in resultado.stderr.lower()
        and "operativa" in resultado.stderr.lower()
    )
    assert "Marcadores: current=v1; previous=v1" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    actual = backend_ids.read_text(encoding="utf-8").splitlines()
    assert "old1-v1" not in actual
    assert "old2-v3" in actual
    assert any(container.endswith("-v2") for container in actual)
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")
    assert (
        len(
            re.findall(
                r"docker compose up .*--scale backend=", "\n".join(host.llamadas())
            )
        )
        == 1
    )


def test_failed_rollout_with_ambiguous_previous_state_reports_and_escalates(
    host: Host,
) -> None:
    _con_previous(host, actual="v1", previa="v0")
    backend_ids = host.fake / "backend_ids"
    backend_ids.write_text("old1-v1\nold2-v3\n", encoding="utf-8", newline="\n")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_UP_BACKEND_EXIT="1",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1, resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 1, resultado.stderr
    assert "destino previo ambiguo" in resultado.stderr
    assert "no se eligio un tag automaticamente" in resultado.stderr
    assert "old1-v1[running=true,image=ghcr.io/x/shifty-backend:v1" in resultado.stderr
    assert "old2-v3[running=true,image=ghcr.io/x/shifty-backend:v3" in resultado.stderr
    assert "image_id=sha256:igual" in resultado.stderr
    assert "escalar" in resultado.stderr.lower()
    assert backend_ids.read_text(encoding="utf-8").splitlines() == [
        "old1-v1",
        "old2-v3",
    ]
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert (
        len(
            re.findall(
                r"docker compose up .*--scale backend=", "\n".join(host.llamadas())
            )
        )
        == 1
    )
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


def test_previous_tag_drift_is_detected_before_compose_restore(host: Host) -> None:
    _con_previous(host, actual="v1", previa="v0")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_RM_FAIL_AFTER_ID="old1",
        FAKE_RUNNING_VERSION="v1",
        FAKE_RUNNING_IMAGE_ID="sha256:observed-old-image",
        FAKE_IMAGE_ID="sha256:tag-now-points-elsewhere",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0, resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 1, resultado.stderr
    assert "el tag ghcr.io/x/shifty-backend:v1 ahora apunta" in resultado.stderr
    assert "estado observado:" in resultado.stderr
    assert "escalar" in resultado.stderr.lower()
    assert (
        len(
            re.findall(
                r"docker compose up .*--scale backend=", "\n".join(host.llamadas())
            )
        )
        == 1
    )
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


def test_failed_new_replica_cleanup_restores_verified_previous_and_checks_state(
    host: Host,
) -> None:
    _con_previous(host, actual="v1", previa="v0")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_UP_BACKEND_EXIT="1",
        FAKE_RM_FAIL_AFTER_ID="new3-v2",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode != 0, resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 1, resultado.stderr
    assert "injected rm failure after removing new3-v2" in resultado.stderr
    assert (
        "replicas previas restauradas con Compose a v1 (2 replicas)" in resultado.stderr
    )
    assert (host.fake / "backend_ids").read_text(encoding="utf-8").splitlines() == [
        "restored-backend1-v1",
        "restored-backend2-v1",
    ]
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


def test_manual_rollback_preflight_failure_emits_terminal_alert_without_mutation(
    host: Host,
) -> None:
    _con_previous(host, actual="v2", previa="v1")
    state = host.repo / ".deploy"
    markers_before = {
        name: (state / name).read_bytes() for name in ("current", "previous")
    }
    containers_before = {
        name: (host.fake / name).read_bytes()
        for name in ("backend_ids", "frontend_ids")
    }

    resultado = host.correr(
        "deploy.sh", "rollback", FAKE_CONFIG_EXIT="1", **_BASE_DEPLOY
    )

    assert resultado.returncode != 0, resultado.stderr
    alerts = [line for line in resultado.stderr.splitlines() if "ALERTA:" in line]
    assert len(alerts) == 1, alerts
    assert "ROLLBACK manual" in alerts[0]
    assert "preflight" in alerts[0].lower()
    assert "current=v2; previous=v1" in alerts[0]
    assert "Estado observado:" in alerts[0]
    assert {
        name: (state / name).read_bytes() for name in markers_before
    } == markers_before
    assert {
        name: (host.fake / name).read_bytes() for name in containers_before
    } == containers_before
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")
    assert not (state / "lock").exists()


@pytest.mark.parametrize(
    "previous", [None, "", "\n"], ids=["absent", "empty", "blank-line"]
)
def test_manual_rollback_without_previous_target_emits_one_terminal_alert(
    host: Host, previous: str | None
) -> None:
    # 2026-12-11, PR #367 review: a manual rollback with .deploy/previous
    # absent, empty or blank died through `die` (exit 1) with no alert.
    _preparar_deploy(host, actual="v2")
    state = host.repo / ".deploy"
    if previous is not None:
        (state / "previous").write_text(previous, encoding="utf-8")
    markers_before = {p.name: p.read_bytes() for p in state.iterdir() if p.is_file()}
    containers_before = {
        name: (host.fake / name).read_bytes()
        for name in ("backend_ids", "frontend_ids")
    }

    resultado = host.correr("deploy.sh", "rollback", **_BASE_DEPLOY)

    assert resultado.returncode == 2, resultado.stderr
    alerts = [line for line in resultado.stderr.splitlines() if "ALERTA:" in line]
    assert len(alerts) == 1, alerts
    assert "ROLLBACK manual sin destino previo" in alerts[0]
    assert ".deploy/previous" in alerts[0]
    assert "current=v2" in alerts[0]
    assert {
        p.name: p.read_bytes() for p in state.iterdir() if p.is_file()
    } == markers_before
    assert {
        name: (host.fake / name).read_bytes() for name in containers_before
    } == containers_before
    assert not _hay(host.llamadas(), r"compose ")
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")
    assert not (state / "lock").exists()


def test_manual_rollback_alert_reaches_only_local_test_receiver(host: Host) -> None:
    _con_previous(host, actual="v2", previa="v1")
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        pytest.skip("requires curl to verify webhook delivery to the local receiver")

    received: list[dict[str, str]] = []
    arrived = threading.Event()

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            length = int(self.headers.get("Content-Length", "0"))
            received.append(json.loads(self.rfile.read(length)))
            self.send_response(202)
            self.end_headers()
            arrived.set()

        def log_message(self, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    host.env["PATH"] = os.pathsep.join([str(Path(curl).parent), host.env["PATH"]])
    endpoint = f"http://127.0.0.1:{server.server_port}/terminal-alert"
    try:
        resultado = host.correr(
            "deploy.sh",
            "rollback",
            FAKE_CONFIG_EXIT="1",
            ALERT_WEBHOOK_URL=endpoint,
            **_BASE_DEPLOY,
        )
        assert resultado.returncode == 2, resultado.stderr
        assert arrived.wait(5), "no webhook reached the local receiver"
        assert len(received) == 1, received
        assert "ROLLBACK manual detenido por preflight" in received[0]["text"]
        assert "No se modificaron contenedores" in received[0]["text"]
        assert "current=v2; previous=v1" in received[0]["text"]
        assert "127.0.0.1" in endpoint
        assert not host.mails(), "the alert must not use email in this test"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize(
    ("extra", "phase"),
    [
        ({"FAKE_PULL_EXIT": "1"}, "pull"),
        ({"FAKE_MISSING_TAG": "v2"}, "image"),
        ({"FAKE_MIGRATE_EXIT": "1"}, "migration"),
    ],
    ids=["pull", "missing-image", "migration"],
)
def test_pre_rollout_failure_preserves_existing_previous_and_never_runs_retention(
    host: Host, extra: dict[str, str], phase: str
) -> None:
    _con_previous(host, actual="v1", previa="v0")
    state = host.repo / ".deploy"
    before = {name: (state / name).read_bytes() for name in ("current", "previous")}

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY, **extra
    )

    assert resultado.returncode != 0, resultado.stderr
    assert {name: (state / name).read_bytes() for name in before} == before
    calls = host.llamadas()
    assert not _hay(calls, r"purge_expired_data|retention")
    assert not _hay(calls, r"compose up")
    if phase == "pull":
        assert not _hay(calls, r"compose run")
    elif phase == "migration":
        assert _hay(calls, r"compose run")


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


@pytest.mark.parametrize(
    ("command", "actual", "previous", "expected_code"),
    [("deploy", "v1", "v0", 1), ("rollback", "v2", "v1", 2)],
)
@pytest.mark.parametrize(
    ("failure", "diagnostic"),
    [
        ("error", "no se pudieron enumerar imagenes de Compose"),
        ("empty", "Compose devolvio una lista de imagenes vacia"),
    ],
)
def test_enumeracion_de_imagenes_fallida_o_vacia_frena_deploy_y_rollback(
    host: Host,
    command: str,
    actual: str,
    previous: str,
    expected_code: int,
    failure: str,
    diagnostic: str,
) -> None:
    _con_previous(host, actual=actual, previa=previous)
    state = host.repo / ".deploy"
    markers_before = {
        name: (state / name).read_bytes() for name in ("current", "previous")
    }
    containers_before = {
        name: (host.fake / name).read_bytes()
        for name in ("backend_ids", "frontend_ids")
    }
    fault = (
        {"FAKE_CONFIG_IMAGES_EXIT": "17"}
        if failure == "error"
        else {"FAKE_CONFIG_IMAGES_EMPTY": "1"}
    )

    result = host.correr(
        "deploy.sh", command, APP_VERSION="v2", **_BASE_DEPLOY, **fault
    )

    assert result.returncode == expected_code, result.stderr
    assert diagnostic in result.stderr
    calls = host.llamadas()
    assert _hay(calls, r"docker compose pull")
    assert not _hay(calls, r"docker compose (run|up)|docker (stop|rm)|alembic")
    assert not _hay(calls, r"purge_expired_data|retention")
    if command == "rollback":
        assert result.stderr.count("ALERTA:") == 1, result.stderr
    assert {
        name: (state / name).read_bytes() for name in markers_before
    } == markers_before
    assert {
        name: (host.fake / name).read_bytes() for name in containers_before
    } == containers_before


@pytest.mark.parametrize(
    "failure",
    [
        "ps",
        "inspect",
        "empty_image",
        "untagged_image",
        "digest_only_image",
        "registry_port_image",
    ],
)
def test_version_en_curso_ilegible_no_inicia_deploy(host: Host, failure: str) -> None:
    _con_previous(host, actual="v1", previa="v0")
    state = host.repo / ".deploy"
    (state / "current").unlink()
    previous_before = (state / "previous").read_bytes()
    containers_before = {
        name: (host.fake / name).read_bytes()
        for name in ("backend_ids", "frontend_ids")
    }
    fault = {
        "ps": {"FAKE_PS_BACKEND_EXIT": "1"},
        "inspect": {"FAKE_INSPECT_EXIT": "1"},
        "empty_image": {"FAKE_INSPECT_IMAGE_EMPTY": "1"},
        "untagged_image": {"FAKE_INSPECT_IMAGE": "ghcr.io/x/shifty-backend"},
        "digest_only_image": {
            "FAKE_INSPECT_IMAGE": "ghcr.io/x/shifty-backend@sha256:" + "a" * 64
        },
        "registry_port_image": {"FAKE_INSPECT_IMAGE": "registry:5000/shifty-backend"},
    }[failure]

    result = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY, **fault
    )

    assert result.returncode == 1, result.stderr
    assert "no se pudo identificar la version en curso" in result.stderr
    calls = host.llamadas()
    assert not _hay(calls, r"docker compose (pull|run|up)|config --images|alembic")
    assert not _hay(calls, r"purge_expired_data|retention")
    assert not (state / "current").exists()
    assert (state / "previous").read_bytes() == previous_before
    assert {
        name: (host.fake / name).read_bytes() for name in containers_before
    } == containers_before


def test_primer_deploy_sin_version_activa_sigue_avanzando(host: Host) -> None:
    _con_previous(host, actual="v1", previa="v0")
    state = host.repo / ".deploy"
    (state / "current").unlink()
    (state / "previous").unlink()
    (host.fake / "backend_ids").write_text("", encoding="utf-8")
    (host.fake / "frontend_ids").write_text("", encoding="utf-8")

    result = host.correr("deploy.sh", "deploy", APP_VERSION="v2", **_BASE_DEPLOY)

    assert result.returncode == 0, result.stderr
    assert _hay(host.llamadas(), r"docker compose run")
    assert _hay(host.llamadas(), r"docker compose up .*--scale backend=")
    assert (state / "current").read_text(encoding="utf-8").strip() == "v2"
    assert not (state / "previous").exists()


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
    assert "ALERTA" in resultado.stderr
    assert "shifty-backend:v1" in resultado.stderr
    assert "Marcadores: current=v2; previous=v1" in resultado.stderr
    assert "Estado observado:" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose up")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


def test_auto_rollback_sin_imagen_previa_alerta_y_conserva_estado_observado(
    host: Host,
) -> None:
    _con_previous(host, actual="v1", previa="v0")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_CURL_EXIT="22",
        FAKE_MISSING_TAG="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 2, resultado.stderr
    assert resultado.stderr.count("ALERTA:") == 2, resultado.stderr
    assert "rollback automatico a v1 imposible" in resultado.stderr
    assert "Sin pull y sin las imagenes en el host" in resultado.stderr
    assert "Marcadores: current=v2; previous=v1" in resultado.stderr
    assert "Estado observado:" in resultado.stderr
    assert "Escalar" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose up .*--scale backend=.*\bv1\b")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    backend_ids = (host.fake / "backend_ids").read_text().splitlines()
    assert len(backend_ids) == 2 and all(
        container.endswith("-v2") for container in backend_ids
    )
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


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
    assert ids == ["front-new2-v3"], ids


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
    # La alerta conserva la fase y causa concreta, no la compuerta.
    assert (
        "ALERTA: deploy v2: frontend: las replicas nuevas no quedaron sanas"
        in resultado.stderr
    )
    assert "rollback a v1" in resultado.stderr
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
    assert (host.fake / "frontend_ids").read_text().split() == ["front-new2-v1"]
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
    alertas = re.findall(r"ALERTA:[^\r\n]*", resultado.stderr)
    assert "nginx -t o reload fallo despues de bajar la replica vieja" in alertas[0]


# Revision de #371 (2026-12-14): la alerta del deploy ya nombraba la recarga
# fallida del frontend, pero la del rollback automatico decia "falló el rollout
# o la compuerta del rollback", y un fallo del resto de la app o de la recarga
# final salia como "fallo la compuerta".
def test_recarga_del_frontend_fallida_se_explica_en_deploy_y_en_rollback(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_NGINX_EXIT="1", **_BASE_DEPLOY
    )

    alertas = re.findall(r"ALERTA:[^\r\n]*", resultado.stderr)
    assert resultado.returncode == 2, resultado.stderr
    assert len(alertas) == 2, alertas
    deploy, rollback = alertas
    assert (
        "deploy v2: frontend: nginx -t o reload fallo despues de bajar la replica "
        "vieja, rollback a v1" in deploy
    )
    assert "ROLLBACK a v1 no pudo completarse" in rollback
    assert (
        "Motivo: frontend: nginx -t o reload fallo despues de bajar la replica vieja."
        in rollback
    )
    assert "compuerta" not in rollback
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"


def test_el_rollback_no_hereda_la_causa_de_recarga_del_deploy(host: Host) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_NGINX_FALLA_EN="v2",
        FAKE_CURL_EXIT="22",
        **_BASE_DEPLOY,
    )

    alertas = re.findall(r"ALERTA:[^\r\n]*", resultado.stderr)
    assert resultado.returncode == 2, resultado.stderr
    assert len(alertas) == 2, alertas
    deploy, rollback = alertas
    assert "nginx -t o reload fallo despues de bajar la replica vieja" in deploy
    assert "Motivo: compuerta HTTP:" in rollback
    assert "nginx" not in rollback.split("Marcadores:")[0]


def test_un_fallo_del_resto_de_la_app_no_se_reporta_como_compuerta(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh", "deploy", APP_VERSION="v2", FAKE_UP_EXIT="1", **_BASE_DEPLOY
    )

    alertas = re.findall(r"ALERTA:[^\r\n]*", resultado.stderr)
    assert resultado.returncode == 2, resultado.stderr
    assert len(alertas) == 2, alertas
    deploy, rollback = alertas
    assert "deploy v2: resto de la app: docker compose up fallo" in deploy
    assert "compuerta" not in deploy
    assert "Motivo: resto de la app: docker compose up fallo" in rollback
    assert "compuerta" not in rollback
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_un_fallo_de_la_recarga_final_no_se_reporta_como_compuerta(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    # Sin frontend no hay recarga intermedia: falla solo la recarga final.
    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        DEPLOY_SERVICES="backend celery_worker",
        FAKE_NGINX_EXIT="1",
        **_BASE_DEPLOY,
    )

    alertas = re.findall(r"ALERTA:[^\r\n]*", resultado.stderr)
    assert resultado.returncode == 2, resultado.stderr
    assert len(alertas) == 2, alertas
    deploy, rollback = alertas
    assert "deploy v2: nginx -t o reload del borde fallo" in deploy
    assert "compuerta" not in deploy
    assert "Motivo: nginx -t o reload del borde fallo" in rollback
    assert "compuerta" not in rollback
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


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
    (host.repo / "nginx").mkdir()
    archivo = host.repo / "nginx" / "nginx.prod.conf"
    archivo.write_text(conf, encoding="utf-8")
    return archivo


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
    alertas = resultado.stderr.split("ALERTA:")[1:]
    assert any(
        "rabbitmq" in alerta.lower() and "alarmas" in alerta.lower()
        for alerta in alertas
    ), alertas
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

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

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
        "deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY, **extra
    )

    assert resultado.returncode != 0
    assert motivo in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"


def test_una_respuesta_de_github_ilegible_frena(host: Host) -> None:
    _preparar_deploy(host)
    (host.fake / "gh_runs").write_text('{"message": "API rate limit exceeded"}\n')

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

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

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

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

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=version, **_BASE_DEPLOY)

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

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

    assert resultado.returncode == 0, resultado.stderr
    assert "(corrida 20)" in resultado.stderr


def test_mas_corridas_que_las_de_una_pagina_frena(host: Host) -> None:
    """Si la ultima corrida pudo quedar en otra pagina, no se adivina."""
    _preparar_deploy(host)
    escribir_corridas_de_quality(
        host.fake / "gh_runs", corridas=[corrida_de_quality()], total=101
    )

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

    assert resultado.returncode != 0
    assert "solo se leyeron 1" in resultado.stderr
    assert not _hay(host.llamadas(), r"compose (pull|run|up)")


def test_fallo_publicando_previous_no_trunca_el_marcador_ni_inicia_deploy(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")
    (host.repo / ".deploy" / "previous").write_text("v0\n", encoding="utf-8")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_MV_FAIL_MARKER="previous",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert "injected marker mv failure for previous" in resultado.stderr
    assert "no se modificaron los servicios" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v0"
    assert not list((host.repo / ".deploy").glob(".previous.*"))
    llamadas = host.llamadas()
    assert _hay(llamadas, r"compose pull")
    assert _hay(llamadas, r"compose run --rm --no-deps -T backend alembic upgrade head")
    assert not _hay(llamadas, r"compose up")
    assert not _hay(llamadas, r"purge_expired_data|retention")


def test_fallo_publicando_current_intenta_rollback_y_conserva_marcadores(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_MV_FAIL_MARKER="current",
        FAKE_MV_FAIL_ONCE="1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 1
    assert resultado.stderr.count("ALERTA:") == 1
    assert "injected marker mv failure for current" in resultado.stderr
    assert "rollback a v1" in resultado.stderr
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not list((host.repo / ".deploy").glob(".current.*"))
    assert all(
        container_id.endswith("-v1")
        for container_id in (host.fake / "backend_ids").read_text().split()
    )
    assert all(
        container_id.endswith("-v1")
        for container_id in (host.fake / "frontend_ids").read_text().split()
    )


def test_automatic_rollback_preserva_causas_distintas_de_compuerta_y_rollout(
    host: Host,
) -> None:
    _con_previous(host, actual="v1", previa="v0")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_CURL_EXIT="22",
        FAKE_STOP_FAIL_ID="new4-v2",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    alertas = resultado.stderr.split("ALERTA:")[1:]
    assert resultado.returncode == 2, resultado.stderr
    assert len(alertas) == 2, alertas
    assert "chequeos fallidos" in alertas[0].lower()
    assert "/api/ops/health/ready" in alertas[0]
    assert "curl exit 22" in alertas[0]
    assert "ROLLBACK a v1 no pudo completarse" in alertas[1]
    assert "Motivo: backend: falló" in alertas[1]
    assert "/api/ops/health/ready" not in alertas[1]
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v2"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


def test_fallo_del_rollback_reporta_su_propio_error_tras_fallo_de_current(
    host: Host,
) -> None:
    _preparar_deploy(host, actual="v1")

    resultado = host.correr(
        "deploy.sh",
        "deploy",
        APP_VERSION="v2",
        FAKE_MV_FAIL_MARKER="current",
        FAKE_MV_FAIL_ONCE="1",
        FAKE_STOP_FAIL_ID="new4-v2",
        FAKE_RUNNING_VERSION="v1",
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 2
    assert resultado.stderr.count("ALERTA:") == 2
    assert "injected marker mv failure for current" in resultado.stderr
    assert "ROLLBACK a v1 no pudo completarse" in resultado.stderr
    assert "Origen: rollback automatico" in resultado.stderr
    ultima_alerta = resultado.stderr.rsplit("ALERTA:", 1)[1]
    assert "injected stop failure for new4-v2" in ultima_alerta
    assert "no se pudo reemplazar el marcador current" not in ultima_alerta
    assert (host.repo / ".deploy" / "current").read_text().strip() == "v1"
    assert (host.repo / ".deploy" / "previous").read_text().strip() == "v1"
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")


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

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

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
        **_BASE_DEPLOY,
    )

    assert resultado.returncode == 0, resultado.stderr
    configuracion = (host.fake / "curl_config").read_text(encoding="utf-8")
    assert f"Authorization: Bearer {TOKEN}" in configuracion
    assert TOKEN not in "\n".join(host.llamadas())


def test_sin_token_la_consulta_a_github_sigue_anonima(host: Host) -> None:
    _preparar_deploy(host)

    resultado = host.correr("deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY)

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
        "deploy.sh", "deploy", APP_VERSION=SHA, **_BASE_DEPLOY, **extra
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


# Regression matrix from PR #357, evaluated against main's manual rollback path.
@pytest.mark.parametrize(
    ("failure", "extra", "cause"),
    [
        ("missing", {}, ".deploy/previous"),
        ("empty", {}, ".deploy/previous"),
        ("unreadable", {}, ".deploy/previous"),
        ("invalid", {}, "tag valido"),
        ("compose-file", {"COMPOSE_FILE": "docker-compose.yml"}, "COMPOSE_FILE"),
        ("version", {"FAKE_COMPOSE_VERSION": "2.23.3"}, "2.24"),
        ("config", {"FAKE_CONFIG_EXIT": "1"}, "config no valida"),
        ("services", {"FAKE_SERVICES": "db backend nginx"}, "celery_worker"),
        ("database", {"FAKE_DB_DOWN": "1"}, "db"),
        ("health-url", {"DEPLOY_HEALTH_URL": "", "DOMAIN": ""}, "DOMAIN"),
        ("backup-dir", {}, "install -d"),
        ("services-query", {}, "listar los servicios"),
        ("database-query", {}, "confirmar que db"),
    ],
)
def test_manual_rollback_preflight_cases_preserve_state(
    host: Host, failure: str, extra: dict[str, str], cause: str
) -> None:
    _preparar_deploy(host, actual="v2")
    previous = host.repo / ".deploy" / "previous"
    if failure == "unreadable":
        previous.mkdir()
    elif failure != "missing":
        previous.write_text(
            {"empty": "", "invalid": "../v1\n"}.get(failure, "v1\n"),
            encoding="utf-8",
            newline="\n",
        )
    if failure == "backup-dir":
        blocked = host.raiz / "not-a-directory"
        blocked.write_text("blocked\n", encoding="utf-8", newline="\n")
        extra = {"BACKUP_DIR": (blocked / "backups").as_posix()}
    if failure in {"services-query", "database-query"}:
        docker = host.raiz / "bin" / "docker"
        command = (
            "config --services"
            if failure == "services-query"
            else "ps -q db"
        )
        output = (
            "db redis_cache redis_state rabbitmq backend celery_worker "
            "celery_worker_interactive celery_beat frontend nginx"
            if failure == "services-query"
            else "dbid"
        )
        docker.write_text(
            docker.read_text(encoding="utf-8").replace(
                "#!/bin/sh\n",
                f'#!/bin/sh\nif [ "$*" = "compose {command}" ]; then\n'
                f'  printf "%s\\n" "{output}"; exit 9\nfi\n',
                1,
            ),
            encoding="utf-8",
            newline="\n",
        )
    state = host.repo / ".deploy"
    tracked = [state / "current", host.fake / "backend_ids", host.fake / "frontend_ids"]
    if previous.is_file():
        tracked.append(previous)
    before = {path: path.read_bytes() for path in tracked}
    previous_exists = previous.exists()
    previous_is_dir = previous.is_dir()

    result = host.correr("deploy.sh", "rollback", **(_BASE_DEPLOY | extra))

    assert result.returncode == 2, result.stderr
    alerts = [line for line in result.stderr.splitlines() if "ALERTA:" in line]
    assert len(alerts) == 1, result.stderr
    assert "ROLLBACK manual" in alerts[0], alerts
    assert cause in result.stderr, result.stderr
    assert {path: path.read_bytes() for path in tracked} == before
    assert previous.exists() == previous_exists
    assert previous.is_dir() == previous_is_dir
    assert not _hay(host.llamadas(), r"compose (pull|run|up|exec)")
    assert not _hay(host.llamadas(), r"purge_expired_data|retention")
    assert not (state / "lock").exists()
