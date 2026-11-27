"""
SPEC-27: el total que muestra el POS (static/js/pos-pricing.js) tiene que ser, al centavo, el que
registra el servidor (sales.services.price_line). Compara las dos cuentas en casos al azar con Node.
"""
import json
import random
import shutil
import subprocess
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from core.decorators import ROLE_CASHIER, set_user_role
from finance.models import CashSession, PaymentMethod
from products.models import Category, Product

from .models import Promotion
from .services import create_sale, price_line

NODE = shutil.which('node')
PRICING_JS = settings.BASE_DIR / 'static' / 'js' / 'pos-pricing.js'
NODE_SCRIPT = """
const pricing = require(process.argv[1]);
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map((c) => {
    const r = pricing.priceLine(c.line, c.promos, c.today);
    return [String(r.unitCents), String(r.subtotalCents), String(r.savingsCents)];
});
process.stdout.write(JSON.stringify(out));
"""


def _promo(kind, rng, product_ids, category_ids):
    return SimpleNamespace(
        promo_type=kind,
        discount_percentage=Decimal(rng.choice(['10', '15', '12.5', '33.33', '7.75', '50'])),
        fixed_qty=rng.choice([2, 3, 4]),
        fixed_price=Decimal(rng.choice(['800', '1599.99', '999.95', '2500.5', '0.99'])),
        day_of_week=rng.choice([None, 0, 2, 4]),
        target_product_ids=set(product_ids),
        target_category_ids=set(category_ids),
    )


def _js_promo(p):
    return {
        'type': p.promo_type, 'discount': str(p.discount_percentage), 'fixed_qty': p.fixed_qty,
        'fixed_price': str(p.fixed_price), 'day': p.day_of_week, 'name': '',
        'product_ids': sorted(p.target_product_ids), 'category_ids': sorted(p.target_category_ids),
    }


class PricingParityTests(SimpleTestCase):
    def setUp(self):
        if not NODE:
            self.skipTest('Node.js no está instalado')

    def run_js(self, cases):
        result = subprocess.run([NODE, '-e', NODE_SCRIPT, str(PRICING_JS)], input=json.dumps(cases),
                                capture_output=True, text=True, timeout=60, check=True)
        return json.loads(result.stdout)

    def test_random_lines_match_server(self):
        rng = random.Random(27)
        today = date(2026, 11, 4)  # miércoles: weekday 2
        cases, expected = [], []
        for _ in range(600):
            product = SimpleNamespace(id=rng.randint(1, 4), category_id=rng.choice([None, 10, 11]))
            fractional = rng.random() < 0.4
            qty = (Decimal(rng.randint(1, 9000)) / 1000) if fractional else Decimal(rng.randint(1, 9))
            price = Decimal(rng.randint(1, 900000)) / 100
            promos = [
                _promo(rng.choice(['PERCENT', 'DAY_DISCOUNT', 'FIXED_QTY']), rng,
                       rng.sample([1, 2, 3, 4], rng.randint(0, 2)), rng.sample([10, 11], rng.randint(0, 1)))
                for _ in range(rng.randint(0, 3))
            ]
            unit, subtotal, savings = price_line(product, qty, price, promos, today)
            expected.append([str(int(v * 100)) for v in (unit, subtotal, savings)])
            cases.append({
                'line': {'productId': product.id, 'categoryId': product.category_id, 'price': str(price), 'qty': str(qty)},
                'promos': [_js_promo(p) for p in promos],
                'today': {'iso': today.isoformat(), 'weekday': today.weekday()},
            })
        got = self.run_js(cases)
        mismatches = [(c, e, g) for c, e, g in zip(cases, expected, got) if e != g]
        self.assertEqual(mismatches[:3], [], f"{len(mismatches)} renglones difieren entre el POS y el servidor")

    def test_two_for_one_odd_quantity_is_exact(self):
        product = SimpleNamespace(id=1, category_id=None)
        promo = SimpleNamespace(promo_type='FIXED_QTY', discount_percentage=Decimal('0'), fixed_qty=2,
                                fixed_price=Decimal('800'), day_of_week=None,
                                target_product_ids={1}, target_category_ids=set())
        unit, subtotal, savings = price_line(product, Decimal('3'), Decimal('800'), [promo], date(2026, 11, 4))
        self.assertEqual((unit, subtotal, savings), (Decimal('533.33'), Decimal('1600.00'), Decimal('800.00')))
        js = self.run_js([{'line': {'productId': 1, 'categoryId': None, 'price': '800', 'qty': '3'},
                           'promos': [_js_promo(promo)], 'today': {'iso': '2026-11-04', 'weekday': 2}}])
        self.assertEqual(js, [['53333', '160000', '80000']])

    def test_promo_outside_dates_is_ignored_by_pos(self):
        promo = {'type': 'PERCENT', 'discount': '10', 'product_ids': [1], 'category_ids': [],
                 'start': '2026-11-05', 'end': '2026-11-30'}
        js = self.run_js([{'line': {'productId': 1, 'categoryId': None, 'price': '100', 'qty': '1'},
                           'promos': [promo], 'today': {'iso': '2026-11-04', 'weekday': 2}}])
        self.assertEqual(js, [['10000', '10000', '0']])


class PromotionsSaleTests(TestCase):
    """Ventas reales con promociones por categoría, por día y pack, y pago mixto."""

    def setUp(self):
        self.user = User.objects.create_user(username='cajero27', password='x')
        set_user_role(self.user, ROLE_CASHIER)
        CashSession.objects.create(user=self.user, initial_amount=Decimal('0'))
        self.cash, _ = PaymentMethod.objects.get_or_create(name='Efectivo')
        self.card, _ = PaymentMethod.objects.get_or_create(name='Débito')
        self.lacteos = Category.objects.create(name='Lácteos')
        self.leche = Product.objects.create(name='Leche', sku='LE', price=Decimal('1500'), category=self.lacteos, stock=50)
        self.alfajor = Product.objects.create(name='Alfajor', sku='AL', price=Decimal('800'), stock=50)
        self.soda = Product.objects.create(name='Soda', sku='SO', unit='litro', price=Decimal('1000'), stock=50)
        self.cable = Product.objects.create(name='Cable', sku='CA', unit='m', price=Decimal('2000'), stock=50)
        today = timezone.localdate()
        self.span = dict(start_date=today - timedelta(days=1), end_date=today + timedelta(days=1))

    def test_category_promo_with_mixed_payment_is_accepted(self):
        promo = Promotion.objects.create(name='Lácteos -10%', promo_type='PERCENT', discount_percentage=10, **self.span)
        promo.categories.add(self.lacteos)
        sale, _ = create_sale(user=self.user, cart=[{'id': self.leche.id, 'qty': 1}], payments=[
            {'method_id': self.cash.id, 'amount': '675.00'}, {'method_id': self.card.id, 'amount': '675.00'}])
        self.assertEqual(sale.total_amount, Decimal('1350.00'))

    def test_two_for_one_three_units_charges_two(self):
        promo = Promotion.objects.create(name='2x1', promo_type='FIXED_QTY', fixed_qty=2, fixed_price=800, **self.span)
        promo.products.add(self.alfajor)
        sale, _ = create_sale(user=self.user, cart=[{'id': self.alfajor.id, 'qty': 3}], payment_method_id=self.cash.id)
        self.assertEqual(sale.total_amount, Decimal('1600.00'))
        self.assertEqual(sale.details.get().subtotal, Decimal('1600.00'))
        self.assertEqual(sale.promo_discount, Decimal('800.00'))

    def test_day_discount_uses_offline_sale_date(self):
        yesterday = timezone.localtime() - timedelta(days=1)
        promo = Promotion.objects.create(name='Día', promo_type='DAY_DISCOUNT', discount_percentage=20,
                                         day_of_week=yesterday.weekday(), **self.span)
        promo.products.add(self.alfajor)
        sale, _ = create_sale(user=self.user, cart=[{'id': self.alfajor.id, 'qty': 1}], payment_method_id=self.cash.id,
                              client_created_at=yesterday.isoformat())
        self.assertEqual(sale.total_amount, Decimal('640.00'))

    def test_litres_and_metres_keep_decimals(self):
        sale, _ = create_sale(user=self.user, payment_method_id=self.cash.id, cart=[
            {'id': self.soda.id, 'qty': 1, 'weight': '1.500'}, {'id': self.cable.id, 'qty': 1, 'weight': '2.250'}])
        quantities = {d.product_id: d.quantity for d in sale.details.all()}
        self.assertEqual(quantities, {self.soda.id: Decimal('1.500'), self.cable.id: Decimal('2.250')})
        self.assertEqual(sale.total_amount, Decimal('6000.00'))
