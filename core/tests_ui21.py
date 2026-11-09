"""
SPEC-UX-FULL-21: las 44 pantallas homologadas cargan con la Propuesta C y los
números que van a atributos HTML salen sin localizar (|unlocalize).
"""
import re
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from customers.models import Customer
from finance.models import CashSession, PaymentMethod
from products.models import Category, Product, PurchaseOrder
from sales.models import Sale
from sales.services import create_sale
from suppliers.models import Supplier


class HomologatedScreensTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('dueno21', 'd@x.com', 'pass12345')
        self.client.force_login(self.admin)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.session = CashSession.objects.create(user=self.admin, initial_amount=Decimal('0'))
        self.category = Category.objects.create(name='Pollería')
        self.supplier = Supplier.objects.create(name='Avícola', phone='1155554444')
        self.product = Product.objects.create(sku='PECH', name='Pechuga', unit='kg', price=Decimal('6490.00'),
                                              cost_price=Decimal('4200.00'), stock=Decimal('20'), category=self.category,
                                              supplier=self.supplier)
        self.customer = Customer.objects.create(full_name='Rotisería', dni_cuit='30711222334',
                                                balance=Decimal('44950.00'), limite_credito=Decimal('99999'))
        self.sale, _ = create_sale(user=self.admin, cart=[{'id': self.product.id, 'qty': 1, 'weight': '1.250'}],
                                   payment_method_id=self.cash.id)
        self.order = PurchaseOrder.objects.create(supplier=self.supplier)

    def screens(self):
        p, c, s = self.product.pk, self.customer.pk, self.supplier.pk
        return [
            # Lote 1 — inventario
            reverse('products:stock_reception'), reverse('products:stock_entry_scanner'), reverse('products:stock_adjust'),
            reverse('products:product_kardex', args=[p]), reverse('products:inventory_history'),
            reverse('products:product_update', args=[p]), reverse('products:product_create'),
            reverse('products:product_delete', args=[p]), reverse('products:category_list'),
            reverse('products:category_create'), reverse('products:category_update', args=[self.category.pk]),
            reverse('products:category_delete', args=[self.category.pk]), reverse('products:admin_tools'),
            reverse('products:order_assistant'),
            # Lote 2 — ventas
            reverse('sales:sale_list'), reverse('sales:sale_return', args=[self.sale.pk]),
            reverse('sales:sale_cancel', args=[self.sale.pk]), reverse('sales:reservation_list'),
            # Lote 3 — clientes
            reverse('customers:customer_list'), reverse('customers:customer_detail', args=[c]),
            reverse('customers:customer_create'), reverse('customers:customer_update', args=[c]),
            reverse('customers:customer_payment', args=[c]), reverse('customers:customer_delete', args=[c]),
            # Lote 4 — proveedores y compras
            reverse('suppliers:supplier_list'), reverse('suppliers:supplier_create'),
            reverse('suppliers:supplier_update', args=[s]), reverse('suppliers:supplier_account', args=[s]),
            reverse('suppliers:supplier_remito_entry'), reverse('suppliers:supplier_delete', args=[s]),
            reverse('products:purchase_list'), reverse('products:purchase_create'),
            reverse('products:purchase_order_list'), reverse('products:supplier_ranking'),
            # Lote 5 — finanzas, usuarios y configuración
            reverse('finance:cash_session_report', args=[self.session.pk]), reverse('finance:fiscal_reports'),
            reverse('finance:profit_report'), reverse('users:user_list'), reverse('users:user_create'),
            reverse('users:user_edit', args=[self.admin.pk]), reverse('users:user_change_password', args=[self.admin.pk]),
            reverse('users:user_delete', args=[self.admin.pk]), reverse('configuracion'),
        ]

    def test_every_screen_renders_with_the_design_system(self):
        for url in self.screens():
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                html = response.content.decode()
                self.assertIn('class="panel', html)
                # Sin las tarjetas viejas con fondo fijo que rompían el modo oscuro
                self.assertNotIn('bg-body-secondary border-0', html)
                self.assertNotIn('card-header bg-primary', html)

    def test_customer_payment_max_is_not_localized(self):
        """Con es-ar salía max="44950,00": el navegador lo descartaba y aceptaba pagar de más."""
        response = self.client.get(reverse('customers:customer_payment', args=[self.customer.pk]))
        self.assertContains(response, 'max="44950.00"')

    def test_sale_return_max_is_not_localized(self):
        response = self.client.get(reverse('sales:sale_return', args=[self.sale.pk]))
        self.assertContains(response, 'max="1.250"')

    def test_margin_bar_width_is_valid_css(self):
        create_sale(user=self.admin, cart=[{'id': self.product.id, 'qty': 1, 'weight': '2.000'}],
                    payment_method_id=self.cash.id)
        html = self.client.get(reverse('products:supplier_ranking')).content.decode()
        widths = re.findall(r'style="width: ([^"]+)%"', html)
        self.assertTrue(widths)
        for width in widths:
            self.assertRegex(width, r'^-?\d+(\.\d+)?$')

    def test_reception_shows_server_error_message(self):
        """SPEC-27: la recepción confirma contra su propia ruta, que devuelve el error en JSON (antes leía .app-toast)."""
        self.assertContains(self.client.get(reverse('products:stock_reception')), "feedback(data.error")
        response = self.client.post(reverse('products:stock_reception'), {'supplier_id': '', 'items_data': '[]'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('proveedor', response.json()['error'])

    def test_closed_cash_screen_keeps_open_cash_form(self):
        CashSession.objects.filter(pk=self.session.pk).update(is_open=False)
        # SPEC-POS-UX-27 §27.1: el POS redirige a la apertura oficial de finance (y vuelve al POS)
        response = self.client.get(reverse('sales:pos'), follow=True)
        self.assertTemplateUsed(response, 'finance/open_cash.html')
        self.assertContains(response, 'name="amount"')
        self.assertContains(response, f'name="next" value="{reverse("sales:pos")}"')
        self.assertContains(response, reverse('finance:open_cash'))
