import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.contrib.auth.models import Permission, User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.decorators import ROLE_CASHIER, set_user_role
from customers.models import Customer
from finance.models import CashSession, PaymentMethod
from finance.services import CashError, close_session
from products.models import InventoryMovement, Product

from . import offline
from .models import OfflineConflict, OfflineContext, OfflineOperation, POSTerminal, Sale, SalePayment


class OfflineFixtures:
    def setUp(self):
        self.operator = User.objects.create_user('vendedor')
        set_user_role(self.operator, ROLE_CASHIER)
        self.other = User.objects.create_user('suplente')
        set_user_role(self.other, ROLE_CASHIER)
        self.admin = User.objects.create_superuser('admin_offline')
        self.terminal = POSTerminal.objects.create(
            name='Mostrador', credential_digest=offline.digest('fixture'), registered_by=self.admin,
        )
        self.cash = CashSession.objects.create(user=self.operator, initial_amount=0)
        self.product = Product.objects.create(name='Yerba', price=Decimal('10.00'), stock=10)
        self.payment = PaymentMethod.objects.create(name='Efectivo')
        self.context = offline.issue_context(self.operator, self.terminal)
        self.payload = {
            'operation_id': str(uuid4()), 'operation_type': 'SALE', 'schema_version': 2,
            'offline_context_id': str(self.context.uuid), 'operator_id': self.operator.pk,
            'terminal_id': str(self.terminal.uuid), 'cash_session_id': self.cash.pk,
            'items': [{'id': self.product.pk, 'qty': '2', 'unit_price_snapshot': '10'}],
            'payments': [{'method_id': self.payment.pk, 'amount': '20'}],
            'client_total': '20',
        }

    def authenticate(self, user=None, credential='fixture'):
        self.client.force_login(user or self.operator)
        self.client.cookies[offline.TERMINAL_COOKIE] = f'{self.terminal.uuid}.{credential}'

    def send(self, data=None):
        response = self.client.post(reverse('secure_offline_sync'), {'operations': [data or self.payload]},
                                    content_type='application/json')
        self.assertEqual(response.status_code, 200)
        return response.json()['results'][0]


@override_settings(SECURE_OFFLINE_ENABLED=True, CASHIER_BLIND_MODE=True)
class SecureOfflineTests(OfflineFixtures, TestCase):
    def test_context_endpoint_reuses_current_schema_and_replaces_older_schema(self):
        self.authenticate()
        url = reverse('sales:offline_context')
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['offline_context_id'], str(self.context.uuid))

        self.context.schema_version = 1
        self.context.save(update_fields=['schema_version'])
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        replacement = OfflineContext.objects.get(uuid=response.json()['offline_context_id'])
        self.assertNotEqual(replacement.pk, self.context.pk)
        self.assertEqual(replacement.schema_version, offline.SCHEMA_VERSION)

    def test_identity_idempotency_payload_conflict_and_no_duplicate_movements(self):
        self.authenticate()
        first = self.send()
        self.assertEqual(first['code'], 'SYNCED')
        equivalent = deepcopy(self.payload)
        equivalent['items'][0]['qty'] = '2.000'
        equivalent['retry_count'] = 4
        self.assertEqual(self.send(equivalent)['code'], 'ALREADY_PROCESSED')
        changed = deepcopy(self.payload)
        changed['client_total'] = '21'
        self.assertEqual(self.send(changed)['code'], 'IDEMPOTENCY_CONFLICT')
        operation = OfflineOperation.objects.get()
        self.assertEqual(operation.context.operator_id, self.operator.id)
        self.assertEqual(operation.terminal_id, self.terminal.id)
        self.assertEqual(operation.sale.cash_session_id, self.cash.id)
        self.assertEqual(SalePayment.objects.count(), 1)
        self.assertEqual(InventoryMovement.objects.filter(movement_type='OUT').count(), 1)
        self.assertTrue(OfflineConflict.objects.filter(code='IDEMPOTENCY_CONFLICT').exists())

    def test_other_operator_and_forged_credential_cannot_read_or_apply_operation(self):
        self.authenticate(self.other)
        self.assertEqual(self.send()['code'], 'OPERATOR_MISMATCH')
        self.authenticate(credential='forged')
        self.assertEqual(self.send()['code'], 'TERMINAL_MISMATCH')
        self.authenticate()
        self.assertEqual(self.send({**self.payload, 'cash_session_id': self.cash.pk + 1})['code'], 'INVALID_CONTEXT')
        self.assertFalse(Sale.objects.exists())

    def test_expired_context_ignores_client_timestamp(self):
        OfflineContext.objects.filter(pk=self.context.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.authenticate()
        item = self.send({**self.payload, 'created_at_client': '2020-01-01T10:00:00Z'})
        self.assertEqual(item['code'], 'CONTEXT_EXPIRED')
        self.assertFalse(Sale.objects.exists())

    def test_revoked_terminal_conserves_pending_operation_as_conflict(self):
        POSTerminal.objects.filter(pk=self.terminal.pk).update(revoked_at=timezone.now())
        self.authenticate()
        self.assertEqual(self.client.post(reverse('sales:offline_context')).status_code, 403)
        self.assertEqual(self.send()['code'], 'TERMINAL_REVOKED')
        self.assertFalse(Sale.objects.exists())

    def test_closed_cash_stays_unchanged_and_manager_requires_explicit_grant(self):
        with self.assertRaises(CashError):
            close_session(user=self.operator, declared_cash=Decimal(0), declared_digital=Decimal(0))
        close_session(user=self.admin, declared_cash=Decimal(0), declared_digital=Decimal(0),
                      force_pending=True, notes='Terminal desconectada')
        self.cash.refresh_from_db()
        end_date = self.cash.end_date
        CashSession.objects.create(user=self.other, initial_amount=0)
        self.authenticate()
        self.assertEqual(self.send()['code'], 'CASH_SESSION_CLOSED')
        item = OfflineConflict.objects.get()
        url = reverse('sales:offline_conflicts')
        decision = {'conflict': item.pk, 'decision': 'REJECT', 'notes': 'Contraste con el registro físico'}
        self.assertEqual(self.client.post(url, decision).status_code, 403)
        manager = User.objects.create_user('encargado_offline', is_staff=True)
        self.authenticate(manager)
        self.assertEqual(self.client.get(url).status_code, 403)
        manager.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='sales', codename__in=('view_offlineconflict', 'change_offlineconflict'),
        ))
        self.authenticate(manager)
        self.assertEqual(self.client.post(url, decision).status_code, 302)
        self.assertEqual(self.client.post(url, {**decision, 'notes': 'Segundo intento'}).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.resolved_by, manager)
        self.assertEqual(len(item.history), 1)
        self.assertEqual(item.notes, decision['notes'])
        self.authenticate(self.other)
        status = reverse('sales:offline_status')
        queried = {'conflicts': [item.pk]}
        self.assertEqual(self.client.post(status, queried, content_type='application/json').json(), {'resolved': []})
        self.authenticate()
        self.assertEqual(self.client.post(status, queried, content_type='application/json').json(), {'resolved': [item.pk]})
        self.cash.refresh_from_db()
        self.assertEqual(self.cash.end_date, end_date)
        self.assertEqual(self.cash.expected_cash, Decimal(0))
        self.assertFalse(Sale.objects.exists())

    def test_changed_price_leaves_no_partial_movements(self):
        self.authenticate()
        Product.objects.filter(pk=self.product.pk).update(price=11)
        item = self.send()
        self.assertEqual(item['code'], 'PRICE_CONFLICT')
        self.assertTrue(item['detail'])
        self.assertFalse(Sale.objects.exists())
        self.assertFalse(SalePayment.objects.exists())
        self.assertFalse(InventoryMovement.objects.exists())

    def test_deferred_sale_without_stock_is_registered_with_audited_adjustment(self):
        # SPEC-INV-02: la venta ya se cobró; el faltante se ajusta (AUTO_ADJUST_IN) y no queda stock negativo
        self.authenticate()
        Product.objects.filter(pk=self.product.pk).update(stock=1)
        self.assertEqual(self.send()['code'], 'SYNCED')
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 0)
        self.assertTrue(InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN').exists())
        self.assertFalse(OfflineConflict.objects.exists())

    def test_business_rule_rejection_keeps_the_reason(self):
        self.authenticate()
        item = self.send({**self.payload, 'discount_amount': '5', 'client_total': '15'})
        self.assertEqual(item['code'], 'SALE_REJECTED')
        self.assertIn('descuento', item['detail'].lower())
        self.assertEqual(OfflineOperation.objects.get().error_detail, item['detail'])

    def live(self, data=None):
        response = self.client.post(reverse('sales:offline_live'), {'operations': [data or self.payload]},
                                    content_type='application/json')
        self.assertEqual(response.status_code, 200)
        return response.json()['results'][0]

    def test_rejected_live_sale_saves_nothing_and_can_be_retried(self):
        self.authenticate()
        Product.objects.filter(pk=self.product.pk).update(price=11)
        item = self.live()
        self.assertEqual((item['status'], item['code']), ('REJECTED', 'PRICE_CONFLICT'))
        self.assertTrue(item['detail'])
        self.assertFalse(OfflineOperation.objects.exists())
        self.assertFalse(OfflineConflict.objects.exists())
        # El cajero corrige (recarga el precio) y cobra con el mismo identificador
        fixed = {**self.payload, 'items': [{'id': self.product.pk, 'qty': '2', 'unit_price_snapshot': '11'}],
                 'payments': [{'method_id': self.payment.pk, 'amount': '22'}], 'client_total': '22'}
        self.assertEqual(self.live(fixed)['code'], 'SYNCED')
        self.assertEqual(Sale.objects.get().total_amount, Decimal('22'))

    def test_live_payment_shortfall_reports_the_reason(self):
        self.authenticate()
        item = self.live({**self.payload, 'payments': [{'method_id': self.payment.pk, 'amount': '5'}]})
        self.assertEqual((item['status'], item['code']), ('REJECTED', 'SALE_REJECTED'))
        self.assertTrue(item['detail'])
        self.assertFalse(Sale.objects.exists())

    def test_admin_registers_conflicted_sale_with_charged_prices(self):
        self.authenticate()
        Product.objects.filter(pk=self.product.pk).update(price=11)
        self.assertEqual(self.send()['code'], 'PRICE_CONFLICT')
        item = OfflineConflict.objects.get()
        url = reverse('sales:offline_conflicts')
        decision = {'conflict': item.pk, 'decision': 'ACCEPT', 'notes': 'Se cobró con el precio anterior'}
        # El cajero no puede registrarla
        self.assertEqual(self.client.post(url, decision).status_code, 403)
        self.authenticate(self.admin)
        page = self.client.get(url)
        self.assertContains(page, 'Registrar venta')
        self.assertEqual(self.client.post(url, decision).status_code, 302)
        sale = Sale.objects.get()
        self.assertEqual((sale.user_id, sale.cash_session_id, sale.total_amount), (self.operator.pk, self.cash.pk, Decimal('20')))
        item.refresh_from_db()
        self.assertEqual(item.resolution, 'ACCEPT')
        self.assertEqual(OfflineOperation.objects.get().sale_id, sale.pk)
        # El reenvío desde el equipo ya no duplica
        self.authenticate()
        self.assertEqual(self.send()['code'], 'ALREADY_PROCESSED')
        self.assertEqual(Sale.objects.count(), 1)

    def test_conflict_from_closed_cash_cannot_be_registered(self):
        self.authenticate()
        Product.objects.filter(pk=self.product.pk).update(price=11)
        self.send()
        close_session(user=self.admin, declared_cash=Decimal(0), declared_digital=Decimal(0),
                      force_pending=True, notes='Cierre con un caso abierto')
        self.authenticate(self.admin)
        item = OfflineConflict.objects.get()
        self.assertNotContains(self.client.get(reverse('sales:offline_conflicts')), 'value="ACCEPT"')
        response = self.client.post(reverse('sales:offline_conflicts'),
                                    {'conflict': item.pk, 'decision': 'ACCEPT', 'notes': 'x'}, follow=True)
        self.assertContains(response, 'ya se cerró')
        self.assertFalse(Sale.objects.exists())

    def test_open_conflict_blocks_cash_close(self):
        self.authenticate()
        Product.objects.filter(pk=self.product.pk).update(price=11)
        self.send()
        OfflineContext.objects.filter(pk=self.context.pk).update(last_seen_at=timezone.now(), announced_pending=0)
        with self.assertRaises(CashError):
            close_session(user=self.admin, declared_cash=Decimal(0), declared_digital=Decimal(0))
        OfflineConflict.objects.update(resolved_at=timezone.now(), resolution='REJECT')
        close_session(user=self.admin, declared_cash=Decimal(0), declared_digital=Decimal(0))
        self.cash.refresh_from_db()
        self.assertFalse(self.cash.is_open)

    def test_invalid_resolution_shows_message_instead_of_json(self):
        self.authenticate(self.admin)
        response = self.client.post(reverse('sales:offline_conflicts'), {'conflict': 1, 'decision': 'REJECT', 'notes': ''},
                                    follow=True)
        self.assertContains(response, 'Escribí el motivo')

    def test_verified_live_sale_preserves_existing_audited_stock_adjustment(self):
        self.authenticate()
        Product.objects.filter(pk=self.product.pk).update(stock=1)
        response = self.client.post(reverse('sales:offline_live'), {'operations': [self.payload]},
                                    content_type='application/json')
        self.assertEqual(response.json()['results'][0]['code'], 'SYNCED')
        self.assertEqual(self.send()['code'], 'ALREADY_PROCESSED')
        self.assertTrue(InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN').exists())
        self.assertEqual(Sale.objects.count(), 1)

    def test_legacy_queue_archives_without_fabricating_origin(self):
        self.authenticate()
        legacy = {
            'schema_version': 1, 'client_uuid': str(uuid4()),
            'items': [{'id': self.product.pk, 'qty': 1, 'price': 10}],
        }
        self.assertEqual(self.send(legacy)['code'], 'LEGACY_CONTEXT_MISSING')
        self.assertEqual(self.send(legacy)['code'], 'LEGACY_CONTEXT_MISSING')
        archived = OfflineOperation.objects.get()
        self.assertIsNone(archived.context_id)
        self.assertIsNone(archived.terminal_id)
        self.assertEqual(archived.intake_terminal_id, self.terminal.pk)
        self.assertEqual(OfflineConflict.objects.count(), 1)
        self.assertEqual(self.client.post(reverse('sales_sync'), {'sales': [legacy]},
                                         content_type='application/json').status_code, 409)

    def test_shell_excludes_customer_and_session_data(self):
        Customer.objects.create(full_name='Privado SC006', dni_cuit='123456789')
        self.authenticate()
        live = self.client.get(reverse('sales:pos'))
        self.assertContains(live, 'Privado SC006')
        self.assertIn('no-store', live['Cache-Control'])
        self.assertEqual(Client().get(reverse('sales:offline_shell')).status_code, 302)
        shell = self.client.get(reverse('sales:offline_shell'))
        self.assertNotContains(shell, 'Privado SC006')
        self.assertNotContains(shell, 'vendedor')
        self.assertContains(shell, 'Consumidor final')
        self.assertEqual(shell['X-POS-Redacted-Shell'], '1')
        # Sin request para el render, el nonce de la CSP igual tiene que llegar a los scripts
        self.assertNotIn('nonce=""', shell.content.decode())
        self.assertIn('nonce-', shell['Content-Security-Policy'])


@skipUnless(connection.vendor == 'postgresql', 'requiere PostgreSQL')
@override_settings(SECURE_OFFLINE_ENABLED=True)
class OfflinePostgresTests(OfflineFixtures, TransactionTestCase):
    def test_two_connections_confirm_one_payment_and_movement(self):
        barrier = Barrier(2)

        def submit():
            try:
                barrier.wait(timeout=10)
                return offline.synchronize(self.operator, self.terminal, self.payload)['code']
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = [future.result(timeout=20) for future in [pool.submit(submit), pool.submit(submit)]]
        self.assertCountEqual(codes, ['SYNCED', 'ALREADY_PROCESSED'])
        self.assertEqual(Sale.objects.count(), 1)
        self.assertEqual(SalePayment.objects.count(), 1)
        self.assertEqual(InventoryMovement.objects.count(), 1)

    def test_offline_sync_and_close_are_serialized(self):
        barrier = Barrier(2)

        def submit():
            try:
                barrier.wait(timeout=10)
                return offline.synchronize(self.operator, self.terminal, self.payload)['code']
            finally:
                connections.close_all()

        def close():
            try:
                barrier.wait(timeout=10)
                close_session(user=self.admin, declared_cash=Decimal(0), declared_digital=Decimal(0),
                              force_pending=True, notes='Prueba de cierre simultáneo')
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            sync_result = pool.submit(submit)
            close_result = pool.submit(close)
            code = sync_result.result(timeout=20)
            close_result.result(timeout=20)
        self.cash.refresh_from_db()
        self.assertFalse(self.cash.is_open)
        if code == 'SYNCED':
            self.assertEqual(Sale.objects.get().cash_session_id, self.cash.pk)
            self.assertEqual(self.cash.expected_cash, Decimal('20'))
        else:
            self.assertEqual(code, 'CASH_SESSION_CLOSED')
            self.assertEqual(self.cash.expected_cash, Decimal(0))
            self.assertFalse(Sale.objects.exists())

    def test_concurrent_resolution_writes_one_final_decision(self):
        OfflineContext.objects.filter(pk=self.context.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        offline.synchronize(self.operator, self.terminal, self.payload)
        item = OfflineConflict.objects.get()
        barrier = Barrier(2)

        def resolve(note):
            try:
                client = Client()
                client.force_login(self.admin)
                barrier.wait(timeout=10)
                return client.post(reverse('sales:offline_conflicts'), {
                    'conflict': item.pk, 'decision': 'REJECT', 'notes': note,
                }).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result(timeout=20) for future in [pool.submit(resolve, 'Primera'), pool.submit(resolve, 'Segunda')]]
        self.assertEqual(results, [302, 302])
        item.refresh_from_db()
        self.assertEqual(item.resolution, 'REJECT')
        self.assertEqual(len(item.history), 1)
        self.assertFalse(Sale.objects.exists())


@skipUnless(os.environ.get('RUN_POS_BROWSER_TESTS') == '1', 'requiere Chrome y Node con WebSocket')
@override_settings(
    ALLOWED_HOSTS=['localhost'],
    SECURE_OFFLINE_ENABLED=True,
    OFFLINE_CONTEXT_ISSUANCE_ENABLED=True,
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
)
class OfflineBrowserTests(OfflineFixtures, StaticLiveServerTestCase):
    def test_real_browser_retains_pending_sale_without_exposing_it_to_new_operator(self):
        import json
        import subprocess
        from pathlib import Path

        Customer.objects.create(full_name='Cliente reservado E2E', dni_cuit='10000000')
        original, alternate, returning = Client(), Client(), Client()
        original.force_login(self.operator)
        returning.force_login(self.operator)
        alternate.force_login(self.other)
        completed = subprocess.run(
            ['node', str(Path(__file__).with_name('tests_secure_offline_browser.mjs'))],
            input=json.dumps({
                'url': self.live_server_url, 'terminal': f'{self.terminal.uuid}.fixture',
                'operatorSession': original.cookies['sessionid'].value,
                'alternateSession': alternate.cookies['sessionid'].value,
                'returningSession': returning.cookies['sessionid'].value,
            }),
            text=True, capture_output=True, timeout=65,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        sale = Sale.objects.get()
        self.assertEqual(sale.user_id, self.operator.pk)
        self.assertEqual(sale.cash_session_id, self.cash.pk)
        self.assertEqual(SalePayment.objects.count(), 1)
