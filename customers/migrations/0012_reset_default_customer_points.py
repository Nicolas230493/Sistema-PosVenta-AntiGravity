"""SPEC-FIX-25 BUG-01: Consumidor Final no acumula puntos; se anulan los ya acumulados."""
from django.db import migrations


def reset_default_customer_points(apps, schema_editor):
    Customer = apps.get_model('customers', 'Customer')
    Customer.objects.filter(dni_cuit='00000000').update(points=0)


class Migration(migrations.Migration):

    dependencies = [
        ('customers', '0011_customer_price_list'),
    ]

    operations = [
        migrations.RunPython(reset_default_customer_points, migrations.RunPython.noop),
    ]
