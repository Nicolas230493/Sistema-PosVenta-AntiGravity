from django.db import migrations

SPEC37_CODES = ('pos.promo_elegir', 'pos.promo_quitar', 'promos.ver', 'promos.gestionar')


def create_defaults(apps, schema_editor):
    """SPEC-37 §6: filas de fábrica de las 4 funciones de promociones en las bases ya migradas."""
    from core.capabilities import CATALOG_BY_CODE, ROLES

    RoleCapability = apps.get_model('core', 'RoleCapability')
    existing = set(RoleCapability.objects.filter(code__in=SPEC37_CODES).values_list('role', 'code'))
    RoleCapability.objects.bulk_create([
        RoleCapability(role=role, code=code, enabled=CATALOG_BY_CODE[code].default_for(role))
        for role in ROLES for code in SPEC37_CODES if (role, code) not in existing
    ])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0012_spec_33_role_capability_defaults'),
    ]

    operations = [
        migrations.RunPython(create_defaults, migrations.RunPython.noop),
    ]
