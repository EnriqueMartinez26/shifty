"""La nota interna de un turno cancelado es historial de solo lectura (#416).

Sintoma (2027-01-02): ``PATCH /appointments/{id}/notes-staff`` no miraba el
estado. Con una pestaña vieja, el personal editaba la nota de un turno ya
cancelado o ya movido, recibia 200 y el texto quedaba en la fila cancelada,
fuera de la agenda: el turno vigente seguia sin la nota nueva.

Decision de Mateo (2027-01-02, issue #416): 409
``CANCELLED_APPOINTMENT_NOTE_READ_ONLY``, despues de tienda (404) y permiso
(403), sin escribir ni auditar nada. Solo ``cancelled``. La carrera con la
reprogramacion se prueba en ``tests/postgres/test_pg_nota_y_reprogramacion.py``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from modules.audit.model import AuditLog
from tests.integration.test_agenda_rol_duenio_y_horario import (
    _cancelar,
    _reprogramar,
)
from tests.integration.test_alta_del_panel_para_cliente import _agenda, _turno
from tests.integration.test_caracterizacion_autogestion import TELEFONO, _con_turno
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    auth_headers,
)
from tests.integration.test_notas_internas_por_rol import (
    LEEN,
    NOTA,
    ROLES,
    _caso,
    _escribir,
    _nota_en_base,
)

NUEVA = "Texto escrito desde una pestaña vieja"
CODIGO = "CANCELLED_APPOINTMENT_NOTE_READ_ONLY"


async def _editar(client: AsyncClient, turno: str, token: str) -> Any:
    return await client.patch(
        f"/appointments/{turno}/notes-staff",
        headers=auth_headers(token),
        json={"notes_staff": NUEVA},
    )


async def _auditorias(session: AsyncSession) -> int:
    return (
        await session.execute(select(func.count()).select_from(AuditLog))
    ).scalar_one()


async def _assert_solo_lectura(
    client: AsyncClient, session: AsyncSession, turno: str, token: str
) -> None:
    """409 con su codigo; ni la nota, ni la version, ni la auditoria cambian."""
    session.expire_all()
    version = (await _turno(session, turno)).version
    auditorias = await _auditorias(session)

    res = await _editar(client, turno, token)

    assert res.status_code == 409, res.text
    assert res.json()["error_code"] == CODIGO
    assert NOTA not in res.text
    assert await _nota_en_base(session, turno) == NOTA
    assert (await _turno(session, turno)).version == version
    assert await _auditorias(session) == auditorias


@pytest.mark.asyncio
async def test_la_nota_de_un_turno_cancelado_no_se_edita(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    c = await _caso(client, test_session, "nota-cancelado", "asignado")
    cancelado = await _cancelar(client, c.turno, c.agenda.token)
    assert cancelado.status_code == 200, cancelado.text

    for rol in ("admin", "asignado"):
        await _assert_solo_lectura(client, test_session, c.turno, c.tokens[rol])


@pytest.mark.asyncio
async def test_editar_el_original_ya_movido_desde_el_panel_no_toca_nada(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    c = await _caso(client, test_session, "nota-movido")
    movido = await _reprogramar(
        client, c.turno, c.agenda.token, c.agenda.slot + timedelta(hours=2)
    )
    assert movido.status_code == 200, movido.text
    vigente = movido.json()["public_id"]
    nota_vigente = await _nota_en_base(test_session, vigente)

    await _assert_solo_lectura(client, test_session, c.turno, c.agenda.token)

    assert await _nota_en_base(test_session, vigente) == nota_vigente
    # El vigente si se edita: lo que es de solo lectura es el historial.
    res = await _editar(client, vigente, c.agenda.token)
    assert res.status_code == 200, res.text
    assert await _nota_en_base(test_session, vigente) == NUEVA
    assert await _nota_en_base(test_session, c.turno) == NOTA


@pytest.mark.asyncio
async def test_editar_el_original_ya_movido_desde_el_portal_no_toca_nada(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, turno = await _con_turno(client, monkeypatch, "nota-movido-portal")
    await _escribir(test_session, turno, notes_staff=NOTA)
    movido = await client.patch(
        f"/public/client/appointments/{turno}/reschedule",
        json={
            "phone": TELEFONO,
            "new_starts_at": (t.slot + timedelta(hours=2)).isoformat(),
            "idempotency_key": "nota-movido-portal-0001",
        },
    )
    assert movido.status_code == 200, movido.text
    vigente = movido.json()["public_id"]
    nota_vigente = await _nota_en_base(test_session, vigente)

    await _assert_solo_lectura(client, test_session, turno, t.token)

    assert await _nota_en_base(test_session, vigente) == nota_vigente


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["panel", "portal"])
async def test_la_nota_editada_antes_de_mover_queda_en_el_original(
    client: AsyncClient,
    test_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    via: str,
) -> None:
    t, turno = await _con_turno(client, monkeypatch, f"nota-antes-{via}")
    nuevo_inicio = t.slot + timedelta(hours=2)
    editada = await _editar(client, turno, t.token)
    assert editada.status_code == 200, editada.text

    if via == "panel":
        movido = await _reprogramar(client, turno, t.token, nuevo_inicio)
    else:
        movido = await client.patch(
            f"/public/client/appointments/{turno}/reschedule",
            json={
                "phone": TELEFONO,
                "new_starts_at": nuevo_inicio.isoformat(),
                "idempotency_key": "nota-antes-portal-0001",
            },
        )

    assert movido.status_code == 200, movido.text
    test_session.expire_all()
    original = await _turno(test_session, turno)
    assert (original.status, original.notes_staff) == ("cancelled", NUEVA)


@pytest.mark.asyncio
@pytest.mark.parametrize("rol", [r for r in ROLES if r not in LEEN])
async def test_sin_permiso_es_403_aunque_el_turno_este_cancelado(
    client: AsyncClient, test_session: AsyncSession, rol: str
) -> None:
    """Permiso antes que estado: a quien no puede editar no se le informa nada."""
    c = await _caso(client, test_session, f"nota-perm-{rol[:5]}", rol)
    await _escribir(test_session, c.turno, status="cancelled")

    res = await _editar(client, c.turno, c.tokens[rol])

    assert res.status_code == 403, res.text
    assert res.json()["error_code"] == "PERMISSION_DENIED"
    assert await _nota_en_base(test_session, c.turno) == NOTA


@pytest.mark.asyncio
async def test_otra_tienda_recibe_404_aunque_el_turno_este_cancelado(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    c = await _caso(client, test_session, "nota-cancel-a")
    ajena = await _agenda(client, "nota-cancel-b")
    await _escribir(test_session, c.turno, status="cancelled")

    res = await _editar(client, c.turno, ajena.token)

    assert res.status_code == 404, res.text
    assert await _nota_en_base(test_session, c.turno) == NOTA


@pytest.mark.asyncio
@pytest.mark.parametrize("estado", ["confirmed", "completed", "absent", "expired"])
async def test_los_demas_estados_se_siguen_editando(
    client: AsyncClient, test_session: AsyncSession, estado: str
) -> None:
    """Solo ``cancelled`` es de solo lectura: la nota se escribe al atender."""
    c = await _caso(client, test_session, f"nota-{estado}")
    await _escribir(test_session, c.turno, status=estado)

    res = await _editar(client, c.turno, c.agenda.token)

    assert res.status_code == 200, res.text
    assert await _nota_en_base(test_session, c.turno) == NUEVA
