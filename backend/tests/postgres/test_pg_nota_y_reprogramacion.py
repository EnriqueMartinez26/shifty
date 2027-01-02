"""La edicion de la nota interna se serializa con la reprogramacion (#416).

2027-01-02. ``update_staff_notes`` leia el turno sin lock: una reprogramacion
que se colaba entre esa lectura y la escritura hacia fallar la edicion por la
columna ``version``, con un 409 generico que invita a reintentar, y el
reintento escribia en el turno ya cancelado. Ahora toma el mismo lock del turno
que la reprogramacion del panel y la del portal, y decide con el estado leido
debajo.

SQLite no tiene locks de fila: el orden se fija aca, con una sesion por
request, y se avanza recien cuando Postgres muestra a la otra esperando.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, NamedTuple

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from modules.audit.repository import AuditRepository
from tests.postgres.conftest import PASSWORD, auth_headers
from tests.postgres.test_pg_reserva_concurrente import (
    Reprogramar,
    _preparar_reprogramacion,
)

pytestmark = pytest.mark.postgres

VIEJA = "Nota anterior"
NUEVA = "Nota nueva"
CODIGO = "CANCELLED_APPOINTMENT_NOTE_READ_ONLY"
EDICIONES = 8
VIAS = pytest.mark.parametrize("via", ["panel", "cliente"])


class Caso(NamedTuple):
    client: AsyncClient
    owner: AsyncEngine
    token: str
    turno: str
    staff: str
    destino: datetime
    reprogramar: Reprogramar

    async def editar(self, nota: str) -> Response:
        return await self.client.patch(
            f"/appointments/{self.turno}/notes-staff",
            headers=auth_headers(self.token),
            json={"notes_staff": nota},
        )

    async def mover(self) -> Response:
        return await self.reprogramar(self.turno, self.destino, "pg-nota-mueve-0001")

    async def turnos(self) -> dict[str, tuple[str, str | None]]:
        """{turno: (estado, nota interna)} del profesional."""
        async with self.owner.connect() as conn:
            filas = await conn.execute(
                text(
                    "select id, status, notes_staff from appointments "
                    "where staff_id = :staff"
                ),
                {"staff": self.staff},
            )
            return {str(f[0]): (str(f[1]), f[2]) for f in filas}

    async def notas_auditadas(self) -> int:
        async with self.owner.connect() as conn:
            total = await conn.scalar(
                text(
                    "select count(*) from audit_logs where resource_id = :turno "
                    "and payload_after::jsonb ? 'notes_staff_changed'"
                ),
                {"turno": self.turno},
            )
        return int(total or 0)


async def _caso(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    owner_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    via: str,
) -> Caso:
    """Un turno con ``VIEJA`` y como moverlo desde ``via``."""
    [turno], staff, destino, reprogramar = await _preparar_reprogramacion(
        client, sessions, monkeypatch, via=via, cantidad=1
    )
    login = await client.post(
        "/auth/login",
        json={"email": f"repro-rafaga-{via}@demo.com", "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    token = str(login.json()["access_token"])
    caso = Caso(client, owner_engine, token, turno, staff, destino, reprogramar)
    primera = await caso.editar(VIEJA)
    assert primera.status_code == 200, primera.text
    return caso


async def _esperar_bloqueadas(owner_engine: AsyncEngine, esperado: int) -> None:
    """Vuelve cuando Postgres muestra ``esperado`` sesiones frenadas por un lock."""
    # Menos que el ``lock_timeout`` de 5 s del rol de la app.
    limite = asyncio.get_running_loop().time() + 2.0
    bloqueadas = 0
    async with owner_engine.connect() as conn:
        while asyncio.get_running_loop().time() < limite:
            bloqueadas = int(
                await conn.scalar(
                    # ``pg_locks`` y no ``pg_stat_activity``: esta ultima se
                    # congela por transaccion y no veria a las que llegan.
                    text("select count(distinct pid) from pg_locks where not granted")
                )
                or 0
            )
            if bloqueadas >= esperado:
                return
            # Avanza el estado de Postgres, no el reloj: esto solo evita
            # consultar el catalogo en un loop ocupado.
            await asyncio.sleep(0.01)
    raise AssertionError(f"{bloqueadas} sesiones esperan un lock, no {esperado}")


@asynccontextmanager
async def _profesional_lockeado(
    owner_engine: AsyncEngine, staff: str
) -> AsyncIterator[None]:
    """Retiene la fila del profesional: la reprogramacion la pide DESPUES del
    lock del turno, asi que queda frenada con el turno tomado."""
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("select id from staff where id = :staff for update"), {"staff": staff}
        )
        yield


@VIAS
@pytest.mark.asyncio
async def test_la_edicion_que_espera_a_la_reprogramacion_se_rechaza(
    via: str,
    client: AsyncClient,
    app_sessions: async_sessionmaker[AsyncSession],
    owner_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caso = await _caso(client, app_sessions, owner_engine, monkeypatch, via)

    async with _profesional_lockeado(owner_engine, caso.staff):
        mover = asyncio.create_task(caso.mover())
        await _esperar_bloqueadas(owner_engine, 1)
        editar = asyncio.create_task(caso.editar(NUEVA))
        await _esperar_bloqueadas(owner_engine, 2)
    movido, editada = await asyncio.gather(mover, editar)

    assert movido.status_code == 200, movido.text
    assert editada.status_code == 409, editada.text
    assert editada.json()["error_code"] == CODIGO
    turnos = await caso.turnos()
    assert turnos.pop(caso.turno) == ("cancelled", VIEJA)
    [(vigente, (estado, nota))] = turnos.items()
    assert vigente == movido.json()["public_id"]
    assert estado != "cancelled"
    assert nota != NUEVA
    assert await caso.notas_auditadas() == 1  # solo la de ``VIEJA``


@VIAS
@pytest.mark.asyncio
async def test_la_reprogramacion_espera_a_la_edicion_y_conserva_la_nota_nueva(
    via: str,
    client: AsyncClient,
    app_sessions: async_sessionmaker[AsyncSession],
    owner_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La edicion se frena entre su lectura y su escritura: sin el lock, la
    reprogramacion se colaba en ese hueco."""
    caso = await _caso(client, app_sessions, owner_engine, monkeypatch, via)
    leida, seguir = asyncio.Event(), asyncio.Event()
    auditar = AuditRepository.log

    async def auditar_en_pausa(self: AuditRepository, **datos: Any) -> None:
        if "notes_staff_changed" in (datos.get("payload_after") or {}):
            leida.set()
            await seguir.wait()
        await auditar(self, **datos)

    monkeypatch.setattr(AuditRepository, "log", auditar_en_pausa)
    editar = asyncio.create_task(caso.editar(NUEVA))
    await asyncio.wait_for(leida.wait(), timeout=10)
    mover = asyncio.create_task(caso.mover())
    try:
        await _esperar_bloqueadas(owner_engine, 1)
    finally:
        seguir.set()
        editada, movido = await asyncio.gather(editar, mover)

    assert editada.status_code == 200, editada.text
    assert movido.status_code == 200, movido.text
    turnos = await caso.turnos()
    assert turnos.pop(caso.turno) == ("cancelled", NUEVA)
    assert list(turnos) == [movido.json()["public_id"]]


@VIAS
@pytest.mark.asyncio
async def test_rafaga_de_ediciones_con_una_reprogramacion(
    via: str,
    client: AsyncClient,
    app_sessions: async_sessionmaker[AsyncSession],
    owner_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gane quien gane: cero 5xx, un solo turno nuevo y ninguna edicion a medias."""
    caso = await _caso(client, app_sessions, owner_engine, monkeypatch, via)
    notas = [f"Edicion {i}" for i in range(EDICIONES)]
    mitad = EDICIONES // 2

    respuestas = await asyncio.gather(
        *(caso.editar(nota) for nota in notas[:mitad]),
        caso.mover(),
        *(caso.editar(nota) for nota in notas[mitad:]),
    )
    movido = respuestas.pop(mitad)

    assert movido.status_code == 200, movido.text
    guardadas = {VIEJA}
    for nota, res in zip(notas, respuestas, strict=True):
        if res.status_code == 200:
            guardadas.add(nota)
        else:
            assert res.status_code == 409, res.text
            assert res.json()["error_code"] == CODIGO
    turnos = await caso.turnos()
    estado, nota_original = turnos.pop(caso.turno)
    assert estado == "cancelled"
    assert nota_original in guardadas
    assert list(turnos) == [movido.json()["public_id"]]
    # Una fila de auditoria por edicion aceptada, ninguna por las rechazadas.
    assert await caso.notas_auditadas() == len(guardadas)
