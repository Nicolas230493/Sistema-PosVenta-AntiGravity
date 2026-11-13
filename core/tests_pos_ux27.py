"""
SPEC-POS-UX-27: caja unificada en finance.CashSession, guardia de caja abierta en el POS,
POS de alta densidad (stock, filtros rápidos, pago mixto, modo kiosko) y estado de caja en el Dashboard.
"""
import json
from decimal import Decimal

from django.apps import apps
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, set_user_role
from customers.models import Customer
from finance.models import CashSession, PaymentMethod
from products.models import Category, Product
from sales.services import DEFAULT_CUSTOMER_DNI, create_sale
from sales.views import top_seller_ranks


def _user(username, role):
    user = User.objects.create_user(username=username, password='Clave-2026!')
    set_user_role(user, role)
    return user


class LegacyShiftRemovalTests(TestCase):
    """§27.1: no queda rastro de core.TurnoCaja; las rutas viejas delegan en finance."""

    def setUp(self):
        self.client.force_login(_user('cajero_legacy', ROLE_CASHIER))

    def test_turnocaja_model_and_sale_fk_are_gone(self):
        with self.assertRaises(LookupError):
            apps.get_model('core', 'TurnoCaja')
        sale_fields = {f.name for f in apps.get_model('sales', 'Sale')._meta.get_fields()}
        self.assertNotIn('turno', sale_fields)
        self.assertIn('cash_session', sale_fields)

    def test_legacy_routes_delegate_to_finance(self):
        self.assertRedirects(self.client.get(reverse('abrir_turno')), reverse('finance:open_cash'),
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse('cerrar_turno')), reverse('finance:close_cash'),
                             fetch_redirect_response=False)
        # Un POST viejo no crea nada por fuera de finance
        self.client.post(reverse('abrir_turno'), {'monto_inicial': '100'})
        self.assertFalse(CashSession.objects.exists())

    def test_opening_page_suggests_previous_float(self):
        CashSession.objects.create(user=None, initial_amount=Decimal('0'), is_open=False,
                                   next_shift_float=Decimal('1500.00'))
        page = self.client.get(reverse('finance:open_cash'))
        self.assertTemplateUsed(page, 'finance/open_cash.html')
        self.assertContains(page, 'value="1500.00"')


class DashboardCashWidgetTests(TestCase):
    """§27.4: banner de estado de caja; el Cajero nunca recibe el efectivo esperado (SPEC-FIN-06)."""

    def setUp(self):
        self.dueno = _user('dueno_ux27', ROLE_ADMIN)
        self.cajero = _user('cajero_ux27', ROLE_CASHIER)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        Customer.objects.get_or_create(dni_cuit=DEFAULT_CUSTOMER_DNI, defaults={'full_name': 'Consumidor Final'})
        self.product = Product.objects.create(sku='UX27', name='Yerba', price=Decimal('1234.00'),
                                              cost_price=Decimal('600'), stock=10)

    def _open_with_sale(self):
        session = CashSession.objects.create(user=self.dueno, initial_amount=Decimal('5000.00'))
        create_sale(user=self.cajero, cart=json.dumps([{'id': self.product.id, 'qty': 1}]),
                    payment_method_id=self.cash.id)
        return session

    def test_closed_cash_shows_open_now_button(self):
        self.client.force_login(self.cajero)
        page = self.client.get(reverse('dashboard'))
        self.assertFalse(page.context['cash_widget']['is_open'])
        self.assertContains(page, 'Abrir Caja Ahora')
        self.assertContains(page, reverse('finance:open_cash'))

    def test_admin_sees_responsible_float_expected_cash_and_digital(self):
        self._open_with_sale()
        self.client.force_login(self.dueno)
        page = self.client.get(reverse('dashboard'))
        widget = page.context['cash_widget']
        self.assertTrue(widget['is_open'])
        self.assertEqual(widget['expected_cash'], Decimal('6234.00'))
        self.assertEqual(widget['expected_digital'], Decimal('0.00'))
        self.assertContains(page, 'id="cash-widget-expected"')
        self.assertContains(page, '6.234,00')
        self.assertContains(page, 'dueno_ux27')
        for url in (reverse('sales:pos'), reverse('finance:cash_dashboard'), reverse('finance:close_cash')):
            self.assertContains(page, f'href="{url}"')

    def test_cashier_sees_sales_count_but_never_expected_cash(self):
        self._open_with_sale()
        self.client.force_login(self.cajero)
        page = self.client.get(reverse('dashboard'))
        widget = page.context['cash_widget']
        self.assertTrue(widget['blind'])
        self.assertNotIn('expected_cash', widget)
        self.assertNotIn('expected_digital', widget)
        self.assertEqual(widget['sales_count'], 1)
        self.assertNotContains(page, 'id="cash-widget-expected"')
        self.assertNotContains(page, 'Efectivo esperado')
        self.assertNotContains(page, '6.234,00')
        # Caja Chica es pantalla de Encargado / Administrador
        self.assertNotContains(page, f'href="{reverse("finance:cash_dashboard")}"')


class PosDensityTests(TestCase):
    """§27.3: contraste de stock, filtros rápidos y modo kiosko en el POS."""

    def setUp(self):
        self.user = _user('cajero_pos_ux27', ROLE_CASHIER)
        self.client.force_login(self.user)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        Customer.objects.get_or_create(dni_cuit=DEFAULT_CUSTOMER_DNI, defaults={'full_name': 'Consumidor Final'})
        CashSession.objects.create(user=self.user, initial_amount=Decimal('0'))
        cat = Category.objects.create(name='Almacén')
        self.out = Product.objects.create(sku='OUT', name='Agotado', price=10, stock=0, min_stock=2, category=cat)
        self.low = Product.objects.create(sku='LOW', name='Poco', price=10, stock=1, min_stock=2, category=cat)
        self.ok = Product.objects.create(sku='OK', name='Mucho', price=10, stock=50, min_stock=2, category=cat)

    def _tile(self, html, sku):
        start = html.index(f'data-sku="{sku}"')
        return html[html.rindex('<div class="product-item"', 0, start):html.index('</button>', start)]

    def test_tiles_flag_out_of_stock_and_low_stock_before_click(self):
        html = self.client.get(reverse('sales:pos')).content.decode()
        self.assertIn('is-stock-out', self._tile(html, 'OUT'))
        self.assertIn('AUTO_ADJUST_IN', self._tile(html, 'OUT'))
        self.assertIn('is-stock-low', self._tile(html, 'LOW'))
        self.assertNotIn('is-stock-', self._tile(html, 'OK'))

    def test_top_sellers_rank_by_tickets(self):
        for _ in range(3):
            create_sale(user=self.user, cart=json.dumps([{'id': self.ok.id, 'qty': 1}]), payment_method_id=self.cash.id)
        create_sale(user=self.user, cart=json.dumps([{'id': self.low.id, 'qty': 1}]), payment_method_id=self.cash.id)

        self.assertEqual(top_seller_ranks(), {self.ok.id: 1, self.low.id: 2})
        html = self.client.get(reverse('sales:pos')).content.decode()
        self.assertIn('data-top="1"', self._tile(html, 'OK'))
        self.assertIn('data-top=""', self._tile(html, 'OUT'))

    def test_kiosk_toggle_and_secondary_topbar_markers(self):
        html = self.client.get(reverse('sales:pos')).content.decode()
        self.assertIn('id="pos-kiosk-toggle"', html)
        self.assertIn("localStorage.getItem('impulso-pos-kiosk')", html)
        self.assertIn('topbar-secondary', html)
        # El semáforo de red queda visible en kiosko: no es parte de la barra secundaria
        self.assertNotIn('topbar-secondary" id="pos-net-badge"', html)


class PosPaymentPanelTests(TestCase):
    """SPEC-POS-UI-29: estructura del panel de cobro (la botonera la arma el JS a partir de esta base)."""

    setUp = PosDensityTests.setUp  # mismo POS con caja abierta, sin volver a correr esos tests

    def test_payment_panel_structure(self):
        html = self.client.get(reverse('sales:pos')).content.decode()
        # Grilla de frecuentes + fila de secundarios con Pago mixto fijo (el handler se engancha una sola vez)
        self.assertIn('id="quick-pay"', html)
        secondary = html[html.index('class="pay-secondary"'):html.index('id="payment-rows"')]
        self.assertIn('id="quick-pay-secondary"', secondary)
        self.assertIn('id="add-payment"', secondary)
        # Totalizador con tamaño fluido y el número sin formato que lee pos-offline.js
        self.assertIn('id="total-value"', html)
        self.assertIn('id="total-amount" hidden', html)
        # Atajo F9 dentro del botón y resumen del acordeón
        confirm = html[html.index('id="confirm-sale-btn"'):]
        self.assertIn('pos-confirm-key', confirm[:confirm.index('</button>')])
        self.assertIn('id="extras-chips"', html)

    def test_payment_panel_lives_outside_the_cart(self):
        """SPEC-POS-UI-31: el carrito queda con total y Cobrar; el cobro va en un modal fuera de .pos-cart."""
        html = self.client.get(reverse('sales:pos')).content.decode()
        start = html.index('id="pos-cart"')
        cart = html[start:html.index('</aside>', start)]
        modal = html[html.index('id="payModal"'):html.index('id="newCustomerModal"')]
        self.assertIn('id="charge-btn"', cart)
        self.assertIn('id="total-amount" hidden', cart)
        for marker in ('id="quick-pay"', 'id="pos-form"', 'id="confirm-sale-btn"', 'id="discount-input"', 'id="payment-rows"'):
            self.assertNotIn(marker, cart)
            self.assertIn(marker, modal)
        # Los campos que quedaron fuera del <form> siguen viajando con la venta
        self.assertIn('name="discount_amount" id="discount-input" form="pos-form"', modal)
        self.assertIn('name="customer_id" id="customer-select" form="pos-form"', cart)
