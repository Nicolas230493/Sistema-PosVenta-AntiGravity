from django.core.management.base import BaseCommand

from finance.models import PaymentMethod
from products.models import Category
from suppliers.models import Supplier

BASE_SUPPLIERS = ['Avícola Granja', 'Panificadora Central', 'Proveedor General']
BASE_CATEGORIES = ['Pollería', 'Panadería', 'Granja', 'Rebozados', 'Otros']
# SPEC-DB-16 §16.1.4: (nombre, is_digital). "Cuenta Corriente" es la que usa el POS para fiar.
BASE_PAYMENT_METHODS = [
    ('Efectivo', False),
    ('Transferencia', True),
    ('Mercado Pago', True),
    ('Débito/Crédito', True),
    ('Cuenta Corriente', False),
]


class Command(BaseCommand):
    help = 'Asegura la existencia de proveedores, categorías y medios de pago base (idempotente).'

    def handle(self, *args, **kwargs):
        for name in BASE_SUPPLIERS:
            Supplier.objects.get_or_create(name=name)
        for name in BASE_CATEGORIES:
            Category.objects.get_or_create(name=name)
        for name, is_digital in BASE_PAYMENT_METHODS:
            PaymentMethod.objects.get_or_create(name=name, defaults={'is_digital': is_digital})
        self.stdout.write(self.style.SUCCESS('Proveedores, categorías y medios de pago base verificados.'))
