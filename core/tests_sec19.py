"""
SPEC-SEC-QA-19: autorización de cambios de precio, savepoint por venta sincronizada,
redirecciones seguras, inactivos en BI y logging de errores inesperados.
"""
import json
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.test import TestCase
from django.urls import reverse

from finance.models import CashSession, PaymentMethod
from products.models import InventoryMovement, PriceLog, Product
from products.signals import mark_system_price_update, set_current_user
from sales.models import Sale, SaleDetail
from sales.services import create_sale
from suppliers.services import receive_stock


def _user(username, group=None, staff=False):
    user = User.objects.create_user(username=username, password='pass12345', is_staff=staff)
    if group:
        user.groups.add(Group.objects.get_or_create(name=group)[0])
    user.user_permissions.add(Permission.objects.get(codename='add_sale', content_type__app_label='sales'))
    return user


class SystemPriceUpdateTests(TestCase):
    """§19.2: sin administrador en el pedido, solo un flujo del sistema marcado cambia precio o costo."""

    def setUp(self):
        self.product = Product.objects.create(sku='NALGA', name='Nalga', unit='kg', price=Decimal('9000.00'),
                                              cost_price=Decimal('6000.00'), stock=Decimal('10'))
        self.addCleanup(set_current_user, None)

    def test_creation_needs_no_flag(self):
        Product.objects.create(sku='NUEVO', name='Nuevo', price=Decimal('100.00'), cost_price=Decimal('50.00'))

    def test_price_or_cost_change_without_user_or_flag_is_denied(self):
        for field, value in (('price', Decimal('1.00')), ('cost_price', Decimal('1.00'))):
            product = Product.objects.get(pk=self.product.pk)
            setattr(product, field, value)
            with self.assertRaises(PermissionDenied):
                product.save()
        self.product.refresh_from_db()
        self.assertEqual((self.product.price, self.product.cost_price), (Decimal('9000.00'), Decimal('6000.00')))

    def test_flag_authorizes_a_single_save(self):
        self.product.cost_price = Decimal('6100.00')
        mark_system_price_update(self.product).save()
        self.product.cost_price = Decimal('6200.00')
        with self.assertRaises(PermissionDenied):
            self.product.save()

    def test_stock_only_save_is_never_blocked(self):
        set_current_user(_user('cajero19', 'Cajeros'))
        self.product.stock = Decimal('3')
        self.product.save()

    def test_owner_can_change_price_and_it_is_logged(self):
        owner = _user('duenio19', 'Administradores')
        set_current_user(owner)
        self.product.price = Decimal('9500.00')
        self.product.save()
        self.assertTrue(PriceLog.objects.filter(product=self.product, price_type='SALE', user=owner).exists())

    def test_manager_cannot_change_cost(self):
        set_current_user(_user('encargado19', 'Encargados', staff=True))
        self.product.cost_price = Decimal('1.00')
        with self.assertRaises(PermissionDenied):
            self.product.save()

    def test_purchase_reception_by_manager_updates_cpp(self):
        """La recepción de compras es un flujo del sistema: el CPP se actualiza aunque la haga un Encargado."""
        manager = _user('encargado19b', 'Encargados', staff=True)
        set_current_user(manager)
        with transaction.atomic():
            receive_stock(product=self.product, quantity=Decimal('10'), unit_cost=Decimal('7000.00'),
                          reference='Compra #1', reason='Factura 1', user=manager)
        self.product.refresh_from_db()
        self.assertEqual(self.product.cost_price, Decimal('6500.00'))


class SyncSavepointTests(TestCase):
    """§19.3: una venta que falla a mitad de camino se revierte entera; el resto del lote se confirma."""

    def setUp(self):
        self.user = _user('cajero19s')
        self.client.force_login(self.user)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        CashSession.objects.create(user=self.user, initial_amount=Decimal('0'))
        self.product = Product.objects.create(sku='VACIO', name='Vacío', unit='kg', price=Decimal('1000.00'), stock=Decimal('5'))

    def _sale(self, uid):
        return {'client_uuid': uid, 'cart': [{'id': self.product.id, 'qty': 1, 'weight': '1.000'}],
                'payment_method': str(self.cash.id), 'price_list': 'default'}

    def test_unexpected_failure_mid_sale_leaves_no_orphans(self):
        bad, good = '11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'
        real_apply = __import__('sales.services', fromlist=['apply_stock_for_sale']).apply_stock_for_sale

        def flaky(product, qty, sale, user):
            if str(sale.client_uuid) == bad:
                raise RuntimeError('disco lleno')
            return real_apply(product, qty, sale, user)

        with mock.patch('sales.services.apply_stock_for_sale', side_effect=flaky), \
                self.assertLogs('sales.views', level='ERROR') as logs:
            response = self.client.post(reverse('sales_sync'), json.dumps({'sales': [self._sale(bad), self._sale(good)]}),
                                        content_type='application/json')

        results = {r['client_uuid']: r for r in response.json()['results']}
        self.assertEqual(response.status_code, 200)
        self.assertEqual(results[bad]['status'], 'error')
        self.assertNotIn('disco lleno', results[bad]['error'])
        self.assertEqual(results[good]['status'], 'created')
        self.assertIn('disco lleno', '\n'.join(logs.output))
        # La venta fallida no dejó Sale, detalle ni movimientos; la buena descontó su kilo
        self.assertFalse(Sale.objects.filter(client_uuid=bad).exists())
        self.assertEqual(SaleDetail.objects.count(), 1)
        self.assertEqual(InventoryMovement.objects.filter(movement_type='OUT').count(), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, Decimal('4.000'))


class StockLockTests(TestCase):
    """§19.1: el stock se evalúa sobre la fila bloqueada y nunca queda negativo."""

    def setUp(self):
        self.user = _user('cajero19l')
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        CashSession.objects.create(user=self.user, initial_amount=Decimal('0'))
        self.product = Product.objects.create(sku='ASADO', name='Asado', unit='kg', price=Decimal('100.00'), stock=Decimal('1.000'))

    def test_stale_instance_does_not_hide_a_concurrent_sale(self):
        # Otro cajero vendió 0,8 kg después de que este proceso leyó el producto
        Product.objects.filter(pk=self.product.pk).update(stock=Decimal('0.200'))
        create_sale(user=self.user, cart=[{'id': self.product.id, 'qty': 1, 'weight': '0.500'}],
                    payment_method_id=self.cash.id)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, Decimal('0.000'))
        adjust = InventoryMovement.objects.get(movement_type='AUTO_ADJUST_IN')
        self.assertEqual(adjust.quantity, Decimal('0.300'))


class SafeRedirectTests(TestCase):
    """§19.4: `next` externo después de abrir caja vuelve a una página interna."""

    def setUp(self):
        self.client.force_login(_user('cajero19r'))

    def test_external_next_is_ignored(self):
        response = self.client.post(reverse('finance:open_cash'), {'amount': '0', 'next': 'https://evil.example/phish'})
        self.assertRedirects(response, reverse('finance:cash_dashboard'), fetch_redirect_response=False)

    def test_internal_next_is_kept(self):
        response = self.client.post(reverse('finance:open_cash'), {'amount': '0', 'next': reverse('sales:pos')})
        self.assertRedirects(response, reverse('sales:pos'), fetch_redirect_response=False)


class BiInactiveBadgeTests(TestCase):
    """§19.4: los productos desactivados con ventas siguen en el ranking, marcados como históricos."""

    def setUp(self):
        self.owner = _user('duenio19b', 'Administradores', staff=True)
        self.client.force_login(self.owner)
        cash = PaymentMethod.objects.create(name='Efectivo')
        CashSession.objects.create(user=self.owner, initial_amount=Decimal('0'))
        self.old = Product.objects.create(sku='VIEJO', name='Matambre viejo', price=Decimal('10.00'), stock=Decimal('5'))
        self.live = Product.objects.create(sku='VIVO', name='Matambre', price=Decimal('10.00'), stock=Decimal('5'))
        for product in (self.old, self.live):
            create_sale(user=self.owner, cart=[{'id': product.id, 'qty': 1}], payment_method_id=cash.id)
        Product.objects.filter(pk=self.old.pk).update(active=False)

    def test_inactive_product_is_flagged_in_top_products(self):
        response = self.client.get(reverse('products:bi_dashboard'))
        top = {row['product__name']: row['inactive'] for row in json.loads(response.context['top_products'])}
        self.assertEqual(top, {'Matambre viejo': True, 'Matambre': False})
        self.assertContains(response, 'Inactivo / Histórico')

    def test_product_list_marks_inactive_products(self):
        response = self.client.get(reverse('products:product_list') + '?inactivos=1')
        self.assertContains(response, 'Matambre viejo')
        self.assertContains(response, 'Inactivo / Histórico')


class UnexpectedErrorLoggingTests(TestCase):
    """§19.4: los errores inesperados quedan con traza en el log y el usuario ve un mensaje amable."""

    def setUp(self):
        self.client.force_login(_user('duenio19c', 'Administradores', staff=True))

    def test_purchase_create_logs_unexpected_errors(self):
        with mock.patch('products.views.Purchase.objects.create', side_effect=RuntimeError('db caída')), \
                self.assertLogs('products.views', level='ERROR') as logs:
            response = self.client.post(reverse('products:purchase_create'),
                                        {'supplier_id': '', 'items_data': '[]'}, follow=True)
        self.assertIn('db caída', '\n'.join(logs.output))
        self.assertContains(response, 'Error inesperado al registrar la compra')
        self.assertNotContains(response, 'db caída')
