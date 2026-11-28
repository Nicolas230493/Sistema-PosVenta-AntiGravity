from django.core.management.base import BaseCommand

from core.decorators import ROLE_GROUPS, ensure_role_group

# SPEC-DB-16 §16.1.4. core.decorators y RoleAccessMiddleware aceptan singular y plural.
# SPEC-33: también deja las filas de Permisos por rol que falten con su valor de fábrica
# (no pisa lo que el Dueño o el Superadmin ya eligieron).


class Command(BaseCommand):
    help = 'Configura los grupos de roles iniciales y los permisos por rol de fábrica que falten (idempotente).'

    def handle(self, *args, **kwargs):
        from core.capabilities import ensure_default_rows

        for name in ROLE_GROUPS:
            ensure_role_group(name)
        created = ensure_default_rows()

        self.stdout.write(self.style.SUCCESS(
            f"Grupos {', '.join(ROLE_GROUPS)} configurados correctamente. "
            f"Permisos por rol: {created} filas de fábrica agregadas."
        ))
