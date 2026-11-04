from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase
from django.utils import timezone

from products.models import Category, Product
from sales.models import Promotion

import stress.generate_dataset as gd


class ServerTotalTests(TestCase):
    """
    El generador de estrés calcula el total igual que el servidor para armar pagos exactos.
    Con promociones vigentes debe usar load_active_promotions() (SPEC-FIX-25 R3), como sales/services.py.
    """

    def setUp(self):
        hoy = timezone.localdate()
        self.lacteos = Category.objects.create(name='Lácteos')
        self.leche = Product.objects.create(name='Leche 1 L', price=Decimal('1000.00'), category=self.lacteos)
        self.alfajor = Product.objects.create(name='Alfajor', price=Decimal('800.00'))
        self.arroz = Product.objects.create(name='Arroz 1 kg', price=Decimal('1500.00'))

        lacteos_10 = Promotion.objects.create(name='Lácteos -10%', promo_type='PERCENT', discount_percentage=Decimal('10'),
                                              start_date=hoy - timedelta(days=1), end_date=hoy + timedelta(days=1))
        lacteos_10.categories.add(self.lacteos)
        dos_por_uno = Promotion.objects.create(name='2x1 Alfajor', promo_type='FIXED_QTY', fixed_qty=2,
                                               fixed_price=Decimal('800.00'),
                                               start_date=hoy - timedelta(days=1), end_date=hoy + timedelta(days=1))
        dos_por_uno.products.add(self.alfajor)
        vencida = Promotion.objects.create(name='Vencida', promo_type='PERCENT', discount_percentage=Decimal('50'),
                                           start_date=hoy - timedelta(days=10), end_date=hoy - timedelta(days=5))
        vencida.products.add(self.arroz)

        self.sim = SimpleNamespace(by_id={p.id: p for p in (self.leche, self.alfajor, self.arroz)})

    def test_total_con_promociones_vigentes(self):
        cart = [{'id': self.leche.id, 'qty': '2'},    # 2 x 900 = 1800 (-10% por categoría)
                {'id': self.alfajor.id, 'qty': '3'},  # 2x1 (pack 800 + 1 suelto 800) / 3 = 533,33 c/u -> 1599,99
                {'id': self.arroz.id, 'qty': '1'}]    # promo vencida: 1500
        total = gd.Sim.server_total(self.sim, cart, None, Decimal('0'), Decimal('0'), 0)
        # Igual que sales/services.py: redondea el precio unitario promocional antes de multiplicar
        self.assertEqual(total, Decimal('4899.99'))

    def test_descuento_recargo_y_puntos(self):
        cart = [{'id': self.arroz.id, 'qty': '2'}]
        total = gd.Sim.server_total(self.sim, cart, None, Decimal('100.00'), Decimal('50.00'), 30)
        self.assertEqual(total, Decimal('2920.00'))
