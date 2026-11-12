"""SPEC-27: la devolución reintegra lo cobrado, por el medio original, y mueve la caja."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from customers.models import Customer, Payment
from finance.models import CashExpense, CashSession, PaymentMethod
from finance.services import compute_expected
from products.models import Product

from .services import SaleError, create_sale, process_return


class ReturnRefundTests(TestCase):
    def setUp(self):
        # Auditoría 12-11 §3: "enc27" es Encargado (fía sin tope a clientes con límite 0)
        self.user = User.objects.create_user(username='enc27', password='x', is_staff=True)
        self.session = CashSession.objects.create(user=self.user, initial_amount=Decimal('0'))
        self.cash, _ = PaymentMethod.objects.get_or_create(name='Efectivo')
        self.card, _ = PaymentMethod.objects.get_or_create(name='Débito', defaults={'is_digital': True})
        self.card.is_digital = True
        self.card.save()
        self.cc, _ = PaymentMethod.objects.get_or_create(name='Cuenta Corriente')
        self.customer = Customer.objects.create(full_name='Ana', dni_cuit='27111222', limite_credito=0)
        self.remera = Product.objects.create(name='Remera', sku='RE', price=Decimal('9000'), stock=20)
        self.queso = Product.objects.create(name='Queso', sku='QU', unit='kg', price=Decimal('10000'), stock=20)

    def sell(self, cart, **kwargs):
        sale, _ = create_sale(user=self.user, cart=cart, **kwargs)
        return sale

    def give_back(self, sale, qty_by_product):
        quantities = {d.id: qty_by_product.get(d.product_id, 0) for d in sale.details.all()}
        return process_return(sale=sale, user=self.user, quantities=quantities, reason='prueba')

    def test_cash_refund_leaves_the_drawer_and_uses_the_discounted_price(self):
        sale = self.sell([{'id': self.remera.id, 'qty': 2}], payment_method_id=self.cash.id, discount_amount=1000)
        self.assertEqual(sale.total_amount, Decimal('17000.00'))

        refund = self.give_back(sale, {self.remera.id: 2})

        self.assertEqual((refund.total_amount, refund.refund_cash), (Decimal('17000.00'), Decimal('17000.00')))
        self.assertEqual(CashExpense.objects.get(kind=CashExpense.KIND_REFUND).amount, Decimal('17000.00'))
        self.assertEqual(compute_expected(self.session)['expected_cash'], Decimal('0.00'))

    def test_partial_returns_never_exceed_what_was_paid(self):
        sale = self.sell([{'id': self.remera.id, 'qty': 3}], payment_method_id=self.cash.id, discount_amount='0.01')
        first = self.give_back(sale, {self.remera.id: 1})
        second = self.give_back(sale, {self.remera.id: 2})
        self.assertEqual(first.total_amount + second.total_amount, sale.total_amount)

    def test_mixed_payment_refunds_each_method_and_lowers_expected_digital(self):
        sale = self.sell([{'id': self.remera.id, 'qty': 1}], payments=[
            {'method_id': self.cash.id, 'amount': '3000'}, {'method_id': self.card.id, 'amount': '6000'}])

        refund = self.give_back(sale, {self.remera.id: 1})

        self.assertEqual((refund.refund_cash, refund.refund_digital), (Decimal('3000.00'), Decimal('6000.00')))
        expected = compute_expected(self.session)
        self.assertEqual((expected['expected_cash'], expected['expected_digital']), (Decimal('0.00'), Decimal('0.00')))

    def test_current_account_refund_does_not_leave_negative_debt(self):
        sale = self.sell([{'id': self.remera.id, 'qty': 1}], payment_method_id=self.cc.id, customer_id=self.customer.id)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('9000.00'))
        # El cliente paga 6000 de la deuda; después devuelve la remera
        Customer.objects.filter(pk=self.customer.pk).update(balance=Decimal('3000.00'))
        Payment.objects.create(customer=self.customer, amount=Decimal('6000'), payment_method=self.cash)

        refund = self.give_back(sale, {self.remera.id: 1})

        self.customer.refresh_from_db()
        self.assertEqual(self.customer.balance, Decimal('0.00'))
        self.assertEqual((refund.refund_current_account, refund.refund_cash), (Decimal('3000.00'), Decimal('6000.00')))

    def test_points_earned_by_returned_part_are_removed(self):
        sale = self.sell([{'id': self.remera.id, 'qty': 2}], payment_method_id=self.cash.id, customer_id=self.customer.id)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.points, 18)

        refund = self.give_back(sale, {self.remera.id: 1})

        self.customer.refresh_from_db()
        self.assertEqual((refund.points_removed, self.customer.points), (9, 9))

    def test_weighed_product_accepts_decimals(self):
        sale = self.sell([{'id': self.queso.id, 'qty': 1, 'weight': '1.500'}], payment_method_id=self.cash.id)
        refund = self.give_back(sale, {self.queso.id: '0.250'})
        self.assertEqual(refund.total_amount, Decimal('2500.00'))

    def test_cash_refund_requires_open_session(self):
        sale = self.sell([{'id': self.remera.id, 'qty': 1}], payment_method_id=self.cash.id)
        CashSession.objects.filter(pk=self.session.pk).update(is_open=False)
        with self.assertRaisesMessage(SaleError, 'abrí la caja'):
            self.give_back(sale, {self.remera.id: 1})
        self.remera.refresh_from_db()
        self.assertEqual(self.remera.stock, Decimal('19'))  # no se tocó nada
