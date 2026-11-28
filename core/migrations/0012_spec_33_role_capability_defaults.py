from django.db import migrations


def create_defaults(apps, schema_editor):
    """SPEC-33 §3: una fila por rol y función con el valor de fábrica (reproduce los permisos de antes)."""
    from core.capabilities import CATALOG, ROLES

    RoleCapability = apps.get_model('core', 'RoleCapability')
    existing = set(RoleCapability.objects.values_list('role', 'code'))
    RoleCapability.objects.bulk_create([
        RoleCapability(role=role, code=cap.code, enabled=cap.default_for(role))
        for role in ROLES for cap in CATALOG if (role, cap.code) not in existing
    ])


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0011_spec_33_role_capability'),
    ]

    operations = [
        migrations.RunPython(create_defaults, migrations.RunPython.noop),
    ]
