from django.core.management.base import BaseCommand

from core.decorators import ROLE_GROUPS, ensure_role_group

# SPEC-DB-16 §16.1.4. core.decorators y RoleAccessMiddleware aceptan singular y plural.


class Command(BaseCommand):
    help = 'Configura los grupos de roles iniciales para el sistema (idempotente).'

    def handle(self, *args, **kwargs):
        for name in ROLE_GROUPS:
            ensure_role_group(name)

        self.stdout.write(self.style.SUCCESS(f"Grupos {', '.join(ROLE_GROUPS)} configurados correctamente."))
