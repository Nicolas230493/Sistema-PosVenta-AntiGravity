"""
SPEC-35 (archivo SPEC_34_PRECIO_VIGENTE_VENTAS_OFFLINE.md, renumerada: el 34 ya lo usa la
actualización de precios) — Las ventas offline se graban con el precio vigente al momento de vender.
Pruebas T1–T23.
"""
import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, set_user_role
from core.models import ActivityLog
from customers.models import Customer
from finance.models import CashSession, PaymentMethod
from pricing.history import cost_at, price_at, valid_prices_between
from pricing.offline import make_catalog_stamp
from products.models import Category, PriceLog, Product
from sales.models import Promotion, Sale, SaleDetail
from sales.services import create_sale
from suppliers.models import Supplier

User = get_user_model()
D = Decimal


def _user(username, role=None, **extra):
    user = User.objects.create_user(username=username, password='pass12345', **extra)
    if role:
        set_user_role(user, role)
    return user


def _aware(*args):
    return timezone.make_aware(datetime(*args))


class HistoryTests(TestCase):
    def setUp(self):
        self.product = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=D('2900.00'),
                                              cost_price=D('1500.00'))

    def _log(self, old, new, when, kind='SALE'):
        log = PriceLog.objects.create(product=self.product, old_price=old, new_price=new, price_type=kind)
        PriceLog.objects.filter(pk=log.pk).update(date=when)

    def test_t1_price_at(self):
        self._log(D('2500'), D('2700'), _aware(2026, 11, 24, 10, 0))
        self._log(D('2700'), D('2900'), _aware(2026, 11, 24, 15, 0))
        for hour, expected in ((9, '2500'), (10, '2700'), (12, '2700'), (16, '2900')):
            with self.subTest(hour=hour):
                self.assertEqual(price_at(self.product, _aware(2026, 11, 24, hour, 0)), D(expected))

    def test_t2_without_history_is_current_price(self):
        self.assertEqual(price_at(self.product, timezone.now() - timedelta(days=3)), D('2900.00'))
        self.assertEqual(cost_at(self.product, timezone.now() - timedelta(days=3)), D('1500.00'))

    def test_t3_cost_at_after_purchase(self):
        from suppliers.services import receive_stock
        owner = _user('dueno', ROLE_ADMIN)
        before = timezone.now()
        Product.objects.filter(pk=self.product.pk).update(stock=D('10'))
        with transaction.atomic():
            receive_stock(product=self.product, quantity=D('10'), unit_cost=D('2500'), reference='F1',
                          reason='Compra', user=owner)
        self.product.refresh_from_db()
        self.assertEqual(self.product.cost_price, D('2000.00'))
        self.assertEqual(cost_at(self.product, before - timedelta(seconds=1)), D('1500.00'))
        self.assertEqual(cost_at(self.product, timezone.now()), D('2000.00'))

    def test_t4_valid_prices_between(self):
        self._log(D('2500'), D('2700'), _aware(2026, 11, 24, 10, 0))
        self._log(D('2700'), D('2900'), _aware(2026, 11, 24, 15, 0))
        self.assertEqual(valid_prices_between(self.product, _aware(2026, 11, 24, 10, 0), _aware(2026, 11, 24, 16, 0)),
                         {D('2700'), D('2900')})
        self.assertEqual(valid_prices_between(self.product, _aware(2026, 11, 24, 9, 0), _aware(2026, 11, 24, 11, 0)),
                         {D('2500'), D('2700')})


class HistoryPathsTests(TestCase):
    """T5: todo camino que cambia precio o costo deja registro con la hora."""

    def setUp(self):
        self.owner = _user('dueno', ROLE_ADMIN)
        self.cat = Category.objects.create(name='Bebidas sin Alcohol')
        self.supplier = Supplier.objects.create(name='Distrib Sur')
        self.product = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=D('2500.00'),
                                              cost_price=D('1500.00'), stock=D('10'), category=self.cat,
                                              supplier=self.supplier)
        self.client.force_login(self.owner)

    def _logs(self, kind):
        return PriceLog.objects.filter(product=self.product, price_type=kind)

    def assertLogged(self, kind, new):
        log = self._logs(kind).order_by('-id').first()
        self.assertIsNotNone(log, kind)
        self.assertEqual(log.new_price, D(new))
        self.assertIsNotNone(log.date)

    def test_t5_every_path_logs(self):
        # Ficha
        self.client.post(reverse('products:product_update', args=[self.product.pk]), {
            'name': self.product.name, 'unit': 'unidad', 'price': '2600.00', 'cost_price': '1550.00',
            'tax_rate': '21', 'stock': '10', 'min_stock': '0', 'category': self.cat.pk})
        self.assertLogged('SALE', '2600.00')
        self.assertLogged('COST', '1550.00')
        # Importación
        upload = SimpleUploadedFile('p.csv', b'codigo;precio;costo\nBSA-0015;2650;1600\n', content_type='text/csv')
        self.client.post(reverse('products:import_inventory_excel'), {'excel_file': upload})
        self.assertLogged('SALE', '2650.00')
        self.assertLogged('COST', '1600.00')
        # Compra manual y recepción por escáner (mismo servicio)
        for url in ('products:purchase_create', 'products:stock_reception'):
            before = self._logs('COST').count()
            self.client.post(reverse(url), {'supplier_id': self.supplier.pk, 'invoice_number': f'F-{url}',
                                            'items_data': json.dumps([{'product_id': self.product.pk, 'qty': '10', 'cost': '2000'}])})
            self.assertEqual(self._logs('COST').count(), before + 1, url)
        # Orden de compra recibida
        from products.models import PurchaseOrder, PurchaseOrderDetail
        from suppliers.services import receive_purchase_order
        order = PurchaseOrder.objects.create(supplier=self.supplier)
        PurchaseOrderDetail.objects.create(order=order, product=self.product, quantity=D('10'), estimated_cost=D('3000'))
        before = self._logs('COST').count()
        receive_purchase_order(order=order, user=self.owner)
        self.assertEqual(self._logs('COST').count(), before + 1)
        # Lote de SPEC-34 y su reversión
        from pricing import bulk
        self.product.refresh_from_db()
        token = bulk.make_token(products=[self.product], general_percent=D('10'), target='ambos', rounding='centavos',
                                direction='arriba', filters={}, reason='Lote')
        batch, _ = bulk.apply_batch(user=self.owner, token=token, percents={}, removed=set(), reason='Lote')
        self.assertEqual(PriceLog.objects.filter(batch=batch).count(), 2)
        bulk.revert_batch(batch=batch, user=self.owner)
        self.assertEqual(PriceLog.objects.filter(batch=batch, reason__contains='Reversión').count(), 2)
        # Guardado directo (Admin de Django): antes el costo no quedaba en el historial
        from products.signals import set_current_user
        set_current_user(self.owner)
        try:
            self.product.refresh_from_db()
            self.product.cost_price = D('1234.00')
            self.product.save()
        finally:
            set_current_user(None)
        self.assertLogged('COST', '1234.00')
        self.assertEqual(self._logs('COST').filter(new_price=D('1234.00')).count(), 1)
        # Los caminos que ya registraban el costo no lo registran dos veces
        self.assertEqual(self._logs('COST').filter(new_price=D('1550.00')).count(), 1)


@override_settings(SECURE_OFFLINE_ENABLED=False)
class OfflineBase(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.owner = _user('dueno', ROLE_ADMIN)
        self.cashier = _user('cajero', ROLE_CASHIER)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.session = CashSession.objects.create(user=self.cashier, initial_amount=D('0'))
        self.open_at(self.now - timedelta(hours=4))
        self.cat = Category.objects.create(name='Bebidas sin Alcohol')
        self.sevenup = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=D('2500.00'),
                                              cost_price=D('1500.00'), stock=D('100'), category=self.cat)

    def open_at(self, when):
        CashSession.objects.filter(pk=self.session.pk).update(start_date=when)
        self.session.refresh_from_db()

    def change_price(self, product, new, when, field='price'):
        from products.signals import set_current_user
        set_current_user(self.owner)
        try:
            product.refresh_from_db()
            setattr(product, field, D(new))
            product.save()
        finally:
            set_current_user(None)
        PriceLog.objects.filter(product=product).order_by('-id')[:1]
        last = PriceLog.objects.filter(product=product).order_by('-id').first()
        PriceLog.objects.filter(pk=last.pk).update(date=when)

    def entry(self, *, created, shown, qty=2, catalog=None, product=None, total=None, **extra):
        product = product or self.sevenup
        data = {
            'client_uuid': str(uuid.uuid4()),
            'items': [{'id': product.pk, 'qty': qty, 'unit_price_shown': str(shown), 'price': str(shown)}],
            'payment_method_id': self.cash.pk,
            'client_created_at': created.isoformat(),
            'total_shown': str(total if total is not None else D(shown) * qty),
        }
        if catalog is not None:
            data['catalog_synced_at'] = catalog.isoformat()
            data['catalog_stamp'] = make_catalog_stamp(self.cashier, catalog)
        data.update(extra)
        return data

    def sync(self, *entries, user=None):
        self.client.force_login(user or self.cashier)
        response = self.client.post(reverse('sales_sync'), json.dumps({'sales': list(entries)}),
                                    content_type='application/json')
        self.assertEqual(response.status_code, 200)
        return response.json()['results']

    def sale(self, entry):
        return Sale.objects.get(client_uuid=entry['client_uuid'])


class ScenarioTests(OfflineBase):
    def _scenario(self):
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1, minutes=30))
        return self.entry(created=self.now - timedelta(hours=1), shown='2500.00',
                          catalog=self.now - timedelta(hours=2, minutes=5))

    def test_t6_stale_catalog_records_what_was_charged(self):
        entry = self._scenario()
        self.assertEqual(self.sync(entry)[0]['status'], 'created')
        sale = self.sale(entry)
        self.assertEqual(sale.total_amount, D('5000.00'))
        self.assertIn('PRECIO_CATALOGO_DESACTUALIZADO', sale.offline_flags)
        self.assertEqual(sale.offline_total_diff, D('0.00'))
        self.assertTrue(ActivityLog.objects.filter(action='VENTA_OFFLINE_REVALORIZADA').exists())

    def test_t7_cash_close_has_no_false_shortage(self):
        from finance.services import close_session
        self.sync(self._scenario())
        session = close_session(user=self.cashier, declared_cash=D('5000'), declared_digital=D('0'))
        self.assertEqual(session.difference, D('0'))

    def test_t8_fresh_catalog_after_increase(self):
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1, minutes=30))
        entry = self.entry(created=self.now - timedelta(hours=1), shown='2700.00',
                           catalog=self.now - timedelta(hours=1, minutes=10))
        self.sync(entry)
        sale = self.sale(entry)
        self.assertEqual(sale.total_amount, D('5400.00'))
        self.assertEqual(sale.offline_flags, [])

    def test_t9_unknown_price_uses_server_price_and_flags_red(self):
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1, minutes=30))
        entry = self.entry(created=self.now - timedelta(hours=1), shown='100.00',
                           catalog=self.now - timedelta(hours=1, minutes=10))
        self.sync(entry)
        sale = self.sale(entry)
        self.assertEqual(sale.total_amount, D('5400.00'))
        self.assertIn('PRECIO_NO_RECONOCIDO', sale.offline_flags)
        self.assertEqual(sale.offline_total_diff, D('5200.00'))


class SaleTimeTests(OfflineBase):
    def test_t10_future_client_time_uses_reception(self):
        entry = self.entry(created=self.now + timedelta(hours=1), shown='2500.00', catalog=self.now - timedelta(hours=2))
        self.sync(entry)
        sale = self.sale(entry)
        self.assertIn('HORA_CORREGIDA', sale.offline_flags)
        self.assertLessEqual(sale.effective_at, timezone.now())
        self.assertGreaterEqual(sale.effective_at, self.now)
        self.assertEqual(sale.client_created_at, self.now + timedelta(hours=1))

    def test_t11_before_cash_opening_uses_opening(self):
        entry = self.entry(created=self.now - timedelta(hours=5), shown='2500.00', catalog=self.now - timedelta(hours=6))
        self.sync(entry)
        sale = self.sale(entry)
        self.assertIn('HORA_CORREGIDA', sale.offline_flags)
        self.assertEqual(sale.effective_at, self.session.start_date)
        self.assertEqual(sale.fecha_hora, self.session.start_date)

    def test_t12_before_catalog_download_is_corrected(self):
        catalog = self.now - timedelta(hours=2)
        entry = self.entry(created=self.now - timedelta(hours=3), shown='2500.00', catalog=catalog)
        self.sync(entry)
        sale = self.sale(entry)
        self.assertIn('HORA_CORREGIDA', sale.offline_flags)
        self.assertEqual(sale.effective_at, catalog)

    @override_settings(OFFLINE_MAX_AGE_HOURS=72)
    def test_t13_older_than_limit_is_kept_and_flagged(self):
        self.open_at(self.now - timedelta(hours=90))
        entry = self.entry(created=self.now - timedelta(hours=80), shown='2500.00', catalog=self.now - timedelta(hours=85))
        self.assertEqual(self.sync(entry)[0]['status'], 'created')
        sale = self.sale(entry)
        self.assertIn('VENTA_ANTIGUA', sale.offline_flags)
        self.assertGreaterEqual(sale.effective_at, self.now)

    def test_t14_backdated_clock_cannot_pick_an_old_cheaper_price(self):
        Product.objects.filter(pk=self.sevenup.pk).update(price=D('2000.00'))
        self.change_price(self.sevenup, '2500.00', self.now - timedelta(hours=10))
        entry = self.entry(created=self.now - timedelta(hours=12), shown='2000.00', catalog=self.now - timedelta(hours=2))
        self.sync(entry)
        sale = self.sale(entry)
        self.assertEqual(sale.total_amount, D('5000.00'))
        self.assertIn('PRECIO_NO_RECONOCIDO', sale.offline_flags)
        # Un sello de catálogo falsificado no amplía la ventana de precios válidos
        forged = self.entry(created=self.now - timedelta(hours=1), shown='2000.00',
                            catalog=self.now - timedelta(hours=11))
        forged['catalog_stamp'] = 'falso'
        self.sync(forged)
        self.assertEqual(self.sale(forged).total_amount, D('5000.00'))
        self.assertIn('PRECIO_NO_RECONOCIDO', self.sale(forged).offline_flags)


class PromotionCostTests(OfflineBase):
    def _at(self, *args):
        return _aware(*args)

    def test_t15_tuesday_promo_kept_when_synced_on_wednesday(self):
        tuesday = self._at(2026, 11, 24, 23, 50)   # martes
        wednesday = self._at(2026, 11, 25, 0, 10)
        self.assertEqual(tuesday.astimezone(timezone.get_current_timezone()).weekday(), 1)
        promo = Promotion.objects.create(name='Martes -10 %', promo_type='DAY_DISCOUNT', day_of_week=1,
                                         discount_percentage=D('10'), start_date=tuesday.date() - timedelta(days=7),
                                         end_date=wednesday.date() + timedelta(days=7))
        promo.products.add(self.sevenup)
        self.open_at(tuesday - timedelta(hours=5))
        Product.objects.filter(pk=self.sevenup.pk).update(price=D('2500.00'))
        with mock.patch('django.utils.timezone.now', return_value=wednesday):
            entry = self.entry(created=tuesday, shown='2500.00', catalog=tuesday - timedelta(hours=1), qty=1,
                               total='2250.00')
            self.sync(entry)
        self.assertEqual(self.sale(entry).total_amount, D('2250.00'))

    def test_t16_promo_that_ended_before_sync_still_applies(self):
        sale_time = self._at(2026, 11, 24, 11, 0)
        sync_time = self._at(2026, 11, 25, 13, 0)
        promo = Promotion.objects.create(name='Liquidación', promo_type='PERCENT', discount_percentage=D('20'),
                                         start_date=sale_time.date(), end_date=sale_time.date())
        promo.products.add(self.sevenup)
        self.open_at(sale_time - timedelta(hours=2))
        with mock.patch('django.utils.timezone.now', return_value=sync_time):
            entry = self.entry(created=sale_time, shown='2500.00', catalog=sale_time - timedelta(hours=1), qty=1,
                               total='2000.00')
            self.sync(entry)
        self.assertEqual(self.sale(entry).total_amount, D('2000.00'))

    def test_t17_frozen_cost_is_cost_at_sale_time(self):
        from finance.services import net_profit
        self.change_price(self.sevenup, '1800.00', self.now - timedelta(minutes=30), field='cost_price')
        entry = self.entry(created=self.now - timedelta(hours=1), shown='2500.00', catalog=self.now - timedelta(hours=2))
        self.sync(entry)
        detail = SaleDetail.objects.get(sale=self.sale(entry))
        self.assertEqual(detail.unit_cost, D('1500.00'))
        report = net_profit(self.now - timedelta(days=1), timezone.now() + timedelta(minutes=1))
        self.assertEqual(report['cmv'], D('3000.00'))

    def test_t18_points_over_recorded_total(self):
        customer = Customer.objects.create(full_name='Ana', dni_cuit='20111222', points=0)
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1, minutes=30))
        entry = self.entry(created=self.now - timedelta(hours=1), shown='2500.00', catalog=self.now - timedelta(hours=2),
                           customer_id=customer.pk)
        self.sync(entry)
        customer.refresh_from_db()
        self.assertEqual(customer.points, 5)  # $5.000 grabados / $1.000 por punto (no $5.400)


class NoRegressionTests(OfflineBase):
    def test_t19_online_sale_uses_current_price(self):
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1))
        sale, _ = create_sale(user=self.cashier, cart=[{'id': self.sevenup.pk, 'qty': 2, 'unit_price_shown': '2500'}],
                              payment_method_id=self.cash.pk)
        self.assertEqual(sale.total_amount, D('5400.00'))
        self.assertEqual(sale.offline_flags, [])

    def test_t20_idempotent(self):
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1, minutes=30))
        entry = self.entry(created=self.now - timedelta(hours=1), shown='2500.00', catalog=self.now - timedelta(hours=2))
        first = self.sync(entry)[0]
        second = self.sync(entry)[0]
        self.assertEqual((first['status'], second['status']), ('created', 'duplicate'))
        self.assertEqual(Sale.objects.filter(client_uuid=entry['client_uuid']).count(), 1)
        self.assertEqual(self.sale(entry).total_amount, D('5000.00'))
        self.assertEqual(ActivityLog.objects.filter(action='VENTA_OFFLINE_REVALORIZADA').count(), 1)

    def test_t21_old_payload_is_processed_as_before_and_flagged_legacy(self):
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1, minutes=30))
        entry = {'client_uuid': str(uuid.uuid4()), 'items': [{'id': self.sevenup.pk, 'qty': 2, 'price': '2500'}],
                 'payment_method_id': self.cash.pk, 'created_at': (self.now - timedelta(hours=1)).isoformat()}
        self.assertEqual(self.sync(entry)[0]['status'], 'created')
        sale = self.sale(entry)
        self.assertEqual(sale.total_amount, D('5400.00'))
        self.assertEqual(sale.offline_flags, ['LEGACY'])

    def test_t22_cashier_never_sees_flags(self):
        self.change_price(self.sevenup, '2700.00', self.now - timedelta(hours=1, minutes=30))
        entry = self.entry(created=self.now - timedelta(hours=1), shown='100.00', catalog=self.now - timedelta(hours=2))
        result = self.sync(entry)[0]
        self.assertEqual(set(result), {'client_uuid', 'status', 'sale_id'})
        sale = self.sale(entry)
        self.client.force_login(self.cashier)
        pages = [reverse('dashboard'), reverse('sales:sale_list'), reverse('sales:export_sale_pdf', args=[sale.pk]),
                 reverse('sales:pos_catalog')]
        for url in pages:
            body = self.client.get(url).content.decode('latin-1')
            for word in ('PRECIO_NO_RECONOCIDO', 'offline-flag', 'Ventas offline para revisar', 'Ventas offline con diferencias'):
                self.assertNotIn(word, body, url)
        # El dueño sí lo ve
        self.client.force_login(self.owner)
        self.assertIn('Ventas offline para revisar', self.client.get(reverse('dashboard')).content.decode())
        self.assertIn('offline-flag', self.client.get(reverse('sales:sale_list')).content.decode())
        report = self.client.get(reverse('finance:cash_session_report', args=[self.session.pk])).content.decode()
        self.assertIn('Ventas offline con diferencias', report)

    def test_t23_one_bad_sale_does_not_block_the_batch(self):
        entries = [self.entry(created=self.now - timedelta(minutes=50 - i), shown='2500.00',
                              catalog=self.now - timedelta(hours=2)) for i in range(9)]
        entries.insert(4, self.entry(created=self.now - timedelta(minutes=30), shown='1.00',
                                     catalog=self.now - timedelta(hours=2)))
        results = self.sync(*entries)
        self.assertEqual([r['status'] for r in results], ['created'] * 10)
        self.assertEqual(Sale.objects.count(), 10)
        self.assertIn('PRECIO_NO_RECONOCIDO', self.sale(entries[4]).offline_flags)

    def test_catalog_returns_server_time_and_stamp(self):
        self.client.force_login(self.cashier)
        data = self.client.get(reverse('sales:pos_catalog')).json()
        self.assertIn('catalog_synced_at', data)
        self.assertIn('catalog_stamp', data)
