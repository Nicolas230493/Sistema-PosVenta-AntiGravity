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


# ---------------------------------------------------------------- SPEC-37: venta completa, todos los tipos
SALE_SCRIPT = """
const pricing = require(process.argv[1]);
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map((c) => {
    const r = pricing.priceSale(c.lines, c.promos, c.ctx);
    return {
        total: String(r.totalCents), savings: String(r.savingsCents),
        lines: r.lines.map((l) => [String(l.unitCents), String(l.subtotalCents)]),
        promos: Object.fromEntries([...r.perPromo].map(([id, v]) => [String(id), String(v)])),
        dropped: Object.keys(r.dropped).sort(),
        available: r.available.map((a) => [String(a.id), String(a.savingCents)]),
    };
});
process.stdout.write(JSON.stringify(out));
"""


def _random_spec(rng, pid, products):
    from datetime import time as dtime
    from sales.promotions.engine import PromoSpec
    kind = rng.choice(['PERCENT', 'FIXED_QTY', 'NXM', 'SECOND_UNIT', 'DAY_DISCOUNT', 'HAPPY_HOUR', 'SPECIAL_PRICE',
                       'COMBO', 'PAYMENT_METHOD', 'GROUP', 'COUPON', 'CART_TOTAL'])
    ids = [p['id'] for p in products]
    size = rng.choice([2, 3, 4])
    start_h = rng.choice([9, 11, 18])
    return PromoSpec(
        id=pid, name=f'P{pid}', type=kind, mode=rng.choice(['AUTO', 'AUTO', 'CHOOSE']),
        combinable=rng.random() < 0.8, all=rng.random() < 0.25,
        product_ids=frozenset(rng.sample(ids, rng.randint(0, 2))), category_ids=frozenset(rng.sample([10, 11], rng.randint(0, 1))),
        excluded_ids=frozenset(rng.sample(ids, 1) if rng.random() < 0.15 else []),
        percent=Decimal(rng.choice(['5', '10', '12.5', '15', '33.33', '50', '7.75'])),
        qty=size, pay=rng.randint(1, size - 1), price=Decimal(rng.choice(['800', '1599.99', '2200', '999.95', '9900', '0.99'])),
        day=rng.choice([None, 0, 2]), weekdays=tuple(rng.sample(range(7), 3)) if rng.random() < 0.2 else (),
        start_time=dtime(start_h) if kind == 'HAPPY_HOUR' or rng.random() < 0.1 else None,
        end_time=dtime(start_h + 2) if kind == 'HAPPY_HOUR' or rng.random() < 0.1 else None,
        method_id=rng.choice([1, 2]), coupon=f'C{pid}', group=rng.choice(['', 'Jubilados']),
        requires_proof=rng.random() < 0.2, only_group=rng.random() < 0.2,
        min_total=Decimal(rng.choice(['1000', '5000', '20000'])),
        cap=Decimal(rng.choice(['300', '1500'])) if rng.random() < 0.2 else None,
        combo=tuple((p, rng.randint(1, 2)) for p in rng.sample(ids, 2)) if kind == 'COMBO' else (),
    )


class SaleParityTests(SimpleTestCase):
    """SPEC-37 §5.1: priceSale (JS) y price_sale (servidor) dan lo mismo al centavo, en ventas al azar."""

    def setUp(self):
        if not NODE:
            self.skipTest('Node.js no está instalado')

    def test_random_sales_match_server(self):
        from datetime import datetime
        from sales.promotions.engine import CartLine, SaleContext, price_sale, spec_to_json
        rng = random.Random(37)
        cases, expected = [], []
        for n in range(400):
            products = [{'id': i, 'category': rng.choice([None, 10, 11]), 'fractional': rng.random() < 0.2}
                        for i in range(1, 6)]
            lines = []
            for p in rng.sample(products, rng.randint(1, 4)):
                qty = (Decimal(rng.randint(100, 3000)) / 1000) if p['fractional'] else Decimal(rng.randint(1, 7))
                lines.append(CartLine(key=len(lines), product_id=p['id'], category_id=p['category'],
                                      fractional=p['fractional'], qty=qty,
                                      list_price=Decimal(rng.randint(50, 600000)) / 100))
            specs = [_random_spec(rng, i, products) for i in range(1, rng.randint(1, 6))]
            when = datetime(2026, 12, rng.choice([14, 16]), rng.choice([10, 12, 19]), rng.choice([0, 30, 59]))
            mixed = rng.random() < 0.3
            payments = ([(1, str(Decimal(rng.randint(0, 5000)))), (2, str(Decimal(rng.randint(0, 5000))))] if mixed
                        else [(rng.choice([1, 2]), None)])
            chosen = {s.id: rng.choice(['', 'DNI 1']) for s in specs if s.mode == 'CHOOSE' and rng.random() < 0.5}
            coupons = {s.coupon for s in specs if s.type == 'COUPON' and rng.random() < 0.6}
            group = rng.choice(['', 'Jubilados'])
            adjust = Decimal(rng.choice(['0', '-100', '50']))
            ctx = SaleContext(when=when, payments=payments, chosen=chosen, coupons=coupons, customer_group=group,
                              adjust=adjust)
            result = price_sale(lines, specs, ctx)
            expected.append({
                'total': str(int(result.total * 100)), 'savings': str(int(result.savings * 100)),
                'lines': [[str(int(r.unit * 100)), str(int(r.subtotal * 100))] for r in result.lines],
                'promos': {str(k): str(int(v * 100)) for k, v in result.per_promo.items()},
                'dropped': sorted(str(k) for k in result.dropped),
                'available': [[str(a['id']), str(int(a['saving'] * 100))] for a in result.available],
            })
            cases.append({
                'lines': [{'productId': l.product_id, 'categoryId': l.category_id, 'fractional': l.fractional,
                           'price': str(l.list_price), 'qty': str(l.qty)} for l in lines],
                'promos': [spec_to_json(s) for s in specs],
                'ctx': {'now': {'iso': when.date().isoformat(), 'weekday': when.weekday(), 'time': when.strftime('%H:%M:%S')},
                        'payments': [[m, a] for m, a in payments], 'chosen': {str(k): v for k, v in chosen.items()},
                        'coupons': sorted(coupons), 'customerGroup': group, 'adjust': str(adjust)},
            })
        result = subprocess.run([NODE, '-e', SALE_SCRIPT, str(PRICING_JS)], input=json.dumps(cases),
                                capture_output=True, text=True, timeout=120, check=True)
        got = json.loads(result.stdout)
        mismatches = [(c, e, g) for c, e, g in zip(cases, expected, got) if e != g]
        self.assertEqual(mismatches[:2], [], f"{len(mismatches)} ventas difieren entre el POS y el servidor")
