"""El motivo de un bloqueo no sale de la tienda (#407, 2027-01-01).

Sintoma: ``_cancel_for_block`` publicaba el motivo interno del bloqueo en
``appointment.cancelled_by_block`` y el mail al cliente lo mostraba como
"Motivo: ...". El de ``POST /appointments/bulk-cancel`` comparte evento y
plantilla pero se escribe PARA el cliente: viaja como ``client_reason``, la
unica clave que la plantilla lee.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import modules.notifications.tasks as tasks
from modules.audit.model import AuditLog
from modules.payments.jobs import process_outbox_batch
from modules.payments.model import OutboxMessage
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    auth_headers,
)
from tests.integration.test_patch_bloqueo_con_turnos import (
    Tienda,
    _bloquear,
    _reservar,
    _tienda,
)

MOTIVO = "Tratamiento medico de Leo"
EVENTO = "appointment.cancelled_by_block"


@pytest.fixture
def enviados(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    mails: list[tuple[str, str, str]] = []

    async def buzon(to: str, subject: str, body: str, smtp: Any = None) -> bool:
        mails.append((to, subject, body))
        return True

    monkeypatch.setattr(tasks, "_send_email", buzon)
    return mails


async def _cubrir_el_turno(client: AsyncClient, t: Tienda, camino: str) -> None:
    """Un bloqueo con ``MOTIVO`` que cancela el turno de ``t.base + 2 h``."""
    fin = (t.base + timedelta(hours=3)).isoformat()
    cuerpo: dict[str, Any] = {
        "staff_id": t.staff,
        "starts_at": t.base.isoformat(),
        "ends_at": fin,
        "reason": MOTIVO,
        "cancel_affected": True,
    }
    headers = auth_headers(t.token)
    if camino == "alta":
        res = await client.post("/appointment-blocks/", headers=headers, json=cuerpo)
    elif camino == "recurrente":
        cuerpo |= {
            "recurrence": "weekly",
            "recurrence_until": (t.base + timedelta(days=8)).isoformat(),
        }
        res = await client.post(
            "/appointment-blocks/batch", headers=headers, json=cuerpo
        )
    elif camino == "cierre":
        del cuerpo["staff_id"]
        res = await client.post(
            "/appointment-blocks/store-wide", headers=headers, json=cuerpo
        )
    else:
        bloqueo = await _bloquear(client, t, t.base, t.base + timedelta(hours=1))
        cambios = {"ends_at": fin, "reason": MOTIVO, "cancel_affected": True}
        res = await client.patch(
            f"/appointment-blocks/{bloqueo}", headers=headers, json=cambios
        )
    assert res.status_code in (200, 201), res.text


async def _cancelaciones(session: AsyncSession) -> list[OutboxMessage]:
    filas = await session.execute(
        select(OutboxMessage).where(OutboxMessage.event_type == EVENTO)
    )
    return list(filas.scalars())


@pytest.mark.asyncio
@pytest.mark.parametrize("camino", ["alta", "recurrente", "cierre", "edicion"])
async def test_el_motivo_queda_en_la_tienda_y_el_cliente_recibe_un_aviso_generico(
    client: AsyncClient,
    test_session: AsyncSession,
    enviados: list[tuple[str, str, str]],
    camino: str,
) -> None:
    t = await _tienda(client, f"motivo-{camino}")
    turno = await _reservar(client, t, t.base + timedelta(hours=2))

    await _cubrir_el_turno(client, t, camino)

    # Nada del motivo en el evento ni, despues del lote, en la cola de mails.
    [evento] = await _cancelaciones(test_session)
    assert MOTIVO not in str(evento.payload)
    await process_outbox_batch(test_session)
    await process_outbox_batch(test_session)
    cola = (await test_session.execute(select(OutboxMessage.payload))).scalars()
    assert all(MOTIVO not in str(payload) for payload in cola)

    # Un solo aviso, que dice que se cancelo y no por que.
    [aviso] = [e for e in enviados if e[1].startswith("Turno cancelado")]
    assert aviso[0] == f"cliente-{t.slug}@example.com"
    assert "fue cancelado por la tienda." in aviso[2]
    assert "Motivo" not in aviso[2]
    assert all(MOTIVO not in asunto + cuerpo for _, asunto, cuerpo in enviados)

    # El personal lo sigue viendo: el bloqueo y la auditoria del turno.
    bloqueos = await client.get("/appointment-blocks/", headers=auth_headers(t.token))
    assert {b["reason"] for b in bloqueos.json()} == {MOTIVO}
    auditado = (
        await test_session.execute(
            select(AuditLog.payload_after).where(
                AuditLog.resource_type == "Appointment", AuditLog.resource_id == turno
            )
        )
    ).scalar_one()
    assert (auditado or {}).get("block_reason") == MOTIVO


@pytest.mark.asyncio
async def test_un_evento_ya_encolado_con_el_motivo_sale_generico(
    client: AsyncClient,
    test_session: AsyncSession,
    enviados: list[tuple[str, str, str]],
) -> None:
    """Fila escrita por el codigo anterior y despachada por este."""
    t = await _tienda(client, "motivo-encolado")
    await _reservar(client, t, t.base + timedelta(hours=2))
    await _cubrir_el_turno(client, t, "alta")
    [evento] = await _cancelaciones(test_session)
    evento.payload = {**evento.payload, "block_reason": MOTIVO}
    await test_session.commit()

    await process_outbox_batch(test_session)

    [aviso] = [e for e in enviados if e[1].startswith("Turno cancelado")]
    assert MOTIVO not in aviso[2] and "Motivo" not in aviso[2]


@pytest.mark.asyncio
async def test_el_motivo_de_la_cancelacion_en_bloque_si_le_llega_al_cliente(
    client: AsyncClient,
    test_session: AsyncSession,
    enviados: list[tuple[str, str, str]],
) -> None:
    t = await _tienda(client, "motivo-bulk")
    turno = await _reservar(client, t, t.base + timedelta(hours=2))
    res = await client.post(
        "/appointments/bulk-cancel",
        headers=auth_headers(t.token),
        json={"appointment_ids": [turno], "reason": "Cerramos por duelo"},
    )
    assert res.json()["cancelled"] == [turno], res.text

    await process_outbox_batch(test_session)

    [aviso] = [e for e in enviados if e[1].startswith("Turno cancelado")]
    assert "fue cancelado por la tienda. Motivo: Cerramos por duelo." in aviso[2]


@pytest.mark.asyncio
async def test_ninguna_respuesta_publica_trae_el_motivo(
    client: AsyncClient,
) -> None:
    """Reservar encima del bloqueo y las dos grillas anonimas."""
    t = await _tienda(client, "motivo-publico")
    await _cubrir_el_turno(client, t, "alta")
    dia = t.base.date().isoformat()
    grilla = {"service_id": t.service, "date": dia}

    respuestas = [
        await client.post(
            "/public/appointments",
            json={
                "store_public_id": t.store,
                "service_id": t.service,
                "staff_id": staff_id,
                "starts_at": t.base.isoformat(),
                "client_name": "Otra Persona",
                "client_email": "otra@example.com",
                "client_phone": "+5491155550999",
                "accepts_terms": True,
                "idempotency_key": f"motivo-publico-{staff_id}",
            },
        )
        for staff_id in (t.staff, None)
    ]
    assert [r.status_code for r in respuestas] == [409, 409]
    respuestas += [
        await client.get(
            "/public/availability",
            params={**grilla, "store_public_id": t.store, "force_all": "true"},
        ),
        await client.get("/appointments/availability", params=grilla),
    ]
    assert [r.status_code for r in respuestas[2:]] == [200, 200]
    for res in respuestas:
        assert MOTIVO not in res.text
