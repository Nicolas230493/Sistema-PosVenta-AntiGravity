"""Utilidades compartidas por las capas del auditor."""
import os
from pathlib import Path

from django.conf import settings

SKIP_DIRS = {'.venv', 'venv', 'node_modules', 'staticfiles', '__pycache__', '.git', 'migrations', 'media'}


def base_dir():
    return Path(settings.BASE_DIR)


def rel(path):
    try:
        return str(Path(path).resolve().relative_to(base_dir().resolve()))
    except ValueError:
        return str(path)


def read(path):
    try:
        return Path(path).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return ''


def line_of(path, needle, after=None):
    """Línea (1-based) de `needle` en `path` (relativo al proyecto), opcionalmente después de `after`."""
    started = after is None
    for number, text in enumerate(read(base_dir() / path).splitlines(), 1):
        if not started and after in text:
            started = True
        if started and needle in text:
            return number
    return 0


def line_at(text, offset):
    return text.count('\n', 0, offset) + 1


APP_DIRS = ('core', 'customers', 'finance', 'products', 'sales', 'suppliers', 'users', 'pos_system', 'static', 'templates')


def project_files(*suffixes, include_tests=False):
    """Archivos de las apps del sistema con esas extensiones (sin migraciones, tests ni el propio auditor)."""
    root = base_dir()
    paths = []
    for top in APP_DIRS:
        for dirpath, dirnames, filenames in os.walk(root / top):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith('.')]
            paths.extend(Path(dirpath) / f for f in filenames)
    for path in sorted(paths):
        if path.suffix not in suffixes:
            continue
        name = path.name
        if not include_tests and (name.startswith('tests') or name.startswith('test_') or 'audit' in path.parts):
            continue
        yield path


def template_files():
    root = base_dir()
    files = list((root / 'templates').rglob('*.html'))
    for app_templates in root.glob('*/templates'):
        files.extend(app_templates.rglob('*.html'))
    return sorted(set(files))


def template_name(path):
    """Nombre con el que Django carga la plantilla (sales/pos.html)."""
    parts = Path(path).parts
    idx = len(parts) - 1 - list(reversed(parts)).index('templates')
    return '/'.join(parts[idx + 1:])
