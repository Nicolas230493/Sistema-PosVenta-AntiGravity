"""
SPEC-STRESS-24 §24.1: settings aislados para la prueba de estrés.

Hereda la configuración real del proyecto y solo cambia la base de datos (efímera, fuera del
repositorio) y lo mínimo para servir en HTTP plano sin collectstatic. Nunca apunta a db.sqlite3.

Variables:
    STRESS_DATABASE_URL  postgres://... -> PostgreSQL (perfil Render + Neon/Supabase)
    STRESS_DB_PATH       ruta del SQLite efímero (por defecto /tmp/impulso_stress_test.sqlite3)
    STRESS_DEBUG         '1' para DEBUG=True (no se usa en las mediciones: infla la RAM)
"""
import os
from pathlib import Path

os.environ.setdefault('SECRET_KEY', 'stress-only-key-' + 'x' * 60)
os.environ['DEBUG'] = 'True' if os.getenv('STRESS_DEBUG') == '1' else 'False'
# El .env del proyecto podría traer un DATABASE_URL real: se anula antes de importar settings
os.environ['DATABASE_URL'] = ''

from pos_system.settings import *  # noqa: E402,F401,F403
from pos_system.settings import BASE_DIR  # noqa: E402

DEBUG = os.getenv('STRESS_DEBUG') == '1'
# Auditoría 12-11 §11: solo local ('testserver' es el host del cliente de pruebas de Django)
ALLOWED_HOSTS = ['127.0.0.1', 'localhost', '[::1]', 'testserver']
# Los datasets simulan descuentos de cajero por montos fijos ($50-600) también en tickets chicos
POS_CASHIER_MAX_DISCOUNT_PERCENT = os.getenv('POS_CASHIER_MAX_DISCOUNT_PERCENT', '100')
CSRF_TRUSTED_ORIGINS = ['http://127.0.0.1', 'http://localhost']
SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
SECURE_HSTS_SECONDS = 0
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

STRESS_DATABASE_URL = os.getenv('STRESS_DATABASE_URL', '')
if STRESS_DATABASE_URL.startswith(('postgres://', 'postgresql://')):
    import dj_database_url
    # Igual que producción (conn_max_age=600), sin SSL en el contenedor local
    DATABASES = {'default': dj_database_url.parse(STRESS_DATABASE_URL, conn_max_age=600, ssl_require=False)}
else:
    STRESS_DB_PATH = Path(os.getenv('STRESS_DB_PATH', '/tmp/impulso_stress_test.sqlite3')).resolve()
    if STRESS_DB_PATH == (BASE_DIR / 'db.sqlite3').resolve() or BASE_DIR.resolve() in STRESS_DB_PATH.parents:
        raise RuntimeError('SPEC-STRESS-24 §24.1: la base de estrés debe estar fuera del repositorio.')
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': STRESS_DB_PATH}}

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'stderr': {'class': 'logging.StreamHandler'}},
    'loggers': {'django.request': {'handlers': ['stderr'], 'level': 'ERROR'},
                'sales': {'handlers': ['stderr'], 'level': 'ERROR'}},
}
