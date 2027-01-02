"""``notes_staff`` solo para el admin y el profesional del turno (#408, 2027-01-01).

Sintoma: toda respuesta de turnos del panel devolvia la nota interna a
cualquier rol del personal (recepcion incluida) y un profesional leia y pisaba
la de un turno de otro. Regla unica en ``appointments/guards.py``
(``internal_notes_for`` / ``require_can_edit_internal_notes``); ``notes``, el
comentario operativo, no cambia.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, NamedTuple

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from core.redis import get_redis
from main import app
from modules.appointments.model import Appointment
from modules.users.model import User
from tests.integration.test_agenda_rol_duenio_y_horario import (
    _reprogramar,
    _segundo_profesional,
    _turno_de,
)
from tests.integration.test_alta_del_panel_para_cliente import (
    Agenda,
    _agenda,
    _cuerpo,
    _turno,
    _usuario,
)
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    auth_headers,
)

NOTA = "Paciente con medicacion X"
COMENTARIO = "Llega diez minutos tarde"
ROLES = ("superadmin", "admin", "asignado", "otro_profesional", "recepcion")
LEEN = {"superadmin", "admin", "asignado"}


class Caso(NamedTuple):
    agenda: Agenda
    turno: str
    tokens: dict[str, str]


async def _caso(
    client: AsyncClient, session: AsyncSession, slug: str, *roles: str
) -> Caso:
    """Un turno de ``agenda.staff`` con nota y comentario, y los tokens pedidos."""
    agenda = await _agenda(client, slug)
    turno = await _turno_de(client, agenda, agenda.staff, agenda.slot, slug)
    await _escribir(session, turno, notes=COMENTARIO, notes_staff=NOTA)
    tokens = {"admin": agenda.token}
    for rol in roles:
        if rol == "admin":
            continue
        if rol == "asignado":
            email, persistido, user_id = (
                f"pro-{slug}@t.com",
                "staff",
                str(agenda.staff),
            )
        elif rol == "otro_profesional":
            user_id = await _segundo_profesional(client, agenda, slug)
            email, persistido = f"pro2-{slug}@t.com", "staff"
        else:
            email, user_id = f"{rol}-{slug}@t.com", ""
            persistido = "receptionist" if rol == "recepcion" else "admin"
        tokens[rol] = await _usuario(
            client,
            session,
            agenda,
            email=email,
            role=persistido,
            user_id=user_id or None,
        )
        if rol == "superadmin":
            await session.execute(
                update(User).where(User.email == email).values(is_global_admin=True)
            )
            await session.commit()
    return Caso(agenda, turno, tokens)


async def _escribir(session: AsyncSession, turno: str, **valores: Any) -> None:
    await session.execute(
        update(Appointment).where(Appointment.id == turno).values(**valores)
    )
    await session.commit()


async def _nota_en_base(session: AsyncSession, turno: str) -> str | None:
    session.expire_all()
    return (await _turno(session, turno)).notes_staff


async def _patch(client: AsyncClient, c: Caso, rol: str, accion: str) -> Any:
    cuerpo = {"notes_staff": NOTA} if accion == "notes-staff" else None
    return await client.patch(
        f"/appointments/{c.turno}/{accion}",
        headers=auth_headers(c.tokens[rol]),
        json=cuerpo,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("rol", ROLES)
async def test_la_busqueda_solo_trae_la_nota_a_quien_le_toca(
    client: AsyncClient, test_session: AsyncSession, rol: str
) -> None:
    c = await _caso(client, test_session, f"nota-busca-{rol[:5]}", rol)
    headers = auth_headers(c.tokens[rol])

    busqueda = await client.get("/appointments/search", headers=headers)
    dia = await client.get(
        "/appointments/",
        headers=headers,
        params={"date": c.agenda.slot.date().isoformat()},
    )

    [hallado] = busqueda.json()["results"]
    assert hallado["notes_staff"] == (NOTA if rol in LEEN else None)
    assert hallado["notes"] == COMENTARIO
    # La agenda del dia nunca la trajo, a nadie.
    [listado] = dia.json()
    assert (listado["notes"], listado["notes_staff"]) == (COMENTARIO, None)


# (accion, estado del turno antes, roles que pueden hacerla hoy)
ACCIONES = [
    ("cancel", "confirmed", set(ROLES) - {"otro_profesional"}),
    ("release", "pending", {"superadmin", "admin"}),
    ("confirm", "pending", set(ROLES) - {"recepcion"}),
    ("complete", "confirmed", set(ROLES) - {"recepcion"}),
    ("absent", "confirmed", set(ROLES) - {"recepcion"}),
    ("notes-staff", "confirmed", LEEN),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("rol", ROLES)
@pytest.mark.parametrize("accion,estado,pueden", ACCIONES, ids=[a[0] for a in ACCIONES])
async def test_cada_accion_responde_la_nota_segun_rol_y_asignacion(
    client: AsyncClient,
    test_session: AsyncSession,
    accion: str,
    estado: str,
    pueden: set[str],
    rol: str,
) -> None:
    c = await _caso(client, test_session, f"nota-{accion}-{rol[:5]}", rol)
    await _escribir(test_session, c.turno, status=estado)

    res = await _patch(client, c, rol, accion)

    assert res.status_code == (200 if rol in pueden else 403), res.text
    assert await _nota_en_base(test_session, c.turno) == NOTA
    if rol in pueden:
        assert res.json()["notes_staff"] == (NOTA if rol in LEEN else None)
        assert res.json()["notes"] == COMENTARIO
    else:
        assert res.json()["error_code"] == "PERMISSION_DENIED"
        assert NOTA not in res.text


@pytest.mark.asyncio
async def test_un_profesional_no_pisa_la_nota_de_un_turno_ajeno(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    c = await _caso(client, test_session, "nota-pisa", "otro_profesional", "asignado")
    for rol, codigo, queda in (
        ("otro_profesional", 403, NOTA),
        ("asignado", 200, "Nueva"),
    ):
        res = await client.patch(
            f"/appointments/{c.turno}/notes-staff",
            headers=auth_headers(c.tokens[rol]),
            json={"notes_staff": "Nueva"},
        )
        assert res.status_code == codigo, res.text
        assert await _nota_en_base(test_session, c.turno) == queda


@pytest.mark.asyncio
async def test_reprogramar_desde_recepcion_no_muestra_ni_borra_la_nota(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    c = await _caso(client, test_session, "nota-mueve", "recepcion")
    res = await _reprogramar(
        client, c.turno, c.tokens["recepcion"], c.agenda.slot + timedelta(hours=2)
    )
    assert res.status_code == 200, res.text
    assert (res.json()["notes"], res.json()["notes_staff"]) == (COMENTARIO, None)
    assert await _nota_en_base(test_session, c.turno) == NOTA


def sin_zona(cuerpo: dict[str, Any]) -> dict[str, Any]:
    """SQLite pierde la zona de una fecha releida; Postgres no, y ahi la
    igualdad es exacta (``test_pg_idempotencia_sin_datos_personales``)."""
    return {
        k: v.removesuffix("Z") if k in ("starts_at", "ends_at") else v
        for k, v in cuerpo.items()
    }


async def _repetir(
    client: AsyncClient, c: Caso, rol: str, camino: str, clave: str
) -> Any:
    """El MISMO pedido idempotente, mandado por ``rol``."""
    headers = auth_headers(c.tokens[rol])
    cuando = (c.agenda.slot + timedelta(hours=3)).isoformat()
    if camino == "reprogramar":
        return await client.patch(
            f"/appointments/{c.turno}/reschedule",
            headers=headers,
            json={"new_starts_at": cuando, "idempotency_key": clave},
        )
    cuerpo = _cuerpo(c.agenda, starts_at=cuando, idempotency_key=clave)
    if camino == "alta propia":
        del cuerpo["client_name"], cuerpo["client_phone"]
    return await client.post("/appointments/", headers=headers, json=cuerpo)


@pytest.mark.asyncio
@pytest.mark.parametrize("rol", ["admin", "asignado", "recepcion"])
@pytest.mark.parametrize("camino", ["alta propia", "alta para cliente", "reprogramar"])
async def test_la_repeticion_idempotente_aplica_la_regla_a_quien_repite(
    client: AsyncClient, test_session: AsyncSession, camino: str, rol: str
) -> None:
    """Quien repite ve la nota segun su rol de hoy (la clave de otro: 409, #415).

    Un alta nace sin nota (reprogramar la copia, #412); se la pone en lo
    guardado para fijar que la regla se aplica al leerlo y no depende de
    quien lo guardo.
    """
    c = await _caso(client, test_session, f"nota-idem-{camino[-5:]}-{rol[:5]}", rol)
    primera = await _repetir(client, c, rol, camino, "nota-idem-0001")
    assert primera.status_code in (200, 201), primera.text
    await _escribir(test_session, primera.json()["public_id"], notes_staff=NOTA)

    repetida = await _repetir(client, c, rol, camino, "nota-idem-0001")

    assert repetida.status_code == primera.status_code, repetida.text
    assert sin_zona(repetida.json()) == {
        **sin_zona(primera.json()),
        "notes_staff": NOTA if rol in LEEN else None,
    }


@pytest.mark.asyncio
async def test_otra_tienda_no_ve_ni_toca_el_turno(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    c = await _caso(client, test_session, "nota-tienda-a")
    ajena = await _agenda(client, "nota-tienda-b")
    c.tokens["ajeno"] = ajena.token

    busqueda = await client.get(
        "/appointments/search", headers=auth_headers(ajena.token)
    )
    assert busqueda.json()["results"] == []
    for accion in ("notes-staff", "cancel", "confirm"):
        res = await _patch(client, c, "ajeno", accion)
        assert res.status_code == 404, res.text
        assert NOTA not in res.text
    assert await _nota_en_base(test_session, c.turno) == NOTA
