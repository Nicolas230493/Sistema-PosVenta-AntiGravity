"""
WSGI del benchmark: la aplicación real del proyecto y, opcionalmente, una demora fija por
consulta SQL (STRESS_DB_RTT_MS) para emular la red hasta un PostgreSQL administrado
(Neon/Supabase). No toca el código del sistema: envuelve el cursor desde afuera.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'stress.settings_stress')

from django.core.wsgi import get_wsgi_application  # noqa: E402
from django.db import connections  # noqa: E402

_application = get_wsgi_application()
RTT = float(os.getenv('STRESS_DB_RTT_MS', '0')) / 1000


def _rtt_wrapper(execute, sql, params, many, context):
    time.sleep(RTT)
    return execute(sql, params, many, context)


def application(environ, start_response):
    if not RTT:
        return _application(environ, start_response)
    with connections['default'].execute_wrapper(_rtt_wrapper):
        return _application(environ, start_response)
