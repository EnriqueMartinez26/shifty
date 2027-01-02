"""La repeticion idempotente no guarda ni devuelve datos personales (#415).

2027-01-02. Sintoma: Redis guardaba 24 horas la respuesta entera de un alta o
una reprogramacion (nombre, telefono, comentario, nota interna, respuestas del
formulario) y la devolvia sin volver a mirar permisos: sobrevivia a la
anonimizacion, a un cambio de rol y a una verificacion de OTP vencida. Ahora
guarda una referencia (ids y una huella del pedido) y la respuesta se arma con
el estado de hoy, despues de autorizar.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import modules.notifications.tasks as tasks
import modules.payments.service as payments_service
from modules.appointments.model import Appointment
from modules.otp.model import OtpVerification
from modules.payments.model import Payment
from modules.users.model import User
from tests.integration.test_caracterizacion_alta_publica import (
    _contar,
    _MercadoPago,
    _redis,
    _reserva,
    _Tienda,
    _tienda,
)
from tests.integration.test_caracterizacion_autogestion import (
    TELEFONO,
    _con_turno,
    _verificar,
)
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    auth_headers,
)
from tests.integration.test_mails_al_cliente import Buzon
from tests.integration.test_notas_internas_por_rol import (
    COMENTARIO,
    NOTA,
    Caso,
    _caso,
    _escribir,
    _repetir,
    sin_zona,
)

CAMINOS = ["alta propia", "alta para cliente", "reprogramar"]


async def _guardado() -> tuple[str, dict[str, Any]]:
    """La unica entrada de idempotencia viva, y su clave."""
    redis = await _redis()
    [clave] = [k for k in redis.store if k.startswith("idempotency:")]
    return clave, json.loads(redis.store[clave])


async def _olvidar_altas() -> None:
    """Saca las entradas del armado del caso: queda solo la del pedido."""
    redis = await _redis()
    for clave in [k for k in redis.store if k.startswith("idempotency:")]:
        del redis.store[clave]


async def _como_antes(respuesta: Response, **extra: Any) -> None:
    """Deja en Redis la entrada que escribia la version anterior."""
    clave, _ = await _guardado()
    redis = await _redis()
    redis.store[clave] = json.dumps({**respuesta.json(), **extra})


async def _panel(
    client: AsyncClient, session: AsyncSession, slug: str, *roles: str
) -> Caso:
    c = await _caso(client, session, slug, *roles)
    await _olvidar_altas()
    return c


async def _cambiar_rol(session: AsyncSession, email: str, rol: str) -> None:
    await session.execute(update(User).where(User.email == email).values(role=rol))
    await session.commit()


async def _anonimizar(
    client: AsyncClient, session: AsyncSession, token: str, turno: str
) -> None:
    """Cancela el turno (un cliente con turnos a futuro no se anonimiza) y
    borra los datos de su titular."""
    headers = auth_headers(token)
    cancelar = await client.patch(f"/appointments/{turno}/cancel", headers=headers)
    assert cancelar.status_code == 200, cancelar.text
    cliente = await session.scalar(
        select(Appointment.client_id).where(Appointment.id == turno)
    )
    await session.execute(
        update(Appointment)
        .where(Appointment.client_id == cliente)
        .values(status="cancelled")
    )
    await session.commit()
    res = await client.post(f"/users/{cliente}/anonymize", headers=headers)
    assert res.status_code == 200, res.text


def _sin_datos(res: Response) -> None:
    for dato in (NOTA, COMENTARIO, "Cliente", "public_id"):
        assert dato not in res.text, res.text


# ---------------------------------------------------------------------------
# Lo que queda en Redis
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("camino", CAMINOS)
async def test_el_panel_guarda_solo_una_referencia(
    client: AsyncClient, test_session: AsyncSession, camino: str
) -> None:
    c = await _panel(client, test_session, f"ref-{camino[-5:]}")

    primera = await _repetir(client, c, "admin", camino, "ref-panel-0001")

    assert primera.status_code in (200, 201), primera.text
    _, guardado = await _guardado()
    assert set(guardado) == {"v", "public_id", "store_id", "subject_id", "request"}
    assert guardado["public_id"] == primera.json()["public_id"]
    repetida = await _repetir(client, c, "admin", camino, "ref-panel-0001")
    assert repetida.status_code == primera.status_code, repetida.text
    assert sin_zona(repetida.json()) == sin_zona(primera.json())


@pytest.mark.asyncio
async def test_el_portal_guarda_solo_una_referencia(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, turno = await _con_turno(client, monkeypatch, "ref-portal")
    _, alta = await _guardado()
    await _olvidar_altas()

    pedido = _mover(t)
    primera = await client.patch(_ruta(turno), json=pedido)
    _, movida = await _guardado()

    assert primera.status_code == 200, primera.text
    for guardado in (alta, movida):
        assert set(guardado) == {"v", "public_id", "store_id", "subject_id", "request"}
    repetida = await client.patch(_ruta(turno), json=pedido)
    assert (repetida.status_code, repetida.json()) == (200, primera.json())
    assert await _contar(test_session, Appointment) == 2


def _ruta(turno: str) -> str:
    return f"/public/client/appointments/{turno}/reschedule"


def _mover(t: _Tienda, horas: int = 2) -> dict[str, Any]:
    return {
        "phone": TELEFONO,
        "new_starts_at": (t.slot + timedelta(hours=horas)).isoformat(),
        "idempotency_key": "portal-mover-0001",
    }


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("formato", ["nuevo", "anterior"])
@pytest.mark.parametrize("camino", ["alta para cliente", "reprogramar"])
async def test_despues_de_anonimizar_el_panel_no_devuelve_lo_borrado(
    client: AsyncClient, test_session: AsyncSession, camino: str, formato: str
) -> None:
    c = await _panel(client, test_session, f"anon-{camino[-5:]}-{formato[:5]}")
    primera = await _repetir(client, c, "admin", camino, "anon-panel-0001")
    nuevo = primera.json()["public_id"]
    await _escribir(test_session, nuevo, notes=COMENTARIO, notes_staff=NOTA)
    if formato == "anterior":
        await _como_antes(primera, notes=COMENTARIO, notes_staff=NOTA)

    await _anonimizar(client, test_session, c.tokens["admin"], nuevo)
    repetida = await _repetir(client, c, "admin", camino, "anon-panel-0001")

    assert repetida.status_code == primera.status_code, repetida.text
    assert repetida.json()["public_id"] == nuevo
    assert (repetida.json()["notes"], repetida.json()["notes_staff"]) == (None, None)
    redis = await _redis()
    assert NOTA not in json.dumps(redis.store)
    assert COMENTARIO not in json.dumps(redis.store)


@pytest.mark.asyncio
@pytest.mark.parametrize("formato", ["nuevo", "anterior"])
async def test_el_rol_de_hoy_decide_que_se_repite(
    client: AsyncClient, test_session: AsyncSession, formato: str
) -> None:
    """El profesional que movio el turno pasa a recepcion, y despues a cliente."""
    slug = f"rol-{formato}"
    c = await _panel(client, test_session, slug, "asignado")
    primera = await _repetir(client, c, "asignado", "reprogramar", "rol-panel-0001")
    nuevo = primera.json()["public_id"]
    await _escribir(test_session, nuevo, notes_staff=NOTA)
    if formato == "anterior":
        await _como_antes(primera, notes_staff=NOTA)
    email = f"pro-{slug}@t.com"

    vistas = {}
    for rol in ("staff", "receptionist", "client"):
        await _cambiar_rol(test_session, email, rol)
        vistas[rol] = await _repetir(
            client, c, "asignado", "reprogramar", "rol-panel-0001"
        )

    assert vistas["staff"].json()["notes_staff"] == NOTA
    assert vistas["receptionist"].status_code == 200, vistas["receptionist"].text
    assert vistas["receptionist"].json()["notes_staff"] is None
    assert vistas["client"].status_code == 403, vistas["client"].text
    _sin_datos(vistas["client"])


@pytest.mark.asyncio
@pytest.mark.parametrize("camino", CAMINOS)
async def test_la_clave_de_otra_persona_de_la_tienda_no_repite_su_operacion(
    client: AsyncClient, test_session: AsyncSession, camino: str
) -> None:
    c = await _panel(client, test_session, f"otro-{camino[-5:]}", "recepcion")
    primera = await _repetir(client, c, "recepcion", camino, "otro-panel-0001")
    assert primera.status_code in (200, 201), primera.text
    antes = await _contar(test_session, Appointment)

    ajena = await _repetir(client, c, "admin", camino, "otro-panel-0001")

    assert ajena.status_code == 409, ajena.text
    assert ajena.json()["error_code"] == "IDEMPOTENCY_KEY_REUSED"
    _sin_datos(ajena)
    assert await _contar(test_session, Appointment) == antes


@pytest.mark.asyncio
async def test_el_auto_turno_con_otro_profesional_lo_repite_su_duenio(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """Un profesional que se agenda con un colega no maneja ese turno, pero es
    su cliente: el reintento le devuelve la respuesta y no un 403."""
    c = await _panel(client, test_session, "colega", "otro_profesional")
    rol, clave = "otro_profesional", "colega-panel-0001"

    primera = await _repetir(client, c, rol, "alta propia", clave)
    repetida = await _repetir(client, c, rol, "alta propia", clave)

    assert primera.status_code == 201, primera.text
    assert repetida.status_code == 201, repetida.text
    assert sin_zona(repetida.json()) == sin_zona(primera.json())


@pytest.mark.asyncio
@pytest.mark.parametrize("formato", ["nuevo", "anterior"])
async def test_la_misma_clave_para_otra_operacion_del_panel_es_409(
    client: AsyncClient, test_session: AsyncSession, formato: str
) -> None:
    c = await _panel(client, test_session, f"reuso-{formato}")
    primera = await _repetir(client, c, "admin", "reprogramar", "reuso-panel-0001")
    if formato == "anterior":
        await _como_antes(primera, notes_staff=NOTA)
    antes = await _contar(test_session, Appointment)

    otra = await client.patch(
        f"/appointments/{c.turno}/reschedule",
        headers=auth_headers(c.tokens["admin"]),
        json={
            "new_starts_at": (c.agenda.slot + timedelta(hours=5)).isoformat(),
            "idempotency_key": "reuso-panel-0001",
        },
    )

    assert otra.status_code == 409, otra.text
    assert otra.json()["error_code"] == "IDEMPOTENCY_KEY_REUSED"
    _sin_datos(otra)
    assert await _contar(test_session, Appointment) == antes
    # La operacion original se sigue pudiendo repetir.
    repetida = await _repetir(client, c, "admin", "reprogramar", "reuso-panel-0001")
    assert repetida.json()["public_id"] == primera.json()["public_id"]


@pytest.mark.asyncio
async def test_la_misma_clave_para_mover_otro_turno_es_409(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """Mismo horario nuevo y misma clave, pero el turno de la ruta es otro."""
    c = await _panel(client, test_session, "reuso-turno")
    primera = await _repetir(client, c, "admin", "reprogramar", "reuso-turno-0001")
    otro = c._replace(turno=primera.json()["public_id"])

    res = await _repetir(client, otro, "admin", "reprogramar", "reuso-turno-0001")

    assert res.status_code == 409, res.text
    assert res.json()["error_code"] == "IDEMPOTENCY_KEY_REUSED"


@pytest.mark.asyncio
async def test_quien_dejo_de_ser_admin_no_repite_un_movimiento_fuera_de_horario(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    c = await _panel(client, test_session, "fuera-horario", "asignado")
    await _cambiar_rol(test_session, "pro-fuera-horario@t.com", "admin")
    pedido = {
        "new_starts_at": (c.agenda.slot + timedelta(hours=3)).isoformat(),
        "idempotency_key": "fuera-horario-0001",
        "allow_outside_schedule": True,
    }
    ruta = f"/appointments/{c.turno}/reschedule"
    headers = auth_headers(c.tokens["asignado"])
    primera = await client.patch(ruta, headers=headers, json=pedido)
    assert primera.status_code == 200, primera.text

    await _cambiar_rol(test_session, "pro-fuera-horario@t.com", "staff")
    repetida = await client.patch(ruta, headers=headers, json=pedido)

    assert repetida.status_code == 403, repetida.text
    _sin_datos(repetida)


# ---------------------------------------------------------------------------
# Portal
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("formato", ["nuevo", "anterior"])
async def test_despues_de_anonimizar_el_portal_no_repite_nada(
    client: AsyncClient,
    test_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    formato: str,
) -> None:
    t, turno = await _con_turno(client, monkeypatch, f"anon-portal-{formato}")
    await _olvidar_altas()
    movida = await client.patch(_ruta(turno), json=_mover(t))
    assert movida.status_code == 200, movida.text
    if formato == "anterior":
        await _como_antes(movida)
    await _anonimizar(client, test_session, t.token, movida.json()["public_id"])

    repetida = await client.patch(_ruta(turno), json=_mover(t))

    assert repetida.status_code == 403, repetida.text
    _sin_datos(repetida)
    # El comentario de la reserva, que la reprogramacion copia.
    assert movida.json()["notes"] == "Primera vez"
    assert "Primera vez" not in json.dumps((await _redis()).store)


@pytest.mark.asyncio
async def test_la_reserva_de_una_ficha_anonimizada_no_se_repite(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "_send_email", Buzon())
    t = await _tienda(client, "anon-alta")
    cuerpo = _reserva(t, "anon-alta-0001")
    primera = await client.post("/public/appointments", json=cuerpo)
    assert primera.status_code == 201, primera.text
    await _anonimizar(client, test_session, t.token, primera.json()["public_id"])

    repetida = await client.post("/public/appointments", json=cuerpo)

    assert repetida.status_code == 403, repetida.text
    _sin_datos(repetida)
    assert await _contar(test_session, Appointment) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("formato", ["nuevo", "anterior"])
@pytest.mark.parametrize("falta", ["token", "verificacion"])
async def test_repetir_la_reprogramacion_exige_el_otp_de_hoy(
    client: AsyncClient,
    test_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    falta: str,
    formato: str,
) -> None:
    t, turno = await _con_turno(client, monkeypatch, f"otp-{falta}-{formato}")
    await _olvidar_altas()
    primera = await client.patch(_ruta(turno), json=_mover(t))
    assert primera.status_code == 200, primera.text
    if formato == "anterior":
        await _como_antes(primera)
    if falta == "token":
        del client.headers["X-Client-Token"]
    else:
        await test_session.execute(delete(OtpVerification))
        await test_session.commit()

    repetida = await client.patch(_ruta(turno), json=_mover(t))
    assert repetida.status_code == 403, repetida.text
    assert repetida.json()["error_code"] == "OTP_VERIFICATION_REQUIRED"
    _sin_datos(repetida)

    # El titular vuelve a verificar y recupera su respuesta, sin otro turno.
    await _verificar(client, t)
    de_nuevo = await client.patch(_ruta(turno), json=_mover(t))
    assert (de_nuevo.status_code, de_nuevo.json()) == (200, primera.json())
    assert await _contar(test_session, Appointment) == 2


@pytest.mark.asyncio
async def test_otro_cliente_de_la_tienda_no_toca_ni_repite_un_turno_ajeno(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tener ficha en la tienda no alcanza: el turno tiene que ser suyo."""
    t, turno = await _con_turno(client, monkeypatch, "otro-titular")
    movida = await client.patch(_ruta(turno), json=_mover(t))
    assert movida.status_code == 200, movida.text
    nuevo = movida.json()["public_id"]
    await test_session.execute(
        update(User).where(User.phone == "5491155558001").values(phone="5491155550000")
    )
    await test_session.commit()
    ajena = await client.post(
        "/public/appointments",
        json=_reserva(
            t,
            "otro-titular-alta-2",
            starts_at=(t.slot + timedelta(hours=4)).isoformat(),
            client_email="segundo@example.com",
        ),
    )
    assert ajena.status_code == 201, ajena.text

    # El telefono del pedido es hoy el de otro cliente de la misma tienda.
    repetida = await client.patch(_ruta(turno), json=_mover(t))
    cancelar = await client.patch(
        f"/public/client/appointments/{nuevo}/cancel", json={"phone": TELEFONO}
    )

    for res in (repetida, cancelar):
        assert res.status_code == 403, res.text
        assert res.json()["error_code"] == "PERMISSION_DENIED"
        _sin_datos(res)


@pytest.mark.asyncio
async def test_repetir_la_reserva_exige_el_otp_si_la_tienda_lo_pide(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, _turno = await _con_turno(client, monkeypatch, "otp-alta")
    flags = await client.put(
        "/stores/me/feature-flags",
        headers=auth_headers(t.token),
        json={"otp_booking": True},
    )
    assert flags.status_code == 200, flags.text
    cuerpo = _reserva(
        t, "otp-alta-otra-0001", starts_at=(t.slot + timedelta(hours=2)).isoformat()
    )
    primera = await client.post("/public/appointments", json=cuerpo)
    assert primera.status_code == 201, primera.text
    repetida = await client.post("/public/appointments", json=cuerpo)
    assert (repetida.status_code, repetida.json()) == (201, primera.json())

    del client.headers["X-Client-Token"]
    sin_token = await client.post("/public/appointments", json=cuerpo)

    assert sin_token.status_code == 403, sin_token.text
    assert sin_token.json()["error_code"] == "OTP_VERIFICATION_REQUIRED"
    _sin_datos(sin_token)


@pytest.mark.asyncio
async def test_la_misma_clave_con_otros_datos_no_repite_la_reserva(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quien sabe telefono, servicio y clave no alcanza: el pedido es otro."""
    monkeypatch.setattr(tasks, "_send_email", Buzon())
    t = await _tienda(client, "reuso-alta")
    cuerpo = _reserva(t, "reuso-alta-0001")
    primera = await client.post("/public/appointments", json=cuerpo)
    assert primera.status_code == 201, primera.text

    otro = await client.post(
        "/public/appointments", json={**cuerpo, "client_name": "Otra Persona"}
    )
    # La trampa para bots no es parte del pedido: el reintento tarda distinto.
    lento = await client.post(
        "/public/appointments", json={**cuerpo, "form_elapsed_ms": 9000}
    )

    assert otro.status_code == 409, otro.text
    assert otro.json()["error_code"] == "IDEMPOTENCY_KEY_REUSED"
    _sin_datos(otro)
    assert (lento.status_code, lento.json()) == (201, primera.json())
    assert await _contar(test_session, Appointment) == 1


@pytest.mark.asyncio
async def test_una_reserva_guardada_por_la_version_anterior_se_repite_sin_sus_textos(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "_send_email", Buzon())
    t = await _tienda(client, "vieja-alta")
    cuerpo = _reserva(t, "vieja-alta-0001")
    primera = await client.post("/public/appointments", json=cuerpo)
    await _como_antes(primera, notes="texto viejo", custom_fields={"dni": "dato viejo"})

    repetida = await client.post(
        "/public/appointments", json={**cuerpo, "notes": "Lo que tipeo ahora"}
    )

    assert repetida.status_code == 201, repetida.text
    assert repetida.json() == {**primera.json(), "notes": "Lo que tipeo ahora"}
    _, guardado = await _guardado()
    assert set(guardado) == {"v", "public_id", "store_id", "subject_id", "request"}


@pytest.mark.asyncio
async def test_la_sena_por_mp_se_repite_sin_otro_cobro_y_sin_link_una_vez_paga(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "_send_email", Buzon())
    llamadas: list[str] = []
    monkeypatch.setattr(
        payments_service, "_mercadopago_api_request", _MercadoPago(llamadas)
    )
    t = await _tienda(client, "sena-mp", pagos=True)
    cuerpo = _reserva(t, "sena-mp-0001", payment_method="mercadopago")
    primera = await client.post("/public/appointments", json=cuerpo)
    assert primera.status_code == 201, primera.text
    assert primera.json()["payment_link"]

    repetida = await client.post("/public/appointments", json=cuerpo)

    assert (repetida.status_code, repetida.json()) == (201, primera.json())
    assert llamadas == ["mp:POST"]
    cobros = await test_session.execute(
        select(func.count(), func.sum(Payment.amount)).select_from(Payment)
    )
    assert cobros.one() == (1, Decimal("2500.00"))

    await test_session.execute(update(Payment).values(status="approved"))
    await test_session.execute(update(Appointment).values(status="confirmed"))
    await test_session.commit()
    test_session.expire_all()
    paga = (await client.post("/public/appointments", json=cuerpo)).json()

    assert (paga["status"], paga["payment_status"]) == ("confirmed", "approved")
    assert (paga["payment_link"], paga["payment_required"]) == (None, False)
