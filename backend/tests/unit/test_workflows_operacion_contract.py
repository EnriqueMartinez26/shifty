"""Workflows de operacion: imagenes versionadas (F0-02) y drill de backup (F0-20).

2026-09-24.
- Las imagenes se construian en el mismo VPS y sin version: no habia a que
  volver en un rollback (R11-02). `build-images.yml` las publica en GHCR con el
  sha del commit; `scripts/deploy.sh` solo hace `pull` de ese sha.
- El drill mensual fallo tres veces sin decir por que: los secretos estaban
  vacios y el error aparecia recien dentro de pg_dump (R11-17). Ahora el
  primer paso los verifica y falla con un mensaje que dice que falta.
- C-23: `security-scan.yml` busca vulnerabilidades conocidas en el lock de
  Python (pip-audit) y en las tres imagenes (Trivy). Solo sirve si un hallazgo
  pone el workflow en rojo y si las herramientas no entran al repo como
  dependencia.
- F5-04 (plan §9): `perf-acceptance.yml` corre la prueba de aceptacion con
  Locust contra STAGING y la juzga `scripts/perf_acceptance_check.py`. Staging
  requiere una Environment protegida y un grupo de runner dedicado; el
  nocturno sigue apagado hasta `vars.PERF_NIGHTLY`.
- #155 (P4, 2026-10-12): antes del manifiesto, de Locust y de cualquier
  request a la API, un paso propio corre `scripts/verify_perf_target.py` y
  falla cerrado. El job no tiene fallback de runner, el checkout no deja el
  token de GitHub en disco y cada paso recibe solo los secretos que usa.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.unit.host_falso import BASH

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DRILL = WORKFLOWS / "monthly-backup-drill.yml"
BUILD = WORKFLOWS / "build-images.yml"
SCAN = WORKFLOWS / "security-scan.yml"
PERF = WORKFLOWS / "perf-acceptance.yml"
QUALITY = WORKFLOWS / "quality.yml"
SERVICIOS = ("backend", "frontend", "nginx")


def _yaml(ruta: Path) -> dict[Any, Any]:
    datos = yaml.safe_load(ruta.read_text(encoding="utf-8"))
    assert isinstance(datos, dict)
    return datos


def _disparadores(workflow: dict[Any, Any]) -> dict[str, Any]:
    # PyYAML (YAML 1.1) lee la clave `on` como True.
    disparadores = workflow.get("on", workflow.get(True))
    assert isinstance(disparadores, dict)
    return disparadores


# --- drill ------------------------------------------------------------------


def _pasos_del_drill() -> list[dict[str, Any]]:
    pasos = _yaml(DRILL)["jobs"]["drill"]["steps"]
    assert isinstance(pasos, list)
    return pasos


def test_el_drill_verifica_los_secretos_antes_que_nada() -> None:
    pasos = _pasos_del_drill()
    primero = pasos[0]
    assert "run" in primero, "el primer paso del drill no es la verificacion"
    for secreto in ("BACKUP_DATABASE_URL", "DRILL_DATABASE_URL", "APP_DB_PASSWORD"):
        assert primero["env"][secreto] == f"${{{{ secrets.{secreto} }}}}"
    assert "::error" in primero["run"]


@pytest.mark.skipif(BASH is None, reason="hace falta bash")
@pytest.mark.parametrize(
    ("backup", "drill", "clave", "falta"),
    [
        ("", "", "", "BACKUP_DATABASE_URL DRILL_DATABASE_URL APP_DB_PASSWORD"),
        ("postgresql://o:x@db/shifty", "", "x", "DRILL_DATABASE_URL"),
        ("", "postgresql://o:x@drill/shifty", "x", "BACKUP_DATABASE_URL"),
        (
            "postgresql://o:x@db/shifty",
            "postgresql://o:x@drill/shifty",
            "",
            "APP_DB_PASSWORD",
        ),
    ],
)
def test_sin_secretos_el_drill_falla_diciendo_cuales_faltan(
    backup: str, drill: str, clave: str, falta: str
) -> None:
    assert BASH is not None
    resultado = subprocess.run(
        [BASH, "-c", _pasos_del_drill()[0]["run"]],
        env={
            **os.environ,
            "BACKUP_DATABASE_URL": backup,
            "DRILL_DATABASE_URL": drill,
            "APP_DB_PASSWORD": clave,
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 1
    assert f"Faltan los secretos del repo: {falta}." in resultado.stdout


@pytest.mark.skipif(BASH is None, reason="hace falta bash")
def test_con_los_secretos_el_drill_sigue() -> None:
    assert BASH is not None
    resultado = subprocess.run(
        [BASH, "-c", _pasos_del_drill()[0]["run"]],
        env={
            **os.environ,
            "BACKUP_DATABASE_URL": "postgresql://o:x@db/shifty",
            "DRILL_DATABASE_URL": "postgresql://o:x@drill/shifty_drill",
            "APP_DB_PASSWORD": "x",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 0, resultado.stdout


def test_el_drill_crea_el_rol_de_la_app_en_el_destino() -> None:
    """Drill 2026-09-24: sin shifty_app en el destino, pg_restore aborta en el
    primer GRANT y restore_backup.py se niega. Decision de Mateo: el drill
    mensual se basta solo, crea el rol con APP_DB_PASSWORD."""
    paso = next(
        p for p in _pasos_del_drill() if "backup_restore_drill.py" in p.get("run", "")
    )
    assert "--create-app-role" in paso["run"]
    assert paso["env"]["APP_DB_PASSWORD"] == "${{ secrets.APP_DB_PASSWORD }}"


def test_el_drill_nunca_pasa_database_url() -> None:
    """DATABASE_URL es el rol de la app, con RLS: pg_dump con ese rol aborta o
    vuelca a medias. El drill usa el rol dueno por BACKUP_DATABASE_URL."""
    for paso in _pasos_del_drill():
        assert "DATABASE_URL" not in (paso.get("env") or {}), paso.get("name")


def test_el_drill_puede_correr_en_un_runner_propio() -> None:
    """Con `ports: !reset []` la base no se publica: ubuntu-latest no la ve."""
    runs_on = _yaml(DRILL)["jobs"]["drill"]["runs-on"]
    assert "vars.BACKUP_DRILL_RUNNER" in runs_on


# --- imagenes ---------------------------------------------------------------


def test_build_images_espera_a_que_quality_pase_en_main() -> None:
    """2026-10-03: build-images corria en cada push a main sin esperar a
    quality.yml, y un commit en rojo quedaba como imagen desplegable. Ahora lo
    dispara el fin de Quality y solo construye si paso."""
    disparadores = _disparadores(_yaml(BUILD))
    assert "push" not in disparadores, "un push publicaria sin esperar a Quality"
    assert "pull_request" not in disparadores, "un PR no publica imagenes"
    assert "pull_request_target" not in disparadores
    assert "workflow_dispatch" in disparadores

    corrida = disparadores["workflow_run"]
    assert corrida["workflows"] == [_yaml(QUALITY)["name"]], (
        "workflow_run tiene que nombrar a Quality tal como se llama"
    )
    assert corrida["types"] == ["completed"]
    assert corrida["branches"] == ["main"]

    condicion = " ".join(_yaml(BUILD)["jobs"]["build"]["if"].split())
    assert condicion.startswith("github.event_name == 'workflow_dispatch' || (")
    for requisito in (
        "github.event.workflow_run.conclusion == 'success'",
        "github.event.workflow_run.head_branch == 'main'",
        # Un PR desde un fork con una rama `main` tambien trae head_branch ==
        # main: sin estos dos, construiria codigo ajeno con packages: write.
        "github.event.workflow_run.event == 'push'",
        "github.event.workflow_run.head_repository.full_name == github.repository",
    ):
        assert requisito in condicion, requisito
    # Todos los requisitos del workflow_run van juntos (AND): un `||` entre
    # ellos dejaria pasar un Quality rojo.
    assert condicion.count("||") == 1


def test_build_images_construye_y_etiqueta_el_sha_que_quality_probo() -> None:
    """En un workflow_run, `github.sha` es el ultimo commit de main, no el que
    Quality probo: la imagen con ese tag podria traer codigo sin probar."""
    workflow = _yaml(BUILD)
    assert workflow["env"]["IMAGE_SHA"] == (
        "${{ github.event.workflow_run.head_sha || github.sha }}"
    )
    job = workflow["jobs"]["build"]
    checkout = next(
        p
        for p in job["steps"]
        if str(p.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout["with"]["ref"] == "${{ env.IMAGE_SHA }}"
    paso = next(
        p
        for p in job["steps"]
        if str(p.get("uses", "")).startswith("docker/build-push-action@")
    )
    assert "github.sha" not in paso["with"]["tags"]
    assert (
        "org.opencontainers.image.revision=${{ env.IMAGE_SHA }}"
        in paso["with"]["labels"]
    )


def test_build_images_conserva_los_build_args_y_la_retencion() -> None:
    """Lo que el cambio a workflow_run no podia perder: las variables del
    front (vars del repo), el sello que invalida la capa de upgrades
    (D-20260930-23) y la limpieza de versiones, que nunca gatea."""
    workflow = _yaml(BUILD)
    paso = next(
        p
        for p in workflow["jobs"]["build"]["steps"]
        if str(p.get("uses", "")).startswith("docker/build-push-action@")
    )
    argumentos = paso["with"]["build-args"].splitlines()
    for variable in (
        "VITE_SENTRY_DSN",
        "VITE_SUPPORT_WHATSAPP",
        "VITE_CONTACT_EMAIL",
        "VITE_LEGAL_RESPONSABLES",
    ):
        assert f"{variable}=${{{{ vars.{variable} }}}}" in argumentos, variable
    assert "SECURITY_UPGRADE_STAMP=${{ github.run_id }}" in argumentos

    retencion = workflow["jobs"]["retention"]
    assert retencion["needs"] == "build"
    assert retencion["permissions"] == {"packages": "write"}
    assert all(p.get("continue-on-error") is True for p in retencion["steps"])


def test_build_images_publica_los_tres_servicios_por_sha() -> None:
    job = _yaml(BUILD)["jobs"]["build"]
    assert job["permissions"]["packages"] == "write"
    servicios = {item["service"] for item in job["strategy"]["matrix"]["include"]}
    assert servicios == set(SERVICIOS)

    paso = next(
        p
        for p in job["steps"]
        if str(p.get("uses", "")).startswith("docker/build-push-action@")
    )
    tags = paso["with"]["tags"]
    base = "ghcr.io/enriquemartinez26/shifty-${{ matrix.service }}"
    env = _yaml(BUILD)["env"]
    resuelto = tags.replace("${{ env.REGISTRY }}", env["REGISTRY"]).replace(
        "${{ env.OWNER }}", env["OWNER"]
    )
    assert f"{base}:${{{{ env.IMAGE_SHA }}}}" in resuelto
    assert f"{base}:latest" in resuelto
    assert paso["with"]["push"] is True
    # Un manifiesto de attestation sin tag lo borraria la limpieza.
    assert paso["with"]["provenance"] is False


def test_las_acciones_de_build_images_van_por_version_exacta() -> None:
    """Mismo criterio que el resto de CI (dependabot las sube)."""
    for job in _yaml(BUILD)["jobs"].values():
        for paso in job["steps"]:
            uso = paso.get("uses")
            if uso:
                assert re.search(r"@v\d+\.\d+\.\d+$", uso), uso


# --- escaneo de vulnerabilidades (C-23) --------------------------------------


def _scan_jobs() -> dict[str, Any]:
    jobs = _yaml(SCAN)["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def _paso(job: str, nombre: str) -> dict[str, Any]:
    return next(p for p in _scan_jobs()[job]["steps"] if p.get("name") == nombre)


def test_security_scan_corre_en_pr_main_cron_y_a_mano() -> None:
    disparadores = _disparadores(_yaml(SCAN))
    assert "pull_request" in disparadores
    assert disparadores["push"]["branches"] == ["main"]
    assert disparadores["schedule"] == [{"cron": "0 6 * * 1"}]
    assert "workflow_dispatch" in disparadores


def test_security_scan_tiene_los_tres_escaneos() -> None:
    jobs = _scan_jobs()
    assert {"python-audit", "image-scan", "npm-audit"} <= set(jobs)

    servicios = {
        i["service"] for i in jobs["image-scan"]["strategy"]["matrix"]["include"]
    }
    assert servicios == set(SERVICIOS)

    # En PR y push el npm audit es el de quality.yml; aca solo el cron y a mano.
    assert "schedule" in jobs["npm-audit"]["if"]
    assert "pull_request" not in jobs["npm-audit"]["if"]
    pasos_front = _yaml(QUALITY)["jobs"]["frontend-quality"]["steps"]
    assert any(
        "npm audit --omit=dev --audit-level=low" in str(p.get("run", ""))
        for p in pasos_front
    ), "quality.yml dejo de auditar el front: npm-audit ya no cubre los PR"


def test_un_hallazgo_pone_el_workflow_en_rojo() -> None:
    for nombre, job in _scan_jobs().items():
        assert "continue-on-error" not in job, nombre
        for paso in job["steps"]:
            assert "continue-on-error" not in paso, paso.get("name")
            assert "|| true" not in str(paso.get("run", "")), paso.get("name")

    trivy = _paso("image-scan", "Trivy")["with"]
    assert str(trivy["exit-code"]) == "1"
    assert set(trivy["severity"].split(",")) == {"CRITICAL", "HIGH"}
    assert set(trivy["vuln-type"].split(",")) == {"os", "library"}
    assert trivy["ignore-unfixed"] is True
    assert trivy["trivyignores"] == ".trivyignore"

    assert "--strict" in _paso("python-audit", "pip-audit")["run"]


def test_pip_audit_audita_exactamente_el_lock_de_produccion() -> None:
    exportar = _paso("python-audit", "Exportar las dependencias de produccion del lock")
    for bandera in ("uv export", "--frozen", "--no-dev", "--no-emit-project"):
        assert bandera in exportar["run"], bandera

    auditar = _paso("python-audit", "pip-audit")["run"]
    # Sin pip no resuelve nada: audita la lista con hashes tal cual sale del lock.
    assert "--disable-pip" in auditar and "--require-hashes" in auditar
    assert '-r "$RUNNER_TEMP/requirements-prod.txt"' in auditar
    assert "pip-audit==${PIP_AUDIT_VERSION}" in auditar
    assert re.fullmatch(r"\d+\.\d+\.\d+", _yaml(SCAN)["env"]["PIP_AUDIT_VERSION"])


@pytest.mark.skipif(BASH is None, reason="hace falta bash")
def test_las_excepciones_de_pip_audit_llegan_como_ignore_vuln(tmp_path: Path) -> None:
    (tmp_path / ".pip-audit-ignore").write_bytes(
        b"# encabezado\r\n\r\n# motivo\r\nPYSEC-2026-1  # al lado\r\n"
        b"# motivo\n  GHSA-abcd-efgh-ijkl"
    )
    # `uvx` falso: anota los argumentos que recibiria pip-audit.
    script = (
        'uvx() { printf "%s\n" "$@"; }\n' + _paso("python-audit", "pip-audit")["run"]
    )
    assert BASH is not None
    resultado = subprocess.run(
        [BASH, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "RUNNER_TEMP": "/tmp", "PIP_AUDIT_VERSION": "2.10.1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 0, resultado.stderr
    argumentos = resultado.stdout.splitlines()
    ignorados = [
        argumentos[i + 1] for i, a in enumerate(argumentos) if a == "--ignore-vuln"
    ]
    assert ignorados == ["PYSEC-2026-1", "GHSA-abcd-efgh-ijkl"]


@pytest.mark.parametrize(
    "archivo", [REPO_ROOT / "backend" / ".pip-audit-ignore", REPO_ROOT / ".trivyignore"]
)
def test_cada_excepcion_aceptada_lleva_su_motivo(archivo: Path) -> None:
    lineas = [
        linea.strip() for linea in archivo.read_text(encoding="utf-8").splitlines()
    ]
    for i, linea in enumerate(lineas):
        if linea and not linea.startswith("#"):
            assert i > 0 and lineas[i - 1].startswith("#"), (
                f"{archivo.name}: {linea} sin comentario de motivo arriba"
            )


ARG_DEL_UPGRADE = "SECURITY_UPGRADE_STAMP"
DOCKERFILES = {s: REPO_ROOT / s / "Dockerfile" for s in SERVICIOS}


@pytest.mark.parametrize("servicio", SERVICIOS)
def test_el_upgrade_de_seguridad_no_sale_de_la_cache(servicio: str) -> None:
    """2026-10-01: la capa de apk/apt upgrade salia de la cache de GHA y las
    imagenes no recibian parches (pcre2 CVE-2026-103111). El texto del
    Dockerfile no cambiaba y BuildKit reusaba la capa vieja (D-20260930-23).
    Un ARG distinto en cada build, justo antes del upgrade y en la etapa que se
    publica, invalida esa capa y las que siguen; las de antes quedan en cache.
    """
    lineas = [
        linea.strip()
        for linea in DOCKERFILES[servicio].read_text(encoding="utf-8").splitlines()
    ]
    utiles = [linea for linea in lineas if linea and not linea.startswith("#")]
    upgrades = [
        i
        for i, linea in enumerate(utiles)
        if linea.startswith("RUN")
        and ("apk upgrade" in linea or "apt-get upgrade" in linea)
    ]
    assert len(upgrades) == 1, f"{servicio}: se esperaba un solo RUN de upgrade"
    upgrade = upgrades[0]
    ultima_etapa = max(i for i, linea in enumerate(utiles) if linea.startswith("FROM"))
    assert upgrade > ultima_etapa, f"{servicio}: el upgrade no esta en la etapa final"

    declaraciones = [
        i
        for i, linea in enumerate(utiles)
        if linea.startswith(f"ARG {ARG_DEL_UPGRADE}")
    ]
    # Una sola declaracion y pegada al RUN: antes invalidaria capas que no
    # hace falta reconstruir (dependencias, build del front).
    assert declaraciones == [upgrade - 1], (
        f"{servicio}: ARG {ARG_DEL_UPGRADE} tiene que ir justo antes del upgrade"
    )


@pytest.mark.parametrize("workflow", [BUILD, SCAN], ids=lambda p: p.name)
def test_los_builds_de_imagenes_cambian_el_arg_del_upgrade(workflow: Path) -> None:
    pasos = [
        paso
        for job in _yaml(workflow)["jobs"].values()
        for paso in job["steps"]
        if str(paso.get("uses", "")).startswith("docker/build-push-action@")
    ]
    assert pasos, workflow.name
    for paso in pasos:
        argumentos = [
            a.strip() for a in str(paso["with"].get("build-args", "")).splitlines()
        ]
        assert f"{ARG_DEL_UPGRADE}=${{{{ github.run_id }}}}" in argumentos, (
            f"{workflow.name}: el build no pasa {ARG_DEL_UPGRADE} y reusa el upgrade"
        )


def test_las_acciones_de_security_scan_van_fijadas() -> None:
    for job in _scan_jobs().values():
        for paso in job["steps"]:
            uso = paso.get("uses")
            if not uso or uso.startswith("./"):
                continue
            if uso.startswith("aquasecurity/"):
                # Sus tags se reescribieron alguna vez: solo sha completo.
                assert re.search(r"@[0-9a-f]{40}$", uso), uso
            else:
                assert re.search(r"@v\d+\.\d+\.\d+$", uso), uso


def test_las_herramientas_de_escaneo_no_entran_como_dependencia() -> None:
    """CLAUDE.md §1: pip-audit y Trivy corren desde CI, no desde el repo."""
    manifiestos = (
        REPO_ROOT / "backend" / "pyproject.toml",
        REPO_ROOT / "backend" / "uv.lock",
        REPO_ROOT / "frontend" / "package.json",
    )
    for manifiesto in manifiestos:
        texto = manifiesto.read_text(encoding="utf-8").lower()
        for herramienta in ("pip-audit", "pip_audit", "trivy"):
            assert herramienta not in texto, f"{herramienta} en {manifiesto.name}"


# --- prueba de aceptacion de rendimiento (F5-04, plan §9) -------------------

SECRETOS_PERF = (
    "STAGING_URL",
    "SEED_OWNER_PASSWORD",
    "SHIFTY_SUPERADMIN_EMAIL",
    "SHIFTY_SUPERADMIN_PASSWORD",
)


def _job_perf() -> dict[str, Any]:
    job = _yaml(PERF)["jobs"]["acceptance"]
    assert isinstance(job, dict)
    return job


def _pasos_perf() -> list[dict[str, Any]]:
    pasos = _job_perf()["steps"]
    assert isinstance(pasos, list)
    return pasos


def test_perf_corre_de_noche_y_a_mano_nunca_en_pr() -> None:
    disparadores = _disparadores(_yaml(PERF))
    assert "workflow_dispatch" in disparadores
    assert len(disparadores["schedule"]) == 1
    assert "pull_request" not in disparadores and "push" not in disparadores


def test_perf_exige_runner_dedicado_environment_y_dispatch_desde_main() -> None:
    """No hay fallback de runner ni ejecucion manual desde una rama."""
    condicion = _job_perf()["if"]
    assert "workflow_dispatch" in condicion
    assert "github.ref == 'refs/heads/main'" in condicion
    assert "vars.PERF_NIGHTLY == 'true'" in condicion
    assert _job_perf()["runs-on"] == {
        "group": "shifty-perf-staging",
        "labels": ["self-hosted", "linux", "x64"],
    }
    assert _job_perf()["environment"] == {"name": "staging", "deployment": False}
    assert _yaml(PERF)["concurrency"]["cancel-in-progress"] is False


def test_perf_exige_atestaciones_antes_del_checkout() -> None:
    pasos = _pasos_perf()
    indice_guardia = next(
        i
        for i, paso in enumerate(pasos)
        if paso.get("name") == "Verificar aislamiento y egress del staging"
    )
    indice_checkout = next(
        i
        for i, paso in enumerate(pasos)
        if str(paso.get("uses", "")).startswith("actions/checkout@")
    )
    guardia = pasos[indice_guardia]

    assert indice_guardia < indice_checkout
    assert guardia["env"] == {
        "PERF_ALLOWED_ORIGIN": "${{ vars.PERF_ALLOWED_ORIGIN }}",
        "PERF_STAGING_ISOLATED": "${{ vars.PERF_STAGING_ISOLATED }}",
        "PERF_RUNNER_EGRESS_RESTRICTED": "${{ vars.PERF_RUNNER_EGRESS_RESTRICTED }}",
    }
    assert "::error" in guardia["run"]
    assert 'exit "$fallo"' in guardia["run"]


def test_perf_solo_lee_el_repo() -> None:
    """Corre con secretos de staging: el token de GitHub no escribe nada."""
    assert _yaml(PERF)["permissions"] == {"contents": "read"}
    assert "permissions" not in _job_perf(), "un job no amplia el permiso global"


def test_perf_verifica_los_secretos_antes_que_nada() -> None:
    paso = next(
        p
        for p in _pasos_perf()
        if p.get("name") == "Verificar configuracion de la prueba"
    )
    for secreto in SECRETOS_PERF:
        assert paso["env"][secreto] == f"${{{{ secrets.{secreto} }}}}"
    assert "::error" in paso["run"]
    assert "Faltan los secretos del Environment staging" in paso["run"]


@pytest.mark.skipif(BASH is None, reason="hace falta bash")
def test_sin_secretos_perf_falla_diciendo_cuales_faltan() -> None:
    assert BASH is not None
    paso = next(
        p
        for p in _pasos_perf()
        if p.get("name") == "Verificar configuracion de la prueba"
    )
    resultado = subprocess.run(
        [BASH, "-c", paso["run"]],
        env={**os.environ, **{s: "" for s in SECRETOS_PERF}, "STAGING_URL": "x"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 1
    assert (
        "Faltan los secretos del Environment staging: SEED_OWNER_PASSWORD "
        "SHIFTY_SUPERADMIN_EMAIL SHIFTY_SUPERADMIN_PASSWORD." in resultado.stdout
    )


def test_perf_corre_locust_y_lo_juzga_el_script() -> None:
    pasos = _pasos_perf()
    textos = [str(p.get("run", "")) for p in pasos]
    assert "PERF_ALLOWED_ORIGIN" in _job_perf()["env"]
    locust = next(i for i, t in enumerate(textos) if "locust_aceptacion.py" in t)
    veredicto = next(i for i, t in enumerate(textos) if "perf_acceptance_check.py" in t)
    assert locust < veredicto
    assert "--headless" in textos[locust] and "--csv" in textos[locust]
    assert "--csv-prefix" in textos[veredicto]
    assert "--network-offset-ms" in textos[veredicto]
    for paso in pasos:
        assert "continue-on-error" not in paso, paso.get("name")
        assert "|| true" not in str(paso.get("run", "")), paso.get("name")
        assert "DATABASE_URL" not in (paso.get("env") or {}), paso.get("name")


# --- preflight del destino (#155) -------------------------------------------

PREFLIGHT = "scripts/verify_perf_target.py"
CONFIGURADO = {
    **{s: "x" for s in SECRETOS_PERF},
    "PERF_ALLOWED_ORIGIN": "https://staging.example.com",
    "PERF_STAGING_ISOLATED": "true",
    "PERF_RUNNER_EGRESS_RESTRICTED": "true",
}


def _indice_perf(texto: str) -> int:
    pasos = _pasos_perf()
    return next(i for i, p in enumerate(pasos) if texto in str(p.get("run", "")))


def test_perf_verifica_el_destino_antes_de_tocar_staging() -> None:
    """El verificador corre antes del manifiesto, Locust y el veredicto.

    El manifiesto es el primer paso que le habla a la API de staging: un
    destino mal configurado tiene que frenar ahi, en un paso propio y sin
    escape (`if`, `continue-on-error`), no dentro de cada cliente.
    """
    pasos = _pasos_perf()
    preflight = _indice_perf(PREFLIGHT)
    paso = pasos[preflight]
    assert paso["run"].split() == ["uv", "run", "python", PREFLIGHT]
    for despues in (
        "loadtests/aceptacion.py",
        "locust_aceptacion.py",
        "perf_acceptance_check.py",
    ):
        assert preflight < _indice_perf(despues), despues
    assert "if" not in paso and "continue-on-error" not in paso
    assert paso["env"] == {"STAGING_URL": "${{ secrets.STAGING_URL }}"}
    assert (
        _job_perf()["env"]["PERF_ALLOWED_ORIGIN"] == "${{ vars.PERF_ALLOWED_ORIGIN }}"
    )
    checkout = next(
        i
        for i, paso in enumerate(pasos)
        if str(paso.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout < preflight
    # Despues del checkout y antes del preflight solo se instala.
    for anterior in pasos[checkout + 1 : preflight]:
        assert "STAGING_URL" not in str(anterior), anterior.get("name")
    assert "PERF_ALLOW_LOCAL_TARGET" not in PERF.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("url", "origen", "motivo"),
    [
        ("https://shifty-ar.tech/api", "https://shifty-ar.tech", "dominio de producci"),
        ("https://www.shifty-ar.tech/api", "https://www.shifty-ar.tech", "producci"),
        ("http://localhost/api", "", "no est"),
        ("https://staging.example.com/api", "https://otro.example.com", "no coincide"),
    ],
)
def test_el_preflight_del_workflow_falla_cerrado_sin_tocar_la_red(
    url: str, origen: str, motivo: str
) -> None:
    """El comando del paso, tal cual, rechaza produccion y loopback en Actions."""
    comando = _pasos_perf()[_indice_perf(PREFLIGHT)]["run"].split()
    assert comando[:3] == ["uv", "run", "python"]
    resultado = subprocess.run(
        [sys.executable, *comando[3:]],
        cwd=REPO_ROOT / "backend",
        env={
            **os.environ,
            "GITHUB_ACTIONS": "true",
            "PERF_ALLOW_LOCAL_TARGET": "true",
            "PYTHONIOENCODING": "utf-8",
            "STAGING_URL": url,
            "PERF_ALLOWED_ORIGIN": origen,
        },
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 1
    assert "Destino de staging rechazado" in resultado.stderr
    assert motivo in resultado.stderr
    assert "validado" not in resultado.stdout


def test_perf_cada_paso_recibe_solo_los_secretos_que_usa() -> None:
    assert "secrets." not in str(_job_perf().get("env", {}))
    texto = PERF.read_text(encoding="utf-8")
    assert "GITHUB_TOKEN" not in texto and "github.token" not in texto
    for paso in _pasos_perf():
        run = str(paso.get("run", ""))
        nombre = paso.get("name")
        if nombre == "Verificar configuracion de la prueba" or (
            "locust_aceptacion.py" in run
        ):
            esperados = set(SECRETOS_PERF)
        elif PREFLIGHT in run or "loadtests/aceptacion.py" in run:
            esperados = {"STAGING_URL"}
        else:
            esperados = set()
        usados = set(re.findall(r"secrets\.(\w+)", str(paso)))
        assert usados == esperados, paso.get("name")


def test_perf_no_deja_el_token_de_github_en_el_checkout() -> None:
    """Locust y las dependencias corren despues: el token no queda en .git."""
    checkout = next(
        p
        for p in _pasos_perf()
        if str(p.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout["with"]["persist-credentials"] is False


@pytest.mark.skipif(BASH is None, reason="hace falta bash")
@pytest.mark.parametrize(
    ("variables", "falla"),
    [
        ({"PERF_STAGING_ISOLATED": ""}, "PERF_STAGING_ISOLATED=true"),
        ({"PERF_STAGING_ISOLATED": "false"}, "PERF_STAGING_ISOLATED=true"),
        (
            {"PERF_RUNNER_EGRESS_RESTRICTED": ""},
            "PERF_RUNNER_EGRESS_RESTRICTED=true",
        ),
        (
            {"PERF_RUNNER_EGRESS_RESTRICTED": "false"},
            "PERF_RUNNER_EGRESS_RESTRICTED=true",
        ),
        ({"PERF_ALLOWED_ORIGIN": ""}, "PERF_ALLOWED_ORIGIN"),
    ],
)
def test_perf_falla_cerrado_sin_aislamiento_egress_u_origen(
    variables: dict[str, str], falla: str
) -> None:
    """Las atestaciones no declaradas o negativas detienen el job."""
    assert BASH is not None
    guardia = next(
        p
        for p in _pasos_perf()
        if p.get("name") == "Verificar aislamiento y egress del staging"
    )
    resultado = subprocess.run(
        [BASH, "-c", guardia["run"]],
        env={**os.environ, **CONFIGURADO, **variables},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 1
    assert "::error" in resultado.stdout
    assert falla in resultado.stdout


@pytest.mark.skipif(BASH is None, reason="hace falta bash")
def test_perf_con_atestaciones_y_origen_configurados_sigue() -> None:
    assert BASH is not None
    guardia = next(
        p
        for p in _pasos_perf()
        if p.get("name") == "Verificar aislamiento y egress del staging"
    )
    resultado = subprocess.run(
        [BASH, "-c", guardia["run"]],
        env={**os.environ, **CONFIGURADO},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 0, resultado.stdout
    assert "::error" not in resultado.stdout


@pytest.mark.skipif(BASH is None, reason="hace falta bash")
def test_perf_rechaza_un_origen_no_https_en_la_configuracion() -> None:
    assert BASH is not None
    paso = next(
        p
        for p in _pasos_perf()
        if p.get("name") == "Verificar configuracion de la prueba"
    )
    resultado = subprocess.run(
        [BASH, "-c", paso["run"]],
        env={
            **os.environ,
            **CONFIGURADO,
            "PERF_ALLOWED_ORIGIN": "http://staging.example.com",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert resultado.returncode == 1
    assert "debe ser el origen HTTPS exacto" in resultado.stdout


def test_perf_sube_el_csv_aunque_falle() -> None:
    subida = next(
        p
        for p in _pasos_perf()
        if str(p.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert subida["if"] == "always()"
    assert "perf" in subida["with"]["path"]


def test_buildx_captura_el_digest_de_cada_imagen_publicada() -> None:
    workflow = _yaml(BUILD)
    job = workflow["jobs"]["build"]
    build = next(
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("docker/build-push-action@")
    )
    assert build.get("id") == "build-image"
    assert build["with"]["push"] is True
    descriptor = next(
        step for step in job["steps"] if step.get("name") == "Write release descriptor"
    )
    assert descriptor["env"]["IMAGE_DIGEST"] == (
        "${{ steps.build-image.outputs.digest }}"
    )
    assert "^sha256:[0-9a-f]{64}$" in descriptor["run"]


def test_release_descriptor_publica_identidad_sha_y_referencia_por_digest() -> None:
    workflow = _yaml(BUILD)
    job = workflow["jobs"]["build"]
    descriptor = next(
        step
        for step in job["steps"]
        if step.get("name") == "Write release descriptor"
    )
    upload = next(
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    )
    assert descriptor["env"]["IMAGE_SHA"] == "${{ env.IMAGE_SHA }}"
    assert descriptor["env"]["SERVICE"] == "${{ matrix.service }}"
    assert "--arg source_sha \"$IMAGE_SHA\"" in descriptor["run"]
    assert "gitSha: $source_sha" in descriptor["run"]
    assert "digest: $digest" in descriptor["run"]
    assert '($repository + "@" + $digest)' in descriptor["run"]
    assert upload["with"]["path"] == "release-descriptor.json"
    assert "${{ env.IMAGE_SHA }}" in upload["with"]["name"]
    assert "${{ matrix.service }}" in upload["with"]["name"]
