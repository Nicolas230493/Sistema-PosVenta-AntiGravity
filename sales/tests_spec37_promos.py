"""
SPEC-37 — Pantalla de Promociones y ofertas para elegir en el POS. Pruebas T1–T27.

Van en sales/ (como el resto de las pruebas por spec del proyecto) y no en tests/: el proyecto no
tiene un paquete tests/ en la raíz.
"""
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.capabilities import CASHIER, MANAGER, invalidate_cache
from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from core.models import RoleCapability
from customers.models import Customer
from finance.models import CashSession, PaymentMethod
from products.models import Category, Product
from sales.models import Promotion, PromotionComboItem, Sale, SaleLinePromotion, SalePromotion
from sales.promotions.engine import CartLine, SaleContext, price_sale, spec_from_model
from sales.promotions.loader import load_promotions
from sales.services import SaleError, cancel_sale, create_sale

User = get_user_model()
D = Decimal
TODAY = date(2026, 12, 14)          # lunes


def _aware(*args):
    return timezone.make_aware(datetime(*args))


def _user(username, role=None):
    user = User.objects.create_user(username=username, password='pass12345')
    if role:
        set_user_role(user, role)
    return user


class PromoBase(TestCase):
    def setUp(self):
        self.owner = _user('dueno', ROLE_ADMIN)
        self.cashier = _user('cajero', ROLE_CASHIER)
        self.manager = _user('encargado', ROLE_MANAGER)
        self.bebidas = Category.objects.create(name='Bebidas')
        self.lacteos = Category.objects.create(name='Lácteos')
        self.rotiseria = Category.objects.create(name='Rotisería')
        self.seven = self._product('7Up 1.5 L', '2700', self.bebidas)
        self.coca = self._product('Coca 1.5 L', '2900', self.bebidas)
        self.alfajor = self._product('Alfajor', '800', None)
        self.leche = self._product('Leche', '1000', self.lacteos)
        self.queso = self._product('Queso por kg', '10000', self.lacteos, unit='kg')
        self.pollo = self._product('Pollo', '7000', self.rotiseria)
        self.papas = self._product('Papas', '2500', self.rotiseria)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.mp = PaymentMethod.objects.create(name='Mercado Pago', is_digital=True)
        self.consumidor, _ = Customer.objects.get_or_create(dni_cuit='00000000', defaults={'full_name': 'Consumidor Final'})
        self.jubilada = Customer.objects.create(full_name='Marta', dni_cuit='12345678', promo_group='Jubilados')
        CashSession.objects.create(user=self.owner, initial_amount=D('0'))
        self.clock = mock.patch('django.utils.timezone.now', return_value=_aware(2026, 12, 14, 11, 0))
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def _product(self, name, price, category, unit='unidad'):
        return Product.objects.create(name=name, price=D(price), cost_price=D(price) / 2, stock=D('100'),
                                      category=category, unit=unit)

    def promo(self, name, promo_type, products=(), categories=(), excluded=(), **fields):
        fields.setdefault('start_date', TODAY - timedelta(days=1))
        fields.setdefault('end_date', TODAY + timedelta(days=7))
        promo = Promotion.objects.create(name=name, promo_type=promo_type, **fields)
        promo.products.set(products)
        promo.categories.set(categories)
        promo.excluded_products.set(excluded)
        return promo

    def sell(self, items, user=None, method=None, **kwargs):
        cart = [{'id': p.id, 'qty': str(q)} for p, q in items]
        kwargs.setdefault('payment_method_id', (method or self.cash).id)
        sale, _ = create_sale(user=user or self.owner, cart=cart, **kwargs)
        return sale


# ---------------------------------------------------------------- Compatibilidad
class CompatibilityTests(PromoBase):
    def test_t1_existing_types_same_total(self):
        """Los 3 tipos de antes, migrados como Automática, dan el total que daban (casos fijos)."""
        self.promo('Lácteos -10%', 'PERCENT', categories=[self.lacteos], discount_percentage=D('10'))
        self.promo('2x1 Alfajor', 'FIXED_QTY', products=[self.alfajor], fixed_qty=2, fixed_price=D('800'))
        self.promo('Lunes -15% bebidas', 'DAY_DISCOUNT', categories=[self.bebidas], discount_percentage=D('15'), day_of_week=0)
        self.promo('Martes -50%', 'DAY_DISCOUNT', categories=[self.bebidas], discount_percentage=D('50'), day_of_week=1)
        self.assertTrue(all(p.mode == Promotion.MODE_AUTO for p in Promotion.objects.all()))
        sale = self.sell([(self.leche, 3), (self.alfajor, 5), (self.seven, 2), (self.queso, D('0.350'))])
        # leche 3×900 = 2700 | alfajor 2 packs + 1 = 2400 | 7Up 2×2295 = 4590 | queso 0.35×9000 = 3150
        self.assertEqual(sale.total_amount, D('12840.00'))
        self.assertEqual(sale.promo_discount, D('300') + D('1600') + D('810') + D('350'))

    def test_t2_two_for_one_with_three_units(self):
        self.promo('2x1', 'FIXED_QTY', products=[self.alfajor], fixed_qty=2, fixed_price=D('800'))
        self.assertEqual(self.sell([(self.alfajor, 3)]).total_amount, D('1600.00'))

    def test_t3_quantity_promos_blocked_for_weighed_products(self):
        for kind, extra in (('FIXED_QTY', {'fixed_qty': 2, 'fixed_price': D('100')}),
                            ('NXM', {'fixed_qty': 3, 'pay_qty': 2}),
                            ('SECOND_UNIT', {'discount_percentage': D('50')})):
            with self.subTest(kind=kind):
                promo = self.promo(f'{kind} queso', kind, products=[self.queso], **extra)
                with self.assertRaises(ValidationError):
                    promo.full_clean_with_relations()
        combo = self.promo('Combo queso', 'COMBO', fixed_price=D('5000'))
        PromotionComboItem.objects.create(promotion=combo, product=self.queso, quantity=1)
        with self.assertRaises(ValidationError):
            combo.full_clean_with_relations()
        # Formulario: el aviso aparece antes de guardar
        self.client.force_login(self.owner)
        response = self.client.post(reverse('promotions:create', args=['NXM']), {
            'name': '3x2 Queso', 'scope': 'products', 'products': [self.queso.id], 'fixed_qty': 3, 'pay_qty': 2,
            'start_date': '2026-12-14', 'end_date': '2026-12-20', 'mode': 'AUTO', 'combinable': 'on',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'por unidad')
        self.assertFalse(Promotion.objects.filter(name='3x2 Queso').exists())

    def test_t4_two_percents_cascade(self):
        self.promo('-10%', 'PERCENT', products=[self.leche], discount_percentage=D('10'))
        self.promo('-20%', 'PERCENT', categories=[self.lacteos], discount_percentage=D('20'))
        self.assertEqual(self.sell([(self.leche, 1)]).total_amount, D('720.00'))


# ---------------------------------------------------------------- Tipos nuevos
class NewTypesTests(PromoBase):
    def test_t5_three_for_two(self):
        self.promo('3x2 Bebidas', 'NXM', categories=[self.bebidas], fixed_qty=3, pay_qty=2)
        self.assertEqual(self.sell([(self.seven, 3)]).total_amount, D('5400.00'))
        self.assertEqual(self.sell([(self.seven, 4)]).total_amount, D('8100.00'))

    def test_t6_second_unit(self):
        self.promo('2da al 50%', 'SECOND_UNIT', products=[self.leche], discount_percentage=D('50'))
        self.assertEqual(self.sell([(self.leche, 2)]).total_amount, D('1500.00'))
        self.assertEqual(self.sell([(self.leche, 3)]).total_amount, D('2500.00'))

    def test_t7_happy_hour(self):
        self.promo('Happy hour', 'HAPPY_HOUR', products=[self.alfajor], discount_percentage=D('20'),
                   start_time=time(18, 0), end_time=time(20, 0))
        self.clock.stop()
        with mock.patch('django.utils.timezone.now', return_value=_aware(2026, 12, 14, 19, 59)):
            self.assertEqual(self.sell([(self.alfajor, 1)]).total_amount, D('640.00'))
        with mock.patch('django.utils.timezone.now', return_value=_aware(2026, 12, 14, 20, 1)):
            self.assertEqual(self.sell([(self.alfajor, 1)]).total_amount, D('800.00'))
        # Venta offline hecha a las 19:30 y sincronizada a las 21:00: lleva el descuento (SPEC 34)
        with mock.patch('django.utils.timezone.now', return_value=_aware(2026, 12, 14, 21, 0)):
            sale = self.sell([(self.alfajor, 1)], offline=True, valuation={'legacy': True},
                             client_created_at=_aware(2026, 12, 14, 19, 30).isoformat())
            self.assertEqual(sale.total_amount, D('640.00'))
        self.clock.start()

    def test_t8_special_price_then_percent(self):
        self.promo('Coca a $2.200', 'SPECIAL_PRICE', products=[self.coca], fixed_price=D('2200'))
        self.assertEqual(self.sell([(self.coca, 1)]).total_amount, D('2200.00'))
        self.promo('Bebidas -10%', 'PERCENT', categories=[self.bebidas], discount_percentage=D('10'))
        self.assertEqual(self.sell([(self.coca, 1)]).total_amount, D('1980.00'))

    def test_t9_combo(self):
        combo = self.promo('Combo pollo', 'COMBO', fixed_price=D('9900'))
        for product in (self.pollo, self.papas, self.coca):
            PromotionComboItem.objects.create(promotion=combo, product=product, quantity=1)
        self.assertEqual(self.sell([(self.pollo, 1), (self.papas, 1), (self.coca, 1)]).total_amount, D('9900.00'))
        self.assertEqual(self.sell([(self.pollo, 1), (self.papas, 1)]).total_amount, D('9500.00'))

    def test_t10_cart_total(self):
        self.promo('Superando $30.000', 'CART_TOTAL', applies_to_all=True, discount_percentage=D('5'),
                   min_total=D('30000'))
        big = Product.objects.create(name='Vino caja', price=D('30000'), stock=10)
        almost = Product.objects.create(name='Vino caja chica', price=D('29999'), stock=10)
        self.assertEqual(self.sell([(big, 1)]).total_amount, D('28500.00'))
        self.assertEqual(self.sell([(almost, 1)]).total_amount, D('29999.00'))

    def test_t11_exclusions(self):
        self.promo('Bebidas -10% menos 7Up', 'PERCENT', categories=[self.bebidas], excluded=[self.seven],
                   discount_percentage=D('10'))
        self.assertEqual(self.sell([(self.seven, 1), (self.coca, 1)]).total_amount, D('2700') + D('2610'))

    def test_t12_cap_per_sale(self):
        self.promo('-50% con tope', 'PERCENT', categories=[self.bebidas], discount_percentage=D('50'),
                   max_discount=D('5000'))
        sale = self.sell([(self.coca, 10)])
        self.assertEqual(sale.total_amount, D('29000') - D('5000'))
        self.assertEqual(sale.promo_discount, D('5000.00'))

    def test_t13_best_quantity_promo_wins(self):
        self.promo('3 por $7.000', 'FIXED_QTY', products=[self.seven], fixed_qty=3, fixed_price=D('7000'))
        self.promo('3x2', 'NXM', products=[self.seven], fixed_qty=3, pay_qty=2)
        self.assertEqual(self.sell([(self.seven, 3)]).total_amount, D('5400.00'))

    def test_t14_non_combinable(self):
        self.promo('Bebidas -10%', 'PERCENT', categories=[self.bebidas], discount_percentage=D('10'))
        self.promo('Coca -15% sola', 'PERCENT', products=[self.coca], discount_percentage=D('15'), combinable=False)
        self.promo('Coca -5% extra', 'PERCENT', products=[self.coca], discount_percentage=D('5'))
        # combinables: 2900 × 0.9 × 0.95 = 2479.50 ; no combinable sola: 2465 → gana la no combinable
        self.assertEqual(self.sell([(self.coca, 1)]).total_amount, D('2465.00'))


# ---------------------------------------------------------------- Para elegir
class ChoosableTests(PromoBase):
    def _ctx_lines(self, items):
        return [CartLine(key=i, product_id=p.id, category_id=p.category_id, fractional=p.is_fractional,
                         qty=D(str(q)), list_price=p.price) for i, (p, q) in enumerate(items)]

    def test_t15_lists_only_applicable_choosables(self):
        jub = self.promo('Jubilados 10%', 'GROUP', applies_to_all=True, discount_percentage=D('10'),
                         mode=Promotion.MODE_CHOOSE, group_name='Jubilados', weekdays=[0])
        wed = self.promo('Jubilados miércoles', 'GROUP', applies_to_all=True, discount_percentage=D('10'),
                         mode=Promotion.MODE_CHOOSE, weekdays=[2])
        mp = self.promo('10% MP', 'PAYMENT_METHOD', applies_to_all=True, discount_percentage=D('10'),
                        mode=Promotion.MODE_CHOOSE, payment_method=self.mp)
        lac = self.promo('Lácteos elegible', 'PERCENT', categories=[self.lacteos], discount_percentage=D('10'),
                         mode=Promotion.MODE_CHOOSE)
        night = self.promo('Noche', 'PERCENT', applies_to_all=True, discount_percentage=D('10'),
                           mode=Promotion.MODE_CHOOSE, start_time=time(20), end_time=time(23))
        only_group = self.promo('Docentes', 'GROUP', applies_to_all=True, discount_percentage=D('10'),
                                mode=Promotion.MODE_CHOOSE, group_name='Docentes', only_group_customers=True)
        promos = [spec_from_model(p) for p in load_promotions(TODAY)]
        ctx = SaleContext(when=datetime(2026, 12, 14, 11, 0), payments=[(self.cash.id, None)],
                          customer_group='Jubilados')
        result = price_sale(self._ctx_lines([(self.seven, 1)]), promos, ctx)
        self.assertEqual({a['id'] for a in result.available}, {jub.id})
        ctx.payments = [(self.mp.id, None)]
        result = price_sale(self._ctx_lines([(self.leche, 1)]), promos, ctx)
        self.assertEqual({a['id'] for a in result.available}, {jub.id, mp.id, lac.id})
        saving = {a['id']: a['saving'] for a in result.available}
        self.assertEqual(saving[jub.id], D('100.00'))
        self.assertNotIn(wed.id, saving)
        self.assertNotIn(night.id, saving)
        self.assertNotIn(only_group.id, saving)

    def test_t16_payment_method_promo(self):
        promo = self.promo('10% con MP', 'PAYMENT_METHOD', applies_to_all=True, discount_percentage=D('10'),
                           mode=Promotion.MODE_CHOOSE, payment_method=self.mp)
        sale = self.sell([(self.alfajor, 10)], method=self.mp, chosen_promos=[{'id': promo.id}])
        self.assertEqual(sale.total_amount, D('7200.00'))
        # Cambió el medio a Efectivo: el motor la quita sola (con motivo para el aviso)
        promos = [spec_from_model(p) for p in load_promotions(TODAY)]
        lines = [CartLine(key=0, product_id=self.alfajor.id, category_id=None, fractional=False, qty=D('10'),
                          list_price=D('800'))]
        result = price_sale(lines, promos, SaleContext(when=datetime(2026, 12, 14, 11), payments=[(self.cash.id, None)],
                                                       chosen={promo.id: ''}))
        self.assertEqual(result.total, D('8000.00'))
        self.assertIn(promo.id, result.dropped)
        # Pago mixto: $3.000 en efectivo, el resto con MP → 10 % solo sobre los $5.000 de MP
        payments = json.dumps([{'method_id': self.cash.id, 'amount': '3000.00'},
                               {'method_id': self.mp.id, 'amount': '4500.00'}])
        sale = self.sell([(self.alfajor, 10)], payments=payments, chosen_promos=[{'id': promo.id}])
        self.assertEqual(sale.total_amount, D('7500.00'))

    def test_t17_coupon(self):
        self.promo('VERANO10', 'COUPON', applies_to_all=True, discount_percentage=D('10'), mode=Promotion.MODE_CHOOSE,
                   coupon_code='VERANO10', max_uses=1)
        sale = self.sell([(self.alfajor, 1)], coupon_code='verano10')
        self.assertEqual(sale.total_amount, D('720.00'))
        self.assertEqual(SalePromotion.objects.get(sale=sale).coupon_code, 'VERANO10')
        with self.assertRaisesMessage(SaleError, 'agotado'):
            self.sell([(self.alfajor, 1)], coupon_code='VERANO10')
        self.promo('VIEJO', 'COUPON', applies_to_all=True, discount_percentage=D('10'), mode=Promotion.MODE_CHOOSE,
                   coupon_code='VIEJO', start_date=date(2026, 12, 1), end_date=date(2026, 12, 10))
        with self.assertRaisesMessage(SaleError, 'Cupón vencido el 10/12'):
            self.sell([(self.alfajor, 1)], coupon_code='VIEJO')
        self.promo('UNO', 'COUPON', applies_to_all=True, discount_percentage=D('10'), mode=Promotion.MODE_CHOOSE,
                   coupon_code='UNO', one_per_customer=True)
        self.sell([(self.alfajor, 1)], coupon_code='UNO', customer_id=self.jubilada.id)
        with self.assertRaisesMessage(SaleError, 'ya usó'):
            self.sell([(self.alfajor, 1)], coupon_code='UNO', customer_id=self.jubilada.id)
        with self.assertRaisesMessage(SaleError, 'no existe'):
            self.sell([(self.alfajor, 1)], coupon_code='NOEXISTE')

    def test_t18_group_requires_proof(self):
        promo = self.promo('Jubilados 10%', 'GROUP', applies_to_all=True, discount_percentage=D('10'),
                           mode=Promotion.MODE_CHOOSE, group_name='Jubilados', requires_proof=True)
        with self.assertRaisesMessage(SaleError, 'dato de respaldo'):
            self.sell([(self.alfajor, 1)], chosen_promos=[{'id': promo.id}])
        sale = self.sell([(self.alfajor, 1)], chosen_promos=[{'id': promo.id, 'proof': 'DNI 12.345.678'}])
        self.assertEqual(sale.total_amount, D('720.00'))
        self.assertEqual(SalePromotion.objects.get(sale=sale).proof, 'DNI 12.345.678')

    def test_t19_invalid_choice_online_rejected_offline_flagged(self):
        lac = self.promo('Lácteos elegible', 'PERCENT', categories=[self.lacteos], discount_percentage=D('10'),
                         mode=Promotion.MODE_CHOOSE)
        with self.assertRaisesMessage(SaleError, 'no aplica'):
            self.sell([(self.alfajor, 1)], chosen_promos=[{'id': lac.id}])
        with self.assertRaisesMessage(SaleError, 'no existe'):
            self.sell([(self.alfajor, 1)], chosen_promos=[{'id': 999999}])
        sale = self.sell([(self.alfajor, 1)], chosen_promos=[{'id': lac.id}], offline=True,
                         valuation={'legacy': True})
        self.assertEqual(sale.total_amount, D('800.00'))
        self.assertIn('PROMO_NO_VALIDA', sale.offline_flags)

    def test_t20_cashier_without_permission(self):
        promo = self.promo('Jubilados', 'GROUP', applies_to_all=True, discount_percentage=D('10'),
                           mode=Promotion.MODE_CHOOSE)
        RoleCapability.objects.update_or_create(role=CASHIER, code='pos.promo_elegir', defaults={'enabled': False})
        invalidate_cache()
        CashSession.objects.all().update(user=self.cashier)
        with self.assertRaisesMessage(SaleError, 'No tenés permiso'):
            self.sell([(self.alfajor, 1)], user=self.cashier, chosen_promos=[{'id': promo.id}])
        self.client.force_login(self.cashier)
        response = self.client.get(reverse('sales:pos'))
        self.assertNotContains(response, 'id="promo-panel-row"')


# ---------------------------------------------------------------- Ticket y reportes
class TicketAndReportTests(PromoBase):
    def _sale_with_promos(self):
        self.promo('2x1 Bebidas', 'NXM', categories=[self.bebidas], fixed_qty=2, pay_qty=1)
        jub = self.promo('Jubilados 10 %', 'GROUP', applies_to_all=True, discount_percentage=D('10'),
                         mode=Promotion.MODE_CHOOSE)
        return self.sell([(self.seven, 2), (self.leche, 3)], chosen_promos=[{'id': jub.id}])

    def test_t21_ticket_lists_each_promo(self):
        sale = self._sale_with_promos()
        self.client.force_login(self.owner)
        for width in ('58', '80'):
            with self.subTest(width=width):
                response = self.client.get(reverse('sales:ticket_escpos', args=[sale.pk]) + f'?width={width}')
                self.assertContains(response, '2x1 Bebidas')
                self.assertContains(response, '-$2700,00')
                self.assertContains(response, 'Jubilados 10 %')
                self.assertContains(response, 'Ahorraste $')
                self.assertNotContains(response, '<td>Promociones</td>')

    def test_t22_line_promotions_add_up(self):
        sale = self._sale_with_promos()
        total = sum(SaleLinePromotion.objects.filter(sale=sale).values_list('amount', flat=True), D('0'))
        self.assertEqual(total, sale.promo_discount)
        gross = sum((d.subtotal for d in sale.details.all()), D('0')) + total
        self.assertEqual(gross, D('2700') * 2 + D('1000') * 3)

    def test_t23_results_report(self):
        sale = self._sale_with_promos()
        self.client.force_login(self.owner)
        response = self.client.get(reverse('promotions:results'), {'desde': '2026-12-01', 'hasta': '2026-12-31'})
        rows = {row['name']: row for row in response.context['rows']}
        self.assertEqual(rows['2x1 Bebidas']['sales'], 1)
        self.assertEqual(rows['2x1 Bebidas']['discount'], D('2700.00'))
        self.assertEqual(rows['Jubilados 10 %']['discount'],
                         sale.promo_discount - D('2700.00'))

    def test_t24_cancelled_sale_returns_coupon(self):
        self.promo('UNICO', 'COUPON', applies_to_all=True, discount_percentage=D('10'), mode=Promotion.MODE_CHOOSE,
                   coupon_code='UNICO', max_uses=1)
        sale = self.sell([(self.alfajor, 1)], coupon_code='UNICO')
        cancel_sale(sale=sale, user=self.owner, reason='Error')
        self.client.force_login(self.owner)
        response = self.client.get(reverse('promotions:results'), {'desde': '2026-12-01', 'hasta': '2026-12-31'})
        self.assertNotIn('UNICO', {row['name'] for row in response.context['rows']})
        self.assertEqual(self.sell([(self.alfajor, 1)], coupon_code='UNICO').total_amount, D('720.00'))


# ---------------------------------------------------------------- Permisos y pantalla
class ScreenTests(PromoBase):
    def test_t25_without_view_permission(self):
        self.client.force_login(self.cashier)
        self.assertNotContains(self.client.get(reverse('dashboard')), reverse('promotions:list'))
        response = self.client.get(reverse('promotions:list'), follow=True)
        self.assertRedirects(response, reverse('dashboard'))
        self.assertContains(response, 'No tenés permiso')
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(reverse('promotions:list')).status_code, 200)

    def test_t26_view_without_manage(self):
        promo = self.promo('Lácteos', 'PERCENT', categories=[self.lacteos], discount_percentage=D('10'))
        self.client.force_login(self.manager)
        response = self.client.get(reverse('promotions:list'))
        self.assertContains(response, 'Lácteos')
        self.assertNotContains(response, reverse('promotions:gallery'))
        response = self.client.post(reverse('promotions:create', args=['PERCENT']), {'name': 'X'})
        self.assertNotEqual(response.status_code, 200)
        self.assertFalse(Promotion.objects.filter(name='X').exists())
        self.client.post(reverse('promotions:toggle', args=[promo.pk]))
        promo.refresh_from_db()
        self.assertTrue(promo.active)
        # Con el permiso delegado puede crear
        RoleCapability.objects.update_or_create(role=MANAGER, code='promos.gestionar', defaults={'enabled': True})
        invalidate_cache()
        self.client.post(reverse('promotions:toggle', args=[promo.pk]))
        promo.refresh_from_db()
        self.assertFalse(promo.active)

    def test_t27_duplicate(self):
        promo = self.promo('3x2 Bebidas', 'NXM', categories=[self.bebidas], fixed_qty=3, pay_qty=2)
        self.client.force_login(self.owner)
        self.client.post(reverse('promotions:duplicate', args=[promo.pk]))
        copy = Promotion.objects.get(name='3x2 Bebidas (copia)')
        self.assertFalse(copy.active)
        self.assertEqual(list(copy.categories.all()), [self.bebidas])
        self.assertEqual((copy.fixed_qty, copy.pay_qty), (3, 2))

    def test_create_from_gallery_and_preview(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse('promotions:gallery')), 'Llevá 3, pagá 2')
        response = self.client.post(reverse('promotions:create', args=['NXM']), {
            'name': '3x2 Bebidas', 'scope': 'categories', 'categories': [self.bebidas.id], 'fixed_qty': 3,
            'pay_qty': 2, 'start_date': '2026-12-14', 'end_date': '2026-12-20', 'mode': 'AUTO', 'combinable': 'on',
        })
        self.assertEqual(response.status_code, 302)
        promo = Promotion.objects.get(name='3x2 Bebidas')
        self.assertEqual(promo.promo_type, 'NXM')
        preview = self.client.post(reverse('promotions:preview'), {
            'promo_type': 'NXM', 'scope': 'categories', 'categories': [self.bebidas.id], 'fixed_qty': 3,
            'pay_qty': 2, 'preview_product': self.seven.id, 'preview_qty': 3,
        }).json()
        self.assertEqual(preview['total'], '5400.00')
        self.assertEqual(preview['saving'], '2700.00')

    def test_overlap_warning(self):
        self.promo('2x1 Bebidas', 'NXM', categories=[self.bebidas], fixed_qty=2, pay_qty=1)
        self.client.force_login(self.owner)
        response = self.client.post(reverse('promotions:create', args=['PERCENT']), {
            'name': '7Up -10%', 'scope': 'products', 'products': [self.seven.id], 'discount_percentage': '10',
            'start_date': '2026-12-14', 'end_date': '2026-12-20', 'mode': 'AUTO', 'combinable': 'on',
        }, follow=True)
        self.assertContains(response, 'ya tiene')
        self.assertTrue(Promotion.objects.filter(name='7Up -10%').exists())

    def test_liquidation_label_and_dashboard(self):
        self.promo('Liquidación por vencimiento: Leche', 'PERCENT', products=[self.leche], discount_percentage=D('20'),
                   end_date=TODAY + timedelta(days=2))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse('promotions:list')), 'Liquidación')
        self.assertContains(self.client.get(reverse('dashboard')), 'vencen esta semana')
