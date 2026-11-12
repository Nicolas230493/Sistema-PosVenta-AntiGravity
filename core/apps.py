from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    def ready(self):
        # SPEC-PROD-30 §30.2.2: contar intentos fallidos y limpiar el contador al entrar
        from django.contrib.auth.signals import user_logged_in, user_login_failed

        from . import throttle

        def on_failure(sender, credentials, request=None, **kwargs):
            if request is not None and getattr(request, 'login_locked_seconds', 0):
                return  # ya bloqueado: no se alarga el bloqueo
            throttle.register_failure(credentials.get('username', ''), request)

        def on_success(sender, request, user, **kwargs):
            throttle.reset_user(user.get_username(), request)

        user_login_failed.connect(on_failure, dispatch_uid='core.throttle.failure')
        user_logged_in.connect(on_success, dispatch_uid='core.throttle.success')
