"""
SPEC-34 (archivo SPEC_33_ACTUALIZACION_DE_PRECIOS.md, renumerada: el 33 ya lo usan los permisos por
rol) — Actualización de precios por categoría o por producto. Pruebas T1–T26.
"""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.capabilities import resolve_changes, save_matrix
from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from core.models import ActivityLog
from finance.models import CashSession, PaymentMethod
from pricing import bulk
from pricing.bulk import PriceUpdateError, calcular_precio
from products.models import (
    Category, PriceList, PriceLog, PriceUpdateBatch, PriceUpdateItem, Product, ProductPrice,
)
from sales.models import Promotion, SaleDetail
from sales.services import create_sale
from suppliers.models import Supplier

User = get_user_model()
D = Decimal


def _user(username, role=None, **extra):
    user = User.objects.create_user(username=username, password='pass12345', **extra)
    if role:
        set_user_role(user, role)
    return user


class Base(TestCase):
    def setUp(self):
        self.owner = _user('dueno', ROLE_ADMIN)
        self.superadmin = _user('superadmin', is_superuser=True, is_staff=True)
        self.manager = _user('encargada', ROLE_MANAGER)
        self.cashier = _user('cajero', ROLE_CASHIER)
        self.sur = Supplier.objects.create(name='Distrib Sur')
        self.norte = Supplier.objects.create(name='Distrib Norte')
        self.bsa = Category.objects.create(name='Bebidas sin Alcohol')
        self.almacen = Category.objects.create(name='Almacén')
        self.sevenup = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=D('2500.00'),
                                              cost_price=D('1500.00'), category=self.bsa, supplier=self.sur)
        self.pepsi = Product.objects.create(sku='BSA-0016', name='Pepsi 1.5 L', price=D('2000.00'),
                                            cost_price=D('1200.00'), category=self.bsa, supplier=self.norte)
        self.agua = Product.objects.create(sku='BSA-0017', name='Agua 2 L', price=D('1000.00'),
                                           cost_price=D('400.00'), category=self.bsa, supplier=self.sur)
        self.viejo = Product.objects.create(sku='BSA-0018', name='Tónica (discontinuada)', price=D('900.00'),
                                            category=self.bsa, active=False)
        self.yerba = Product.objects.create(sku='ALM-0001', name='Yerba 1 kg', price=D('3000.00'),
                                            cost_price=D('2000.00'), category=self.almacen, supplier=self.sur)

    def _preview(self, user=None, **data):
        self.client.force_login(user or self.owner)
        post = {'categories': [self.bsa.pk], 'percent': '8', 'target': 'venta', 'rounding': 'centavos',
                'direction': 'arriba', 'reason': 'Aumento Distrib Sur noviembre'}
        post.update(data)
        return self.client.post(reverse('products:price_update_preview'), post)

    def _apply(self, token, extra=None, reason='Aumento Distrib Sur noviembre'):
        data = {'token': token, 'reason': reason}
        data.update(extra or {})
        return self.client.post(reverse('products:price_update_apply'), data)

    def _batch(self, user=None, target='venta', percent='8', products=None):
        rows = products or [self.sevenup, self.pepsi]
        token = bulk.make_token(products=rows, general_percent=D(percent), target=target, rounding='centavos',
                                direction='arriba', filters={}, reason='Lote de prueba')
        batch, _ = bulk.apply_batch(user=user or self.owner, token=token, percents={}, removed=set(),
                                    reason='Lote de prueba')
        return batch


# ---------------------------------------------------------------- Cálculo
class CalcTests(TestCase):
    def test_t1_reference_examples(self):
        cases = [
            (D('2500'), D('8'), 'centavos', 'arriba', D('2700.00')),
            (D('1499.90'), D('10'), 'centavos', 'arriba', D('1649.89')),
            (D('1499.90'), D('10'), '10', 'arriba', D('1650')),
            (D('1230'), D('5'), '50', 'arriba', D('1300')),
            (D('1230'), D('5'), '50', 'cercano', D('1300')),
            (D('1270'), D('5'), '50', 'cercano', D('1350')),
            (D('2000'), D('-10'), 'peso', 'arriba', D('1800')),
        ]
        for actual, pct, rounding, direction, expected in cases:
            with self.subTest(actual=actual, pct=pct, rounding=rounding, direction=direction):
                result = calcular_precio(actual, pct, rounding, direction)
                self.assertIsInstance(result, Decimal)
                self.assertEqual(result, expected)

    def test_t2_percent_range_and_comma(self):
        for value in ('-91', '501', 'abc', ''):
            with self.subTest(value=value), self.assertRaises(PriceUpdateError):
                bulk.parse_percent(value)
        self.assertEqual(bulk.parse_percent('8,5'), D('8.5'))
        self.assertEqual(bulk.parse_percent('-90'), D('-90'))
        self.assertEqual(bulk.parse_percent('500'), D('500'))

    def test_t3_zero_or_negative_result_is_blocked(self):
        product = Product(pk=1, name='Chicle', price=D('40.00'), cost_price=D('0'))
        row = bulk.preview_row(product, D('-10'), general=D('-10'), target='venta', rounding='100',
                               direction='cercano', today=timezone.localdate())
        self.assertEqual(row['new_price'], D('0'))
        self.assertTrue(row['blocked'])


# ---------------------------------------------------------------- Selección
class SelectionTests(Base):
    def test_t4_category_plus_loose_product_appears_once(self):
        products = bulk.select_products(categories=[self.bsa.pk], products=[self.sevenup.pk])
        self.assertEqual([p.pk for p in products].count(self.sevenup.pk), 1)

    def test_t5_inactive_products_are_excluded(self):
        products = bulk.select_products(categories=[self.bsa.pk], products=[self.viejo.pk])
        self.assertNotIn(self.viejo, products)
        self.assertEqual(set(products), {self.sevenup, self.pepsi, self.agua})

    def test_t6_supplier_filter(self):
        self.assertEqual(set(bulk.select_products(categories=[self.bsa.pk], supplier=self.sur.pk)),
                         {self.sevenup, self.agua})
        self.assertEqual(set(bulk.select_products(supplier=self.sur.pk)), {self.sevenup, self.agua, self.yerba})
        with self.assertRaises(PriceUpdateError):
            bulk.select_products()


# ---------------------------------------------------------------- Vista previa y aplicación
class PreviewApplyTests(Base):
    def test_t7_custom_percent_and_removed_row(self):
        response = self._preview()
        self.assertEqual(response.status_code, 200)
        token = response.context['token']
        self._apply(token, {f'pct_{self.sevenup.pk}': '5', f'remove_{self.pepsi.pk}': 'on'})
        for product in (self.sevenup, self.pepsi, self.agua):
            product.refresh_from_db()
        self.assertEqual(self.sevenup.price, D('2625.00'))
        self.assertEqual(self.agua.price, D('1080.00'))
        self.assertEqual(self.pepsi.price, D('2000.00'))
        batch = PriceUpdateBatch.objects.get()
        self.assertEqual(set(batch.items.values_list('product_id', flat=True)), {self.sevenup.pk, self.agua.pk})
        item = batch.items.get(product=self.sevenup)
        self.assertEqual((item.percent, item.is_custom), (D('5.00'), True))
        self.assertFalse(batch.items.get(product=self.agua).is_custom)

    def test_t8_loss_row_is_red_but_can_be_applied(self):
        self.agua.cost_price = D('1100.00')
        Product.objects.filter(pk=self.agua.pk).update(cost_price=D('1100.00'))
        response = self._preview()
        row = next(r for r in response.context['rows'] if r['product'].pk == self.agua.pk)
        self.assertIn('loss', row['alerts'])
        self.assertContains(response, 'venderías a pérdida')
        self._apply(response.context['token'])
        self.agua.refresh_from_db()
        self.assertEqual(self.agua.price, D('1080.00'))

    def test_t9_warns_about_fixed_price_promo_and_price_list(self):
        today = timezone.localdate()
        promo = Promotion.objects.create(name='3 por $6000', promo_type='FIXED_QTY', fixed_qty=3,
                                         fixed_price=D('6000'), start_date=today - timedelta(days=1),
                                         end_date=today + timedelta(days=5))
        promo.products.add(self.sevenup)
        mayorista = PriceList.objects.create(name='Mayorista')
        ProductPrice.objects.create(product=self.pepsi, price_list=mayorista, price=D('1800'))
        response = self._preview()
        rows = {r['product'].pk: r for r in response.context['rows']}
        self.assertIn('promo', rows[self.sevenup.pk]['alerts'])
        self.assertIn('price_list', rows[self.pepsi.pk]['alerts'])
        self.assertContains(response, 'la promo no cambia sola')
        self.assertContains(response, 'la lista no cambia')

    def test_t10_apply_creates_batch_items_and_history(self):
        response = self._preview()
        self._apply(response.context['token'])
        batch = PriceUpdateBatch.objects.get()
        self.assertEqual(batch.created_by, self.owner)
        self.assertEqual(batch.items.count(), 3)
        log = PriceLog.objects.get(product=self.sevenup, price_type='SALE')
        self.assertEqual((log.old_price, log.new_price), (D('2500.00'), D('2700.00')))
        self.assertEqual(log.user, self.owner)
        self.assertEqual(log.batch, batch)
        self.assertIn('Aumento Distrib Sur noviembre', log.reason)
        self.assertIn(f'Lote #{batch.pk}', log.reason)

    def test_t11_reason_is_required(self):
        response = self._preview(reason='')
        self.assertNotIn('token', response.context or {})
        token = bulk.make_token(products=[self.sevenup], general_percent=D('8'), target='venta',
                                rounding='centavos', direction='arriba', filters={}, reason='x')
        self.client.force_login(self.owner)
        self._apply(token, reason='   ')
        self.assertFalse(PriceUpdateBatch.objects.exists())
        self.sevenup.refresh_from_db()
        self.assertEqual(self.sevenup.price, D('2500.00'))

    def test_t12_browser_new_price_is_ignored(self):
        response = self._preview()
        self._apply(response.context['token'], {f'new_price_{self.sevenup.pk}': '1.00',
                                                f'price_{self.sevenup.pk}': '1.00'})
        self.sevenup.refresh_from_db()
        self.assertEqual(self.sevenup.price, D('2700.00'))

    def test_t13_price_changed_after_preview_aborts_everything(self):
        response = self._preview()
        Product.objects.filter(pk=self.pepsi.pk).update(price=D('2100.00'))
        response = self._apply(response.context['token'])
        self.assertFalse(PriceUpdateBatch.objects.exists())
        self.sevenup.refresh_from_db()
        self.assertEqual(self.sevenup.price, D('2500.00'))
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertTrue(any('Pepsi 1.5 L' in m for m in messages), messages)

    def test_t14_one_failing_row_applies_nothing(self):
        response = self._preview()
        real = bulk._save_product
        calls = {'n': 0}

        def flaky(*args, **kwargs):
            calls['n'] += 1
            if calls['n'] == 2:
                raise RuntimeError('disco lleno')
            return real(*args, **kwargs)

        with mock.patch('pricing.bulk._save_product', side_effect=flaky):
            self._apply(response.context['token'])
        self.assertFalse(PriceUpdateBatch.objects.exists())
        for product, price in ((self.sevenup, D('2500.00')), (self.pepsi, D('2000.00')), (self.agua, D('1000.00'))):
            product.refresh_from_db()
            self.assertEqual(product.price, price)

    def test_t15_same_token_twice_applies_once(self):
        token = self._preview().context['token']
        self._apply(token)
        response = self._apply(token)
        self.assertEqual(PriceUpdateBatch.objects.count(), 1)
        self.sevenup.refresh_from_db()
        self.assertEqual(self.sevenup.price, D('2700.00'))
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertTrue(any('Este lote ya fue aplicado' in m for m in messages), messages)

    def test_t16_target_both_and_cost_only(self):
        self._apply(self._preview(target='ambos').context['token'])
        self.sevenup.refresh_from_db()
        self.assertEqual((self.sevenup.price, self.sevenup.cost_price), (D('2700.00'), D('1620.00')))
        self.assertTrue(PriceLog.objects.filter(product=self.sevenup, price_type='COST', new_price=D('1620.00')).exists())
        self._apply(self._preview(target='costo', percent='10').context['token'])
        self.sevenup.refresh_from_db()
        self.assertEqual((self.sevenup.price, self.sevenup.cost_price), (D('2700.00'), D('1782.00')))

    def test_preview_exports(self):
        response = self._preview()
        token = response.context['token']
        for fmt, ctype in (('xlsx', 'spreadsheetml'), ('pdf', 'pdf')):
            export = self.client.post(reverse('products:price_update_export'), {'token': token, 'format': fmt})
            self.assertEqual(export.status_code, 200)
            self.assertIn(ctype, export['Content-Type'])


# ---------------------------------------------------------------- Deshacer
class RevertTests(Base):
    def test_t17_revert_restores_values_and_logs(self):
        batch = self._batch(target='ambos')
        self.client.force_login(self.owner)
        self.client.post(reverse('products:price_batch_revert', args=[batch.pk]))
        batch.refresh_from_db()
        self.assertIsNotNone(batch.reverted_at)
        self.assertEqual(batch.reverted_by, self.owner)
        self.sevenup.refresh_from_db()
        self.assertEqual((self.sevenup.price, self.sevenup.cost_price), (D('2500.00'), D('1500.00')))
        self.assertTrue(PriceLog.objects.filter(product=self.sevenup, price_type='SALE', new_price=D('2500.00'),
                                                reason__contains=f'Reversión del lote #{batch.pk}').exists())
        self.assertTrue(PriceLog.objects.filter(product=self.sevenup, price_type='COST', new_price=D('1500.00'),
                                                reason__contains=f'Reversión del lote #{batch.pk}').exists())
        self.assertEqual(PriceUpdateItem.objects.filter(batch=batch).count(), 2)  # no borra nada

    def test_t18_later_change_blocks_revert(self):
        batch = self._batch()
        from products.signals import set_current_user
        set_current_user(self.owner)
        try:
            self.pepsi.refresh_from_db()
            self.pepsi.price = D('2300.00')
            self.pepsi.save()
        finally:
            set_current_user(None)
        with self.assertRaises(bulk.RevertBlocked) as error:
            bulk.revert_batch(batch=batch, user=self.owner)
        self.assertIn('Pepsi 1.5 L', error.exception.products)
        self.sevenup.refresh_from_db()
        self.assertEqual(self.sevenup.price, D('2700.00'))
        batch.refresh_from_db()
        self.assertIsNone(batch.reverted_at)

        # Una compra que recalcula el CPP bloquea si el lote tocó el costo, no si tocó solo la venta
        from suppliers.services import receive_stock
        cost_batch = self._batch(target='costo', products=[self.yerba])
        sale_batch = self._batch(target='venta', products=[self.agua])
        with transaction.atomic():
            receive_stock(product=self.yerba, quantity=D('10'), unit_cost=D('3000'), reference='F1',
                          reason='Compra', user=self.owner)
            receive_stock(product=self.agua, quantity=D('10'), unit_cost=D('900'), reference='F2',
                          reason='Compra', user=self.owner)
        with self.assertRaises(bulk.RevertBlocked):
            bulk.revert_batch(batch=cost_batch, user=self.owner)
        bulk.revert_batch(batch=sale_batch, user=self.owner)
        self.agua.refresh_from_db()
        self.assertEqual(self.agua.price, D('1000.00'))

    def test_t19_cannot_revert_twice(self):
        batch = self._batch()
        bulk.revert_batch(batch=batch, user=self.owner)
        with self.assertRaises(PriceUpdateError):
            bulk.revert_batch(batch=batch, user=self.owner)
        self.assertEqual(PriceLog.objects.filter(reason__contains='Reversión').count(), 2)

    def test_t20_owner_and_superadmin_revert_each_others_batches(self):
        by_owner = self._batch(user=self.owner, products=[self.sevenup])
        by_super = self._batch(user=self.superadmin, products=[self.pepsi])
        bulk.revert_batch(batch=by_owner, user=self.superadmin)
        self.client.force_login(self.owner)
        self.client.post(reverse('products:price_batch_revert', args=[by_super.pk]))
        by_owner.refresh_from_db()
        by_super.refresh_from_db()
        self.assertEqual(by_owner.reverted_by, self.superadmin)
        self.assertEqual(by_super.reverted_by, self.owner)


# ---------------------------------------------------------------- Permisos
class PermissionTests(Base):
    def test_t21_owner_and_superadmin_without_group_apply(self):
        self.assertFalse(self.superadmin.groups.exists())
        for user, percent in ((self.owner, '8'), (self.superadmin, '10')):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('products:price_update')).status_code, 200)
            self.assertIn(f'href="{reverse("products:price_update")}"',
                          self.client.get(reverse('dashboard')).content.decode())
            response = self._preview(user, percent=percent)
            self._apply(response.context['token'])
        self.assertEqual(PriceUpdateBatch.objects.count(), 2)
        self.assertEqual(set(PriceUpdateBatch.objects.values_list('created_by__username', flat=True)),
                         {'dueno', 'superadmin'})

    def test_t22_manager_with_price_permission_and_cashier_are_denied(self):
        new, _ = resolve_changes({'encargado': {'precios.cambiar': True}})
        save_matrix(new, actor=self.owner)
        token = bulk.make_token(products=[self.sevenup], general_percent=D('8'), target='venta',
                                rounding='centavos', direction='arriba', filters={}, reason='x')
        for user in (self.manager, self.cashier):
            self.client.force_login(user)
            for name in ('products:price_update', 'products:price_batch_list'):
                with self.subTest(user=user.username, name=name):
                    self.assertRedirects(self.client.get(reverse(name)), reverse('dashboard'),
                                         fetch_redirect_response=False)
            self.assertEqual(self._apply(token).status_code, 403)
            self.assertEqual(self.client.post(reverse('products:price_update_preview'),
                                              {'categories': [self.bsa.pk], 'percent': '8'}).status_code, 403)
            self.assertNotIn(reverse('products:price_update'), self.client.get(reverse('dashboard')).content.decode())
        self.assertFalse(PriceUpdateBatch.objects.exists())
        with self.assertRaises(Exception):
            bulk.apply_batch(user=self.manager, token=token, percents={}, removed=set(), reason='x')
        self.assertFalse(PriceUpdateBatch.objects.exists())

    def test_t23_old_tools_url_redirects_to_new_screen(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('products:admin_tools'), {'category': self.bsa.pk, 'percentage': '10'})
        self.assertRedirects(response, reverse('products:price_update'), fetch_redirect_response=False)
        self.sevenup.refresh_from_db()
        self.assertEqual(self.sevenup.price, D('2500.00'))
        tools = self.client.get(reverse('products:admin_tools')).content.decode()
        self.assertIn(reverse('products:price_update'), tools)
        self.assertIn(reverse('products:download_backup'), tools)


# ---------------------------------------------------------------- No regresión
class NoRegressionTests(Base):
    def setUp(self):
        super().setUp()
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        CashSession.objects.create(user=self.cashier, initial_amount=D('0'))

    def test_t24_past_sale_and_profit_unchanged(self):
        from finance.services import net_profit
        sale, _ = create_sale(user=self.cashier, cart=[{'id': self.sevenup.pk, 'qty': 1}], payment_method_id=self.cash.pk)
        today = timezone.localdate()
        before = net_profit(today, today)
        self._batch(target='ambos', products=[self.sevenup])
        detail = SaleDetail.objects.get(sale=sale)
        self.assertEqual((detail.price, detail.unit_cost), (D('2500.00'), D('1500.00')))
        self.assertEqual(net_profit(today, today), before)

    def test_t25_new_sale_uses_new_price(self):
        self._batch(products=[self.sevenup])
        sale, _ = create_sale(user=self.cashier, cart=[{'id': self.sevenup.pk, 'qty': 1}], payment_method_id=self.cash.pk)
        self.assertEqual(sale.total_amount, D('2700.00'))

    def test_t26_activity_log_with_user_kind(self):
        batch = self._batch(user=self.owner)
        bulk.revert_batch(batch=batch, user=self.superadmin)
        applied = ActivityLog.objects.get(action='PRECIOS_LOTE_APLICADO')
        reverted = ActivityLog.objects.get(action='PRECIOS_LOTE_REVERTIDO')
        self.assertIn('(Dueño)', applied.details)
        self.assertIn('2 productos', applied.details)
        self.assertIn('Lote de prueba', applied.details)
        self.assertIn('(Superadmin)', reverted.details)
        self.assertEqual(reverted.user, self.superadmin)


class OfflineFindingTests(NoRegressionTests):
    """§4.5 (solo se verifica y se informa; este spec no cambia el comportamiento)."""

    def test_legacy_offline_sync_after_increase_charges_new_price(self):
        import json
        from django.test import override_settings
        from sales.models import Sale

        self._batch(products=[self.sevenup])  # 2500 -> 2700 mientras la venta esperaba en la cola
        self.client.force_login(self.cashier)
        entry = {'client_uuid': '9f1c2a7e-1b2c-4d5e-8f90-aaaaaaaaaaaa', 'items': [{'id': self.sevenup.pk, 'qty': 1}],
                 'payment_method_id': self.cash.pk, 'created_at': timezone.now().isoformat()}
        with override_settings(SECURE_OFFLINE_ENABLED=False):
            response = self.client.post(reverse('sales_sync'), json.dumps({'sales': [entry]}),
                                        content_type='application/json')
        self.assertEqual(response.json()['results'][0]['status'], 'created')
        # Hallazgo de SPEC-34. SPEC-35 lo resolvió para la cola nueva; un payload viejo (sin sello de
        # catálogo, como este) se sigue procesando como antes y queda marcado LEGACY
        self.assertEqual(Sale.objects.get(client_uuid=entry['client_uuid']).total_amount, D('2700.00'))
