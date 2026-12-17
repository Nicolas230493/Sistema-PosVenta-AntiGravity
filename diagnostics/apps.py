from django.apps import AppConfig


class DiagnosticsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'diagnostics'
    verbose_name = 'Centro de diagnóstico'

    def ready(self):
        from . import checks  # noqa: F401  registra el catálogo de chequeos
        from .capture import init_sentry
        init_sentry()
