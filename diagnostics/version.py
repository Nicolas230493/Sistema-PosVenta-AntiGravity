"""
SPEC-38 §7: versión visible del sistema.

- La versión sale del archivo VERSION de la raíz del proyecto (ej. 1.0.0).
- El commit corto sale, en este orden, de la variable IMPULSO_COMMIT, de RENDER_GIT_COMMIT (Render la
  define sola), del archivo BUILD_COMMIT que escribe build.sh, o de git si el proyecto es un repositorio.
"""
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

from django.conf import settings

UNKNOWN = 'sin versión'


def _root():
    return Path(settings.BASE_DIR)


@lru_cache(maxsize=1)
def get_version():
    try:
        text = (_root() / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        return UNKNOWN
    return text.splitlines()[0].strip() if text else UNKNOWN


@lru_cache(maxsize=1)
def get_commit():
    for name in ('IMPULSO_COMMIT', 'RENDER_GIT_COMMIT'):
        value = (os.getenv(name) or '').strip()
        if value:
            return value[:7]
    try:
        value = (_root() / 'BUILD_COMMIT').read_text(encoding='utf-8').strip()
        if value:
            return value[:7]
    except OSError:
        pass
    try:
        result = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=_root(), capture_output=True,
                                text=True, timeout=3)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()[:7]
    except (OSError, subprocess.SubprocessError):
        pass
    return ''


def version_key(value):
    """'2.0.10' > '2.0.9'. Lo que no es número se ignora; vacío es la versión más vieja."""
    return tuple(int(part) for part in re.findall(r'\d+', value or ''))
