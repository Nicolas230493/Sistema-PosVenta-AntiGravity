import gc
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from unittest import skipUnless

from django.apps import apps
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from . import throttle
from .decorators import ROLE_CASHIER, ROLE_MANAGER, set_user_role
from .models import LoginThrottle


class AuthenticationSignalTests(TestCase):
    def test_receivers_survive_collection_and_repeated_registration(self):
        config = apps.get_app_config('core')
        config.ready()
        config.ready()
        gc.collect()
        request = RequestFactory().post('/', REMOTE_ADDR='192.0.2.1')
        user_login_failed.send(sender=__name__, credentials={'username': 'operador'}, request=request)
        self.assertEqual(LoginThrottle.objects.get(key='user:operador').failures, 1)

        from django.contrib.sessions.middleware import SessionMiddleware

        user = get_user_model().objects.create_user(username='operador')
        SessionMiddleware(lambda request: None).process_request(request)
        user_logged_in.send(sender=type(user), request=request, user=user)
        self.assertFalse(LoginThrottle.objects.filter(key='user:operador').exists())

    @override_settings(LOGIN_TRUST_X_FORWARDED_FOR=True, LOGIN_TRUSTED_PROXIES=2)
    def test_only_trusted_proxy_can_supply_client_address(self):
        from ipaddress import ip_network

        with self.settings(LOGIN_TRUSTED_PROXY_NETWORKS=(ip_network('192.0.2.0/24'),)):
            factory = RequestFactory()
            header = '203.0.113.4, 192.0.2.9'
            direct = factory.get('/', REMOTE_ADDR='198.51.100.1', HTTP_X_FORWARDED_FOR=header)
            forwarded = factory.get('/', REMOTE_ADDR='192.0.2.1', HTTP_X_FORWARDED_FOR=header)
            short = factory.get('/', REMOTE_ADDR='192.0.2.1', HTTP_X_FORWARDED_FOR='203.0.113.4')
            self.assertEqual(throttle.client_ip(direct), '198.51.100.1')
            self.assertEqual(throttle.client_ip(forwarded), '203.0.113.4')
            self.assertEqual(throttle.client_ip(short), '192.0.2.1')

    @override_settings(LOGIN_TRUST_X_FORWARDED_FOR=True, LOGIN_TRUSTED_PROXIES=1, LOGIN_TRUSTED_PROXY_NETWORKS=())
    def test_without_proxy_networks_each_client_keeps_its_own_address(self):
        # Render: sin CIDR cargados, la IP del proxy no puede ser la de todos los clientes
        factory = RequestFactory()
        first = factory.get('/', REMOTE_ADDR='10.0.0.5', HTTP_X_FORWARDED_FOR='203.0.113.4')
        second = factory.get('/', REMOTE_ADDR='10.0.0.5', HTTP_X_FORWARDED_FOR='203.0.113.9')
        self.assertEqual(throttle.client_ip(first), '203.0.113.4')
        self.assertEqual(throttle.client_ip(second), '203.0.113.9')


class CommercialAccessTests(TestCase):
    def setUp(self):
        from finance.models import CashSession, PaymentMethod
        from products.models import Product

        users = get_user_model().objects
        self.cashier = users.create_user(username='cajera')
        self.other = users.create_user(username='otro_cajero')
        self.manager = users.create_user(username='encargada')
        self.unassigned = users.create_user(username='sin_rol')
        set_user_role(self.cashier, ROLE_CASHIER)
        set_user_role(self.other, ROLE_CASHIER)
        set_user_role(self.manager, ROLE_MANAGER)
        CashSession.objects.create(user=self.cashier, initial_amount=Decimal('100'))
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.product = Product.objects.create(
            name='Producto', barcode='123456', price=10, cost_price=7, stock=5,
        )

    def test_authenticated_account_without_role_cannot_use_commercial_views(self):
        self.client.force_login(self.unassigned)
        urls = [
            reverse('finance:open_cash'), reverse('finance:close_cash'),
            reverse('customers:customer_list'), reverse('products:stock_reception'),
            reverse('sales:pos_catalog'), reverse('sales:sale_list'),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)

    def test_scanner_only_returns_cost_to_authorized_user(self):
        url = reverse('products:barcode_lookup')
        self.client.force_login(self.cashier)
        self.assertNotIn('cost_price', self.client.get(url, {'code': '123456'}).json()['product'])
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(url, {'code': '123456'}).json()['product']['cost_price'], '7.00')

    @override_settings(CASHIER_BLIND_MODE=True)
    def test_fresh_receipt_is_private_to_operator_and_requires_session_grant(self):
        import json

        self.client.force_login(self.cashier)
        response = self.client.post(reverse('sales:pos'), {
            'cart_data': json.dumps([{'id': self.product.pk, 'qty': 1}]),
            'payment_method': self.cash.pk,
        }, HTTP_X_POS_AJAX='1')
        self.assertEqual(response.status_code, 200)
        sale_id = response.json()['sale_id']
        url = reverse('sales:ticket_escpos', args=[sale_id])
        ticket = self.client.get(url)
        self.assertEqual(ticket.status_code, 200)
        self.assertIn('no-store', ticket['Cache-Control'])
        self.client.force_login(self.other)
        for route in ('ticket_escpos', 'export_sale_pdf', 'export_thermal_ticket', 'whatsapp_ticket'):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(f'sales:{route}', args=[sale_id])).status_code, 404)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.cashier)
        self.assertEqual(self.client.get(url).status_code, 404)


@skipUnless(connection.vendor == 'postgresql', 'requiere PostgreSQL')
class ConcurrentAuthenticationTests(TransactionTestCase):
    @override_settings(LOGIN_MAX_FAILURES=20, LOGIN_USER_MAX_FAILURES=20, LOGIN_IP_MAX_FAILURES=20)
    def test_parallel_failures_from_independent_connections_are_counted(self):
        workers = 5
        barrier = Barrier(workers)

        def fail():
            try:
                request = RequestFactory().post('/', REMOTE_ADDR='192.0.2.1')
                barrier.wait(timeout=10)
                throttle.register_failure('operador', request)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(lambda _: fail(), range(workers)))

        self.assertEqual(LoginThrottle.objects.count(), 3)
        self.assertFalse(LoginThrottle.objects.exclude(failures=workers).exists())


@skipUnless(connection.vendor == 'postgresql', 'requiere PostgreSQL')
class ConcurrentCashTests(TransactionTestCase):
    def test_sale_waiting_on_closed_cash_is_rejected(self):
        from finance.models import CashSession, PaymentMethod
        from finance.services import close_session
        from products.models import Product
        from sales.models import Sale
        from sales.services import SaleError, create_sale

        user = get_user_model().objects.create_superuser(username='operador')
        cash = CashSession.objects.create(user=user, initial_amount=Decimal('100'))
        method = PaymentMethod.objects.create(name='Efectivo')
        product = Product.objects.create(name='Producto', price=10, stock=2)
        worker_pid = Queue()

        def sell():
            try:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_backend_pid()')
                    worker_pid.put(cursor.fetchone()[0])
                return create_sale(user=user, cart=[{'id': product.pk, 'qty': 1}], payment_method_id=method.pk)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                CashSession.objects.select_for_update().get(pk=cash.pk)
                attempt = pool.submit(sell)
                pid = worker_pid.get(timeout=10)
                deadline = monotonic() + 5
                while True:
                    with connection.cursor() as cursor:
                        cursor.execute('SELECT pg_stat_clear_snapshot()')
                        cursor.execute('SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s', [pid])
                        if cursor.fetchone() == ('Lock',):
                            break
                    if monotonic() >= deadline:
                        self.fail('La venta no quedó esperando el bloqueo de caja.')
                    sleep(0.05)
                close_session(user=user, declared_cash=Decimal('100'), declared_digital=Decimal('0'))
            with self.assertRaisesMessage(SaleError, 'No hay una caja abierta'):
                attempt.result(timeout=10)

        cash.refresh_from_db()
        product.refresh_from_db()
        self.assertFalse(cash.is_open)
        self.assertEqual(product.stock, 2)
        self.assertFalse(Sale.objects.exists())


class ContentSecurityPolicyTests(TestCase):
    """Auditoría 27-11: scripts en línea solo con nonce; ningún atributo onclick/onchange."""

    def assert_scripts_have_nonce(self, response):
        import re

        header = response.headers.get('Content-Security-Policy', '')
        script_src = next(part for part in header.split(';') if part.strip().startswith('script-src '))
        self.assertNotIn('unsafe-inline', script_src)
        nonce = re.search(r"'nonce-([^']+)'", script_src).group(1)
        html = response.content.decode()
        inline = [tag for tag in re.findall(r'<script\b[^>]*>', html) if 'src=' not in tag]
        self.assertTrue(inline)
        for tag in inline:
            self.assertIn(f'nonce="{nonce}"', tag)
        self.assertIsNone(re.search(r'\son[a-z]+\s*=\s*["\']', html), 'atributo de evento en línea')

    def test_login_and_pos_pages_only_run_nonced_scripts(self):
        from finance.models import CashSession

        self.assert_scripts_have_nonce(self.client.get(reverse('login')))
        admin = get_user_model().objects.create_superuser('csp_admin')
        CashSession.objects.create(user=admin, initial_amount=0)
        self.client.force_login(admin)
        for name in ('dashboard', 'sales:pos', 'products:product_list', 'finance:close_cash', 'products:admin_tools'):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assert_scripts_have_nonce(response)

    def test_templates_have_no_inline_event_handlers(self):
        import re
        from pathlib import Path

        from django.conf import settings

        roots = [settings.BASE_DIR / 'templates', settings.BASE_DIR / 'sales' / 'templates']
        offenders = [
            str(path) for root in roots for path in Path(root).rglob('*.html')
            if re.search(r'\son(click|change|submit|input|load|keyup|keydown|blur|focus)\s*=', path.read_text(encoding='utf-8'))
        ]
        self.assertEqual(offenders, [])
