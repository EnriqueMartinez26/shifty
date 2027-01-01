"""``GET /appointments/search?pending_deposits=true``: las senas pendientes.

2027-01-01, issue #405. Cobros priorizaba las senas por la fecha del turno:
la busqueda no exponia el vencimiento real de la retencion ni sabia ordenar
por el. El contrato (comentario del issue): una sena pendiente es un turno
``pending_payment`` con su cobro vivo (``pending`` o ``rejected``), sin comparar
importes; el vencimiento es el que guardo el servidor; el filtro va antes de
paginar y el orden es vencimiento ascendente, los ``null`` al final, con el id
como desempate. Sin el parametro la busqueda no cambia.

El orden de los ``null``, el cursor y la RLS en Postgres los fija
``tests/postgres/test_pg_senas_pendientes_en_busqueda.py``.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from core.keyset import encode_cursor
from core.security import hash_password
from core.utils import ensure_utc_aware
from modules.appointments.model import Appointment, AppointmentStatus
from modules.payments.model import Payment
from modules.users.model import User, UserRole
from tests.integration.test_busqueda_y_resumen_contrato_aditivo import (
    _de_turnos,
    _Registro,
)
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    auth_headers,
)
from tests.integration.test_paginacion_por_clave import DESBORDES
from tests.integration.test_payments_hardening_and_legal import _stub_preference
from tests.integration.test_reportes_funciones_cortas import _tienda as _tienda_base
from tests.integration.test_sena_por_mp_o_whatsapp import (
    _reservar,
    _tienda as _tienda_con_sena,
)

# Con microsegundos: el cursor no puede redondear el vencimiento.
AHORA = datetime.now(timezone.utc)
CAMPOS = ("deposit_pending", "deposit_channel", "deposit_expires_at")


@dataclass
class Sembrador:
    """Turnos con su cobro, escritos directo en la base (SQLite o Postgres)."""

    session: AsyncSession
    store_id: str
    staff_id: str
    service_id: str
    cliente: User
    creados: int = 0

    async def turno(
        self,
        vence: datetime | None = None,
        *,
        estado: AppointmentStatus = AppointmentStatus.PENDING_PAYMENT,
        cobro: str | None = "pending",
        proveedor: str = "mercadopago",
        cliente: User | None = None,
    ) -> str:
        """El primero es el mas lejano: el orden por turno es el de creacion."""
        self.creados += 1
        inicio = AHORA + timedelta(days=60) - timedelta(hours=self.creados)
        turno = Appointment(
            store_id=self.store_id,
            staff_id=self.staff_id,
            service_id=self.service_id,
            client_id=(cliente or self.cliente).id,
            client_name="Snapshot",
            starts_at=inicio,
            ends_at=inicio + timedelta(minutes=30),
            duration_minutes=30,
            price_amount=Decimal("10000"),
            status=estado.value,
            expires_at=vence,
            idempotency_key=f"senas-{self.store_id}-{self.creados}",
        )
        self.session.add(turno)
        await self.session.flush()
        if cobro is not None:
            self.session.add(
                Payment(
                    store_id=self.store_id,
                    appointment_id=turno.id,
                    amount=Decimal("3000"),
                    status=cobro,
                    provider=proveedor,
                )
            )
        await self.session.commit()
        return turno.public_id


async def _tienda(
    client: AsyncClient, session: AsyncSession, slug: str = "senas"
) -> tuple[str, Sembrador]:
    token, store, staff, servicio = await _tienda_base(client, session, slug)
    ana = _usuario(store.id, UserRole.CLIENT, f"ana-{slug}@test.com", "Ana")
    session.add(ana)
    await session.commit()
    return token, Sembrador(session, store.id, staff.id, servicio.id, ana)


def _usuario(store_id: str, rol: UserRole, email: str, nombre: str) -> User:
    return User(
        email=email,
        hashed_password=hash_password("Password123!"),
        first_name=nombre,
        last_name="Senas",
        role=rol,
        store_id=store_id,
    )


async def _buscar(client: AsyncClient, token: str, **params: Any) -> dict[str, Any]:
    res = await client.get(
        "/appointments/search", params=params, headers=auth_headers(token)
    )
    assert res.status_code == 200, res.text
    cuerpo: dict[str, Any] = res.json()
    return cuerpo


async def _senas(client: AsyncClient, token: str, **params: Any) -> dict[str, Any]:
    return await _buscar(client, token, pending_deposits="true", **params)


def _ids(cuerpo: dict[str, Any]) -> list[str]:
    return [r["public_id"] for r in cuerpo["results"]]


async def recorrer_senas(
    client: AsyncClient, token: str, page_size: int, **params: Any
) -> list[list[str]]:
    """Los ids de cada pagina, de la primera a la ultima, por cursor."""
    pagina = await _senas(client, token, page_size=page_size, **params)
    paginas = [_ids(pagina)]
    while pagina["next_cursor"] is not None:
        pagina = await _senas(
            client, token, page_size=page_size, after=pagina["next_cursor"], **params
        )
        assert pagina["results"], "un next_cursor nunca apunta a una pagina vacia"
        paginas.append(_ids(pagina))
        # Un cursor que no avanza tiene que fallar, no colgar la suite.
        assert len(paginas) <= 20, "el cursor no avanza"
    return paginas


@pytest.mark.asyncio
async def test_el_vencimiento_es_el_que_guardo_la_reserva_de_mp_y_de_whatsapp(
    client: AsyncClient, test_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Las reglas difieren (ventana corta y hasta 2 h antes del turno) y salen
    del alta real: la busqueda repite el plazo que se le dijo al cliente."""
    _stub_preference(monkeypatch)
    t = await _tienda_con_sena(client, "senas-alta", mercadopago=True)
    plazos = {}
    for canal, metodo, hora in (
        ("whatsapp", "manual", 11),
        ("mercadopago", "mercadopago", 13),
    ):
        reserva = await _reservar(client, t, hora=hora, metodo=metodo)
        assert reserva.status_code == 201, reserva.text
        cuerpo = reserva.json()
        plazos[canal] = (cuerpo["public_id"], cuerpo["deposit_deadline"])

    senas = (await _senas(client, t.token))["results"]
    assert [s["deposit_channel"] for s in senas] == ["mercadopago", "whatsapp"]
    for sena in senas:
        public_id, plazo = plazos[sena["deposit_channel"]]
        assert sena["public_id"] == public_id
        assert sena["deposit_pending"] is True
        vence = ensure_utc_aware(datetime.fromisoformat(sena["deposit_expires_at"]))
        assert vence == datetime.fromisoformat(plazo)


@pytest.mark.asyncio
async def test_solo_cuenta_la_sena_viva_de_un_turno_que_depende_de_ella(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    token, s = await _tienda(client, test_session)
    futuro = AHORA + timedelta(hours=5)
    pendiente = await s.turno(futuro)
    rechazada = await s.turno(futuro + timedelta(hours=1), cobro="rejected")
    # Vencida pero todavia no liberada (o retenida para revision): va primera.
    vencida = await s.turno(AHORA - timedelta(hours=3), proveedor="manual")
    E = AppointmentStatus
    for estado, cobro in (
        (E.CONFIRMED, "pending"),  # link del panel: cobro vivo, no es sena
        (E.CONFIRMED, "approved"),
        (E.CONFIRMED, "manual_confirmed"),
        (E.PENDING_PAYMENT, "approved"),
        (E.PENDING_PAYMENT, None),
        (E.PENDING, None),
        (E.EXPIRED, "expired"),
        (E.CANCELLED, "expired"),
    ):
        await s.turno(futuro, estado=estado, cobro=cobro)

    cuerpo = await _senas(client, token)
    assert _ids(cuerpo) == [vencida, pendiente, rechazada]
    assert cuerpo["total"] == 3
    assert [r["payment_status"] for r in cuerpo["results"]] == [
        "pending",
        "pending",
        "rejected",
    ]
    # Los mismos campos en la busqueda de siempre, con la misma regla.
    todo = (await _buscar(client, token, page_size=100))["results"]
    assert len(todo) == 11
    for r in todo:
        es_sena = r["public_id"] in (vencida, pendiente, rechazada)
        assert r["deposit_pending"] is es_sena, r
        assert (r["deposit_channel"] is not None) is es_sena, r
        assert (r["deposit_expires_at"] is not None) is es_sena, r


@pytest.mark.asyncio
async def test_filtra_y_ordena_antes_de_paginar(
    client: AsyncClient, test_session: AsyncSession, test_engine: AsyncEngine
) -> None:
    """Cuatro senas enterradas entre 60 turnos: la primera pagina las trae."""
    token, s = await _tienda(client, test_session)
    plazos = iter([AHORA + timedelta(hours=h) for h in (30, 10, 20, 40)])
    senas: dict[datetime, str] = {}
    for indice in range(64):
        if indice % 16 == 8:
            vence = next(plazos)
            senas[vence] = await s.turno(vence)
        else:
            await s.turno(estado=AppointmentStatus.CONFIRMED, cobro=None)
    esperado = [senas[vence] for vence in sorted(senas)]

    with _Registro(test_engine) as sentencias:
        primera = await _senas(client, token, page_size=3)
    assert _ids(primera) == esperado[:3] and primera["total"] == 4
    # Un conteo y una pagina: el modo no suma sentencias (regla 12).
    assert len(_de_turnos(sentencias)) == 2, sentencias

    # Tambien por numero de pagina, con su cursor.
    segunda = await _senas(client, token, page=2, page_size=2, include_total="false")
    assert _ids(segunda) == esperado[2:]
    assert (segunda["total"], segunda["next_cursor"]) == (None, None)
    una = await _senas(client, token, page=2, page_size=1)
    sigue = await _senas(client, token, page_size=1, after=una["next_cursor"])
    assert _ids(sigue) == esperado[2:3]


async def sembrar_empates_y_nulos(s: Sembrador) -> list[str]:
    """Nueve senas: 2 con plazo propio, 3 empatadas y 4 sin vencimiento.

    Devuelve los ids en el orden del contrato.
    """
    empate = AHORA + timedelta(hours=6)
    nulos = [await s.turno(None) for _ in range(2)]
    ultima = await s.turno(AHORA + timedelta(hours=9))
    empatadas = [await s.turno(empate) for _ in range(3)]
    nulos += [await s.turno(None) for _ in range(2)]
    primera = await s.turno(AHORA - timedelta(hours=1))
    return [primera, *sorted(empatadas), ultima, *sorted(nulos)]


@pytest.mark.asyncio
async def test_el_cursor_recorre_empates_y_nulos_sin_repetir_ni_saltear(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    token, s = await _tienda(client, test_session)
    esperado = await sembrar_empates_y_nulos(s)
    completo = await _senas(client, token, page_size=100)
    assert _ids(completo) == esperado and completo["total"] == 9
    assert [r["deposit_expires_at"] for r in completo["results"][5:]] == [None] * 4
    # De a 1 cae en todos los bordes; de a 5, justo entre el ultimo plazo y el
    # primer nulo; de a 2 y 3, dentro del empate y del bloque de nulos.
    for tamano in (1, 2, 3, 5):
        paginas = await recorrer_senas(client, token, tamano)
        assert [i for pagina in paginas for i in pagina] == esperado, tamano
        assert all(len(pagina) == tamano for pagina in paginas[:-1])


@pytest.mark.asyncio
async def test_se_combina_con_los_filtros_de_siempre(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    token, s = await _tienda(client, test_session)
    beto = _usuario(s.store_id, UserRole.CLIENT, "beto-senas@test.com", "Beto")
    test_session.add(beto)
    await test_session.commit()
    vence = AHORA + timedelta(hours=4)
    de_ana = await s.turno(vence)
    de_beto = [
        await s.turno(vence + timedelta(hours=2), cliente=beto),
        await s.turno(vence + timedelta(hours=1), cliente=beto),
    ]
    await s.turno(cliente=beto, estado=AppointmentStatus.CONFIRMED, cobro=None)

    por_nombre = await _senas(client, token, client_name="beto", page_size=1)
    assert _ids(por_nombre) == de_beto[1:] and por_nombre["total"] == 2
    assert await recorrer_senas(client, token, 1, client_name="beto") == [
        [de_beto[1]],
        [de_beto[0]],
    ]
    assert _ids(await _senas(client, token, staff_id=s.staff_id))[0] == de_ana
    assert _ids(await _senas(client, token, staff_id="otro")) == []
    assert _ids(await _senas(client, token, statuses="confirmed")) == []
    lejos = (AHORA + timedelta(days=90)).date().isoformat()
    assert _ids(await _senas(client, token, from_date=lejos)) == []
    assert len(_ids(await _senas(client, token, to_date=lejos))) == 3


@pytest.mark.asyncio
async def test_cada_modo_rechaza_el_cursor_del_otro_y_los_rotos(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    token, s = await _tienda(client, test_session)
    for vence in (AHORA, None, None):
        await s.turno(vence)
    con_plazo = (await _senas(client, token, page_size=1))["next_cursor"]
    sin_plazo = (await _senas(client, token, page_size=2))["next_cursor"]
    de_siempre = (await _buscar(client, token, page_size=1))["next_cursor"]
    assert con_plazo and sin_plazo and de_siempre

    crudo = base64.urlsafe_b64decode(con_plazo + "=" * (-len(con_plazo) % 4)).decode()
    prefijo, _, row_id = crudo.split("|")

    def armar(*partes: str) -> str:
        return base64.urlsafe_b64encode("|".join(partes).encode()).decode()

    assert armar(prefijo, "", row_id).rstrip("=") != con_plazo
    senas_rotas = [
        de_siempre,
        encode_cursor(AHORA, row_id),
        "no-es-un-cursor",
        "x" * 500,
        *DESBORDES,
        armar(prefijo, "2027-01-02T13:00:00", row_id),  # sin zona
        armar(prefijo, "0001-01-01T00:00:00+14:00", row_id),  # desborda en UTC
        armar(prefijo, "null", row_id),
        armar(prefijo, "", "a b"),
        armar(prefijo, ""),
        armar("", "", row_id),
    ]
    casos: list[tuple[dict[str, Any], str]] = [
        *(({"pending_deposits": "true"}, c) for c in senas_rotas),
        ({"pending_deposits": "true", "page": 2}, con_plazo),
        ({}, con_plazo),
        ({}, sin_plazo),
        ({"pending_deposits": "false"}, con_plazo),
    ]
    for params, cursor in casos:
        res = await client.get(
            "/appointments/search",
            params={**params, "after": cursor},
            headers=auth_headers(token),
        )
        assert res.status_code == 422, (params, cursor, res.text)


async def _entrar(client: AsyncClient, email: str) -> str:
    login = await client.post(
        "/auth/login", json={"email": email, "password": "Password123!"}
    )
    assert login.status_code == 200, login.text
    return str(login.json()["access_token"])


@pytest.mark.asyncio
async def test_la_recepcion_no_usa_el_modo_y_no_ve_los_campos(
    client: AsyncClient, test_session: AsyncSession, test_engine: AsyncEngine
) -> None:
    _, s = await _tienda(client, test_session)
    await s.turno(AHORA + timedelta(hours=1))
    for rol, email in (
        (UserRole.RECEPTIONIST, "recep-senas@test.com"),
        (UserRole.STAFF, "prof-senas@test.com"),
    ):
        test_session.add(_usuario(s.store_id, rol, email, "Persona"))
    await test_session.commit()
    recepcion = await _entrar(client, "recep-senas@test.com")

    # El permiso va antes que el cursor y que cualquier lectura de turnos.
    for params in ({}, {"after": "%%%"}):
        with _Registro(test_engine) as sentencias:
            res = await client.get(
                "/appointments/search",
                params={"pending_deposits": "true", **params},
                headers=auth_headers(recepcion),
            )
        assert res.status_code == 403, res.text
        assert "PERMISSION_DENIED" in res.text
        assert _de_turnos(sentencias) == []
    (fila,) = (await _buscar(client, recepcion))["results"]
    assert [fila[campo] for campo in CAMPOS] == [None, None, None]

    profesional = await _entrar(client, "prof-senas@test.com")
    assert (await _senas(client, profesional))["total"] == 1
    anonimo = await client.get(
        "/appointments/search", params={"pending_deposits": "true"}
    )
    assert anonimo.status_code == 401, anonimo.text


@pytest.mark.asyncio
async def test_las_senas_de_otra_tienda_no_aparecen(
    client: AsyncClient, test_session: AsyncSession
) -> None:
    token_a, a = await _tienda(client, test_session, "senas-a")
    token_b, b = await _tienda(client, test_session, "senas-b")
    plazos = [AHORA + timedelta(hours=h) for h in (1, 2, 3)]
    de_a = [await a.turno(vence) for vence in plazos]
    de_b = [await b.turno(vence) for vence in plazos]
    assert await recorrer_senas(client, token_a, 2) == [de_a[:2], de_a[2:]]
    assert _ids(await _senas(client, token_b)) == de_b
    # El cursor de otra tienda no abre sus filas.
    ajeno = (await _senas(client, token_b, page_size=1))["next_cursor"]
    assert set(_ids(await _senas(client, token_a, after=ajeno))) <= set(de_a)


@pytest.mark.asyncio
async def test_sin_el_modo_la_busqueda_no_cambia(
    client: AsyncClient, test_session: AsyncSession, test_engine: AsyncEngine
) -> None:
    token, s = await _tienda(client, test_session)
    creados = []
    for indice in range(5):
        confirmado = indice % 2 == 0
        creados.append(
            await s.turno(
                None if confirmado else AHORA + timedelta(hours=indice),
                estado=AppointmentStatus.CONFIRMED
                if confirmado
                else AppointmentStatus.PENDING_PAYMENT,
                cobro=None if confirmado else "pending",
            )
        )
    with _Registro(test_engine) as sentencias:
        omitido = await _buscar(client, token, page_size=2)
    conteo, pagina = _de_turnos(sentencias)
    assert "expires_at" not in conteo and "payments" not in conteo, conteo
    assert pagina.endswith(
        "order by appointments.starts_at desc, appointments.id desc"
    ), pagina
    assert omitido == await _buscar(
        client, token, page_size=2, pending_deposits="false"
    )
    # El turno mas lejano primero, y el cursor de siempre, ``(starts_at, id)``.
    assert _ids(omitido) == creados[:2] and omitido["total"] == 5
    ultimo = omitido["results"][-1]
    assert omitido["next_cursor"] == encode_cursor(
        datetime.fromisoformat(ultimo["starts_at"]), ultimo["public_id"]
    )
    resto = await _buscar(client, token, after=omitido["next_cursor"])
    assert _ids(resto) == creados[2:]
