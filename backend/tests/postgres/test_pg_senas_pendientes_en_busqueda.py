"""Senas pendientes en la busqueda (issue #405), contra Postgres real.

2027-01-01. La suite de SQLite fija el contrato
(``tests/integration/test_senas_pendientes_en_busqueda.py``); aca va lo que
SQLite no prueba: el lugar de los ``null`` y la comparacion de ``timestamptz``
con microsegundos en el cursor, el desempate por id con la intercalacion de la
base, y que la RLS sostiene el aislamiento aunque el filtro de tienda apunte a
otra (en SQLite no hay RLS).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.database import _apply_tenant_context, set_tenant_context
from modules.appointments.repository import AppointmentRepository
from modules.appointments.schemas import AppointmentFilterParams
from modules.services.model import Service
from modules.users.model import UserRole
from tests.integration.test_feature_flags_finance_and_public_privacy import (
    create_service,
    create_staff,
)
from tests.integration.test_senas_pendientes_en_busqueda import (
    AHORA,
    Sembrador,
    _senas,
    _usuario,
    recorrer_senas,
    sembrar_empates_y_nulos,
)
from tests.postgres.conftest import register_and_login

pytestmark = pytest.mark.postgres


async def _tienda(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    session: AsyncSession,
    slug: str,
) -> tuple[str, Sembrador]:
    """Token de la tienda y su sembrador; deja ``session`` con bypass."""
    store, token = await register_and_login(
        client, sessions, slug=slug, email=f"{slug}@demo.com"
    )
    servicio = await create_service(client, token)
    staff = await create_staff(client, token, servicio, email=f"pro-{slug}@demo.com")
    set_tenant_context(None, True)
    await _apply_tenant_context(session)
    servicio_id = (
        await session.execute(select(Service.id).where(Service.public_id == servicio))
    ).scalar_one()
    ana = _usuario(store, UserRole.CLIENT, f"ana-{slug}@demo.com", "Ana")
    session.add(ana)
    await session.commit()
    return token, Sembrador(session, store, staff, servicio_id, ana)


@pytest.mark.asyncio
async def test_el_cursor_recorre_empates_y_nulos_en_postgres(
    client: AsyncClient, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with app_sessions() as session:
        try:
            token, s = await _tienda(client, app_sessions, session, "pg-senas")
            esperado = await sembrar_empates_y_nulos(s)
        finally:
            set_tenant_context(None, False)

    completo = await _senas(client, token, page_size=100)
    assert [r["public_id"] for r in completo["results"]] == esperado
    assert completo["total"] == 9
    plazos = [r["deposit_expires_at"] for r in completo["results"]]
    assert plazos[5:] == [None] * 4
    # El instante guardado, con zona y sin perder los microsegundos.
    assert [datetime.fromisoformat(plazo) for plazo in plazos[:5]] == [
        AHORA + timedelta(hours=horas) for horas in (-1, 6, 6, 6, 9)
    ]
    for tamano in (1, 2, 3, 5):
        paginas = await recorrer_senas(client, token, tamano)
        assert [i for pagina in paginas for i in pagina] == esperado, tamano


@pytest.mark.asyncio
async def test_la_rls_aisla_las_senas_aunque_el_filtro_apunte_a_otra_tienda(
    client: AsyncClient, app_sessions: async_sessionmaker[AsyncSession]
) -> None:
    async with app_sessions() as session:
        try:
            token_a, a = await _tienda(client, app_sessions, session, "pg-senas-a")
            de_a = [await a.turno(AHORA + timedelta(hours=h)) for h in (1, 2, 3)]
            token_b, b = await _tienda(client, app_sessions, session, "pg-senas-b")
            de_b = [await b.turno(AHORA + timedelta(hours=1))]
        finally:
            set_tenant_context(None, False)

    assert await recorrer_senas(client, token_a, 2) == [de_a[:2], de_a[2:]]
    assert await recorrer_senas(client, token_b, 2) == [de_b]

    # Contexto de la tienda A, filtro explicito de la B: lo corta la RLS.
    filtros = AppointmentFilterParams.model_validate({"pending_deposits": True})
    async with app_sessions() as session:
        try:
            set_tenant_context(a.store_id, False)
            await _apply_tenant_context(session)
            repo = AppointmentRepository(session)
            ajena = await repo.search_appointments(filtros, b.store_id)
            propia = await repo.search_appointments(filtros, a.store_id)
        finally:
            set_tenant_context(None, False)
    assert (ajena.total, ajena.rows) == (0, [])
    assert [fila[0].public_id for fila in propia.rows] == de_a
