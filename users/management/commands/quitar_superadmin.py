"""
SPEC-36 R10: única vía para dar de baja una cuenta de Superadmin (ej. cambio de proveedor técnico).

    python manage.py quitar_superadmin <usuario> --confirmar

- Le quita is_superuser / is_staff y la desactiva. NO la borra: sus ventas, turnos y logs siguen
  apuntando a ella.
- Se niega si quedarían cero Superadmins activos.
- Deja SUPERADMIN_QUITADO en el log de actividad.
- Sin --confirmar solo muestra qué haría.
"""
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import ActivityLog


class Command(BaseCommand):
    help = 'Quita el rol de Superadmin a una cuenta y la desactiva, sin borrarla (SPEC-36).'

    def add_arguments(self, parser):
        parser.add_argument('usuario', help='Nombre de usuario del Superadmin a dar de baja.')
        parser.add_argument('--confirmar', action='store_true', help='Aplica el cambio (sin esto, solo informa).')

    def handle(self, *args, usuario, confirmar, **options):
        with transaction.atomic():
            user = User.objects.select_for_update().filter(username=usuario).first()
            if user is None:
                raise CommandError(f"No existe el usuario '{usuario}'.")
            if not user.is_superuser:
                raise CommandError(f"'{usuario}' no es Superadmin: no hay nada que quitar.")
            others = User.objects.select_for_update().filter(is_superuser=True, is_active=True).exclude(pk=user.pk)
            if not others.exists():
                raise CommandError(
                    f"'{usuario}' es el único Superadmin activo: si se lo quita, el sistema queda sin acceso "
                    "técnico. Creá otro antes (ensure_superuser o createsuperuser) y volvé a correr el comando.")

            self.stdout.write(
                f"Se va a quitar el rol de Superadmin a '{usuario}': deja de ser superusuario y staff y se "
                "desactiva. La cuenta NO se borra (se conservan sus registros históricos). "
                f"Superadmins activos que quedan: {', '.join(others.values_list('username', flat=True))}.")
            if not confirmar:
                self.stdout.write(self.style.WARNING("Simulación: no se cambió nada. Agregá --confirmar para aplicarlo."))
                return

            user.is_superuser = False
            user.is_staff = False
            user.is_active = False
            user._allow_superadmin_removal = True
            user.save(update_fields=['is_superuser', 'is_staff', 'is_active'])
            ActivityLog.objects.create(
                user=user, action='SUPERADMIN_QUITADO', module='Usuarios',
                details=f"Cuenta técnica '{usuario}': se quitó Superadmin y se desactivó con el comando "
                        "quitar_superadmin (servidor). No se borró.")
        self.stdout.write(self.style.SUCCESS(f"Listo: '{usuario}' ya no es Superadmin y quedó desactivado."))
