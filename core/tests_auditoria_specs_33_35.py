"""
Auditoría 28-11-2026 de SPEC-33, 34 y 35: una prueba por hallazgo de la revisión de código.
"""
import json
import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.capabilities import CASHIER, MANAGER, load_matrix, resolve_changes, save_matrix
from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from core.models import ActivityLog
from customers.models import Customer
from finance.models import CashSession, PaymentMethod
from pricing.offline import (
    FLAG_LIST, FLAG_UNKNOWN, evaluate_line, make_catalog_stamp, read_catalog_stamp,
)
from products.models import Category, PriceLog, Product, Purchase
from sales.models import Sale
from sales.services import _fit_payments_to_total, create_sale
from suppliers.models import Supplier

User = get_user_model()
D = Decimal


def _user(username, role=None, **extra):
    user = User.objects.create_user(username=username, password='pass12345', **extra)
    if role:
        set_user_role(user, role)
    return user


def _set(actor, role, code, enabled):
    new, _ = resolve_changes({role: {code: enabled}})
    return save_matrix(new, actor=actor)


class Base(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.owner = _user('dueno', ROLE_ADMIN)
        self.manager = _user('encargada', ROLE_MANAGER)
        self.cashier = _user('cajero', ROLE_CASHIER)
        self.other_cashier = _user('cajera2', ROLE_CASHIER)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.card = PaymentMethod.objects.create(name='Tarjeta')
        self.cc = PaymentMethod.objects.create(name='Cuenta Corriente')
        self.session = CashSession.objects.create(user=self.cashier, initial_amount=D('1000'))
        self.product = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=D('100.00'),
                                              cost_price=D('60.00'), stock=D('50'))
        self.customer = Customer.objects.create(full_name='Ana Pérez', dni_cuit='20111222',
                                                limite_credito=D('100000'))

    def open_at(self, when):
        CashSession.objects.filter(pk=self.session.pk).update(start_date=when)
        self.session.refresh_from_db()


# 1. Sello del catálogo viejo
class CatalogStampTests(Base):
    def test_old_stamp_is_rejected(self):
        old = make_catalog_stamp(self.cashier, self.now - timedelta(days=30))
        self.assertIsNone(read_catalog_stamp(old, self.cashier))
        fresh = make_catalog_stamp(self.cashier, self.now - timedelta(hours=2))
        self.assertIsNotNone(read_catalog_stamp(fresh, self.cashier))

    def test_price_window_does_not_start_before_the_cash_session(self):
        # El precio subió antes de abrir la caja: el precio viejo no vale para una venta de este turno
        self.open_at(self.now - timedelta(hours=3))
        from products.signals import set_current_user
        set_current_user(self.owner)
        try:
            self.product.price = D('150.00')
            self.product.save()
        finally:
            set_current_user(None)
        log = PriceLog.objects.filter(product=self.product).order_by('-id').first()
        PriceLog.objects.filter(pk=log.pk).update(date=self.now - timedelta(hours=4))
        price, _, flags = evaluate_line(
            self.product, {'unit_price_shown': '100.00'}, effective_at=self.now - timedelta(hours=1),
            catalog_at=self.now - timedelta(hours=5), session_start=self.session.start_date,
        )
        self.assertEqual((price, flags), (D('150.00'), [FLAG_UNKNOWN]))


# 2. Permisos revocados en la sincronización
@override_settings(SECURE_OFFLINE_ENABLED=False)
class RevokedOfflineTests(Base):
    def _sync(self, created_at=None):
        entry = {'client_uuid': str(uuid.uuid4()), 'items': [{'id': self.product.id, 'qty': 1}],
                 'customer_id': self.customer.id,
                 'payments': [{'method_id': self.cc.id, 'amount': '100.00'}]}
        if created_at:
            entry['created_at'] = created_at.isoformat()
        self.client.force_login(self.cashier)
        response = self.client.post(reverse('sales_sync'), json.dumps({'sales': [entry]}),
                                    content_type='application/json')
        return response.json()['results'][0]

    def test_sale_made_after_revocation_is_rejected(self):
        _set(self.owner, CASHIER, 'pos.fiado', False)
        result = self._sync(created_at=timezone.now())
        self.assertEqual(result['status'], 'error')
        self.assertIn('No tenés permiso', result['error'])
        self.assertFalse(Sale.objects.exists())

    def test_sale_without_time_is_rejected(self):
        _set(self.owner, CASHIER, 'pos.fiado', False)
        self.assertEqual(self._sync()['status'], 'error')

    def test_time_before_cash_session_does_not_help(self):
        _set(self.owner, CASHIER, 'pos.fiado', False)
        self.open_at(timezone.now())
        self.assertEqual(self._sync(created_at=timezone.now() - timedelta(hours=5))['status'], 'error')

    def test_sale_made_before_revocation_is_kept(self):
        sold_at = timezone.now()
        _set(self.owner, CASHIER, 'pos.fiado', False)
        self.assertEqual(self._sync(created_at=sold_at)['status'], 'created')
        self.assertTrue(ActivityLog.objects.filter(action='VENTA_OFFLINE_PERMISO_REVOCADO').exists())

    def test_revoked_requirement_counts(self):
        # Quitar «Vender» también vale para la venta sincronizada después
        _set(self.owner, CASHIER, 'pos.vender', False)
        self.assertEqual(self._sync(created_at=timezone.now())['status'], 'error')


# 3. % inválido al aplicar un lote
class PriceApplyInvalidPercentTests(Base):
    def test_out_of_range_percent_shows_error_instead_of_500(self):
        cat = Category.objects.create(name='Bebidas')
        Product.objects.filter(pk=self.product.pk).update(category=cat)
        self.client.force_login(self.owner)
        response = self.client.post(reverse('products:price_update_preview'), {
            'categories': [cat.pk], 'percent': '8', 'target': 'venta', 'rounding': 'centavos',
            'direction': 'arriba', 'reason': 'Aumento'})
        token = response.context['token']
        for value in ('600', 'abc'):
            response = self.client.post(reverse('products:price_update_apply'), {
                'token': token, 'reason': 'Aumento', f'pct_{self.product.pk}': value})
            self.assertEqual(response.status_code, 400)
            self.assertContains(response, 'No se aplicó ningún cambio', status_code=400)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, D('100.00'))


# 4. Pagos de una venta offline revalorizada
class FitPaymentsTests(Base):
    def test_lower_total_spreads_over_payments(self):
        payments = [(self.cash, D('900.00'), ''), (self.card, D('50.00'), '')]
        fitted = _fit_payments_to_total(payments, D('880.00'), Sale.STATUS_COMPLETED)
        self.assertEqual([(m, a) for m, a, _ in fitted], [(self.cash, D('880.00'))])

    def test_higher_total_avoids_current_account(self):
        payments = [(self.cash, D('500.00'), ''), (self.cc, D('500.00'), '')]
        fitted = _fit_payments_to_total(payments, D('1100.00'), Sale.STATUS_COMPLETED)
        self.assertEqual([a for _, a, _ in fitted], [D('600.00'), D('500.00')])

    def test_reservation_deposit_above_new_total_is_reduced(self):
        payments = [(self.cash, D('500.00'), '')]
        self.assertEqual(_fit_payments_to_total(payments, D('450.00'), Sale.STATUS_RESERVED)[0][1], D('450.00'))
        self.assertEqual(_fit_payments_to_total(payments, D('800.00'), Sale.STATUS_RESERVED)[0][1], D('500.00'))


# 5. Anular / devolver ventas de otro cajero
class CancelScopeTests(Base):
    def test_delegated_cashier_only_cancels_own_sales(self):
        _set(self.owner, CASHIER, 'ventas.anular', True)
        _set(self.owner, CASHIER, 'ventas.devolver', True)
        other, _ = create_sale(user=self.other_cashier, cart=[{'id': self.product.id, 'qty': 1}],
                               payment_method_id=self.cash.id)
        own, _ = create_sale(user=self.cashier, cart=[{'id': self.product.id, 'qty': 1}],
                             payment_method_id=self.cash.id)
        self.client.force_login(self.cashier)
        self.assertEqual(self.client.post(reverse('sales:sale_cancel', args=[other.pk]),
                                          {'reason': 'x'}).status_code, 404)
        self.assertEqual(self.client.get(reverse('sales:sale_return', args=[other.pk])).status_code, 404)
        other.refresh_from_db()
        self.assertFalse(other.is_cancelled)
        self.client.post(reverse('sales:sale_cancel', args=[own.pk]), {'reason': 'error de carga'})
        own.refresh_from_db()
        self.assertTrue(own.is_cancelled)


# 6. Compras directas sin Recepción
class PurchaseCapabilityTests(Base):
    def test_direct_purchase_does_not_need_reception(self):
        _set(self.owner, MANAGER, 'compras.recepcion', False)
        supplier = Supplier.objects.create(name='Distrib Sur')
        self.client.force_login(self.manager)
        self.client.post(reverse('products:purchase_create'), {
            'supplier_id': supplier.pk, 'invoice_number': 'A-1',
            'items_data': json.dumps([{'product_id': self.product.pk, 'qty': 2, 'cost': '60'}]),
        })
        self.assertEqual(Purchase.objects.count(), 1)

    def test_purchase_order_does_not_need_reception(self):
        from products.models import PurchaseOrder, PurchaseOrderDetail
        from suppliers.services import receive_purchase_order
        _set(self.owner, MANAGER, 'compras.recepcion', False)
        order = PurchaseOrder.objects.create(supplier=Supplier.objects.create(name='Distrib Norte'))
        PurchaseOrderDetail.objects.create(order=order, product=self.product, quantity=D('3'),
                                           estimated_cost=D('60.00'))
        receive_purchase_order(order=order, user=self.manager)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, D('53'))


# 7. Lista de precios en una venta offline
class ListPriceFlagTests(Base):
    def test_list_price_different_from_shown_is_flagged(self):
        _, _, flags = evaluate_line(self.product, {'unit_price_shown': '90.00'}, effective_at=self.now,
                                    catalog_at=self.now, list_price=D('80.00'))
        self.assertEqual(flags, [FLAG_LIST])
        _, _, flags = evaluate_line(self.product, {'unit_price_shown': '80.00'}, effective_at=self.now,
                                    catalog_at=self.now, list_price=D('80.00'))
        self.assertEqual(flags, [])


# 8. Matriz completa con el requisito apagado
class FullMatrixTests(Base):
    def test_turning_off_requirement_wins_over_checked_dependent(self):
        requested = load_matrix()
        requested[MANAGER]['ventas.historial'] = False  # ventas.anular sigue tildada
        new, _ = resolve_changes(requested)
        self.assertFalse(new[MANAGER]['ventas.historial'])
        self.assertFalse(new[MANAGER]['ventas.anular'])

    def test_turning_on_dependent_still_turns_on_requirement(self):
        _set(self.owner, CASHIER, 'ventas.historial', False)
        new, notices = resolve_changes({CASHIER: {'ventas.anular': True}})
        self.assertTrue(new[CASHIER]['ventas.historial'])
        self.assertTrue(notices)


# 9 y 10. Panel del Dashboard
@override_settings(SECURE_OFFLINE_ENABLED=False)
class DashboardPanelTests(Base):
    def test_full_label_and_working_link(self):
        sold_at = timezone.now()
        _set(self.owner, CASHIER, 'pos.fiado', False)
        entry = {'client_uuid': str(uuid.uuid4()), 'items': [{'id': self.product.id, 'qty': 1}],
                 'customer_id': self.customer.id, 'created_at': sold_at.isoformat(),
                 'payments': [{'method_id': self.cc.id, 'amount': '100.00'}]}
        self.client.force_login(self.cashier)
        self.client.post(reverse('sales_sync'), json.dumps({'sales': [entry]}), content_type='application/json')
        create_sale(user=self.cashier, cart=[{'id': self.product.id, 'qty': 1}], payment_method_id=self.cash.id)
        sale = Sale.objects.get(client_uuid=entry['client_uuid'])
        self.client.force_login(self.owner)
        page = self.client.get(reverse('dashboard')).content.decode()
        self.assertIn('Cobrar con Cuenta Corriente (fiado)', page)
        self.assertIn(f"?venta={sale.pk}", page)
        response = self.client.get(reverse('sales:sale_list') + f'?venta={sale.pk}')
        self.assertEqual([s.pk for s in response.context['sales']], [sale.pk])


# Revisión de seguridad 1: fechar una venta antes de un aumento
@override_settings(SECURE_OFFLINE_ENABLED=False)
class BackdatedSaleTests(Base):
    def setUp(self):
        super().setUp()
        self.open_at(timezone.now() - timedelta(hours=8))
        from products.signals import set_current_user
        set_current_user(self.owner)
        try:
            self.product.price = D('120.00')  # aumento del 20 % hace una hora
            self.product.save()
        finally:
            set_current_user(None)
        log = PriceLog.objects.filter(product=self.product, new_price=D('120.00')).order_by('-id').first()
        PriceLog.objects.filter(pk=log.pk).update(date=timezone.now() - timedelta(hours=1))

    def _sync(self, **extra):
        entry = {'client_uuid': str(uuid.uuid4()),
                 'items': [{'id': self.product.id, 'qty': 1, 'unit_price_shown': '100.00'}],
                 'payment_method_id': self.cash.id, 'total_shown': '100.00',
                 'client_created_at': (timezone.now() - timedelta(hours=2)).isoformat()}
        entry.update(extra)
        self.client.force_login(self.cashier)
        self.client.post(reverse('sales_sync'), json.dumps({'sales': [entry]}), content_type='application/json')
        return Sale.objects.get(client_uuid=entry['client_uuid'])

    def test_without_stamp_uses_current_price_and_flags_red(self):
        sale = self._sync()
        self.assertEqual(sale.total_amount, D('120.00'))
        self.assertIn(FLAG_UNKNOWN, sale.offline_flags)

    def test_with_old_stamp_the_old_price_is_flagged_for_review(self):
        stamp = make_catalog_stamp(self.cashier, timezone.now() - timedelta(hours=3))
        sale = self._sync(catalog_stamp=stamp)
        self.assertEqual(sale.total_amount, D('100.00'))
        self.assertIn('PRECIO_HISTORICO', sale.offline_flags)

    def test_fresh_stamp_cannot_go_back_in_time(self):
        sale = self._sync(catalog_stamp=make_catalog_stamp(self.cashier))
        self.assertEqual(sale.total_amount, D('120.00'))


# Revisión de seguridad 2: funciones que muestran costos
class CostExposureTests(Base):
    def test_cost_functions_cannot_be_given_to_cashier(self):
        from core.capabilities import CapabilityChangeError
        for code in ('productos.exportar', 'compras.cargar', 'compras.ordenes'):
            with self.subTest(code=code), self.assertRaises(CapabilityChangeError):
                resolve_changes({CASHIER: {code: True}})
