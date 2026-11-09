"""
SPEC-27: login sin distinguir mayúsculas en el usuario (el celular pone "Cajero1" en lugar de "cajero1").
SPEC-PROD-30 §30.2.2: respeta el bloqueo por intentos fallidos (core/throttle.py).
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class CaseInsensitiveModelBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        if username is None or password is None:
            return None
        username = username.strip()
        # SPEC-PROD-30 §30.2.2: con el usuario o la IP bloqueados no se prueba la contraseña
        from .throttle import seconds_locked
        locked = seconds_locked(username, request)
        if locked:
            if request is not None:
                request.login_locked_seconds = locked
            User().set_password(password)  # mismo tiempo de respuesta
            return None
        matches = list(User._default_manager.filter(**{f'{User.USERNAME_FIELD}__iexact': username})[:2])
        if len(matches) > 1:
            # Usuarios viejos que solo difieren en mayúsculas: se exige el nombre exacto
            matches = [u for u in matches if u.get_username() == username]
        if len(matches) != 1:
            User().set_password(password)  # mismo tiempo de respuesta que con un usuario existente
            return None
        user = matches[0]
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
