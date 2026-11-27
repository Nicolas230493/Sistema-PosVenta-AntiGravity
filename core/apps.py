from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    def ready(self):
        from django.contrib.auth.signals import user_logged_in, user_login_failed

        from .signals import record_login_failure, reset_login_attempts

        user_login_failed.connect(
            record_login_failure, dispatch_uid='core.throttle.failure', weak=False,
        )
        user_logged_in.connect(
            reset_login_attempts, dispatch_uid='core.throttle.success', weak=False,
        )
