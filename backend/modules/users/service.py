"""Alta, edicion y baja de usuarios del panel: dueno de la transaccion.

Hasta el 2026-09-17 (B3-06) ``UserRepository`` commiteaba por su cuenta y no
estaba en la lista de deuda declarada de CLAUDE.md. Ahora el repositorio solo
hace ``flush`` y este service, como ``appointments``, cierra la transaccion.

Ni en el alta ni en la edicion se traduce el ``IntegrityError``: sube al
handler global de ``main.py``, que responde 409 neutro (regla 20). Antes el
alta salia 400 "Ya existe un usuario con ese email" aunque la restriccion
violada fuera otra -el telefono unico de cliente por tienda-, o sea una causa
falsa (B3-12, 2026-09-18); la edicion se quedo con un 400 de mensaje neutro
pero codigo equivocado hasta AUD2-B3-10 (2026-09-20).
"""

from __future__ import annotations

import re
from http import HTTPStatus
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import AppException
from modules.users.model import User, UserRole
from modules.users.repository import (
    UserRepository,
    _valor_de_rol,
    clients_with_phone,
)


class UserService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = UserRepository(db)

    async def create(self, data: dict[str, Any], store_id: str | None) -> User:
        if store_id and _valor_de_rol(data.get("role")) == UserRole.CLIENT.value:
            await self._reject_taken_phone(store_id, data.get("phone"))
        try:
            user = await self.repo.create(data, store_id)
            await self.db.commit()
        except IntegrityError:
            # Rollback para dejar la sesion sana y re-raise: el handler global
            # responde 409 neutro sin nombrar la columna en conflicto.
            await self.db.rollback()
            raise
        await self.db.refresh(user)
        return user

    async def update(self, user: User, data: dict[str, Any]) -> User:
        rol_anterior = _valor_de_rol(user.role)
        rol = _valor_de_rol(data.get("role")) or rol_anterior
        telefono = data["phone"] if "phone" in data else user.phone
        # Solo si cambia: con dos fichas repetidas de antes, editar el nombre de
        # una tiene que seguir andando.
        if (
            user.store_id
            and rol == UserRole.CLIENT.value
            and (telefono != user.phone or rol != rol_anterior)
        ):
            await self._reject_taken_phone(
                user.store_id, telefono, exclude_id=str(user.id)
            )
        try:
            updated = await self.repo.update(user, data)
            await self.db.commit()
        except IntegrityError:
            # Misma decision que el alta (AUD2-B3-10): rollback y re-raise. El
            # 400 anterior tenia mensaje neutro pero codigo equivocado; chocar
            # con uq_users_client_phone_per_store o con el email unico
            # (uq_users_client_email_per_store / uq_users_email_non_client) es
            # un conflicto, no un error de la solicitud, y el front no lo podia
            # distinguir de una validacion.
            await self.db.rollback()
            raise
        await self.db.refresh(updated)
        return updated

    async def _reject_taken_phone(
        self, store_id: str, phone: str | None, *, exclude_id: str | None = None
    ) -> None:
        """Otro cliente de la tienda ya tiene ese telefono, quiza con otro
        formato. El lock que toma la busqueda queda hasta el commit: sin esto,
        Usuarios y el alta de un turno a la vez dejaban dos fichas."""
        # Sin cualquier simbolo, tambien los que el alta de turnos no acepta
        # ("011.15.5555.0001"): asi se compara lo guardado.
        digits = re.sub(r"[^0-9]", "", phone or "")
        if not digits:
            return
        if await clients_with_phone(self.db, store_id, digits, exclude_id=exclude_id):
            raise AppException(
                message="Ya hay un cliente con ese teléfono.",
                http_status=HTTPStatus.CONFLICT,
                error_code="RESOURCE_CONFLICT",
            )

    async def soft_delete(self, user: User) -> None:
        await self.repo.soft_delete(user)
        await self.db.commit()
