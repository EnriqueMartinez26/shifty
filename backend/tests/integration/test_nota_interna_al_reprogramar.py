"""La nota interna sigue al turno cuando se reprograma (#412, 2027-01-01).

Sintoma: reprogramar crea una fila nueva y copiaba ``notes`` pero no
``notes_staff``, desde el panel y desde "Mis turnos": el profesional abria el
turno movido y la nota no estaba (quedaba solo en el original cancelado). La
copia no depende de quien mueve el turno; quien la lee sigue saliendo de
``appointments/guards.py`` (#408, ``test_notas_internas_por_rol.py``).
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import modules.notifications.tasks as tasks
from core.redis import get_redis
from main import app
from modules.appointments.model import Appointment
from modules.audit.model import AuditLog
from modules.notifications.model import Notification
from modules.payments.jobs import process_outbox_batch
from modules.payments.model import OutboxMessage
from tests.integration.test_agenda_rol_duenio_y_horario import _reprogramar
from tests.integration.test_alta_del_panel_para_cliente import _agenda
from tests.integration.test_caracterizacion_autogestion import TELEFONO, _con_turno
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    auth_headers,
)
from tests.integration.test_mails_al_cliente import Buzon
from tests.integration.test_notas_internas_por_rol import (
    COMENTARIO,
    LEEN,
    NOTA,
    ROLES,
    _caso,
    _escribir,
    sin_zona,
)

EN_DOS_HORAS = timedelta(hours=2)


async def _turnos(session: AsyncSession) -> dict[str, Appointment]:
    session.expire_all()
    return {t.id: t for t in (await session.execute(select(Appointment))).scalars()}


async def _sin_la_nota_hacia_afuera(session: AsyncSession, buzon: Buzon) -> None:
    """Ni los eventos, ni los avisos, ni la auditoria, ni los mails la llevan."""
    await process_outbox_batch(session)
    eventos = (await session.execute(select(OutboxMessage))).scalars().all()
    avisos = (await session.execute(select(Notification))).scalars().all()
    auditoria = (await session.execute(select(AuditLog))).scalars().all()
    rastro: list[Any] = [e.payload for e in eventos]
    rastro += [(a.title, a.body) for a in avisos]
    rastro += [(a.payload_before, a.payload_after) for a in auditoria]
    assert eventos
    assert NOTA not in json.dumps([rastro, buzon.enviados], default=str)


@pytest.mark.asyncio
@pytest.mark.parametrize("mueve", ["superadmin", "admin", "asignado", "recepcion"])
async def test_la_nota_viaja_aunque_quien_mueve_no_la_lea(
    client: AsyncClient,
    test_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    mueve: str,
) -> None:
    """2027-01-01: el turno movido nacia con ``notes_staff`` nulo."""
    buzon = Buzon()
    monkeypatch.setattr(tasks, "_send_email", buzon)
    c = await _caso(client, test_session, f"repro-nota-{mueve[:5]}", *ROLES)
    await _escribir(test_session, c.turno, client_email="paciente@example.com")
    cuando = c.agenda.slot + EN_DOS_HORAS

    res = await _reprogramar(client, c.turno, c.tokens[mueve], cuando)

    assert res.status_code == 200, res.text
    turnos = await _turnos(test_session)
    original = turnos.pop(c.turno)
    [nuevo] = turnos.values()
    assert res.json()["public_id"] == nuevo.id
    assert (nuevo.notes_staff, nuevo.notes) == (NOTA, COMENTARIO)
    assert nuevo.staff_id == original.staff_id
    # El original queda cancelado con su nota: no se mueve, se copia.
    assert (original.status, original.notes_staff) == ("cancelled", NOTA)

    for rol in (mueve, *ROLES):
        headers = auth_headers(c.tokens[rol])
        visible = NOTA if rol in LEEN else None
        # Repite quien movio, con la nota segun su rol; la clave de otro es
        # 409, y 403 si no puede mover ese turno (#415).
        repetida = await _reprogramar(client, c.turno, c.tokens[rol], cuando)
        busqueda = await client.get("/appointments/search", headers=headers)
        dia = await client.get(
            "/appointments/",
            headers=headers,
            params={"date": cuando.date().isoformat()},
        )
        if rol == mueve:
            assert sin_zona(repetida.json()) == sin_zona(res.json()), rol
        else:
            codigo = 403 if rol == "otro_profesional" else 409
            assert repetida.status_code == codigo, repetida.text
            assert NOTA not in repetida.text
        hallados = {t["public_id"]: t for t in busqueda.json()["results"]}
        assert hallados[nuevo.id]["notes_staff"] == visible, rol
        assert {t["notes_staff"] for t in hallados.values()} == {visible}, rol
        assert hallados[nuevo.id]["notes"] == COMENTARIO
        assert nuevo.id in {t["public_id"] for t in dia.json()}
        assert NOTA not in dia.text
    assert res.json()["notes_staff"] == (NOTA if mueve in LEEN else None)

    await _sin_la_nota_hacia_afuera(test_session, buzon)
    assert "paciente@example.com" in {para for para, _a, _c in buzon.enviados}


@pytest.mark.asyncio
async def test_reprogramar_no_cambia_de_profesional_ni_de_lector(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """2027-01-01: la nota es del profesional asignado y mover no lo cambia.

    Ningun camino reasigna un turno: un ``staff_id`` en el pedido se ignora.
    """
    c = await _caso(
        client, test_session, "repro-nota-pro", "asignado", "otro_profesional"
    )
    cuando = c.agenda.slot + EN_DOS_HORAS
    ajeno = c.tokens["otro_profesional"]

    negado = await _reprogramar(client, c.turno, ajeno, cuando)
    assert negado.status_code == 403, negado.text
    assert NOTA not in negado.text
    assert set(await _turnos(test_session)) == {c.turno}

    personal = (
        await client.get("/staff/", headers=auth_headers(c.agenda.token))
    ).json()
    [otro] = [p["public_id"] for p in personal if p["public_id"] != c.agenda.staff]
    res = await _reprogramar(client, c.turno, c.agenda.token, cuando, staff_id=otro)
    assert res.status_code == 200, res.text
    nuevo = res.json()["public_id"]
    turno = (await _turnos(test_session))[nuevo]
    assert (turno.staff_id, turno.notes_staff) == (c.agenda.staff, NOTA)
    for rol, codigo in (("otro_profesional", 403), ("asignado", 200)):
        edicion = await client.patch(
            f"/appointments/{nuevo}/notes-staff",
            headers=auth_headers(c.tokens[rol]),
            json={"notes_staff": "Nueva"},
        )
        assert edicion.status_code == codigo, edicion.text


@pytest.mark.asyncio
async def test_sin_nota_el_turno_movido_sigue_sin_nota(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """2027-01-01: copiar una nota nula no inventa una ni usa ``notes``."""
    c = await _caso(client, test_session, "repro-nota-nula")
    await _escribir(test_session, c.turno, notes_staff=None)
    res = await _reprogramar(
        client, c.turno, c.agenda.token, c.agenda.slot + EN_DOS_HORAS
    )
    assert res.status_code == 200, res.text
    assert (res.json()["notes"], res.json()["notes_staff"]) == (COMENTARIO, None)
    assert {t.notes_staff for t in (await _turnos(test_session)).values()} == {None}


@pytest.mark.asyncio
async def test_otra_tienda_no_mueve_el_turno_ni_copia_la_nota(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """2027-01-01: la copia no abre un camino entre tiendas (404, sin filas)."""
    c = await _caso(client, test_session, "repro-nota-a")
    ajena = await _agenda(client, "repro-nota-b")
    res = await _reprogramar(client, c.turno, ajena.token, c.agenda.slot + EN_DOS_HORAS)
    assert res.status_code == 404, res.text
    assert NOTA not in res.text
    [(turno, fila)] = (await _turnos(test_session)).items()
    assert (turno, fila.status, fila.notes_staff) == (c.turno, "confirmed", NOTA)


@pytest.mark.asyncio
async def test_el_cliente_reprograma_y_la_nota_sigue_sin_que_la_vea(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2027-01-01: desde "Mis turnos" la nota se perdia igual que en el panel."""
    t, turno = await _con_turno(client, monkeypatch, "repro-nota-portal")
    buzon = Buzon()
    monkeypatch.setattr(tasks, "_send_email", buzon)
    await _escribir(test_session, turno, notes_staff=NOTA)
    pedido = {
        "phone": TELEFONO,
        "new_starts_at": (t.slot + EN_DOS_HORAS).isoformat(),
        "idempotency_key": "repro-nota-portal-0001",
    }
    url = f"/public/client/appointments/{turno}/reschedule"

    res = await client.patch(url, json=pedido)
    repetida = await client.patch(url, json=pedido)
    historial = await client.get(f"/public/client/{t.store}/{TELEFONO}/appointments")

    assert res.status_code == repetida.status_code == 200, res.text
    turnos = await _turnos(test_session)
    nuevo = turnos.pop(res.json()["public_id"])
    [original] = turnos.values()
    assert (nuevo.notes_staff, nuevo.notes) == (NOTA, "Primera vez")
    assert (original.status, original.notes_staff) == ("cancelled", NOTA)
    assert nuevo.id in historial.text
    redis = await app.dependency_overrides[get_redis]()
    for texto in (res.text, repetida.text, historial.text, str(redis.store)):
        assert NOTA not in texto and "notes_staff" not in texto
    await _sin_la_nota_hacia_afuera(test_session, buzon)


@pytest.mark.asyncio
async def test_anonimizar_al_cliente_borra_la_nota_de_los_dos_turnos(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """2027-01-01: la copia suma una segunda fila con la nota; se borran las dos."""
    c = await _caso(client, test_session, "repro-nota-olvido")
    res = await _reprogramar(
        client, c.turno, c.agenda.token, c.agenda.slot + EN_DOS_HORAS
    )
    headers = auth_headers(c.agenda.token)
    nuevo = res.json()["public_id"]
    await client.patch(f"/appointments/{nuevo}/cancel", headers=headers)
    turnos = await _turnos(test_session)
    assert [t.notes_staff for t in turnos.values()] == [NOTA, NOTA]

    borrado = await client.post(
        f"/users/{turnos[nuevo].client_id}/anonymize", headers=headers
    )

    assert borrado.status_code == 200, borrado.text
    assert {t.notes_staff for t in (await _turnos(test_session)).values()} == {None}
