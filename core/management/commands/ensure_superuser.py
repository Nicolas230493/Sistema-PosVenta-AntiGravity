"""
Crea el superusuario de forma idempotente a partir de variables de entorno (lo corre build.sh).

SPEC-PROD-30 §30.2.1: nunca más admin/admin.
- Producción (DEBUG=False): DJANGO_SUPERUSER_PASSWORD es obligatoria y tiene que pasar los
  validadores de contraseña de Django; si falta o es débil, el comando falla y el build se corta.
- Desarrollo / demo: si falta, se genera una contraseña aleatoria y se muestra una sola vez.
- Si ya existe un superusuario con la contraseña por defecto "admin" (de un despliegue viejo),
  se le pone la de la variable de entorno; en producción, sin variable, el build falla.
"""
import os
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

# Auditoría 12-11 §4: el db.sqlite3 que quedó en el historial de git trae al superusuario "admin" con
# una clave trivial. Cualquiera de estas (o el propio nombre de usuario) se reemplaza en el próximo deploy.
DEFAULT_WEAK_PASSWORDS = (
    'admin', 'admin123', 'admin1234', 'administrador', 'password', 'contraseña', 'clave',
    '1234', '12345', '123456', '12345678', '123456789', 'qwerty', 'pos', 'impulso', 'impulsosmart',
)


class Command(BaseCommand):
    help = 'Crea el superusuario de forma idempotente a partir de variables de entorno.'

    def handle(self, *args, **kwargs):
        production = getattr(settings, 'IS_PRODUCTION', not settings.DEBUG)
        username = os.getenv('DJANGO_SUPERUSER_USERNAME', 'admin')
        email = os.getenv('DJANGO_SUPERUSER_EMAIL', 'admin@impulsosmart.com')
        password = os.getenv('DJANGO_SUPERUSER_PASSWORD') or ''

        User = get_user_model()
        user = User.objects.filter(username=username).first()

        if password:
            self._validate(password, username, production)
        elif production:
            raise CommandError(
                "DJANGO_SUPERUSER_PASSWORD no está definida. En producción no se crean credenciales por "
                "defecto: definila en las variables de entorno (Render > Environment) y volvé a desplegar.")

        if user is not None:
            if any(user.check_password(weak) for weak in DEFAULT_WEAK_PASSWORDS + (username,)):
                if not password:
                    password = self._random_password()
                user.set_password(password)
                user.save(update_fields=['password'])
                self.stdout.write(self.style.WARNING(
                    f"El superusuario '{username}' tenía la contraseña por defecto: se reemplazó."))
                return
            self.stdout.write(f"Superusuario '{username}' ya existe. Sin cambios.")
            return

        if not password:
            password = self._random_password()
        User.objects.create_superuser(username=username, email=email, password=password)
        self.stdout.write(self.style.SUCCESS(f"Superusuario '{username}' creado."))

    def _validate(self, password, username, production):
        if password.lower() in DEFAULT_WEAK_PASSWORDS or password.lower() == username.lower():
            raise CommandError("DJANGO_SUPERUSER_PASSWORD es una contraseña conocida (admin, 123456, el nombre "
                               "de usuario...): elegí otra.")
        if not production:
            return
        try:
            validate_password(password, get_user_model()(username=username))
        except ValidationError as e:
            raise CommandError("DJANGO_SUPERUSER_PASSWORD es débil: " + " ".join(e.messages))

    def _random_password(self):
        password = secrets.token_urlsafe(12)
        self.stdout.write(self.style.WARNING(
            f"DJANGO_SUPERUSER_PASSWORD no definida (desarrollo): contraseña generada → {password}  "
            "(se muestra una sola vez)"))
        return password
