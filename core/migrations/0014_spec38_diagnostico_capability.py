from django.db import migrations

CODES = ('diagnostico.ver',)


def create_defaults(apps, schema_editor):
    """SPEC-38 §5.1: filas de fábrica de diagnostico.ver en las bases ya migradas (apagado)."""
    from core.capabilities import CATALOG_BY_CODE, ROLES

    RoleCapability = apps.get_model('core', 'RoleCapability')
    existing = set(RoleCapability.objects.filter(code__in=CODES).values_list('role', 'code'))
    RoleCapability.objects.bulk_create([
        RoleCapability(role=role, code=code, enabled=CATALOG_BY_CODE[code].default_for(role))
        for role in ROLES for code in CODES if (role, code) not in existing
    ])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0013_spec37_promo_capabilities'),
    ]

    operations = [
        migrations.RunPython(create_defaults, migrations.RunPython.noop),
    ]
