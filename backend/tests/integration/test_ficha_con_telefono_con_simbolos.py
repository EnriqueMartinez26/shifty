"""Un cliente con el telefono guardado con simbolos no se duplica.

2026-12-27. Sintoma: ``POST``/``PATCH /users/`` guardaban el telefono de un
cliente tal cual ("+54 9 11 5555-1234"). ``GET /users/?q=`` comparaba digitos
contra ese texto y no lo encontraba, y el alta del panel, que busca por los
digitos exactos, creaba otra ficha (o 409 si ademas llevaba su email).

2026-12-28. Dos incumplimientos de #397: "011 15 5555-0001" no encontraba la
ficha "+54 9 11 5555-0001", y con dos fichas posibles el alta usaba sola la de
digitos exactos. Regla: ``core/panel_phone.py``. Un fijo, diez digitos sueltos
o un pedazo NO se igualan con nada. La reserva publica y el OTP no cambian:
siguen por igualdad.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.security import hash_password
from modules.appointments.model import Appointment
from modules.stores.model import Store
from modules.users.model import User, UserRole
from tests.integration.test_alta_del_panel_para_cliente import (
    Agenda,
    _agenda,
    _reservar,
    _usuario,
)
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    auth_headers,
)

DIGITOS = "5491155551234"
CON_SIMBOLOS = "+54 9 11 5555-1234"


async def _ficha(
    session: AsyncSession, agenda: Agenda, telefono: str, nombre: str = "Ana Real"
) -> str:
    store_id = (
        await session.execute(select(Store.id).where(Store.public_id == agenda.store))
    ).scalar_one()
    user = User(
        email=f"{nombre.replace(' ', '.').lower()}@example.com",
        hashed_password=hash_password("x-no-login-123"),
        full_name=nombre,
        phone=telefono,
        role=UserRole.CLIENT,
        store_id=store_id,
    )
    session.add(user)
    await session.commit()
    return str(user.id)


async def _clientes(session: AsyncSession) -> int:
    return int(
        await session.scalar(
            select(func.count()).select_from(User).where(User.role == UserRole.CLIENT)
        )
        or 0
    )


async def _cliente_del_turno(session: AsyncSession, res: Any) -> str:
    assert res.status_code == 201, res.text
    return str(
        await session.scalar(
            select(Appointment.client_id).where(
                Appointment.id == res.json()["public_id"]
            )
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "guardado",
    [
        CON_SIMBOLOS,
        "(549) 11 5555 1234",
        "+5491155551234",
        "011.15.5555.1234",
        "011\u201115\u20115555\u20111234",
        "\u202a+54 9 11 5555-1234\u202c",
        "549\u00a011\u00a05555-1234",
    ],
)
async def test_se_encuentra_y_el_alta_usa_su_ficha(
    guardado: str, client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "simbolos")
    ficha = await _ficha(test_session, agenda, guardado)

    for q in (DIGITOS, "551234"):
        res = await client.get(
            "/users/", headers=auth_headers(agenda.token), params={"q": q}
        )
        assert [u["public_id"] for u in res.json()] == [ficha], q

    # Con el email de la propia ficha: antes, 409 por el email repetido.
    alta = await _reservar(
        client,
        agenda,
        client_phone=DIGITOS,
        client_name="Otro Nombre",
        client_email="ana.real@example.com",
    )

    assert await _cliente_del_turno(test_session, alta) == ficha
    assert await _clientes(test_session) == 1
    user = await test_session.get(User, ficha)
    assert user is not None
    assert (user.full_name, user.phone) == ("Ana Real", guardado)


@pytest.mark.asyncio
@pytest.mark.parametrize("tipeado", ["1155551234", "01155551234", "55551234"])
async def test_otro_prefijo_o_un_pedazo_no_se_asocia_solo(
    tipeado: str, client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "prefijos")
    ficha = await _ficha(test_session, agenda, CON_SIMBOLOS)

    alta = await _reservar(client, agenda, client_phone=tipeado)

    assert await _cliente_del_turno(test_session, alta) != ficha
    assert await _clientes(test_session) == 2


@pytest.mark.asyncio
async def test_dos_fichas_posibles_no_se_elige_y_la_elegida_si(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "ambiguo")
    await _ficha(test_session, agenda, CON_SIMBOLOS)
    beto = await _ficha(test_session, agenda, "+5491155551234", "Beto Real")

    dudoso = await _reservar(client, agenda, client_phone=DIGITOS)

    assert dudoso.status_code == 409, dudoso.text
    assert dudoso.json()["error_code"] == "CLIENT_PHONE_AMBIGUOUS"
    # Lo puede ver recepcion: no nombra a ningun cliente.
    assert "Real" not in dudoso.text
    assert await _clientes(test_session) == 2
    assert await test_session.scalar(select(func.count()).select_from(Appointment)) == 0

    # Misma clave: el rechazo la solto. Con la ficha elegida no hay duda.
    elegido = await _reservar(client, agenda, client_phone=DIGITOS, client_id=beto)
    assert await _cliente_del_turno(test_session, elegido) == beto


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("una", "otra"),
    [
        ("+54 9 11 5555-0001", "011 15 5555-0001"),
        ("+54 9 381 555-1234", "0381 15 555-1234"),
        ("5493815551234", "381155551234"),
        ("+54 9 2966 41-2345", "02966 15 412345"),
        ("+54 9 11 5555-0001", "+54 11 15 5555-0001"),
    ],
)
@pytest.mark.parametrize("al_reves", [False, True])
async def test_el_mismo_celular_escrito_distinto_es_la_misma_ficha(
    una: str,
    otra: str,
    al_reves: bool,
    client: AsyncClient,
    test_session: AsyncSession,
) -> None:
    guardado, tipeado = (otra, una) if al_reves else (una, otra)
    agenda = await _agenda(client, "formatos")
    ficha = await _ficha(test_session, agenda, guardado)

    buscado = await client.get(
        "/users/", headers=auth_headers(agenda.token), params={"q": tipeado}
    )
    assert [u["public_id"] for u in buscado.json()] == [ficha]

    alta = await _reservar(client, agenda, client_phone=tipeado)

    assert await _cliente_del_turno(test_session, alta) == ficha
    assert await _clientes(test_session) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("vieja", [CON_SIMBOLOS, "011 15 5555-1234"])
async def test_la_ficha_de_digitos_exactos_no_gana_sola(
    vieja: str, client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "gemelas")
    elegida = await _ficha(test_session, agenda, vieja)
    await _ficha(test_session, agenda, DIGITOS, "Beto Exacto")

    dudoso = await _reservar(client, agenda, client_phone=DIGITOS)

    assert dudoso.status_code == 409, dudoso.text
    assert dudoso.json()["error_code"] == "CLIENT_PHONE_AMBIGUOUS"
    assert await _clientes(test_session) == 2
    assert await test_session.scalar(select(func.count()).select_from(Appointment)) == 0

    # Misma clave: el rechazo la solto.
    res = await _reservar(client, agenda, client_phone=DIGITOS, client_id=elegida)
    assert await _cliente_del_turno(test_session, res) == elegida


@pytest.mark.asyncio
async def test_la_ficha_elegida_tiene_que_tener_ese_telefono(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "incompatible")
    ficha = await _ficha(test_session, agenda, CON_SIMBOLOS)

    for telefono in ("55551234", "1155551234", "5491155559999"):
        res = await _reservar(client, agenda, client_phone=telefono, client_id=ficha)
        assert res.status_code == 409, res.text
        assert res.json()["error_code"] == "CLIENT_PHONE_MISMATCH"
        assert "Ana" not in res.text and "1234" not in res.text
    assert await _clientes(test_session) == 1
    assert await test_session.scalar(select(func.count()).select_from(Appointment)) == 0

    equivalente = await _reservar(
        client, agenda, client_phone="011 15 5555-1234", client_id=ficha
    )
    assert await _cliente_del_turno(test_session, equivalente) == ficha


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("guardado", "pegado"),
    [
        ("4444-3333/12", "4444333312"),
        ("4444-3333 #12", "4444333312"),
        ("4444-3333, 4444-5555", "4444333344445555"),
    ],
)
async def test_elegir_la_ficha_no_pega_un_interno_ni_dos_numeros(
    guardado: str, pegado: str, client: AsyncClient, test_session: AsyncSession
) -> None:
    """2026-12-28: con ``client_id`` se sacaban todos los simbolos de lo
    guardado y "4444-3333/12" pasaba por el 4444333312, que es otro telefono."""
    agenda = await _agenda(client, "interno")
    ficha = await _ficha(test_session, agenda, guardado)

    res = await _reservar(client, agenda, client_phone=pegado, client_id=ficha)

    assert res.status_code == 409, res.text
    assert res.json()["error_code"] == "CLIENT_PHONE_MISMATCH"
    assert await _clientes(test_session) == 1
    assert await test_session.scalar(select(func.count()).select_from(Appointment)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "guardado",
    [CON_SIMBOLOS, "011.15.5555.1234", "\u202a+54 9 11 5555\u20111234\u202c"],
)
async def test_elegir_una_ficha_con_simbolos_sigue_andando(
    guardado: str, client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "elegida")
    ficha = await _ficha(test_session, agenda, guardado)

    res = await _reservar(client, agenda, client_phone=DIGITOS, client_id=ficha)

    assert await _cliente_del_turno(test_session, res) == ficha


@pytest.mark.asyncio
async def test_no_cruza_tiendas_ni_asocia_a_una_cuenta_del_personal(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    ajena = await _agenda(client, "tienda-a")
    ficha = await _ficha(test_session, ajena, CON_SIMBOLOS)
    propia = await _agenda(client, "tienda-b")

    buscado = await client.get(
        "/users/", headers=auth_headers(propia.token), params={"q": DIGITOS}
    )
    assert buscado.json() == []
    for ajeno in (ficha, propia.staff):
        res = await _reservar(client, propia, client_phone=DIGITOS, client_id=ajeno)
        assert res.status_code == 404, res.text

    alta = await _reservar(client, propia, client_phone=DIGITOS)
    assert await _cliente_del_turno(test_session, alta) != ficha


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["receptionist", "professional"])
async def test_solo_un_administrador_busca_y_elige_ficha(
    role: str, client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "roles")
    ficha = await _ficha(test_session, agenda, CON_SIMBOLOS)
    es_profesional = role == "professional"
    token = await _usuario(
        client,
        test_session,
        agenda,
        email="pro-roles@t.com" if es_profesional else "rec@t.com",
        role=role,
        user_id=agenda.staff if es_profesional else None,
    )

    buscar = await client.get(
        "/users/", headers=auth_headers(token), params={"q": DIGITOS}
    )
    assert buscar.status_code == 403
    elegir = await _reservar(
        client, agenda, token, client_phone=DIGITOS, client_id=ficha
    )
    assert elegir.status_code == 403, elegir.text

    # Sin elegir, el mismo numero cae en su ficha: no nace otra.
    alta = await _reservar(client, agenda, token, client_phone=DIGITOS)
    assert await _cliente_del_turno(test_session, alta) == ficha


@pytest.mark.asyncio
async def test_reintentar_el_alta_no_repite_turno_ni_ficha(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "reintento")
    await _ficha(test_session, agenda, CON_SIMBOLOS)

    primero = await _reservar(client, agenda, client_phone=DIGITOS)
    segundo = await _reservar(client, agenda, client_phone=DIGITOS)

    assert primero.json()["public_id"] == segundo.json()["public_id"]
    assert await _clientes(test_session) == 1


@pytest.mark.asyncio
async def test_usuarios_guarda_el_telefono_del_cliente_normalizado(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "usuarios")
    headers = auth_headers(agenda.token)

    async def crear(role: str, phone: str) -> dict[str, Any]:
        res = await client.post(
            "/users/",
            headers=headers,
            json={
                "email": f"{role}@example.com",
                "password": "Password123!",
                "first_name": "Ana",
                "role": role,
                "phone": phone,
            },
        )
        assert res.status_code == 201, res.text
        creado: dict[str, Any] = res.json()
        return creado

    cliente = await crear("client", CON_SIMBOLOS)
    assert cliente["phone"] == DIGITOS
    pegado = await client.patch(
        f"/users/{cliente['public_id']}",
        headers=headers,
        json={"phone": "\u202a11.4444\u20112222\u202c"},
    )
    assert pegado.json()["phone"] == "1144442222"
    # El telefono del personal no es identidad de nadie: queda como se escribio.
    recepcion = await crear("receptionist", CON_SIMBOLOS)
    assert recepcion["phone"] == CON_SIMBOLOS


@pytest.mark.asyncio
async def test_usuarios_no_pega_dos_numeros_en_uno(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """Un interno, una nota o dos telefonos en el mismo campo quedan como se
    escribieron: sin el separador eran otro numero, de otra persona."""
    agenda = await _agenda(client, "dos-numeros")
    headers = auth_headers(agenda.token)
    ficha = await _ficha(test_session, agenda, DIGITOS)

    for texto in (
        "11 4444-3333 / 11 5555-2222",
        "11 4444-3333, 11 5555-2222",
        "11 4444-3333 - 11 5555-2222",
        "4444-3333 #12",
        "4444-3333/12",
        "11 4444-3333 (casa)",
    ):
        res = await client.patch(
            f"/users/{ficha}", headers=headers, json={"phone": texto}
        )
        assert res.status_code == 200, res.text
        assert res.json()["phone"] == texto

    # "4444-3333/12" no es el 4444333312.
    alta = await _reservar(client, agenda, client_phone="4444333312")
    assert await _cliente_del_turno(test_session, alta) != ficha


@pytest.mark.asyncio
async def test_editar_el_nombre_no_toca_un_telefono_viejo(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    """El formulario reenvia el telefono: normalizarlo ahi chocaba con la ficha
    gemela y no dejaba corregir ni el nombre."""
    agenda = await _agenda(client, "nombre")
    vieja = await _ficha(test_session, agenda, CON_SIMBOLOS)
    await _ficha(test_session, agenda, DIGITOS, "Beto Exacto")

    res = await client.patch(
        f"/users/{vieja}",
        headers=auth_headers(agenda.token),
        json={"first_name": "Ana Maria", "phone": CON_SIMBOLOS},
    )

    assert res.status_code == 200, res.text
    assert res.json()["phone"] == CON_SIMBOLOS


@pytest.mark.asyncio
async def test_usuarios_no_carga_dos_clientes_con_el_mismo_celular(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    agenda = await _agenda(client, "usuarios-gemelos")
    headers = auth_headers(agenda.token)
    ana = await _ficha(test_session, agenda, CON_SIMBOLOS)
    beto = await _ficha(test_session, agenda, "1144449999", "Beto Real")
    equivalente = "011 15 5555-1234"

    alta = await client.post(
        "/users/",
        headers=headers,
        json={
            "email": "nuevo@example.com",
            "password": "Password123!",
            "role": "client",
            "phone": equivalente,
        },
    )
    assert alta.status_code == 409, alta.text
    edicion = await client.patch(
        f"/users/{beto}", headers=headers, json={"phone": equivalente}
    )
    assert edicion.status_code == 409, edicion.text
    assert await _clientes(test_session) == 2

    # Reescribir el propio numero, o cargarselo al personal, se puede.
    propio = await client.patch(
        f"/users/{ana}", headers=headers, json={"phone": equivalente}
    )
    assert propio.status_code == 200, propio.text
    personal = await client.post(
        "/users/",
        headers=headers,
        json={
            "email": "recepcion@example.com",
            "password": "Password123!",
            "role": "receptionist",
            "phone": equivalente,
        },
    )
    assert personal.status_code == 201, personal.text
    # Pasarlo a cliente lo vuelve identidad: choca aunque no mande el telefono.
    pasa_a_cliente = await client.patch(
        f"/users/{personal.json()['public_id']}",
        headers=headers,
        json={"role": "client"},
    )
    assert pasa_a_cliente.status_code == 409, pasa_a_cliente.text
