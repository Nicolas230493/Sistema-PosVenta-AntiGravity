"""
SPEC-AUDIT-26: auditor de bugs del sistema. Desde la SPEC-38 es un alias de
`python manage.py diagnostico --solo-auditoria` (la lógica vive en diagnostics/audit_runner.py).

    python manage.py audit_system_bugs                 # las 5 capas
    python manage.py audit_system_bugs --layers 1,2    # solo algunas capas
    python manage.py audit_system_bugs --no-sandbox    # sin pruebas dinámicas (capas 4-5 y fórmulas)
    python manage.py audit_system_bugs --markdown REPORTE.md --json salida.json
    python manage.py audit_system_bugs --fail-on MEDIO

Los controles sobre datos (capas 1 y 2) solo leen la base configurada.
Las pruebas dinámicas (matriz de roles, sync offline, stock, Ganancia Neta) corren en una base
temporal creada para la ocasión (como la de los tests) que se borra al terminar: nunca tocan los datos reales.

Código de salida: 0 sin hallazgos de severidad >= --fail-on (por defecto ALTO); 1 si los hay; 2 si el auditor falló.
"""
from django.core.management.base import BaseCommand

from diagnostics.audit_runner import add_audit_arguments, run_audit


class Command(BaseCommand):
    help = ('SPEC-AUDIT-26 (alias de `diagnostico --solo-auditoria`): busca bugs contables, de stock, de frontend, '
            'de permisos y de sincronización offline.')

    def add_arguments(self, parser):
        add_audit_arguments(parser)

    def handle(self, *args, **options):
        run_audit(self, options)
