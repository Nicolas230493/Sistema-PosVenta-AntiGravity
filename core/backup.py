"""
SPEC-PROD-30 §30.1.1: respaldo de la base independiente del motor.

- SQLite: copia consistente con la API de backup de SQLite (sirve aunque el POS esté escribiendo;
  copiar el archivo a mano puede dejar una copia corrupta), comprimida en .sqlite3.gz.
- PostgreSQL (Render) u otro motor: volcado JSON de Django (dumpdata --natural-foreign)
  comprimido en .json.gz. Conserva las claves primarias, incluidos los IDs de operador que
  el POS conserva en IndexedDB. No depende de pg_dump y se puede restaurar en cualquier motor.

Restaurar un .json.gz en una base vacía:
    python manage.py migrate
    python manage.py loaddata backup_impulso_smart_AAAA-MM-DD_HHMM.json.gz
Restaurar un .sqlite3.gz: descomprimirlo (gunzip) y usarlo como db.sqlite3.
"""
import gzip
import os
import shutil
import sqlite3
import tempfile

from django.core.management import call_command
from django.db import connection
from django.utils import timezone

FORMAT_SQLITE = 'sqlite'
FORMAT_JSON = 'json'

# Se regeneran solos con migrate, o son datos efímeros: no hacen falta para restaurar
JSON_EXCLUDE = [
    'contenttypes',
    'auth.permission',
    'sessions',
    'core.loginthrottle',
    'finance.posdevice',
]

CONTENT_TYPES = {
    FORMAT_SQLITE: 'application/gzip',
    FORMAT_JSON: 'application/gzip',
}


def default_format():
    return FORMAT_SQLITE if connection.vendor == 'sqlite' else FORMAT_JSON


def backup_filename(fmt, now=None):
    stamp = timezone.localtime(now or timezone.now()).strftime('%Y-%m-%d_%H%M%S')
    extension = 'sqlite3.gz' if fmt == FORMAT_SQLITE else 'json.gz'
    return f'backup_impulso_smart_{stamp}.{extension}'


def create_backup(directory, fmt=None):
    """Escribe el respaldo en `directory` y devuelve la ruta del archivo."""
    fmt = fmt or default_format()
    if fmt not in (FORMAT_SQLITE, FORMAT_JSON):
        raise ValueError(f"Formato de backup desconocido: {fmt}")
    if fmt == FORMAT_SQLITE and connection.vendor != 'sqlite':
        raise ValueError("El formato sqlite solo sirve si la base es SQLite; usá json.")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, backup_filename(fmt))
    fd, pending_path = tempfile.mkstemp(prefix='.backup-', suffix='.gz', dir=directory)
    os.close(fd)
    try:
        if fmt == FORMAT_SQLITE:
            _sqlite_backup(pending_path)
        else:
            # dumpdata comprime solo por la extensión .gz
            call_command('dumpdata', natural_foreign=True,
                         exclude=JSON_EXCLUDE, output=pending_path, verbosity=0)
        os.replace(pending_path, path)
    finally:
        if os.path.exists(pending_path):
            os.unlink(pending_path)
    return path


def _sqlite_backup(path):
    # Se usa la conexión de Django (y no el nombre del archivo): funciona también con la base
    # en memoria de los tests.
    connection.ensure_connection()
    with tempfile.TemporaryDirectory() as tmp:
        raw = os.path.join(tmp, 'copia.sqlite3')
        target = sqlite3.connect(raw)
        try:
            if connection.in_atomic_block:
                # Con una transacción abierta en esta conexión la API de backup espera un bloqueo que
                # no se libera nunca: se vuelca por SQL desde la misma conexión (ve lo ya escrito).
                target.executescript('\n'.join(connection.connection.iterdump()))
            else:
                connection.connection.backup(target)
        finally:
            target.close()
        with open(raw, 'rb') as src, gzip.open(path, 'wb') as dst:
            shutil.copyfileobj(src, dst)


def prune_backups(directory, keep):
    """Deja los `keep` respaldos más nuevos de `directory`. Devuelve los borrados."""
    if not keep or keep < 1:
        return []
    files = sorted(
        (f for f in os.listdir(directory) if f.startswith('backup_impulso_smart_') and f.endswith('.gz')),
        reverse=True,
    )
    removed = []
    for name in files[keep:]:
        os.remove(os.path.join(directory, name))
        removed.append(name)
    return removed
