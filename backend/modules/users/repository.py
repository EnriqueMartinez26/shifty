"""Consultas y escrituras de usuarios del panel. Sin commit: lo hace UserService."""

import re
from typing import Any, cast

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from core.panel_phone import panel_phone_forms, panel_phone_key
from core.security import hash_password_async
from core.validation import normalize_client_phone
from infrastructure.persistence.patch import apply_patch
from modules.auth.service import normalize_email, revoke_sessions_for_user
from modules.users.model import User, UserRole


def _valor_de_rol(dato: object) -> str | None:
    """El rol como cadena, venga como ``UserRole`` o como ``str`` de la base.

    Misma lectura que ``core.roles``: la columna es ``String`` y el payload
    puede traer el enum, asi que la comparacion se hace sobre el valor.
    """
    return None if dato is None else str(getattr(dato, "value", dato))


_LIKE_ESCAPE = "\\"
_PHONE_SEPARATORS = re.compile(r"[\s\-\(\)\+]")
# Lo que puede separar los digitos de un mismo telefono: lo que se tipea y lo que
# viene en un numero pegado (espacios y guiones "duros", marcas de direccion
# invisibles). La barra, la coma y el numeral no estan: separan dos telefonos o
# un interno. ``replace`` anda igual en Postgres y SQLite.
_SQL_PHONE_SEPARATORS = (
    *(" ", "-", "(", ")", "+", ".", "\t", "\u00a0", "\u202f"),
    *("\u2010", "\u2011", "\u2013", "\u2014"),
    *("\u200e", "\u202a", "\u202c", "\u2066", "\u2069"),
)
# E.164: con mas digitos hay mas de un numero.
_MAX_PHONE_DIGITS = 15
# Primer entero del advisory lock del telefono de un cliente. Los otros: 7001
# (jobs de pagos) y 0x5348 (billing); los de un solo argumento (fiado) viven en
# otro espacio.
_CLIENT_PHONE_LOCK_NAMESPACE = 7002


def phone_digits(column: Any) -> ColumnElement[str]:
    """El telefono guardado sin separadores, para comparar digitos.

    Hay fichas cargadas desde Usuarios con el telefono como se tipeo. No es
    condicion de indice: usarlo SIEMPRE junto a ``users.store_id``. Que numeros
    son el mismo lo dice ``core.panel_phone``.
    """
    for separator in _SQL_PHONE_SEPARATORS:
        column = func.replace(column, separator, "")
    return cast(ColumnElement[str], column)


async def clients_with_phone(
    db: AsyncSession, store_id: str, phone: str, *, exclude_id: str | None = None
) -> list[User]:
    """Fichas de cliente de la tienda con ese telefono (``core.panel_phone``);
    a lo sumo 2: alcanza para saber si hay una o es ambiguo.

    Primero toma el lock de (tienda, telefono), hasta el commit o el rollback:
    quien despues crea o edita la ficha no compite con otra alta del PANEL,
    aunque el numero venga con otro formato. El lock va en su propia sentencia;
    dentro del SELECT, la foto de los datos seria anterior a la espera. Se toma
    ANTES que el de la ficha y el del profesional. En SQLite (tests) no hay lock.

    El portal y la lista de espera crean clientes sin este lock: contra ellos
    queda ``uq_users_client_phone_per_store``, que compara el texto guardado.
    """
    if db.bind and db.bind.dialect.name == "postgresql":
        await db.execute(
            text("SELECT pg_advisory_xact_lock(:namespace, hashtext(:clave))"),
            {
                "namespace": _CLIENT_PHONE_LOCK_NAMESPACE,
                "clave": f"{store_id}:{panel_phone_key(phone)}",
            },
        )
    # Sin ORDER BY: con LIMIT, Postgres recorria la clave primaria (todas las
    # tiendas) en vez del indice de la tienda.
    query = (
        select(User)
        .where(
            User.store_id == store_id,
            User.role == UserRole.CLIENT,
            phone_digits(User.phone).in_(panel_phone_forms(phone)),
        )
        .limit(2)
    )
    if exclude_id is not None:
        query = query.where(User.id != exclude_id)
    return list((await db.execute(query)).scalars().all())


def client_phone_text(phone: str) -> str:
    """Como se guarda el telefono de un cliente: solo digitos, como el alta de
    turnos. Lo que no es claramente UN telefono (letras, dos numeros, un
    interno, muy corto) queda como vino: este endpoint nunca lo rechazo."""
    digits = "".join(phone.split())
    for separator in _SQL_PHONE_SEPARATORS:
        digits = digits.replace(separator, "")
    try:
        digits = normalize_client_phone(digits)
    except ValueError:
        return phone
    return digits if len(digits) <= _MAX_PHONE_DIGITS else phone


def _like_contains(texto: str) -> str:
    """``%texto%`` con los comodines de LIKE del texto como literales."""
    escapado = (
        texto.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", _LIKE_ESCAPE + "%")
        .replace("_", _LIKE_ESCAPE + "_")
    )
    return f"%{escapado}%"


def user_search_condition(q: str, *, by_phone: bool = True) -> ColumnElement[bool]:
    """Nombre que contiene ``q`` (sin distinguir mayusculas) o, si ``q`` es un
    telefono (digitos y separadores, 2 o mas digitos), telefono que contiene
    esos digitos (FF-20, F4-03) o es el mismo celular escrito de otra forma.

    ``ILIKE`` no es leakproof: bajo RLS nunca es condicion de indice. La
    consulta queda acotada por ``users.store_id`` (igualdad leakproof sobre
    ``ix_users_store_id``) y el filtro recorre solo las filas de la tienda;
    lo fija ``tests/postgres/test_pg_busqueda_de_clientes.py``.

    ``by_phone=False``: solo por nombre. Lo usa el buscador del fiado para
    el profesional, que ve el telefono enmascarado (decision de Mateo,
    2026-09-25): con digitos reconstruia el numero de a uno.
    """
    patron = _like_contains(q)
    nombre_completo = (
        func.coalesce(User.first_name, "") + " " + func.coalesce(User.last_name, "")
    )
    condiciones = [
        User.first_name.ilike(patron, escape=_LIKE_ESCAPE),
        User.last_name.ilike(patron, escape=_LIKE_ESCAPE),
        nombre_completo.ilike(patron, escape=_LIKE_ESCAPE),
    ]
    digitos = _PHONE_SEPARATORS.sub("", q)
    if by_phone and len(digitos) >= 2 and digitos.isdigit():
        guardado = phone_digits(User.phone)
        condiciones.append(guardado.like(f"%{digitos}%"))
        formas = panel_phone_forms(digitos)
        if len(formas) > 1:
            condiciones.append(guardado.in_(formas))
    return or_(*condiciones)


class UserRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(self, data: dict[str, Any], store_id: str | None) -> User:
        """Alta sin commit (lo hace UserService)."""
        if store_id is None:
            raise ValueError("No se pudo determinar el store del administrador")

        payload = data.copy()
        password = payload.pop("password")
        first_name = payload.get("first_name") or ""
        last_name = payload.get("last_name") or ""
        # El login busca por igualdad sobre el email normalizado (F1-12): sin
        # normalizar, "X@a.com" y "x@a.com" convivian como dos filas y el login
        # de ambas pasaba a 500 (MultipleResultsFound). Con el email en
        # minusculas el duplicado choca con el indice unico y sale como 409
        # neutro; ck_users_email_lower rechaza en la base a cualquier camino
        # que se olvide de normalizar.
        payload["email"] = normalize_email(str(payload["email"]))
        if payload.get("phone") and (
            _valor_de_rol(payload.get("role")) == UserRole.CLIENT.value
        ):
            payload["phone"] = client_phone_text(payload["phone"])

        new_user = User(
            **payload,
            hashed_password=await hash_password_async(password),
            store_id=store_id,
            full_name=f"{first_name} {last_name}".strip(),
        )
        self.db.add(new_user)
        await self.db.flush()
        return new_user

    async def get_all(
        self,
        store_id: str,
        only_active: bool = True,
        email: str | None = None,
        role: str | None = None,
        limit: int = 200,
        offset: int = 0,
        include_global_admins: bool = False,
        q: str | None = None,
        q_by_phone: bool = True,
    ) -> list[User]:
        query = select(User).where(
            User.store_id == store_id,
        )
        if not include_global_admins:
            # Para el panel de una tienda la cuenta del superadmin no existe
            # aunque su store_id sea esta tienda (S-15, reglas 14 y 16).
            query = query.where(User.is_global_admin.is_(False))
        if only_active:
            query = query.where(User.is_active.is_(True))
        if email:
            query = query.where(User.email == email)
        if role:
            query = query.where(User.role == role)
        if q:
            query = query.where(user_search_condition(q, by_phone=q_by_phone))

        # Cota: la tabla crece con cada reserva publica (un User CLIENT por
        # cliente nuevo), asi que un listado sin techo escalaba mal. El default
        # de 200 preserva el contrato actual para tiendas chicas. Sin
        # desempate, dos altas del mismo instante no tienen orden definido y
        # el OFFSET repetia o salteaba filas entre paginas: el id (ULID)
        # desempata, como en services/repository.py.
        query = (
            query.order_by(User.created_at.desc(), User.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def get_by_public_id(
        self, public_id: str, store_id: str, *, include_global_admins: bool = False
    ) -> User | None:
        query = select(User).where(
            User.id == public_id,
            User.store_id == store_id,
        )
        if not include_global_admins:
            # Por defecto oculto: quien no lo pide explicitamente (el panel de
            # un admin de tienda, el fiado) no puede ver ni tocar la cuenta
            # global (S-15). Solo el superadmin la incluye.
            query = query.where(User.is_global_admin.is_(False))
        result = await self.db.execute(query)
        return result.scalar_one_or_none()

    async def update(self, user: User, data: dict[str, Any]) -> User:
        """Edicion sin commit (lo hace UserService)."""
        payload = data.copy()
        password = payload.pop("password", None)
        # El rol vigente ANTES del patch: el formulario del panel reenvia el
        # ``role`` actual en cada edicion, asi que "vino un rol" no significa
        # "cambio el rol" (AUD2-B3-09).
        rol_pedido = _valor_de_rol(payload.get("role"))
        rol_anterior = _valor_de_rol(user.role)

        # Solo un telefono que cambia: el formulario reenvia el guardado, y
        # normalizarlo ahi chocaba con otra ficha al editar solo el nombre.
        telefono = payload.get("phone")
        if (
            telefono
            and telefono != user.phone
            and (rol_pedido or rol_anterior) == UserRole.CLIENT.value
        ):
            payload["phone"] = client_phone_text(telefono)

        # El router manda solo lo que vino (``exclude_unset``) y ``apply_patch``
        # distingue "vino null" de "no vino": un null borra si la columna admite
        # NULL (telefono, nombre) y se ignora si es NOT NULL (rol, estado). Con
        # el patron viejo -- ``if value is not None`` -- no se podia borrar el
        # telefono de un usuario desde el panel (AUD2-B3-08).
        apply_patch(user, payload)

        if "first_name" in payload or "last_name" in payload:
            user.full_name = f"{user.first_name or ''} {user.last_name or ''}".strip()

        if password:
            user.hashed_password = await hash_password_async(password)

        # Una desactivacion, un cambio de rol o una clave impuesta por el admin
        # deben cortar las sesiones vivas: sin esto, los refresh tokens del
        # usuario siguen operando 30 dias con los permisos viejos (regla 15).
        # Reenviar el MISMO rol no es un cambio y no revoca nada: la misma
        # lectura que ya hacian ``assert_can_grant_role`` (con ``current``) y
        # ``assert_can_change_access`` en ``core/roles.py``.
        cambio_de_rol = rol_pedido is not None and rol_pedido != rol_anterior
        if payload.get("is_active") is False or cambio_de_rol or password:
            await revoke_sessions_for_user(self.db, user.id)

        await self.db.flush()
        return user

    async def soft_delete(self, user: User) -> None:
        """Baja sin commit (lo hace UserService)."""
        user.is_active = False
        user.password_reset_token_hash = None
        user.password_reset_expires_at = None
        # La baja revoca las sesiones: si el usuario se reactiva mas adelante,
        # sus refresh tokens viejos no deben revivir con el.
        await revoke_sessions_for_user(self.db, user.id)
        await self.db.flush()
