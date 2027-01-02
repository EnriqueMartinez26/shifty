from __future__ import annotations

import asyncio
import errno
import re
import smtplib
import socket
import ssl
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Callable, cast
from uuid import uuid4

import structlog
from celery.exceptions import SoftTimeLimitExceeded

from core.celery_app import celery_app
from core.enqueue import enqueue
from core.mail_budget import (
    MailPriority,
    current_mail_context,
    current_mail_pre_data_retry,
    finish_mail,
    mail_delivery_context,
    reserve_mail,
)
from core.worker_loop import run_in_worker_loop
from core.config import settings
from core.crypto import decrypt_secret
from core.utils import ARGENTINA_TZ, format_ars
from modules.services.addons import lines_from_snapshot
from modules.services.selection import services_label
from core.database import (
    AsyncSessionFactory,
    _apply_tenant_context,
    set_tenant_context,
)
from core.observability import report_mail_failure
from modules.notifications.reminders import (
    STAGE_2H,
    STAGE_24H,
    ReminderStage,
    due_stages,
)

logger = structlog.get_logger()

# B4-02 (2026-09-17): el lote tiene un tope de filas y un presupuesto de
# tiempo. Cada etapa y su email.send se guardan juntos en SQL antes de marcar
# el recordatorio programado. El SMTP lo procesa el despachador del outbox:
# un reinicio entre la programacion y el envio deja la fila pendiente para el
# siguiente tick. Las filas que no entran al presupuesto siguen con la marca
# en NULL y vuelven a salir en la corrida siguiente.
#
# S-06 (2026-09-18): el resultado decia ``deferred`` y contaba solo las filas
# TRAIDAS que el presupuesto no alcanzo a revisar; lo que quedaba afuera del
# tope (o bloqueado por otra corrida, SKIP LOCKED) no aparecia. Saberlo exige
# otra consulta, asi que el numero se llama por lo que es: ``unexamined``
# (filas del lote sin revisar) y ``batch_full`` avisa que el lote vino lleno
# y puede haber mas turnos pendientes afuera del tope.
REMINDER_BATCH_LIMIT = 200
REMINDER_TIME_BUDGET_SECONDS = 90


def _mask_email(email: str | None) -> str:
    """Enmascara el email para no dejar PII de clientes en los logs."""
    if not email or "@" not in email:
        return "***"
    nombre, dominio = email.split("@", 1)
    visible = nombre[0] if nombre else ""
    return f"{visible}***@{dominio}"


# Direcciones dentro de un texto libre (p. ej. el ``str`` de
# ``SMTPRecipientsRefused``, que repite el destinatario rechazado). Cualquier
# token sin espacios ni ``<>"'`` a cada lado del ``@``: toma locales no ASCII
# y direcciones entre comillas; peca por tapar de mas, nunca de menos.
_EMAIL_IN_TEXT = re.compile(r"[^\s<>\"']+@[^\s<>\"']+")
# Telefonos dentro de un texto libre (Twilio repite el ``To`` en su error):
# 8 o mas digitos, con separadores habituales entre medio.
_PHONE_IN_TEXT = re.compile(r"\+?\d(?:[\s\-().]?\d){7,}")


def _mask_emails_in_text(text: str) -> str:
    """Enmascara cada direccion de un mensaje de error antes de loguearlo."""
    return _EMAIL_IN_TEXT.sub(lambda match: _mask_email(match.group(0)), text)


def _mask_phone(phone: str) -> str:
    """Deja solo los ultimos 4 digitos."""
    digits = re.sub(r"\D", "", phone)
    return f"***{digits[-4:]}"


def _mask_phones_in_text(text: str) -> str:
    """Enmascara cada telefono de un mensaje de error antes de loguearlo."""
    return _PHONE_IN_TEXT.sub(lambda match: _mask_phone(match.group(0)), text)


def _safe_error(exc: BaseException) -> str:
    """Texto de una excepcion ajena, listo para el log.

    AUD2-B4-08 (2026-09-20): tres logs volcaban ``str(exc)`` crudo. En el
    camino feliz esas excepciones eran siempre ``RuntimeError("SMTP send
    failed")``, asi que no filtraban nada: la garantia dependia de que
    ninguna excepcion con datos llegara ahi, no de una guarda. Ahora la
    guarda existe y tapa direcciones y telefonos, como el sink.
    """
    return _mask_emails_in_text(_mask_phones_in_text(str(exc)))


def _header_safe(value: str) -> str:
    """Colapsa CR/LF/TAB a espacio: el Subject interpola nombres de servicio/
    tienda controlados por el usuario, y un CRLF ahi inyecta cabeceras (Bcc,
    asunto multiple). Se sanea en el sink para cubrir todos los callers."""
    return " ".join(value.split()) if value else value


# Separadores de una lista y especiales de RFC 5322 que no van en una direccion
# simple de ``Reply-To``.
_REPLY_TO_FORBIDDEN = frozenset(' ,;<>"()[]\\')


def _reply_to_header(value: str | None) -> str | None:
    """La direccion para ``Reply-To``, o None si no va la cabecera (#283).

    Una sola direccion entregable: el valor ya llega validado por
    ``StoreUpdate``, pero el sink no confia en eso. Saneado como el Subject,
    una direccion con espacios o comas (un CRLF colapsado, una lista) no va.

    Solo ASCII y sin los especiales de RFC 5322 (verificacion, 2026-11-03):
    con un dominio Unicode ``email`` escribia un encoded-word DENTRO de la
    direccion (RFC 2047 en lugar del dominio) y la respuesta no
    llegaba; un ``<`` o una comilla sueltos cambian lo que lee el cliente.
    """
    limpio = _header_safe(value or "")
    if (
        not limpio
        or not limpio.isascii()
        or any(sep in limpio for sep in _REPLY_TO_FORBIDDEN)
        or parseaddr(limpio)[1] != limpio
    ):
        return None
    return limpio if is_deliverable_email(limpio) else None


def _build_message(
    to: str, subject: str, body: str, reply_to: str | None = None
) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = _header_safe(subject)
    message["From"] = settings.EMAILS_FROM_EMAIL
    message["To"] = _header_safe(to)
    responder_a = _reply_to_header(reply_to)
    if responder_a:
        message["Reply-To"] = responder_a
    message.set_content(body)
    return message


# El servidor respondio con un error (destinatario rechazado, 5xx al DATA): la
# conversacion sigue coherente y la conexion se puede seguir usando.
_SMTP_REPLIES: tuple[type[Exception], ...] = (
    smtplib.SMTPRecipientsRefused,
    smtplib.SMTPResponseException,
)


def _is_retryable_pre_data_error(exc: Exception) -> bool:
    """Only transient SMTP/network failures before DATA can reuse a delivery ID."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [code for code, _response in exc.recipients.values()]
        return bool(codes) and all(400 <= code < 500 for code in codes)
    if isinstance(exc, smtplib.SMTPResponseException):
        return 400 <= exc.smtp_code < 500
    if isinstance(exc, socket.gaierror):
        return exc.errno == socket.EAI_AGAIN
    if isinstance(exc, OSError) and exc.errno in {
        errno.ENETUNREACH,
        errno.EHOSTUNREACH,
    }:
        return True
    return isinstance(
        exc,
        (ConnectionError, TimeoutError, smtplib.SMTPServerDisconnected),
    )


class SmtpSession:
    """Una conexion SMTP (conexion + STARTTLS + LOGIN) para varios envios.

    B4-08 (2026-09-18): ``_send_email`` abria conexion, STARTTLS y LOGIN por
    cada mensaje. El dispatcher reutiliza una sesion SMTP a lo largo del lote
    de outbox para evitar N handshakes en serie contra el time limit de Celery.

    La conexion se abre en el primer envio, no al entrar: un lote sin mails
    no toca el SMTP, y el cierre nunca ocurre con el lote de la base sin
    commitear.

    Revision V-diff (2026-09-18): una conexion YA USADA se sondea con ``NOOP``
    antes de cada envio; si esta muerta se descarta y se abre otra. Un error
    ambiguo durante DATA no se reintenta: smtplib puede esperar el ``250``
    despues de que el servidor acepto el mensaje. Solo un fallo positivo antes
    de DATA queda habilitado para el reintento acotado del dispatcher; los
    demas reclamos permanecen terminales.
    """

    def __init__(self) -> None:
        self._smtp: smtplib.SMTP | None = None
        self.last_budget_decision: str | None = None
        self.last_budget_retry_at: datetime | None = None
        self.last_delivery_attempted = False
        self.last_delivery_retryable = False
        self.last_delivery_ambiguous = False
        self._last_pre_data_failure = False

    def _reset_attempt_state(self) -> None:
        self.last_budget_decision = None
        self.last_budget_retry_at = None
        self.last_delivery_attempted = False
        self.last_delivery_retryable = False
        self.last_delivery_ambiguous = False
        self._last_pre_data_failure = False

    def _connect(self) -> smtplib.SMTP:
        smtp = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=10)
        try:
            # PV-06: sin contexto smtplib cifra pero no verifica certificado
            # ni hostname; cualquiera en el camino leia mails y la clave SMTP.
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(settings.SMTP_USER, settings.SMTP_PASS)
        except Exception:
            smtp.close()
            raise
        return smtp

    def _discard(self) -> None:
        smtp, self._smtp = self._smtp, None
        if smtp is not None:
            try:
                smtp.close()
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                pass

    def _probe(self) -> None:
        """Descarta la conexion reusada si no responde al NOOP."""
        if self._smtp is None:
            return
        try:
            code, _ = self._smtp.noop()
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.warning("smtp_session_reconnect", error_type=type(exc).__name__)
            self._discard()
            return
        if code != 250:
            logger.warning("smtp_session_reconnect", noop_code=code)
            self._discard()

    def _send_sync(self, message: EmailMessage) -> None:
        self.last_delivery_attempted = True
        self._last_pre_data_failure = False
        self.last_delivery_ambiguous = False
        self._probe()
        if self._smtp is None:
            try:
                self._smtp = self._connect()
            except Exception as exc:
                self._last_pre_data_failure = _is_retryable_pre_data_error(exc)
                raise
        smtp = self._smtp
        original_data: Callable[[bytes | str], tuple[int, bytes]] | None = getattr(
            smtp, "data", None
        )
        # If an SMTP test double omits smtplib's ``data`` method, treat any
        # send_message error conservatively as ambiguous; production smtplib
        # always exposes it, so stage tracking remains precise there.
        data_started = original_data is None

        # smtplib.SMTP.data writes DATA and reads the 354 response before it
        # sends the message body. Track that boundary: a refusal before 354 is
        # a known pre-body failure, while an error after body transmission may
        # follow provider acceptance and must remain terminal.
        if original_data is not None:
            data_method = original_data
            original_send = getattr(smtp, "send", None)
            original_getreply = getattr(smtp, "getreply", None)

            def tracked_data(message_bytes: bytes | str) -> tuple[int, bytes]:
                nonlocal data_started
                if not callable(original_send) or not callable(original_getreply):
                    # Small SMTP test doubles only expose ``data``; without
                    # smtplib's protocol hooks, keep the conservative behavior.
                    data_started = True
                    self.last_delivery_ambiguous = True
                    response = data_method(message_bytes)
                    if response[0] == 250:
                        self.last_delivery_ambiguous = False
                    return response

                data_accepted = False
                data_reply_seen = False

                def tracked_send(payload: bytes | str) -> None:
                    nonlocal data_started
                    if data_accepted:
                        data_started = True
                        self.last_delivery_ambiguous = True
                    original_send(payload)

                def tracked_getreply() -> tuple[int, bytes]:
                    nonlocal data_accepted, data_reply_seen
                    response = original_getreply()
                    if not data_reply_seen:
                        data_reply_seen = True
                        data_accepted = response[0] == 354
                    return cast(tuple[int, bytes], response)

                setattr(smtp, "send", tracked_send)
                setattr(smtp, "getreply", tracked_getreply)
                try:
                    response = data_method(message_bytes)
                    if response[0] == 250:
                        self.last_delivery_ambiguous = False
                    return response
                finally:
                    setattr(smtp, "send", original_send)
                    setattr(smtp, "getreply", original_getreply)

            setattr(smtp, "data", tracked_data)
        try:
            smtp.send_message(message)
        except Exception as exc:
            self._last_pre_data_failure = (
                not data_started and _is_retryable_pre_data_error(exc)
            )
            if not isinstance(exc, _SMTP_REPLIES):
                self._discard()
            raise
        finally:
            if original_data is not None:
                setattr(smtp, "data", original_data)

    async def send(
        self,
        to: str,
        subject: str,
        body: str,
        reply_to: str | None = None,
        *,
        priority: MailPriority = "medium",
        message_id: str | None = None,
    ) -> bool:
        self._reset_attempt_state()
        try:
            # AUD2-B4-08: dentro del try. Un error del parser de cabeceras se
            # registra sin PII y no escapa del sink. Como no es un fallo SMTP
            # transitorio pre-DATA, el outbox no reabre el reclamo.
            message = _build_message(to, subject, body, reply_to)
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.error(
                "smtp_send_failed",
                to=_mask_email(to),
                error_type=type(exc).__name__,
                error=_safe_error(exc),
            )
            report_mail_failure(
                component="notifications", error_type=type(exc).__name__
            )
            return False

        budget_context = current_mail_context()
        retry_pre_data = current_mail_pre_data_retry()
        effective_priority, effective_message_id = budget_context or (
            "medium",
            f"smtp:{uuid4().hex}",
        )
        reservation = await reserve_mail(
            priority=effective_priority,
            message_id=effective_message_id,
        )
        self.last_budget_decision = reservation.decision
        self.last_budget_retry_at = reservation.retry_at
        if reservation.decision != "admitted":
            logger.warning(
                "mail_budget_admission_rejected",
                decision=reservation.decision,
                priority=effective_priority,
                window=reservation.window_id,
            )
            return False

        try:
            await asyncio.to_thread(self._send_sync, message)
        except SoftTimeLimitExceeded:
            await finish_mail(reservation, sent=False)
            raise
        except Exception as exc:
            self.last_delivery_retryable = (
                retry_pre_data and self._last_pre_data_failure
            )
            await finish_mail(
                reservation,
                sent=False,
                retryable=self.last_delivery_retryable,
            )
            logger.error(
                "smtp_send_failed",
                to=_mask_email(to),
                error_type=type(exc).__name__,
                error=_safe_error(exc),
            )
            if not (retry_pre_data and self.last_delivery_retryable):
                report_mail_failure(
                    component="notifications", error_type=type(exc).__name__
                )
            return False
        await finish_mail(reservation, sent=True)
        return True

    def close(self) -> None:
        smtp, self._smtp = self._smtp, None
        if smtp is None:
            return
        try:
            smtp.quit()
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            try:
                smtp.close()
            except SoftTimeLimitExceeded:
                raise
            except Exception:
                pass


@asynccontextmanager
async def smtp_session() -> AsyncIterator[SmtpSession]:
    """Sesion SMTP para un lote; se cierra al salir aunque el lote falle."""
    session = SmtpSession()
    try:
        yield session
    finally:
        await asyncio.to_thread(session.close)


async def _send_email(
    to: str,
    subject: str,
    body: str,
    smtp: SmtpSession | None = None,
    *,
    reply_to: str | None = None,
) -> bool:
    """Sink unico de correo: con la sesion del lote la reusa, sin ella abre
    y cierra la suya.

    AUD2-B4-02 (2026-09-20): el consumidor del outbox despachaba su lista de
    mails post-commit abriendo conexion + STARTTLS + LOGIN por mensaje. Todos
    los ``send_*_email`` aceptan ahora la sesion del lote (B4-08), asi que un
    mail nuevo en el outbox no reintroduce el handshake por mail. El parametro
    vive aca y no en un helper aparte para que el sink -y el punto donde los
    tests lo reemplazan- siga siendo uno solo.

    ``reply_to`` lo pasan solo los mails al cliente (``_send_client_email``).
    """
    if smtp is not None:
        return await smtp.send(to, subject, body, reply_to)
    async with smtp_session() as session:
        return await session.send(to, subject, body, reply_to)


def _mail_message_id(kind: str, details: dict[str, Any]) -> str:
    entity_id = details.get("public_id") or details.get("appointment_id")
    if not entity_id:
        return f"{kind}:{uuid4().hex}"
    discriminator = details.get("stage")
    if kind == "waitlist-offer":
        # Una entrada puede recibir ofertas para distintos turnos; el id de
        # entrada solo deduplica el reintento de ESTA oferta, no las siguientes.
        discriminator = details.get("starts_at") or discriminator
    suffix = f":{discriminator}" if discriminator else ""
    return f"{kind}:{entity_id}{suffix}"


async def _send_client_email(
    to: str,
    subject: str,
    body: str,
    smtp: SmtpSession | None,
    details: dict[str, Any],
    *,
    priority: MailPriority = "high",
    message_id: str | None = None,
) -> bool:
    """Sink de los mails AL CLIENTE: la respuesta va a la tienda (#283).

    ``details["reply_to"]`` lo pone ``build_client_details`` (o la oferta de
    la lista de espera) solo si la tienda tiene un contacto entregable. Sin
    contacto el llamado a ``_send_email`` es el de siempre, sin el argumento:
    los dobles del sink en los tests mantienen su firma. El OTP, la clave y
    los avisos al dueno no pasan por aca.
    """
    reply_to = _reply_to_header(details.get("reply_to"))
    effective_context = current_mail_context() or (
        priority,
        message_id or _mail_message_id("client", details),
    )
    with mail_delivery_context(
        priority=effective_context[0],
        message_id=effective_context[1],
        retry_pre_data=current_mail_pre_data_retry(),
    ):
        if reply_to is None:
            return await _send_email(to, subject, body, smtp)
        return await _send_email(to, subject, body, smtp, reply_to=reply_to)


async def send_email(
    to: str,
    subject: str,
    body: str,
    *,
    priority: MailPriority = "medium",
    message_id: str | None = None,
) -> bool:
    """Envio suelto para otros modulos (p. ej. el OTP). Devuelve si salio.

    B4-12 (2026-09-18): ``otp`` importaba ``_send_email`` dentro de la
    funcion. Esta es la entrada publica; delega en ``_send_email`` al momento
    de la llamada (no es un alias ligado al importar), asi el sink SMTP sigue
    siendo uno solo y los tests que lo reemplazan cubren tambien este camino.
    """
    with mail_delivery_context(
        priority=priority, message_id=message_id or f"smtp:{uuid4().hex}"
    ):
        return await _send_email(to, subject, body)


async def send_encrypted_outbox_email(
    *,
    smtp: SmtpSession,
    to: str,
    subject: str,
    encrypted_body: str,
) -> dict[str, str]:
    """Descifra un cuerpo durable solo durante el despacho SMTP."""
    try:
        body = decrypt_secret(encrypted_body)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning("outbox_email_payload_invalid", error_type=type(exc).__name__)
        report_mail_failure(
            component="notifications", error_type="OutboxEmailPayloadInvalid"
        )
        return {"status": "failed", "reason": "invalid_payload"}
    if body is None:
        logger.warning("outbox_email_payload_invalid", error_type="missing_payload")
        report_mail_failure(
            component="notifications", error_type="OutboxEmailPayloadMissing"
        )
        return {"status": "failed", "reason": "invalid_payload"}

    sent = await _send_email(to, subject, body, smtp)
    return {"status": "sent" if sent else "failed", "reason": "smtp"}


async def deliver_otp_email(
    to: str,
    subject: str,
    body: str,
    *,
    message_id: str | None = None,
) -> dict[str, str]:
    """Cuerpo de la tarea ``send_otp_email``: manda por el sink unico.

    Vive aparte del wrapper de Celery para poder probarse con ``await``
    (``run_in_worker_loop`` se niega a anidarse en un loop activo).
    """
    with mail_delivery_context(
        priority="critical", message_id=message_id or f"otp:{uuid4().hex}"
    ):
        delivered = await _send_email(to, subject, body)
    if not delivered:
        # El detalle ya lo logueo el sink, enmascarado. Aca solo queda que
        # este pedido de OTP no llego.
        logger.warning("otp_email_dispatch_failed", to=_mask_email(to))
    return {"status": "sent" if delivered else "failed"}


def _send_otp_email_task(self: Any, to: str, subject: str, body: str) -> dict[str, str]:
    """Tarea de Celery: el mail del OTP sale del worker, no de la API.

    AUD2-B4-06 (2026-09-20): B4-01 saco el envio del camino sincronico con
    ``BackgroundTasks.add_task``, que no sale del proceso: el SMTP corria
    dentro de la misma llamada ASGI y un servidor colgado retenia el slot
    los 10 s del timeout por pedido, sin rastro durable si el proceso se
    reiniciaba entre la respuesta y el envio.

    Sin reintento (``max_retries=0``): un OTP que no salio se pide de nuevo,
    y reintentar un mail cuyo DATA pudo haber llegado lo duplica (misma
    razon que en ``SmtpSession``). La durabilidad la da el broker, no el
    reintento de la tarea.
    """
    return run_in_worker_loop(
        deliver_otp_email(
            to,
            subject,
            body,
            message_id=f"otp:{self.request.id or uuid4().hex}",
        )
    )


# Anotada ``Any``: el nombre publico es la tarea de Celery, y a esta ademas
# se le llama ``.delay``, que el tipo de la funcion cruda no tiene.
send_otp_email: Any = celery_app.task(name="send_otp_email", bind=True, max_retries=0)(
    _send_otp_email_task
)


async def enqueue_otp_email(to: str, subject: str, body: str) -> bool:
    """Encola el mail del OTP; True si la cola lo acepto. Nunca propaga.

    La respuesta del pedido de OTP es neutra por contrato (regla 20): no
    puede cambiar de forma ni de tiempo porque el broker este caido. Un
    fallo de encolado se trata como un fallo de envio: se loguea sin datos
    personales y el cliente vuelve a pedir el codigo. El ``bool`` es para el
    servicio del OTP, que con False no guarda el codigo nuevo y deja vivo el
    anterior (2026-10-05).

    F1-03 (2026-09-24): por ``core.enqueue.enqueue``. El ``.delay`` directo
    bloqueaba el event loop hasta 33 s con el broker inalcanzable.
    """
    encolado = await enqueue(send_otp_email, to, subject, body)
    if not encolado:
        logger.warning("otp_email_enqueue_failed")
        report_mail_failure(component="notifications", error_type="MailEnqueueFailed")
    return encolado


def is_deliverable_email(email: str | None) -> bool:
    """Descarta vacios y los emails tecnicos ``{tel}@store{id}.noreply``.

    El alta publica inventa un email tecnico cuando el cliente no deja uno:
    mandarle ahi rebota y ensucia la reputacion del remitente.
    """
    if not email or "@" not in email:
        return False
    return not email.lower().endswith(".noreply")


def format_local_datetime(value: Any) -> tuple[str, str]:
    """(fecha, hora) en hora argentina a partir de un ISO o datetime UTC.

    Los mails mostraban el ISO en UTC ("2026-09-11T14:00:00+00:00"); el
    cliente lee "11/09/2026" y "11:00".
    """
    if isinstance(value, datetime):
        instant = value
    else:
        try:
            instant = datetime.fromisoformat(str(value))
        except ValueError:
            return (str(value), "")
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    local = instant.astimezone(ARGENTINA_TZ)
    return (local.strftime("%d/%m/%Y"), local.strftime("%H:%M"))


# ``strftime("%A")`` depende del locale del proceso: los dias van a mano.
_DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def format_local_deadline(value: Any) -> str:
    """Un plazo en hora argentina para personas: "sábado 12/10 a las 15:00".

    El mismo formato que la pantalla de exito de la reserva
    (``formatArgentinaDayHeading`` + hora en ``BookingSuccess.tsx``): el
    cliente y el dueno leen el plazo de la sena igual en la pantalla, en el
    mail y en el aviso. Cadena vacia si el valor no se puede leer.
    """
    if isinstance(value, datetime):
        instant = value
    else:
        try:
            instant = datetime.fromisoformat(str(value))
        except ValueError:
            return ""
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    local = instant.astimezone(ARGENTINA_TZ)
    return f"{_DIAS[local.weekday()]} {local:%d/%m} a las {local:%H:%M}"


def build_client_details(
    appointment: Any, service: Any, staff: Any, store: Any | None
) -> dict[str, Any]:
    """Datos que necesitan todas las plantillas al cliente, en un solo lugar."""
    slug = getattr(store, "slug", None)
    base = settings.FRONTEND_URL.rstrip("/")
    return store_reply_to(store) | {
        "public_id": appointment.public_id,
        "client_name": getattr(appointment, "client_name", None) or "",
        # "Corte + Barba" en un turno de varios servicios (2026-10-16); el
        # nombre solo si es uno.
        "service": services_label(
            getattr(service, "name", ""),
            getattr(appointment, "extra_services_snapshot", None),
        ),
        "staff": getattr(staff, "display_name", ""),
        "staff_kind": getattr(staff, "kind", None) or "person",
        "starts_at": appointment.starts_at.isoformat(),
        "store_name": getattr(store, "name", "") or "",
        "store_phone": getattr(store, "whatsapp_number", None) or "",
        "booking_url": f"{base}/b/{slug}" if slug else "",
        # Deep-link "reserva de nuevo": mismo servicio y mismo profesional.
        "rebook_url": rebook_url(base, slug, service, staff),
        # Linea de adicionales (2026-10-14); vacia si el turno no los tiene.
        "addons_line": addons_line(appointment),
    }


def store_reply_to(store: Any | None) -> dict[str, str]:
    """``{"reply_to": ...}`` con el mail de contacto de la tienda, o vacio.

    #283 (decision de Mateo, 2026-11-02): la respuesta de la clienta va a la
    tienda. Se lee de la tienda que releyo quien arma el mail, asi que sale
    el contacto vigente. Sin contacto entregable la clave no va y los
    detalles quedan como antes.
    """
    contacto = _reply_to_header(getattr(store, "contact_email", None))
    return {"reply_to": contacto} if contacto else {}


def addons_line(appointment: Any) -> str:
    """``Adicionales: Strass x6 ($ 3.000) · Total $ 30.000``, o vacio.

    Sale solo con el snapshot congelado del turno: lo que el cliente eligio,
    no el catalogo de hoy. El total es ``price_amount``, que ya incluye los
    adicionales.
    """
    lineas = lines_from_snapshot(getattr(appointment, "addons_snapshot", None))
    if not lineas:
        return ""
    detalle = ", ".join(
        f"{linea.get('name', '')} x{linea.get('quantity', '')} "
        f"({format_ars(linea.get('amount', '0'))})"
        for linea in lineas
    )
    total = getattr(appointment, "price_amount", None)
    sufijo = f" · Total {format_ars(total)}" if total is not None else ""
    return f"Adicionales: {detalle}{sufijo}"


def _adicionales(details: dict[str, Any]) -> str:
    linea = str(details.get("addons_line") or "")
    return f"{linea}\n\n" if linea else ""


def rebook_url(base: str, slug: str | None, service: Any, staff: Any) -> str:
    if not slug:
        return ""
    params = []
    service_id = getattr(service, "public_id", None)
    # B4-11 (2026-09-18): sin fallback a ``staff.id``. Con el modelo real no
    # se alcanzaba (``Staff.public_id`` devuelve ``id``) y sugeria que un id
    # interno podia salir en el link al cliente. ``getattr`` porque el
    # profesional puede faltar (``waitlist/offers.py`` lo obtiene con db.get).
    staff_id = getattr(staff, "public_id", None)
    if service_id:
        params.append(f"service={service_id}")
    if staff_id:
        params.append(f"staff={staff_id}")
    query = f"?{'&'.join(params)}" if params else ""
    return f"{base}/b/{slug}{query}"


def _con_quien(details: dict[str, Any]) -> str:
    """'con Ana' para una persona, 'en Cancha 2' para un recurso."""
    nexo = "en" if details.get("staff_kind") == "resource" else "con"
    return f"{nexo} {details.get('staff')}"


def _saludo(details: dict[str, Any]) -> str:
    nombre = str(details.get("client_name") or "").strip()
    return f"Hola {nombre}," if nombre else "Hola,"


def _contacto(details: dict[str, Any]) -> str:
    tienda = details.get("store_name") or "la tienda"
    telefono = details.get("store_phone")
    link = details.get("booking_url")
    partes = [f"Para cambios o cancelaciones, comunicate con {tienda}"]
    if telefono:
        partes.append(f"por WhatsApp al {telefono}")
    if link:
        partes.append(f"o entrá en {link}")
    return " ".join(partes) + "."


def privacy_url() -> str:
    """Link a la politica de privacidad para el pie de los mails (L3-05)."""
    return settings.PUBLIC_PRIVACY_URL or (
        f"{settings.FRONTEND_URL.rstrip('/')}/legal/privacidad"
    )


def client_mail_footer(store_name: str | None, reason: str) -> str:
    """Pie de TODO mail al cliente (L3-05, L1 O-7; 2026-09-25).

    La responsable del dato es la tienda y Shifty escribe por ella: el mail
    lo dice, dice por que llega (``reason`` completa "Recibis este mail
    porque ...") y enlaza la politica de privacidad. Reemplaza la firma "El
    equipo de Shifty", que presentaba a Shifty como remitente propio.
    """
    tienda = (store_name or "").strip() or "la tienda"
    return (
        f"Te escribimos en nombre de {tienda} a través de Shifty, la plataforma "
        f"de turnos que usa {tienda}. Recibís este mail porque {reason}.\n"
        f"Política de privacidad: {privacy_url()}"
    )


def _pie(details: dict[str, Any], reason: str) -> str:
    tienda = str(details.get("store_name") or "").strip() or "la tienda"
    return client_mail_footer(tienda, reason.format(tienda=tienda))


def _cuando(details: dict[str, Any]) -> str:
    fecha, hora = format_local_datetime(details.get("starts_at") or details.get("date"))
    return f"{fecha} a las {hora} hs" if hora else fecha


def _registration_subject(details: dict[str, Any]) -> str:
    return f"Reserva registrada - {details.get('service', '')}"


def _registration_next_step(details: dict[str, Any]) -> str:
    """Que sigue despues de reservar. Con una sena por WhatsApp pendiente, el
    plazo exacto para pagarla (decision de Mateo, 2026-10-03): si no se paga,
    el turno se libera (``deposit_channels.whatsapp_hold_deadline``)."""
    plazo = format_local_deadline(details.get("deposit_deadline") or "")
    if not plazo:
        return "Te vamos a avisar cuando esté confirmada."
    importe = details.get("deposit_amount")
    sena = f"la seña de {format_ars(importe)}" if importe else "la seña"
    return (
        f"Tenés hasta el {plazo} para pagar {sena} por WhatsApp. Si no, el "
        "turno se libera. Te vamos a avisar cuando esté confirmada."
    )


def _registration_body(details: dict[str, Any]) -> str:
    return (
        f"{_saludo(details)}\n\n"
        f'Tu reserva para "{details.get("service")}" {_con_quien(details)} '
        f"quedó registrada para el {_cuando(details)}.\n\n"
        f"{_adicionales(details)}"
        f"{_registration_next_step(details)}\n\n"
        f"{_contacto(details)}\n\n" + _pie(details, "reservaste un turno en {tienda}")
    )


def _confirmation_subject(details: dict[str, Any]) -> str:
    return f"Turno confirmado - {details.get('service', '')}"


def _confirmation_body(details: dict[str, Any]) -> str:
    return (
        f"{_saludo(details)}\n\n"
        f'Tu turno para "{details.get("service")}" {_con_quien(details)} '
        f"está confirmado para el {_cuando(details)}.\n\n"
        f"{_adicionales(details)}"
        f"{_contacto(details)}\n\n" + _pie(details, "tenés un turno en {tienda}")
    )


def _rescheduled_subject(details: dict[str, Any]) -> str:
    return f"Te movimos el turno - {details.get('service', '')}"


def _rescheduled_body(details: dict[str, Any]) -> str:
    return (
        f"{_saludo(details)}\n\n"
        f'La tienda movió tu turno de "{details.get("service")}" '
        f"{_con_quien(details)}: ahora es el {_cuando(details)}.\n\n"
        "Si ese horario no te sirve, avisanos.\n\n"
        f"{_contacto(details)}\n\n" + _pie(details, "tenés un turno en {tienda}")
    )


# B4-04 (2026-09-18): los ``send_*_email`` se llamaban ``enqueue_*_email`` y no
# encolaban nada: mandan SMTP ahora, en el camino del llamador (el llamador
# espera la respuesta del servidor de correo). Van siempre despues del commit
# y fuera de cualquier lock (regla 5; outbox: ``OfferResult.pending_email`` y
# los ``partial`` de payments/jobs). Quien necesite asincronia despacha una
# tarea de verdad; ``tests/architecture/test_enqueue_encola_de_verdad.py``
# impide que vuelva un ``enqueue_*`` que mande en linea.
def _reset_smtp_attempt(smtp: SmtpSession | None) -> None:
    reset = getattr(smtp, "_reset_attempt_state", None)
    if callable(reset):
        reset()


def _report_mail_wrapper_failure(smtp: SmtpSession | None, exc: Exception) -> None:
    if (
        smtp is not None
        and getattr(smtp, "last_delivery_attempted", False)
        and getattr(smtp, "last_delivery_retryable", False)
    ):
        return
    report_mail_failure(component="notifications", error_type=type(exc).__name__)


async def send_reschedule_email(
    *, email: str | None, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    """Mail "te movimos el turno". Nunca aborta la reprogramacion."""
    _reset_smtp_attempt(smtp)
    if not is_deliverable_email(email):
        return {"status": "skipped", "reason": "no-deliverable"}
    assert email is not None
    try:
        success = await _send_client_email(
            email,
            _rescheduled_subject(details),
            _rescheduled_body(details),
            smtp,
            details,
            priority="high",
            message_id=_mail_message_id("reschedule", details),
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning(
            "reschedule_email_dispatch_failed",
            appointment=details.get("public_id"),
            error_type=type(exc).__name__,
        )
        _report_mail_wrapper_failure(smtp, exc)
        return {"status": "failed", "reason": type(exc).__name__}
    if not success:
        return {"status": "failed", "reason": "smtp"}
    return {"status": "sent", "to": email}


def _cancellation_subject(details: dict[str, Any]) -> str:
    return f"Turno cancelado - {details.get('service', '')}"


def _cancellation_body(details: dict[str, Any]) -> str:
    # Solo ``client_reason``, escrito para el cliente (bulk-cancel). Nunca
    # ``block_reason``: es interno (#407) y todavia puede venir en filas del
    # outbox encoladas por el codigo anterior, que salen genericas. A cambio,
    # un bulk-cancel encolado antes del deploy sale sin su motivo.
    motivo = str(details.get("client_reason") or "").strip()
    linea_motivo = f" Motivo: {motivo}." if motivo else ""
    return (
        f"{_saludo(details)}\n\n"
        f'Lamentamos avisarte que tu turno para "{details.get("service")}" '
        f"{_con_quien(details)} del {_cuando(details)} fue cancelado por la "
        f"tienda.{linea_motivo}\n\n"
        "Podés elegir otro horario cuando quieras.\n\n"
        f"{_contacto(details)}\n\n" + _pie(details, "tenías un turno en {tienda}")
    )


def _reminder_subject(details: dict[str, Any]) -> str:
    fecha, hora = format_local_datetime(details.get("starts_at") or details.get("date"))
    if details.get("stage") == "2h":
        return f"Tu turno es a las {hora} - {details.get('service', '')}"
    return f"Recordatorio: tu turno del {fecha} - {details.get('service', '')}"


def _reminder_body(details: dict[str, Any]) -> str:
    # Sin "manana" ni "hoy": el job puede correr con atraso y la fecha explicita
    # nunca queda mal.
    if details.get("stage") == "2h":
        _, hora = format_local_datetime(details.get("starts_at") or details.get("date"))
        aviso = (
            f"Te recordamos que en un rato, a las {hora} hs, tenés turno para "
            f'"{details.get("service")}" {_con_quien(details)}.'
        )
    else:
        aviso = (
            f'Te recordamos que tenés turno para "{details.get("service")}" '
            f"{_con_quien(details)}, el {_cuando(details)}."
        )
    return f"{_saludo(details)}\n\n{aviso}\n\n{_contacto(details)}\n\n" + _pie(
        details, "tenés un turno en {tienda}"
    )


def _rebook_subject(details: dict[str, Any]) -> str:
    tienda = details.get("store_name") or "Shifty"
    return f"Gracias por tu visita - {tienda}"


def _rebook_body(details: dict[str, Any]) -> str:
    link = details.get("rebook_url") or details.get("booking_url") or ""
    tienda = details.get("store_name") or "la tienda"
    linea_link = f"\n\nReservá tu próximo turno en un toque: {link}" if link else ""
    baja = details.get("unsubscribe_url")
    # Art. 27 Ley 25.326: el derecho a pedir el retiro, expreso y destacado.
    linea_baja = (
        f"\n\nSi no querés recibir más estas invitaciones de {tienda}, podés "
        f"darte de baja acá: {baja}"
        if baja
        else ""
    )
    return (
        f"{_saludo(details)}\n\n"
        f'Gracias por venir a {tienda}. Esperamos que "{details.get("service")}" '
        f"{_con_quien(details)} haya salido bien.{linea_link}{linea_baja}\n\n"
        f"{_contacto(details)}\n\n" + _pie(details, "tuviste un turno en {tienda}")
    )


async def send_appointment_confirmation(
    email: str, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    logger.info(
        "sending_confirmation_email",
        email=_mask_email(email),
        appointment=details.get("public_id"),
    )
    success = await _send_client_email(
        email,
        _confirmation_subject(details),
        _confirmation_body(details),
        smtp,
        details,
        priority="high",
        message_id=_mail_message_id("confirmation", details),
    )
    if not success:
        raise RuntimeError("SMTP send failed")
    logger.info("confirmation_email_sent", email=_mask_email(email))
    return {"status": "sent", "to": email}


async def notify_client_reminder(
    *,
    email: str | None,
    details: dict[str, Any],
    smtp: SmtpSession | None = None,
) -> dict[str, str]:
    """Avisa al cliente por mail. Unico canal del recordatorio.

    AUD2-B4-07 (2026-09-20): antes probaba WhatsApp (API de Twilio) primero y
    solo caia al mail si el envio devolvia False. Ese camino protegia a quien
    reserva sin dejar mail -el telefono es obligatorio y el mail no-, pero
    protegia mal: Twilio responde 2xx al ENCOLAR, no al entregar, asi que un
    numero sin WhatsApp daba 201, contaba como enviado, marcaba el reclamo y
    el mail no salia. El cliente no recibia nada y no quedaba rastro. Como el
    producto difirio WhatsApp (solo email + wa.me manual), el canal se saca:
    quien reserva sin mail hoy queda sin recordatorio, que es lo que ya
    pasaba de hecho porque TWILIO_* no esta configurado en produccion, y
    queda declarado en ``reminder_sin_canal`` en vez de escondido detras de
    un 201 de Twilio.

    ``smtp`` es la sesion compartida del lote de outbox; sin ella el mail sale
    con una sesion suelta.
    """
    # El email tecnico {tel}@store{id}.noreply no recibe nada: mandarle ahi
    # rebota y ensucia la reputacion del remitente. El scheduler lo descarta
    # antes de crear la fila durable.
    if not is_deliverable_email(email):
        email = None

    if email:
        asunto = _reminder_subject(details)
        enviado = await _send_client_email(
            email,
            asunto,
            _reminder_body(details),
            smtp,
            details,
            priority="medium",
            message_id=_mail_message_id("reminder", details),
        )
        if enviado:
            logger.info(
                "reminder_sent", canal="email", appointment=details.get("public_id")
            )
            return {"status": "sent", "channel": "email", "to": email}
        raise RuntimeError("SMTP send failed")

    logger.warning(
        "reminder_sin_canal",
        appointment=details.get("public_id"),
        motivo="el cliente no dejo un mail entregable",
    )
    return {"status": "skipped", "channel": "none"}


async def send_appointment_registration(
    email: str, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    logger.info(
        "sending_registration_email",
        email=_mask_email(email),
        appointment=details.get("public_id"),
    )
    success = await _send_client_email(
        email,
        _registration_subject(details),
        _registration_body(details),
        smtp,
        details,
        priority="high",
        message_id=_mail_message_id("registration", details),
    )
    if not success:
        raise RuntimeError("SMTP send failed")
    return {"status": "sent", "to": email}


async def send_registration_email(
    *, email: str | None, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    """Mail "reserva registrada" al crear un turno pendiente. Nunca aborta."""
    _reset_smtp_attempt(smtp)
    if not is_deliverable_email(email):
        return {"status": "skipped", "reason": "no-deliverable"}
    assert email is not None
    try:
        return await send_appointment_registration(email, details, smtp)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning(
            "registration_email_dispatch_failed",
            appointment=details.get("public_id"),
            error_type=type(exc).__name__,
        )
        _report_mail_wrapper_failure(smtp, exc)
        return {"status": "failed", "reason": type(exc).__name__}


async def send_cancellation_email(
    *, email: str | None, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    """Mail "turno cancelado" (p.ej. por un bloqueo de agenda). Nunca aborta."""
    _reset_smtp_attempt(smtp)
    if not is_deliverable_email(email):
        return {"status": "skipped", "reason": "no-deliverable"}
    assert email is not None
    try:
        success = await _send_client_email(
            email,
            _cancellation_subject(details),
            _cancellation_body(details),
            smtp,
            details,
            priority="high",
            message_id=_mail_message_id("cancellation", details),
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning(
            "cancellation_email_dispatch_failed",
            appointment=details.get("public_id"),
            error_type=type(exc).__name__,
        )
        _report_mail_wrapper_failure(smtp, exc)
        return {"status": "failed", "reason": type(exc).__name__}
    if not success:
        return {"status": "failed", "reason": "smtp"}
    return {"status": "sent", "to": email}


async def send_rebook_email(
    *, email: str | None, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    """Mail "reserva tu proximo turno" al completar. Nunca aborta."""
    _reset_smtp_attempt(smtp)
    if not is_deliverable_email(email):
        return {"status": "skipped", "reason": "no-deliverable"}
    assert email is not None
    try:
        success = await _send_client_email(
            email,
            _rebook_subject(details),
            _rebook_body(details),
            smtp,
            details,
            priority="low",
            message_id=_mail_message_id("rebook", details),
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning(
            "rebook_email_dispatch_failed",
            appointment=details.get("public_id"),
            error_type=type(exc).__name__,
        )
        _report_mail_wrapper_failure(smtp, exc)
        return {"status": "failed", "reason": type(exc).__name__}
    if not success:
        return {"status": "failed", "reason": "smtp"}
    return {"status": "sent", "to": email}


def _waitlist_offer_subject(details: dict[str, Any]) -> str:
    fecha, hora = format_local_datetime(details.get("starts_at"))
    return f"Se liberó un turno el {fecha} a las {hora} - {details.get('service', '')}"


def _waitlist_offer_body(details: dict[str, Any]) -> str:
    minutos = details.get("offer_minutes") or 10
    link = details.get("offer_url") or details.get("booking_url") or ""
    linea_link = f"\n\nReservalo acá: {link}" if link else ""
    return (
        f"{_saludo(details)}\n\n"
        f'Se liberó un turno para "{details.get("service")}" {_con_quien(details)} '
        f"el {_cuando(details)}, como pediste en la lista de espera.{linea_link}\n\n"
        f"Te lo reservamos durante {minutos} minutos; después se lo ofrecemos a la "
        "siguiente persona de la lista.\n\n"
        f"{_contacto(details)}\n\n"
        + _pie(details, "te anotaste en la lista de espera de {tienda}")
    )


async def send_waitlist_offer_email(
    *, email: str | None, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    """Mail "se libero un turno" a quien esta en lista de espera. Nunca aborta."""
    _reset_smtp_attempt(smtp)
    if not is_deliverable_email(email):
        return {"status": "skipped", "reason": "no-deliverable"}
    assert email is not None
    try:
        success = await _send_client_email(
            email,
            _waitlist_offer_subject(details),
            _waitlist_offer_body(details),
            smtp,
            details,
            priority="high",
            message_id=_mail_message_id("waitlist-offer", details),
        )
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning(
            "waitlist_offer_email_dispatch_failed",
            entry=details.get("public_id"),
            error_type=type(exc).__name__,
        )
        _report_mail_wrapper_failure(smtp, exc)
        return {"status": "failed", "reason": type(exc).__name__}
    if not success:
        return {"status": "failed", "reason": "smtp"}
    return {"status": "sent", "to": email}


async def send_confirmation_email(
    *, email: str | None, details: dict[str, Any], smtp: SmtpSession | None = None
) -> dict[str, str]:
    """Mail "turno confirmado". Nunca aborta la confirmacion."""
    _reset_smtp_attempt(smtp)
    if not is_deliverable_email(email):
        return {"status": "skipped", "reason": "no-deliverable"}
    assert email is not None
    try:
        return await send_appointment_confirmation(email, details, smtp)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        # Confirmations are operational side effects; they must never abort bookings.
        logger.warning(
            "confirmation_email_dispatch_failed",
            email=_mask_email(email),
            appointment=details.get("public_id"),
            error_type=type(exc).__name__,
            error=_safe_error(exc),
        )
        _report_mail_wrapper_failure(smtp, exc)
        return {
            "status": "failed",
            "reason": type(exc).__name__,
        }


# F2-01 (plan de rendimiento, R1-04, 2026-09-24): el 201 de la reserva publica
# esperaba al SMTP (conexion + STARTTLS + LOGIN + DATA, hasta 10 s por
# operacion). El request ahora solo encola ``send_booking_email`` por el helper
# unico (``core.enqueue``) y el worker de la cola ``interactive`` -el del OTP-
# relee el turno y manda. Por el broker viajan el tipo de mail, la tienda y el
# id del turno: ni el email ni el nombre del cliente (PV-19). Sin reintento,
# como el OTP: reintentar un mail cuyo DATA pudo haber llegado lo duplica.
BOOKING_MAIL_REGISTRATION = "registration"
BOOKING_MAIL_CONFIRMATION = "confirmation"

# F2-02 (plan de rendimiento, R2-01, 2026-09-24): eventos del outbox que
# terminan en un mail al cliente. Los publica el panel en la MISMA transaccion
# que el cambio de estado y los manda el lote del outbox despues de su commit
# (``payments/jobs.py``), releyendo el turno. Payload: ``appointment_id`` y,
# solo si el mail no va al email del turno, ``email``.
EVENT_APPOINTMENT_BOOKED_BY_PANEL = "appointment.booked_by_panel"
EVENT_APPOINTMENT_CONFIRMED = "appointment.confirmed"
EVENT_APPOINTMENT_COMPLETED = "appointment.completed"
EVENT_APPOINTMENT_RESCHEDULED = "appointment.rescheduled"
# Un turno que ya se cayo no recibe "reserva registrada".
_BOOKING_CLOSED_STATUSES = frozenset({"cancelled", "expired"})


async def _load_booking_mail(
    store_id: str, appointment_id: str
) -> tuple[str | None, dict[str, Any], str] | None:
    """(email, detalles, estado) del turno, leidos en una sesion propia.

    Bypass de RLS como los demas jobs (el worker no tiene tienda), con la
    tienda en el filtro igual. La sesion se cierra ANTES de volver: el SMTP
    nunca corre con una transaccion abierta (regla 5).
    """
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload

    from modules.appointments.model import Appointment
    from modules.stores.model import Store

    async with AsyncSessionFactory() as db:
        set_tenant_context(None, True)
        try:
            await _apply_tenant_context(db)
            appointment = (
                await db.execute(
                    select(Appointment)
                    .options(
                        joinedload(Appointment.service), joinedload(Appointment.staff)
                    )
                    .where(
                        Appointment.id == appointment_id,
                        Appointment.store_id == store_id,
                    )
                )
            ).scalar_one_or_none()
            if appointment is None:
                return None
            store = await db.get(Store, store_id)
            details = build_client_details(
                appointment, appointment.service, appointment.staff, store
            )
            details |= await _whatsapp_deposit_details(db, appointment)
            return appointment.client_email, details, str(appointment.status)
        finally:
            set_tenant_context(None, False)


async def _whatsapp_deposit_details(db: Any, appointment: Any) -> dict[str, Any]:
    """Plazo e importe de la sena por WhatsApp pendiente, para "reserva
    registrada" (decision de Mateo, 2026-10-03); vacio si no hay una.

    Se relee aca, como el resto del turno: el plazo es la retencion del turno
    (``expires_at``) y el cobro tiene que seguir vivo y ser ``manual``.
    """
    from sqlalchemy import select

    from modules.appointments.model import AppointmentStatus
    from modules.payments.model import (
        LIVE_CHARGE_PAYMENT_STATUSES,
        PAYMENT_PROVIDER_MANUAL,
        Payment,
    )

    if (
        appointment.status != AppointmentStatus.PENDING_PAYMENT.value
        or appointment.expires_at is None
    ):
        return {}
    importe = await db.scalar(
        select(Payment.amount).where(
            Payment.store_id == appointment.store_id,
            Payment.appointment_id == appointment.id,
            Payment.provider == PAYMENT_PROVIDER_MANUAL,
            Payment.status.in_(sorted(LIVE_CHARGE_PAYMENT_STATUSES)),
        )
    )
    if importe is None:
        return {}
    return {
        "deposit_deadline": appointment.expires_at.isoformat(),
        "deposit_amount": str(importe),
    }


async def deliver_booking_email(
    kind: str, store_id: str, appointment_id: str
) -> dict[str, str]:
    """Cuerpo de la tarea ``send_booking_email``: relee el turno y manda.

    El turno pudo cambiar entre el encolado y el envio: la confirmacion sale
    solo si sigue confirmado y "reserva registrada" no sale para un turno
    cancelado o vencido. El resultado no lleva el destinatario.
    """
    cargado = await _load_booking_mail(store_id, appointment_id)
    if cargado is None:
        logger.warning("booking_email_appointment_missing", appointment=appointment_id)
        return {"status": "skipped", "reason": "not-found"}
    email, details, status = cargado
    if kind == BOOKING_MAIL_CONFIRMATION:
        if status != "confirmed":
            return {"status": "skipped", "reason": "status"}
        resultado = await send_confirmation_email(email=email, details=details)
    else:
        if status in _BOOKING_CLOSED_STATUSES:
            return {"status": "skipped", "reason": "status"}
        resultado = await send_registration_email(email=email, details=details)
    salida = {"status": resultado.get("status", "failed")}
    if "reason" in resultado:
        salida["reason"] = resultado["reason"]
    return salida


def _send_booking_email_task(
    kind: str, store_id: str, appointment_id: str
) -> dict[str, str]:
    """Tarea de Celery del mail de la reserva publica (cola ``interactive``)."""
    return run_in_worker_loop(deliver_booking_email(kind, store_id, appointment_id))


# Anotada ``Any`` como ``send_otp_email``.
send_booking_email: Any = celery_app.task(name="send_booking_email", max_retries=0)(
    _send_booking_email_task
)


async def enqueue_registration_email(*, store_id: str, appointment_id: str) -> bool:
    """Encola "reserva registrada". Nunca propaga; False si no se encolo."""
    encolado = await enqueue(
        send_booking_email, BOOKING_MAIL_REGISTRATION, store_id, appointment_id
    )
    if not encolado:
        logger.warning(
            "booking_email_enqueue_failed",
            kind=BOOKING_MAIL_REGISTRATION,
            appointment=appointment_id,
        )
        report_mail_failure(component="notifications", error_type="MailEnqueueFailed")
    return encolado


async def enqueue_confirmation_email(*, store_id: str, appointment_id: str) -> bool:
    """Encola "turno confirmado". Nunca propaga; False si no se encolo."""
    encolado = await enqueue(
        send_booking_email, BOOKING_MAIL_CONFIRMATION, store_id, appointment_id
    )
    if not encolado:
        logger.warning(
            "booking_email_enqueue_failed",
            kind=BOOKING_MAIL_CONFIRMATION,
            appointment=appointment_id,
        )
        report_mail_failure(component="notifications", error_type="MailEnqueueFailed")
    return encolado


async def _dispatch_reminder(
    repo: Any,
    reminder_service: Any,
    row: tuple[Any, Any, Any, Any, Any],
    stage: ReminderStage,
    now: datetime,
) -> bool:
    """Persists a reminder email and its stage marker as one durable schedule."""
    appointment, service, staff, client, store = row
    details = build_client_details(appointment, service, staff, store)
    details["stage"] = stage.name
    # AUD2-B4-01 (2026-09-20): usa el email de ESTA reserva y cae al registro
    # si el turno no trae uno. Sin un destino entregable no hay mail que
    # persistir; sellamos la etapa como una disposición terminal.
    email = getattr(appointment, "client_email", None) or getattr(client, "email", None)
    if not is_deliverable_email(email):
        claimed = await repo.claim_reminder(appointment.id, stage.column, now)
        if claimed:
            logger.warning(
                "reminder_sin_canal",
                appointment=appointment.public_id,
                motivo="el cliente no dejo un mail entregable",
            )
        return False

    logical_id = _mail_message_id("reminder", details)
    payload = {
        "mail": "reminder",
        "args": {"email": email, "details": details},
        "source_event": "appointment.reminder",
        "appointment_id": appointment.id,
        "logical_id": logical_id,
        "expires_at": appointment.starts_at.isoformat(),
    }
    scheduled = await reminder_service.schedule_reminder(
        appointment_id=appointment.id,
        column=stage.column,
        scheduled_at=now,
        payload=payload,
    )
    return bool(scheduled)


@dataclass(frozen=True)
class _ReminderWindow:
    """Ventana de UNA etapa: el tope corta sobre filas que hay que mandar.

    AUD2-B4-04 (2026-09-20): antes habia una sola consulta de 48 h con el
    predicado "reminder_24h_sent_at IS NULL OR reminder_2h_sent_at IS NULL"
    -o sea, casi todos los turnos-, ordenada por ``starts_at`` y cortada en
    ``limit``. Los primeros del orden son los mas proximos, asi que con
    ``limit`` turnos empezando dentro de las proximas horas los que estaban a
    24 h no entraban nunca al lote; cuando entraban ya les faltaban menos de
    3 h y el piso de la etapa (``_PISO_24H``) los descartaba. El cliente
    dejaba de recibir el aviso de 24 h sin un solo error en el camino.
    """

    stage: ReminderStage
    starts_after: datetime
    starts_before: datetime


@dataclass
class _ReminderTotals:
    """Contadores compartidos por las ventanas de una corrida."""

    published: int = 0
    skipped: int = 0
    unexamined: int = 0
    batch_full: bool = False
    windows: list[str] = field(default_factory=list)


def _reminder_windows(now: datetime, lookahead_hours: int) -> list[_ReminderWindow]:
    """Una ventana por etapa, la mas urgente primero.

    Cada etapa se pide por separado para que su ``limit`` sea suyo y ninguna
    le coma el lugar a la otra. ``lookahead_hours`` queda solo como cota
    superior. Los extremos exactos los sigue decidiendo ``stage_is_due``: la
    ventana pide de mas (un minuto de margen) y nunca de menos.
    """
    tope = now + timedelta(hours=lookahead_hours)
    margen = timedelta(minutes=1)
    ventanas = []
    for stage in (STAGE_2H, STAGE_24H):
        starts_after = now + stage.floor
        starts_before = min(now + stage.lead + margen, tope)
        if starts_after < starts_before:
            ventanas.append(_ReminderWindow(stage, starts_after, starts_before))
    return ventanas


async def _process_reminder_window(
    repo: Any,
    reminder_service: Any,
    ventana: _ReminderWindow,
    rows: list[tuple[Any, Any, Any, Any, Any]],
    now: datetime,
    deadline: float,
    totales: _ReminderTotals,
) -> bool:
    """Manda la etapa de esta ventana. False si se agoto el presupuesto.

    Cada reclamo y su fila de salida se confirman juntos; los limites del lote
    dejan sin cambios los turnos que esperan al proximo tick.
    """
    for index, row in enumerate(rows):
        if time.monotonic() >= deadline:
            # Presupuesto agotado: no se reclama ni uno mas. Los que quedan
            # siguen en NULL y salen en el proximo tick.
            totales.unexamined += len(rows) - index
            logger.warning(
                "reminders_time_budget_exhausted",
                stage=ventana.stage.name,
                unexamined=totales.unexamined,
                published=totales.published,
                budget_seconds=REMINDER_TIME_BUDGET_SECONDS,
            )
            return False
        appointment, _service, _staff, _client, store = row
        if ventana.stage not in due_stages(appointment, now):
            continue
        # Se cuenta salteado el turno al que le tocaba un aviso, no cada fila
        # que trajo la ventana.
        if not getattr(store, "send_email_reminders", True):
            totales.skipped += 1
            continue
        if await _dispatch_reminder(repo, reminder_service, row, ventana.stage, now):
            totales.published += 1
    return True


async def process_due_appointment_reminders(
    *,
    now: datetime | None = None,
    lookahead_hours: int = 48,
    limit: int = REMINDER_BATCH_LIMIT,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    # Reloj monotonico y no ``now``: ``now`` es la hora logica del lote
    # (inyectable en tests) y el presupuesto es tiempo real de proceso.
    deadline = time.monotonic() + REMINDER_TIME_BUDGET_SECONDS

    from core.uow import AsyncSqlAlchemyUnitOfWork
    from modules.appointments.service import ReminderScheduleService

    totales = _ReminderTotals()
    async with AsyncSessionFactory() as db:
        # Job global cross-tenant: sin request/tenant necesita el bypass RLS para
        # ver los turnos de TODAS las tiendas (shifty_app es NOBYPASSRLS). El
        # agendado y su fila outbox commitean juntos; el repositorio reaplica
        # este contexto antes de cada sentencia.
        set_tenant_context(None, True)
        try:
            await _apply_tenant_context(db)
            async with AsyncSqlAlchemyUnitOfWork(db) as uow:
                repo = uow.appointments
                reminder_service = ReminderScheduleService(uow)
                for ventana in _reminder_windows(now, lookahead_hours):
                    rows = await repo.get_upcoming_for_reminders(
                        starts_after=ventana.starts_after,
                        starts_before=ventana.starts_before,
                        # V-diff de AUD2-B4-04: la columna de ESTA etapa. Con
                        # el OR de antes, los turnos que ya tenian el de 24 h
                        # ocupaban el tope de su ventana.
                        pending_column=ventana.stage.column,
                        limit=limit,
                    )
                    totales.windows.append(ventana.stage.name)
                    # Ventana llena: puede haber mas turnos afuera del tope.
                    totales.batch_full = totales.batch_full or len(rows) >= limit
                    if not await _process_reminder_window(
                        repo,
                        reminder_service,
                        ventana,
                        rows,
                        now,
                        deadline,
                        totales,
                    ):
                        break
        finally:
            set_tenant_context(None, False)

    window_start = now
    window_end = now + timedelta(hours=lookahead_hours)
    logger.info(
        "reminders_processed",
        published=totales.published,
        skipped=totales.skipped,
        unexamined=totales.unexamined,
        batch_full=totales.batch_full,
        stages=totales.windows,
        window_start=window_start.isoformat(),
        window_end=window_end.isoformat(),
    )
    return {
        "status": "processed",
        "published": totales.published,
        "skipped": totales.skipped,
        "unexamined": totales.unexamined,
        "batch_full": totales.batch_full,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
    }


def _process_appointment_reminders_task(
    self: Any, lookahead_hours: int = 48
) -> dict[str, Any]:
    """Wrapper de Celery del lote de recordatorios.

    AUD2-B4-10 (2026-09-20): S-06 agrego ``unexamined`` y ``batch_full``
    justamente para que se sepa cuando el lote quedo corto, y este wrapper
    los tiraba: el resultado de la tarea -lo que se ve en el backend de
    resultados y en cualquier monitor- traia solo ``published`` y
    ``skipped``. Con AUD2-B4-04 encima, la unica evidencia de que se estaban
    perdiendo recordatorios de 24 h era una linea de ``info``. Ahora la
    tarea devuelve los cuatro y, si el lote quedo corto, avisa aparte con el
    contexto que hace falta para decidir (tope de filas y presupuesto de
    tiempo de esta corrida).
    """

    async def _run() -> dict[str, Any]:
        result = await process_due_appointment_reminders(
            now=datetime.now(timezone.utc),
            lookahead_hours=lookahead_hours,
        )
        resumen: dict[str, Any] = {
            "published": int(result["published"]),
            "skipped": int(result["skipped"]),
            "unexamined": int(result["unexamined"]),
            "batch_full": bool(result["batch_full"]),
        }
        if resumen["batch_full"] or resumen["unexamined"]:
            logger.warning(
                "reminders_batch_incompleto",
                **resumen,
                lookahead_hours=lookahead_hours,
                batch_limit=REMINDER_BATCH_LIMIT,
                time_budget_seconds=REMINDER_TIME_BUDGET_SECONDS,
            )
        return resumen

    try:
        return run_in_worker_loop(_run())
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        raise self.retry(exc=exc, countdown=60 * (2**self.request.retries))


# Anotada ``Any`` como ``send_otp_email``: el nombre publico es la tarea de
# Celery, no la funcion cruda, y quien la llama no le pasa ``self``.
process_appointment_reminders: Any = celery_app.task(
    name="process_appointment_reminders", bind=True, max_retries=3
)(_process_appointment_reminders_task)


def _store_notification_body(title: str, body: str | None) -> str:
    lines = [title]
    if body:
        lines.append("")
        lines.append(body)
    lines.append("")
    lines.append("Ingresá a Shifty para verlo en tu panel.")
    return "\n".join(lines)


async def send_store_notification_email(
    *,
    email: str,
    title: str,
    body: str | None = None,
    smtp: SmtpSession | None = None,
) -> dict[str, str]:
    """Avisa por mail al dueño de la tienda.

    La campanita del panel solo sirve si el dueño entra. Un turno que espera
    confirmacion manual o una seña acreditada necesitan llegarle aunque no
    tenga Shifty abierto.

    Nunca propaga errores: es un efecto secundario operativo y no puede
    abortar el procesamiento del outbox.

    AUD2-B4-09 (2026-09-20): la guarda de entregabilidad faltaba aca y su
    proveedor (``payments/jobs.py::_store_owner_mails``) solo filtra
    ``if email``. Un administrador con un email tecnico o roto generaba un
    rebote por cada evento del outbox -que corre cada minuto-, que es
    exactamente lo que ``is_deliverable_email`` existe para evitar. La guarda
    va en el sink del aviso, no en el proveedor, para que cubra a cualquier
    llamador nuevo sin que haya que acordarse.
    """
    _reset_smtp_attempt(smtp)
    if not is_deliverable_email(email):
        return {"status": "skipped", "reason": "no-deliverable"}
    try:
        effective_context = current_mail_context() or (
            "high",
            f"store-notification:{uuid4().hex}",
        )
        with mail_delivery_context(
            priority=effective_context[0],
            message_id=effective_context[1],
            retry_pre_data=current_mail_pre_data_retry(),
        ):
            delivered = await _send_email(
                email,
                f"Shifty - {title}",
                _store_notification_body(title, body),
                smtp,
            )
        return {"status": "sent" if delivered else "failed"}
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:
        logger.warning(
            "store_notification_email_failed",
            email=_mask_email(email),
            error_type=type(exc).__name__,
        )
        _report_mail_wrapper_failure(smtp, exc)
        return {"status": "failed", "reason": type(exc).__name__}
