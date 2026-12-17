"""
SPEC-38 §4.2 — Sistema (solo Superadmin).

En la PC del programador (DEBUG=True sin un dominio público) los chequeos de backup, https y clave
no aplican: son de la instalación real. DIAG_PRODUCTION=True en el entorno los fuerza.
"""
import os
import shutil
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.utils import timezone

from core.backup import create_backup

from .base import AREA_SYSTEM, FIX_GUIDED, FIX_MANUAL, Check, Hit, NotApplicable, url
from .registry import register

LOCAL_HOSTS = {'localhost', '127.0.0.1', '[::1]', '::1', 'testserver', ''}
BACKUP_OK_ACTIONS = ('Backup creado', 'Descarga de backup')
BACKUP_FAILED_ACTION = 'Backup falló'


def public_hosts():
    hosts = [h for h in settings.ALLOWED_HOSTS if h.lstrip('.') not in LOCAL_HOSTS and h != '*']
    if os.getenv('RENDER_EXTERNAL_HOSTNAME'):
        hosts.append(os.getenv('RENDER_EXTERNAL_HOSTNAME'))
    return hosts


def is_production():
    forced = getattr(settings, 'DIAG_PRODUCTION', None)
    if forced is not None:
        return bool(forced)
    return bool(public_hosts()) or not settings.DEBUG and not getattr(settings, 'IS_TESTING', False)


def _require_production():
    if not is_production():
        raise NotApplicable('Instalación de desarrollo (DEBUG sin dominio público).')


class _System(Check):
    area = AREA_SYSTEM
    fix_kind = FIX_MANUAL


@register
class Backup(_System):
    code = 'sistema.backup'
    title = 'Backup atrasado o fallido'
    explanation = 'El último backup correcto es de hace más de 26 horas, o el último intento falló.'
    why = 'Si se rompe el disco o la base, se pierde todo lo que no está en un backup.'
    severity = 'critico'
    fix_kind = FIX_GUIDED

    def applicable(self):
        _require_production()

    @staticmethod
    def last_backups():
        from core.models import ActivityLog
        ok = (ActivityLog.objects.filter(action__in=BACKUP_OK_ACTIONS, module__in=('Backup', 'Herramientas'))
              .order_by('-timestamp').values_list('timestamp', flat=True).first())
        failed = (ActivityLog.objects.filter(module='Backup', action=BACKUP_FAILED_ACTION)
                  .order_by('-timestamp').values_list('timestamp', 'details').first())
        return ok, failed

    def run(self):
        ok, failed = self.last_backups()
        limit = timezone.now() - timedelta(hours=26)
        last_failed = failed and (ok is None or failed[0] > ok)
        if ok and ok >= limit and not last_failed:
            return []
        if last_failed:
            message = f"El último backup falló ({timezone.localtime(failed[0]):%d/%m/%Y %H:%M})."
        elif ok:
            message = f"El último backup correcto es del {timezone.localtime(ok):%d/%m/%Y %H:%M}."
        else:
            message = 'No hay registro de ningún backup.'
        return [Hit(key='backup', message=message,
                    data={'last_ok': str(ok) if ok else None, 'last_failed': str(failed[0]) if failed else None},
                    tech=f"Último backup OK: {ok}; último fallido: {failed[0] if failed else None}")]

    def options(self, finding):
        return [{'value': 'ahora', 'label': 'Hacer backup ahora (queda guardado en el servidor)', 'input': None}]

    def preview(self, finding, option=None, params=None):
        return [f"Se crea un backup completo de la base en {backup_dir()}.",
                'También lo podés descargar desde Herramientas → Descargar backup.']

    def apply(self, finding, *, option=None, params=None, user=None):
        from core.models import ActivityLog
        try:
            path = create_backup(backup_dir())
        except Exception as exc:
            ActivityLog.objects.create(user=user, module='Backup', action=BACKUP_FAILED_ACTION, details=str(exc)[:500])
            from ..runner import FixError
            raise FixError(f"El backup falló: {exc}")
        ActivityLog.objects.create(user=user, module='Backup', action='Backup creado',
                                   details=f"Desde el Centro de diagnóstico: {os.path.basename(path)}")
        return {'action': f"Backup creado: {os.path.basename(path)}", 'before': finding.data,
                'after': {'file': os.path.basename(path)}}

    def links(self, finding):
        return [('Descargar backup', url('products:download_backup'))]


def backup_dir():
    return str(getattr(settings, 'BACKUP_DIR', None) or os.path.join(settings.BASE_DIR, 'backups'))


@register
class Migraciones(_System):
    code = 'sistema.migraciones'
    title = 'Migraciones pendientes'
    explanation = 'La base no tiene aplicadas todas las migraciones del código.'
    why = 'Pantallas nuevas pueden fallar con error 500.'
    severity = 'critico'

    def run(self):
        from django.db.migrations.executor import MigrationExecutor
        executor = MigrationExecutor(connection)
        plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if not plan:
            return []
        names = [f"{m.app_label}.{m.name}" for m, _ in plan]
        return [Hit(key='migraciones', message=f"Faltan {len(names)} migraciones. Correr `python manage.py migrate`.",
                    data={'pending': names[:30]}, tech=f"Migraciones pendientes: {', '.join(names[:30])}")]


@register
class Debug(_System):
    code = 'sistema.debug'
    title = 'DEBUG activado en producción'
    explanation = 'El sistema corre con DEBUG=True en una dirección pública.'
    why = 'Ante un error se mostrarían datos internos y es más lento.'
    severity = 'critico'

    def run(self):
        if not (settings.DEBUG and public_hosts()):
            return []
        return [Hit(key='debug', message='DEBUG=True en producción: poner DEBUG=False en las variables del hosting.',
                    data={'hosts': public_hosts()}, tech='settings.DEBUG=True con ALLOWED_HOSTS públicos')]


@register
class Https(_System):
    code = 'sistema.https'
    title = 'Sitio sin https'
    explanation = 'El sistema no obliga a usar https.'
    why = 'Sin https la cámara (lector de códigos) y la instalación como app (PWA) no funcionan, y las claves viajan sin cifrar.'
    severity = 'importante'

    def applicable(self):
        _require_production()

    def run(self):
        if getattr(settings, 'SECURE_SSL_REDIRECT', False):
            return []
        return [Hit(key='https', message='El sitio no redirige a https. Activar https en el hosting (SECURE_SSL_REDIRECT).',
                    data={'ssl_redirect': False}, tech='SECURE_SSL_REDIRECT=False')]


@register
class Secret(_System):
    code = 'sistema.secret'
    title = 'SECRET_KEY débil'
    explanation = 'La clave secreta de Django es la de fábrica o es corta.'
    why = 'Con esa clave alguien podría falsificar sesiones.'
    severity = 'critico'

    def applicable(self):
        _require_production()

    def run(self):
        key = settings.SECRET_KEY or ''
        if len(key) >= 50 and not key.startswith('django-insecure') and len(set(key)) >= 5:
            return []
        return [Hit(key='secret', message='Definir una SECRET_KEY larga y al azar en las variables del hosting.',
                    data={'length': len(key)}, tech=f"SECRET_KEY débil (largo {len(key)})")]


def database_size_mb():
    if connection.vendor == 'sqlite':
        name = str(connection.settings_dict.get('NAME') or '')
        return os.path.getsize(name) / 1024 / 1024 if name and os.path.exists(name) else None
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_database_size(current_database())')
            return cursor.fetchone()[0] / 1024 / 1024
    return None


@register
class Disco(_System):
    code = 'sistema.disco'
    title = 'Base o disco casi llenos'
    explanation = 'La base de datos o el disco superan el 80 % del límite.'
    why = 'Cuando se llena, el sistema deja de guardar ventas.'
    severity = 'importante'

    def run(self):
        hits = []
        limit = float(getattr(settings, 'DIAG_DB_LIMIT_MB', 0) or 0)
        size = database_size_mb()
        if limit and size is not None and size > limit * 0.8:
            hits.append(Hit(key='base', message=f"La base ocupa {size:.0f} MB de {limit:.0f} MB ({size / limit:.0%}).",
                            data={'size_mb': round(size), 'limit_mb': limit}, tech=f"DB {size:.1f} MB / {limit} MB"))
        try:
            usage = shutil.disk_usage(settings.BASE_DIR)
        except OSError:
            usage = None
        if usage and usage.total and usage.used / usage.total > 0.8:
            hits.append(Hit(key='disco', message=f"El disco está al {usage.used / usage.total:.0%}.",
                            data={'percent': round(usage.used / usage.total * 100)},
                            tech=f"Disco {usage.used / usage.total:.1%} usado"))
        return hits


@register
class ErroresRepetidos(_System):
    code = 'sistema.errores'
    title = 'Un error se repite mucho'
    explanation = 'Un mismo error ocurrió más de 10 veces en las últimas 24 horas.'
    why = 'Algo está fallando seguido y conviene que lo vea el programador.'
    severity = 'importante'

    def run(self):
        from ..models import ErrorEvent
        since = timezone.now() - timedelta(hours=24)
        rows = (ErrorEvent.objects.filter(window_start__gte=since, window_count__gt=10)
                .exclude(status=ErrorEvent.RESOLVED).values_list('id', 'code', 'message', 'window_count'))
        return [Hit(key=f'error:{code}', message=f"El error {code} ocurrió {n} veces en 24 h: {message[:120]}",
                    data={'error_id': pk, 'code': code},
                    tech=f"ErrorEvent {code} (id={pk}): {n} veces en 24 h") for pk, code, message, n in rows]
