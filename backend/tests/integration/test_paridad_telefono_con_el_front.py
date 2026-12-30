"""El alta manual decide si un telefono es de una ficha con la misma regla que
el servidor (#401, 2026-12-29).

Sintoma: el front reusaba la lectura de WhatsApp. Ofrecia "Es otro cliente"
para una ficha con puntos que el servidor reusaba, y daba por el mismo cliente
a un numero con un codigo de area que no existe, que el servidor cargaba como
nuevo. Los casos viven en ``panelPhone.cases.json``, que lee tambien
``panelPhone.test.ts``: si cambia la regla, cambian los dos lados.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from core.panel_phone import AREA_CODES, panel_phone_key
from core.security import hash_password
from core.validation import normalize_client_phone
from modules.stores.model import Store
from modules.users.model import User, UserRole
from modules.users.repository import (
    UserRepository,
    client_phone_text,
    clients_with_phone,
)

_UTILS = Path(__file__).resolve().parents[3] / "frontend" / "src" / "shared" / "utils"


def _json(nombre: str) -> Any:
    return json.loads((_UTILS / nombre).read_text(encoding="utf-8"))


CASOS = _json("panelPhone.cases.json")


def test_los_codigos_de_area_son_los_mismos() -> None:
    assert set(" ".join(_json("panelPhone.areaCodes.json")).split()) == AREA_CODES


@pytest.mark.asyncio
@pytest.mark.parametrize("caso", CASOS["identidad"], ids=lambda caso: caso["caso"])
async def test_misma_identidad(
    test_session: AsyncSession, caso: dict[str, Any]
) -> None:
    store = Store(name="Paridad", slug="paridad-telefono")
    test_session.add(store)
    await test_session.flush()
    test_session.add(
        User(
            email="ficha@example.com",
            hashed_password=hash_password("x-no-login-123"),
            full_name="Ana Real",
            phone=caso["stored"],
            role=UserRole.CLIENT,
            store_id=store.id,
        )
    )
    await test_session.flush()

    tipeado = normalize_client_phone(caso["typed"])
    fichas = await clients_with_phone(test_session, store.id, tipeado)

    assert bool(fichas) is caso["same"]
    if caso["same"]:
        # 2026-12-30: con la lista recortada, el panel pregunta por el numero
        # entero para saber si falta esa ficha: tiene que ver la que usa el alta.
        vistas = await UserRepository(test_session).get_all(
            store.id, only_active=False, role=UserRole.CLIENT.value, q=tipeado
        )
        assert fichas == vistas


@pytest.mark.parametrize("caso", CASOS["ficha"], ids=lambda caso: caso["caso"])
def test_ficha_que_se_puede_elegir(caso: dict[str, Any]) -> None:
    """Con esos digitos el alta acepta la ficha elegida; sin ellos no hay un
    telefono que mandar que coincida con el suyo."""
    texto = client_phone_text(caso["stored"])
    if caso["digits"] is None:
        assert not (texto.isdigit() and 6 <= len(texto) <= 15)
    else:
        enviado = normalize_client_phone(caso["digits"])
        assert panel_phone_key(texto) == panel_phone_key(enviado)
