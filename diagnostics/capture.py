"""
SPEC-38 Parte A: captura de errores en el momento.

Todo error se agrupa por huella (tipo + archivo + función + línea, o categoría + clave para las fallas
de proceso) en un único ErrorEvent con su cantidad. Registrar un error nunca rompe lo que se estaba
haciendo: si la base no responde, se deja en el log del servidor y se sigue.
"""
import hashlib
import logging
import os
import traceback as tb
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.models import F
from django.utils import timezone

from .sanitize import sanitize_mapping, sanitize_querydict, sanitize_text
from .version import get_version

logger = logging.getLogger('diagnostics')

MAX_PAGES = 10
WINDOW = timedelta(hours=24)
_sentry_enabled = False


# ------------------------------------------------------------------ Sentry (opcional)
def init_sentry():
    """§3.4: con SENTRY_DSN en el entorno los errores también van a Sentry. Por defecto, apagado."""
    global _sentry_enabled
    dsn = os.getenv('SENTRY_DSN', '').strip()
    if not dsn or getattr(settings, 'IS_TESTING', False):
        return
    try:
        import sentry_sdk
    except ImportError:
        logger.warning("SENTRY_DSN está definida pero falta el paquete sentry-sdk (pip install sentry-sdk).")
        return
    sentry_sdk.init(dsn=dsn, release=get_version(), send_default_pii=False, traces_sample_rate=0,
                    before_send=_sentry_before_send)
    _sentry_enabled = True


def _sentry_before_send(event, hint):
    request = event.get('request') or {}
    for key in ('data', 'cookies', 'headers', 'query_string'):
        if key in request:
            request[key] = sanitize_mapping(request[key]) if isinstance(request[key], dict) else '[REDACTED]'
    return event


def _to_sentry(exc=None, message=None):
    if not _sentry_enabled:
        return
    try:
        import sentry_sdk
        if exc is not None:
            sentry_sdk.capture_exception(exc)
        elif message:
            sentry_sdk.capture_message(sanitize_text(message))
    except Exception:  # pragma: no cover - Sentry nunca frena el sistema
        pass


# ------------------------------------------------------------------ helpers
def _rel(path):
    try:
        return str(Path(path).resolve().relative_to(Path(settings.BASE_DIR).resolve()))
    except ValueError:
        return Path(path).name


def _project_frame(exc):
    """El último cuadro del traceback que es código del proyecto (si no hay, el último)."""
    frames = tb.extract_tb(exc.__traceback__) if exc.__traceback__ else []
    base = str(Path(settings.BASE_DIR).resolve())
    own = [f for f in frames if str(Path(f.filename).resolve()).startswith(base) and '/.venv/' not in f.filename
           and 'site-packages' not in f.filename]
    frame = (own or frames or [None])[-1]
    return frame


def _code_for(fingerprint):
    from .models import ErrorEvent
    digest = hashlib.sha1(fingerprint.encode()).hexdigest().upper()
    for size in range(4, 12):
        code = f"E-{digest[:size]}"
        if not ErrorEvent.objects.filter(code=code).exclude(fingerprint=fingerprint).exists():
            return code
    return f"E-{digest[:12]}"


def _role(user):
    if user is None or not getattr(user, 'is_authenticated', False):
        return ''
    try:
        from core.decorators import role_badge
        return str(role_badge(user).get('label', ''))[:40]
    except Exception:
        return ''


def _request_info(request):
    if request is None:
        return {}
    user = getattr(request, 'user', None)
    info = {
        'url': request.path[:300],
        'method': request.method or '',
        'user': user if user is not None and user.is_authenticated else None,
        'device_id': (request.headers.get('X-POS-Device') or request.COOKIES.get('impulso-device-id') or '')[:64],
    }
    extra = {}
    if request.method == 'POST' and request.content_type != 'application/json':
        extra['post'] = sanitize_querydict(request.POST)
    if request.GET:
        extra['get_keys'] = sorted(request.GET.keys())[:20]
    info['extra'] = extra
    return info


# ------------------------------------------------------------------ registro
def _store(*, fingerprint, category, severity, message, exc_type='', location='', traceback_text='', url='',
           method='', user=None, device_id='', extra=None, version=None):
    from .models import ErrorEvent

    now = timezone.now()
    version = version or get_version()
    message = sanitize_text(message, limit=500)
    traceback_text = sanitize_text(traceback_text, limit=20000)
    extra = sanitize_mapping(extra or {})
    url = sanitize_text(url, limit=300)
    # La captura no debe quedar atada a una transacción del pedido que se va a deshacer
    with transaction.atomic():
        event = ErrorEvent.objects.select_for_update().filter(fingerprint=fingerprint).first()
        if event is None:
            try:
                with transaction.atomic():
                    return ErrorEvent.objects.create(
                        fingerprint=fingerprint, code=_code_for(fingerprint), category=category, severity=severity,
                        exc_type=exc_type[:120], message=message, location=location[:300], traceback=traceback_text,
                        url=url, method=method[:10], pages=[url] if url else [], user=user, role=_role(user),
                        device_id=device_id[:64], version=version, first_version=version, extra=extra,
                        first_seen=now, last_seen=now, window_start=now, window_count=1)
            except IntegrityError:
                event = ErrorEvent.objects.select_for_update().get(fingerprint=fingerprint)
        fields = {'count': F('count') + 1, 'last_seen': now, 'message': message, 'version': version,
                  'severity': severity}
        if traceback_text:
            fields['traceback'] = traceback_text
        if url:
            fields['url'] = url
            if url not in event.pages:
                fields['pages'] = (event.pages + [url])[-MAX_PAGES:]
        if method:
            fields['method'] = method[:10]
        if user is not None:
            fields['user'] = user
            fields['role'] = _role(user)
        if device_id:
            fields['device_id'] = device_id[:64]
        if extra:
            fields['extra'] = extra
        if now - event.window_start > WINDOW:
            fields.update(window_start=now, window_count=1)
        else:
            fields['window_count'] = F('window_count') + 1
        if event.reopens_with(version):
            fields['status'] = ErrorEvent.REOPENED
        ErrorEvent.objects.filter(pk=event.pk).update(**fields)
        event.refresh_from_db()
        return event


def _safely(func, *args, **kwargs):
    try:
        if connection.needs_rollback:
            # Dentro de una transacción rota no se puede escribir: queda en el log del servidor
            logger.error("No se registró el error en el Centro de diagnóstico (transacción rota): %s", kwargs.get('message'))
            return None
        return func(*args, **kwargs)
    except Exception:
        logger.exception("No se pudo registrar el error en el Centro de diagnóstico")
        return None


def record_exception(exc, request=None, category=None, severity=None):
    """Excepción no manejada (middleware y handler500). Devuelve el ErrorEvent (o None)."""
    from .models import ErrorEvent

    frame = _project_frame(exc)
    location = f"{_rel(frame.filename)}:{frame.name}:{frame.lineno}" if frame else ''
    exc_type = f"{type(exc).__module__}.{type(exc).__qualname__}".replace('builtins.', '')
    fingerprint = hashlib.sha256(f"exc|{exc_type}|{location}".encode()).hexdigest()
    info = _request_info(request)
    text = ''.join(tb.format_exception(type(exc), exc, exc.__traceback__))
    _to_sentry(exc=exc)
    return _safely(_store, fingerprint=fingerprint, category=category or ErrorEvent.CAT_SERVER,
                   severity=severity or ErrorEvent.SEV_CRITICAL, message=f"{type(exc).__name__}: {exc}",
                   exc_type=exc_type, location=location, traceback_text=text, url=info.get('url', ''),
                   method=info.get('method', ''), user=info.get('user'), device_id=info.get('device_id', ''),
                   extra=info.get('extra'))


def record_process_error(category, message, *, key=None, severity=None, request=None, user=None, device_id='',
                         extra=None, traceback_text='', url=''):
    """
    §3.3: fallas de proceso (sincronización, ARCA, tareas programadas, impresión). `key` agrupa las
    repeticiones (por defecto, el mensaje).
    """
    from .models import ErrorEvent

    fingerprint = hashlib.sha256(f"proc|{category}|{key or message}".encode()).hexdigest()
    info = _request_info(request)
    _to_sentry(message=f"[{category}] {message}")
    return _safely(_store, fingerprint=fingerprint, category=category, severity=severity or ErrorEvent.SEV_IMPORTANT,
                   message=message, traceback_text=traceback_text, url=url or info.get('url', ''),
                   method=info.get('method', ''), user=user or info.get('user'),
                   device_id=device_id or info.get('device_id', ''),
                   extra=dict(info.get('extra') or {}, **(extra or {})))


def record_client_error(*, user, kind, message, stack='', url='', device_id='', version='', browser=''):
    """§3.2: error de JavaScript (o de impresión) informado por el navegador."""
    from .models import ErrorEvent

    category = {'print': ErrorEvent.CAT_PRINT, 'sync': ErrorEvent.CAT_SYNC}.get(kind, ErrorEvent.CAT_CLIENT)
    first_line = (stack or '').strip().splitlines()[:2]
    fingerprint = hashlib.sha256(f"js|{category}|{message[:200]}|{'|'.join(first_line)}".encode()).hexdigest()
    return _safely(_store, fingerprint=fingerprint, category=category,
                   severity=ErrorEvent.SEV_IMPORTANT if category != ErrorEvent.CAT_CLIENT else ErrorEvent.SEV_WARNING,
                   message=message, traceback_text=stack, url=url, method='JS', user=user, device_id=device_id,
                   extra={'browser': browser[:200]}, version=version[:40] or None, exc_type=f"JS ({kind})")


def record_broken_link(request):
    """§3.1: 404 de un enlace interno (vino de una pantalla del propio sistema)."""
    from .models import ErrorEvent

    fingerprint = hashlib.sha256(f"404|{request.path}".encode()).hexdigest()
    referer = request.headers.get('Referer', '')
    return _safely(_store, fingerprint=fingerprint, category=ErrorEvent.CAT_BROKEN_LINK, severity=ErrorEvent.SEV_WARNING,
                   message=f"Enlace roto: {request.path}", url=request.path[:300], method=request.method or '',
                   user=request.user if request.user.is_authenticated else None,
                   extra={'desde': sanitize_text(referer.split('?')[0], limit=300)})


def purge_old_events(days=None):
    """§3.4: borra los errores que no se repiten hace más de DIAG_RETENTION_DAYS días."""
    from .models import ErrorEvent
    days = days or getattr(settings, 'DIAG_RETENTION_DAYS', 90)
    deleted, _ = ErrorEvent.objects.filter(last_seen__lt=timezone.now() - timedelta(days=days)).delete()
    return deleted
