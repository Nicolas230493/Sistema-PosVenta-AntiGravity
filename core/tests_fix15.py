"""
SPEC-FIX-15: bloqueo de 30 días, compras fraccionales, consultas N+1 y serialización de Decimals.
"""
import json
import os
import subprocess
import sys
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from finance.models import CashSession, PaymentMethod
from products.models import Product, Purchase, PurchaseDetail, PurchaseOrder, PurchaseOrderDetail
from sales.models import Sale, SalePayment
from suppliers.models import Supplier
from suppliers.services import receive_purchase_order, weighted_average_cost


def _admin(username='admin_fix15'):
    user = User.objects.create_user(username=username, password='pass12345', is_staff=True)
    user.groups.add(Group.objects.get_or_create(name='Administrador')[0])
    user.user_permissions.add(Permission.objects.get(codename='add_sale', content_type__app_label='sales'))
    return user


class TrialExpirationTests(TestCase):
    def setUp(self):
        self.cajero = User.objects.create_user(username='cajero_viejo', password='pass12345')
        self.cajero.groups.add(Group.objects.get_or_create(name='Cajeros')[0])
        User.objects.filter(pk=self.cajero.pk).update(date_joined=timezone.now() - timedelta(days=400))
        self.client.force_login(self.cajero)

    def test_disabled_by_default(self):
        self.assertFalse(settings.ENABLE_TRIAL_EXPIRATION)

    @override_settings(ENABLE_TRIAL_EXPIRATION=False)
    def test_old_staff_is_never_blocked(self):
        response = self.client.get(reverse('dashboard'))
        self.assertNotEqual(response.get('Location'), reverse('cuenta_expirada'))
        self.assertIn('_auth_user_id', self.client.session)

    @override_settings(ENABLE_TRIAL_EXPIRATION=True)
    def test_flag_enables_the_block(self):
        response = self.client.get(reverse('dashboard'))
        self.assertRedirects(response, reverse('cuenta_expirada'), fetch_redirect_response=False)


class FractionalPurchaseTests(TestCase):
    def setUp(self):
        self.user = _admin()
        self.client.force_login(self.user)
        self.supplier = Supplier.objects.create(name='Avícola')
        self.pollo = Product.objects.create(
            name='Pollo entero', sku='POLLO', unit='kg', price=Decimal('4000.00'),
            cost_price=Decimal('2000.00'), stock=Decimal('10.000'),
        )
        self.gaseosa = Product.objects.create(
            name='Gaseosa', sku='GAS', unit='unidad', price=Decimal('1500.00'),
            cost_price=Decimal('800.00'), stock=Decimal('0'),
        )

    def _post(self, items):
        return self.client.post(reverse('products:purchase_create'), {
            'supplier_id': self.supplier.id,
            'invoice_number': 'A-0001',
            'items_data': json.dumps(items),
        })

    def test_purchase_keeps_three_decimals(self):
        self._post([{'product_id': self.pollo.id, 'qty': '14.500', 'cost': '2100.00'}])
        detail = PurchaseDetail.objects.get()
        self.assertEqual(detail.quantity, Decimal('14.500'))
        self.assertEqual(detail.subtotal, Decimal('30450.00'))
        self.pollo.refresh_from_db()
        self.assertEqual(self.pollo.stock, Decimal('24.500'))
        # CPP = (10 * 2000 + 14.5 * 2100) / 24.5 = 2059.1836... -> 2059.18
        self.assertEqual(self.pollo.cost_price, Decimal('2059.18'))
        self.assertEqual(Purchase.objects.get().total_amount, Decimal('30450.00'))

    def test_discrete_product_rejects_decimals(self):
        self._post([{'product_id': self.gaseosa.id, 'qty': '1.5', 'cost': '800.00'}])
        self.assertFalse(Purchase.objects.exists())
        self.gaseosa.refresh_from_db()
        self.assertEqual(self.gaseosa.stock, Decimal('0'))

    def test_purchase_order_receives_fractional_quantity(self):
        order = PurchaseOrder.objects.create(supplier=self.supplier)
        PurchaseOrderDetail.objects.create(order=order, product=self.pollo, quantity=Decimal('3.333'), estimated_cost=Decimal('2000.00'))
        receive_purchase_order(order=order, user=self.user)
        order.refresh_from_db()
        self.pollo.refresh_from_db()
        self.assertEqual(self.pollo.stock, Decimal('13.333'))
        self.assertEqual(order.total_amount, Decimal('6666.00'))

    def test_cpp_rounds_half_up_to_cents(self):
        # (1 * 0.00 + 1 * 0.01) / 2 = 0.005 -> 0.01
        self.assertEqual(weighted_average_cost(Decimal('1'), Decimal('0.00'), Decimal('1'), Decimal('0.01')), Decimal('0.01'))
        self.assertEqual(weighted_average_cost(Decimal('-3'), Decimal('100'), Decimal('0.250'), Decimal('99.995')), Decimal('100.00'))


class QueryCountTests(TestCase):
    """Las pantallas de listados no deben hacer una consulta extra por fila."""

    def setUp(self):
        self.user = _admin()
        self.client.force_login(self.user)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.n = 0

    def _add_rows(self, count):
        for _ in range(count):
            self.n += 1
            cashier = User.objects.create_user(username=f'cj{self.n}', password='x')
            supplier = Supplier.objects.create(name=f'Prov {self.n}')
            product = Product.objects.create(name=f'Prod {self.n}', sku=f'P{self.n}', price=Decimal('10'))
            CashSession.objects.create(user=cashier, initial_amount=Decimal('0'), is_open=False, end_date=timezone.now())
            order = PurchaseOrder.objects.create(supplier=supplier)
            PurchaseOrderDetail.objects.create(order=order, product=product, quantity=Decimal('1.5'), estimated_cost=Decimal('5'))
            Purchase.objects.create(supplier=supplier, user=cashier, total_amount=Decimal('5'))
            Sale.objects.create(user=cashier, total_amount=Decimal('10'), payment_method=self.cash)
            reserved = Sale.objects.create(user=cashier, total_amount=Decimal('10'), status=Sale.STATUS_RESERVED)
            SalePayment.objects.create(sale=reserved, payment_method=self.cash, amount=Decimal('4'))

    def _count(self, url):
        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(self.client.get(url).status_code, 200)
        return len(ctx.captured_queries)

    def test_list_views_do_constant_queries(self):
        urls = [
            reverse('finance:cash_dashboard'),
            reverse('finance:fiscal_reports'),
            reverse('products:purchase_order_list'),
            reverse('sales:reservation_list'),
        ]
        self._add_rows(2)
        for url in urls:
            self.client.get(url)  # la primera petición carga sesión y permisos
        before = {url: self._count(url) for url in urls}
        self._add_rows(3)
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self._count(url), before[url])


class DecimalSerializationTests(TestCase):
    def setUp(self):
        self.user = _admin()
        self.client.force_login(self.user)
        CashSession.objects.create(user=self.user, initial_amount=Decimal('0'))
        self.product = Product.objects.create(name='Milanesa', sku='MILA', unit='kg', price=Decimal('1499.90'))

    def test_pos_data_price_is_not_localized(self):
        """Con es-ar Django imprime '1499,90' y parseFloat lo leía como 1499."""
        response = self.client.get(reverse('sales:pos'))
        self.assertContains(response, 'data-price="1499.90"')
        self.assertNotContains(response, 'data-price="1499,90"')

    def test_purchase_form_cost_is_not_localized(self):
        self.product.cost_price = Decimal('812.35')
        self.product._system_price_update = True
        self.product.save()
        response = self.client.get(reverse('products:purchase_create'))
        self.assertContains(response, 'data-cost="812.35"')


class EmailFallbackTests(TestCase):
    """El runner de tests fuerza locmem: se evalúa settings.py en un proceso aparte."""

    def _backend(self, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith('EMAIL_')}
        base.update(env, DEBUG='True', PYTHONPATH=str(settings.BASE_DIR))
        code = ("import dotenv; dotenv.load_dotenv = lambda *a, **k: None; "
                "import pos_system.settings as s; print(s.EMAIL_BACKEND)")
        result = subprocess.run([sys.executable, '-c', code], env=base, capture_output=True, text=True, check=True)
        return result.stdout.strip()

    def test_console_backend_without_smtp_user(self):
        self.assertEqual(self._backend(), 'django.core.mail.backends.console.EmailBackend')

    def test_smtp_backend_with_smtp_user(self):
        self.assertEqual(self._backend(EMAIL_HOST_USER='ventas@example.com'), 'django.core.mail.backends.smtp.EmailBackend')
