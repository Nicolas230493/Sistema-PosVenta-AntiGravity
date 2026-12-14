"""SPEC-FIX-25 §25.1: un test por cada bug encontrado en la prueba de estrés (SPEC-STRESS-24)."""
import json
from decimal import Decimal

from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from django.urls import reverse

from customers.models import Customer
from finance.models import CashExpense, CashSession, PaymentMethod
from finance.services import close_session, compute_expected
from products.models import Product, PurchaseOrder, PurchaseOrderDetail
from sales.models import Sale, SaleDetail
from sales.services import SaleError, cancel_sale, complete_reservation, create_sale
from suppliers.models import Supplier, SupplierAccountMovement
from suppliers.services import SupplierError, receive_purchase_order, register_supplier_payment


class Fix25Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username='dueno', password='pass12345')
        self.client.force_login(self.user)
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.transfer = PaymentMethod.objects.create(name='Transferencia', is_digital=True)
        self.default_customer, _ = Customer.objects.get_or_create(
            dni_cuit='00000000', defaults={'full_name': 'Consumidor Final'}
        )
        self.customer = Customer.objects.create(full_name='Ana', dni_cuit='27111222', points=0)
        self.product = Product.objects.create(
            sku='P1', name='Asado', unit='kg', price=Decimal('6009.84'),
            cost_price=Decimal('3000.00'), stock=Decimal('100.000'),
        )
        self.session = CashSession.objects.create(user=self.user, initial_amount=Decimal('1000.00'))

    def _sale(self, *, customer=None, status=Sale.STATUS_COMPLETED, qty='1.000', amount=None, points=0, method=None):
        cart = [{'id': self.product.id, 'qty': 1, 'weight': qty}]
        total = (self.product.price * Decimal(qty)).quantize(Decimal('0.01')) - points
        sale, _ = create_sale(
            user=self.user, cart=cart, customer_id=customer.id if customer else None,
            payments=[{'method_id': (method or self.cash).id, 'amount': str(amount if amount is not None else total)}],
            points_redeemed=points, status=status,
        )
        return sale


class Bug01DefaultCustomerPointsTests(Fix25Base):
    def test_sale_without_customer_does_not_earn_points(self):
        self._sale(qty='10.000')
        self.default_customer.refresh_from_db()
        self.assertEqual(self.default_customer.points, 0)

    def test_cannot_redeem_points_of_default_customer(self):
        Customer.objects.filter(pk=self.default_customer.pk).update(points=10000)
        with self.assertRaisesMessage(SaleError, 'Consumidor Final'):
            self._sale(points=6008)
        self.assertFalse(Sale.objects.exists())


class Bug02SupplierDoublePaymentTests(Fix25Base):
    def setUp(self):
        super().setUp()
        self.supplier = Supplier.objects.create(name='Frigorífico')
        self.order = PurchaseOrder.objects.create(supplier=self.supplier, status='ORDERED')
        PurchaseOrderDetail.objects.create(order=self.order, product=self.product, quantity=10, estimated_cost=Decimal('1000.00'))
        receive_purchase_order(order=self.order, user=self.user)
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('10000.00'))

    def _pay_order(self):
        return self.client.post(reverse('products:update_purchase_order_status', args=[self.order.id]),
                                {'status': 'PAID', 'source': SupplierAccountMovement.SOURCE_CASH})

    def test_paying_order_already_covered_by_account_payment_does_not_pay_again(self):
        register_supplier_payment(supplier=self.supplier, amount=Decimal('10000.00'),
                                  source=SupplierAccountMovement.SOURCE_CASH, user=self.user)
        self._pay_order()

        self.supplier.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, 'PAID')
        self.assertEqual(self.supplier.balance, Decimal('0.00'))
        self.assertEqual(CashExpense.objects.filter(kind=CashExpense.KIND_SUPPLIER_PAYMENT).count(), 1)

    def test_paying_order_after_partial_payment_pays_only_the_rest(self):
        register_supplier_payment(supplier=self.supplier, amount=Decimal('4000.00'),
                                  source=SupplierAccountMovement.SOURCE_CASH, user=self.user)
        self._pay_order()

        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('0.00'))
        last = SupplierAccountMovement.objects.filter(purchase_order=self.order, movement_type='CREDIT').get()
        self.assertEqual(last.amount, Decimal('6000.00'))

    def test_payment_greater_than_debt_is_rejected(self):
        with self.assertRaisesMessage(SupplierError, 'supera'):
            register_supplier_payment(supplier=self.supplier, amount=Decimal('10000.01'),
                                      source=SupplierAccountMovement.SOURCE_CASH, user=self.user)
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('10000.00'))


class Bug03CustomerOverpaymentTests(Fix25Base):
    def test_payment_greater_than_debt_is_rejected(self):
        Customer.objects.filter(pk=self.customer.pk).update(balance=Decimal('1156.07'))
        self.client.post(reverse('customers:customer_payment', args=[self.customer.id]),
                         {'amount': '51156.07', 'payment_method': self.cash.id})
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('1156.07'))
        self.assertFalse(self.customer.payments.exists())

    def test_payment_equal_to_debt_is_accepted(self):
        Customer.objects.filter(pk=self.customer.pk).update(balance=Decimal('1156.07'))
        self.client.post(reverse('customers:customer_payment', args=[self.customer.id]),
                         {'amount': '1156.07', 'payment_method': self.cash.id})
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('0.00'))


class Bug04ClosedSessionImmutabilityTests(Fix25Base):
    def _reservation_in_closed_session(self):
        sale = self._sale(customer=self.customer, status=Sale.STATUS_RESERVED, amount='2000.00')
        expected_before = compute_expected(self.session)['expected_cash']
        close_session(user=self.user, declared_cash=expected_before, declared_digital=Decimal('0'),
                      next_shift_float=Decimal('0'))
        new_session = CashSession.objects.create(user=self.user, initial_amount=Decimal('5000.00'))
        return sale, expected_before, new_session

    def test_cancel_with_refund_keeps_closed_session_and_refunds_in_current(self):
        sale, expected_before, new_session = self._reservation_in_closed_session()

        cancel_sale(sale=sale, user=self.user, reason='No retiró', refund_deposit=True)

        self.session.refresh_from_db()
        self.assertEqual(compute_expected(self.session)['expected_cash'], expected_before)
        refund = new_session.expenses.get()
        self.assertEqual(refund.amount, Decimal('2000.00'))
        self.assertEqual(compute_expected(new_session)['expected_cash'], Decimal('3000.00'))

    def test_cancel_retaining_deposit_touches_no_cash(self):
        sale, expected_before, new_session = self._reservation_in_closed_session()

        cancel_sale(sale=sale, user=self.user, reason='No retiró', refund_deposit=False)

        self.assertEqual(compute_expected(self.session)['expected_cash'], expected_before)
        self.assertFalse(new_session.expenses.exists())
        self.assertEqual(compute_expected(new_session)['expected_cash'], Decimal('5000.00'))
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, Decimal('100.000'))

    def test_cancel_in_same_session_with_refund_nets_to_zero(self):
        sale = self._sale(customer=self.customer, status=Sale.STATUS_RESERVED, amount='2000.00')
        cancel_sale(sale=sale, user=self.user, reason='Error', refund_deposit=True)
        self.assertEqual(compute_expected(self.session)['expected_cash'], Decimal('1000.00'))

    def test_cancel_in_same_session_retaining_keeps_deposit_in_drawer(self):
        sale = self._sale(customer=self.customer, status=Sale.STATUS_RESERVED, amount='2000.00')
        cancel_sale(sale=sale, user=self.user, reason='No retiró', refund_deposit=False)
        self.assertEqual(compute_expected(self.session)['expected_cash'], Decimal('3000.00'))

    def test_refund_of_closed_session_requires_open_session(self):
        sale, expected_before, new_session = self._reservation_in_closed_session()
        close_session(user=self.user, declared_cash=Decimal('5000.00'), declared_digital=Decimal('0'))
        with self.assertRaisesMessage(SaleError, 'caja abierta'):
            cancel_sale(sale=sale, user=self.user, reason='No retiró', refund_deposit=True)
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.STATUS_RESERVED)

    def test_cancel_view_passes_refund_choice(self):
        sale, expected_before, new_session = self._reservation_in_closed_session()
        page = self.client.get(reverse('sales:sale_cancel', args=[sale.id]))
        self.assertContains(page, 'name="refund_deposit" id="refund-no" value="0"')
        self.client.post(reverse('sales:sale_cancel', args=[sale.id]), {'reason': 'No retiró', 'refund_deposit': '0'})
        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.STATUS_CANCELLED)
        self.assertFalse(new_session.expenses.exists())


class Bug05PointsLifecycleTests(Fix25Base):
    def test_reservation_earns_points_only_when_completed(self):
        sale = self._sale(customer=self.customer, status=Sale.STATUS_RESERVED, qty='2.000', amount='1000.00')
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 0)

        complete_reservation(sale=sale, user=self.user,
                             payments=[{'method_id': self.cash.id, 'amount': str(sale.balance_due)}])
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 12)  # $12.019,68 -> 12 puntos

    def test_cancel_removes_points_earned(self):
        Customer.objects.filter(pk=self.customer.pk).update(points=496)
        sale = self._sale(customer=self.customer)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 502)

        cancel_sale(sale=sale, user=self.user, reason='Error')
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 496)

    def test_cancel_restores_redeemed_and_removes_earned(self):
        Customer.objects.filter(pk=self.customer.pk).update(points=100)
        sale = self._sale(customer=self.customer, qty='2.000', points=50)  # gana 11, canjea 50
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 61)

        cancel_sale(sale=sale, user=self.user, reason='Error')
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 100)

    def test_cancel_of_reservation_does_not_remove_points(self):
        Customer.objects.filter(pk=self.customer.pk).update(points=30)
        sale = self._sale(customer=self.customer, status=Sale.STATUS_RESERVED, amount='0')
        cancel_sale(sale=sale, user=self.user, reason='No retiró')
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 30)


class Bug06AjaxMessagesTests(Fix25Base):
    def test_ajax_sale_does_not_queue_flash_messages(self):
        cart = [{'id': self.product.id, 'qty': 1, 'weight': '1.000'}]
        response = self.client.post(reverse('sales:pos'), {
            'cart_data': json.dumps(cart), 'payment_method': self.cash.id, 'price_list': 'default',
        }, HTTP_X_POS_AJAX='1')
        self.assertTrue(response.json()['ok'])
        response = self.client.post(reverse('sales:pos'), {'cart_data': '[]', 'payment_method': self.cash.id},
                                    HTTP_X_POS_AJAX='1')
        self.assertEqual(response.status_code, 400)

        page = self.client.get(reverse('sales:sale_list'))
        self.assertEqual(list(page.context['messages']), [])


class Bug07LineSubtotalRoundingTests(Fix25Base):
    def test_line_subtotal_is_rounded_half_up_and_matches_total(self):
        Product.objects.filter(pk=self.product.pk).update(price=Decimal('12991.00'))
        sale = self._sale(qty='2.155', amount='27995.61')

        detail = SaleDetail.objects.get(sale=sale)
        self.assertEqual(detail.subtotal, Decimal('27995.61'))
        self.assertEqual(sale.total_amount, detail.subtotal)

    def test_model_save_rounds_subtotal(self):
        sale = self._sale()
        detail = SaleDetail.objects.create(sale=sale, product=self.product, quantity=Decimal('2.155'),
                                           price=Decimal('12991.00'), subtotal=0)
        detail.refresh_from_db()
        self.assertEqual(detail.subtotal, Decimal('27995.61'))


class R3SaleQueryCountTests(Fix25Base):
    """SPEC-FIX-25 §25.2 R3: las promociones se precargan una vez por venta."""

    def _count(self, lines):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        cart = [{'id': p.id, 'qty': 1} for p in self.products[:lines]]
        with CaptureQueriesContext(connection) as ctx:
            create_sale(user=self.user, cart=cart, payment_method_id=self.cash.id)
        return len(ctx)

    def test_promotions_do_not_multiply_queries(self):
        from datetime import timedelta
        from django.utils import timezone
        from products.models import Category
        from sales.models import Promotion
        category = Category.objects.create(name='Almacén')
        self.products = [Product.objects.create(sku=f'Q{i}', name=f'Prod {i}', price=Decimal('100'),
                                                stock=10, category=category) for i in range(3)]
        without_promos = self._count(3)
        today = timezone.localdate()
        for i in range(10):
            promo = Promotion.objects.create(name=f'Promo {i}', promo_type='PERCENT', discount_percentage=1,
                                             start_date=today, end_date=today + timedelta(days=1))
            promo.categories.add(category)
        with_promos = self._count(3)
        for i in range(10, 20):
            promo = Promotion.objects.create(name=f'Promo {i}', promo_type='PERCENT', discount_percentage=1,
                                             start_date=today, end_date=today + timedelta(days=1))
            promo.categories.add(category)
        twice_the_promos = self._count(3)

        # SPEC-37: +3 relaciones precargadas (productos, categorías, excluidos) y +2 inserts del registro por
        # promo (SalePromotion y SaleLinePromotion, en bloque). Lo importante: no crece con más promos.
        self.assertLessEqual(with_promos - without_promos, 5)
        self.assertEqual(twice_the_promos, with_promos)
        self.assertLessEqual(with_promos, 30)


class R1R5PaginationTests(Fix25Base):
    """SPEC-FIX-25 §25.2 R1/R5: listados largos paginados de a 50."""

    def test_sale_history_is_paginated(self):
        Sale.objects.bulk_create([
            Sale(user=self.user, total_amount=Decimal('10.00'), cash_session=self.session) for _ in range(120)
        ])
        page = self.client.get(reverse('sales:sale_list'))
        self.assertEqual(len(page.context['sales']), 50)
        self.assertEqual(page.context['page_obj'].paginator.count, 120)
        page = self.client.get(reverse('sales:sale_list'), {'page': 3})
        self.assertEqual(len(page.context['sales']), 20)

    def test_sale_history_filters_by_date_range(self):
        from datetime import timedelta
        from django.utils import timezone
        Sale.objects.bulk_create([Sale(user=self.user, total_amount=Decimal('10.00')) for _ in range(15)])
        old_day = timezone.localdate() - timedelta(days=5)
        old_ids = list(Sale.objects.values_list('id', flat=True)[:10])
        Sale.objects.filter(id__in=old_ids).update(fecha_hora=timezone.now() - timedelta(days=5))

        page = self.client.get(reverse('sales:sale_list'), {'desde': old_day.isoformat(), 'hasta': old_day.isoformat()})
        self.assertEqual(sorted(s.id for s in page.context['sales']), sorted(old_ids))

    def test_product_list_is_paginated(self):
        Product.objects.bulk_create([Product(name=f'Prod {i:03}', price=Decimal('1')) for i in range(120)])
        page = self.client.get(reverse('products:product_list'))
        self.assertEqual(len(page.context['products']), 50)
        self.assertEqual(page.context['page_obj'].paginator.count, 121)

    def test_inventory_history_is_paginated(self):
        from products.models import InventoryMovement
        InventoryMovement.objects.bulk_create([
            InventoryMovement(product=self.product, quantity=1, movement_type='OUT', user=self.user) for _ in range(60)
        ])
        page = self.client.get(reverse('products:inventory_history'))
        self.assertEqual(len(page.context['movements']), 50)


class R4DateRangeTests(Fix25Base):
    """SPEC-FIX-25 §25.2 R4: filtros de fecha por rango (usan índice) en lugar de __date/__month."""

    def test_date_columns_are_indexed(self):
        from products.models import InventoryMovement
        self.assertTrue(Sale._meta.get_field('fecha_hora').db_index)
        self.assertTrue(CashSession._meta.get_field('start_date').db_index)
        self.assertTrue(InventoryMovement._meta.get_field('date').db_index)

    def _sql_for(self, url, params=None):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url, params or {})
        self.assertEqual(response.status_code, 200)
        # Solo importa el WHERE: una función por fila ahí impide usar el índice de la fecha
        return ' '.join(q['sql'].split(' WHERE ', 1)[1] for q in ctx.captured_queries if ' WHERE ' in q['sql'])

    def test_dashboards_do_not_cast_dates_per_row(self):
        self._sale()
        for url, params in [(reverse('dashboard'), None), (reverse('finance:cash_dashboard'), None),
                            (reverse('finance:fiscal_reports'), None),
                            (reverse('products:inventory_history'), {'date': '2026-10-29'})]:
            sql = self._sql_for(url, params)
            self.assertNotIn('django_datetime_cast_date', sql, url)
            self.assertNotIn('django_datetime_extract', sql, url)

    def test_dashboard_today_totals_still_correct(self):
        sale = self._sale()
        page = self.client.get(reverse('finance:cash_dashboard'))
        self.assertEqual(page.context['profit_stats']['revenue'], sale.total_amount)


class R2OfflineBatchSizeTests(TestCase):
    """SPEC-FIX-25 §25.2 R2: lotes de 10 ventas para no superar los 30 s de Render Free."""

    def test_sync_batch_size_is_ten(self):
        from django.conf import settings
        script = (settings.BASE_DIR / 'static' / 'js' / 'pos-offline.js').read_text(encoding='utf-8')
        self.assertIn('const SYNC_BATCH_SIZE = 10;', script)
