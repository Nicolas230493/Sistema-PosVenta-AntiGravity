"""SPEC-FIN-22: doble caja (Caja Chica por turnos / Caja Grande - Tesorería)."""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sales.models import Sale
from suppliers.models import Supplier, SupplierAccountMovement
from suppliers.services import SupplierError, register_supplier_payment

from .models import CashExpense, CashSession, PaymentMethod, TreasuryAccount, TreasuryMovement
from .services import CashError, close_session, compute_expected, net_profit
from .treasury import TreasuryError, record_movement, register_manual_movement, shift_relief


def _user(username, group=None, **extra):
    user = User.objects.create_user(username=username, password='pass12345', **extra)
    if group:
        user.groups.add(Group.objects.get_or_create(name=group)[0])
    return user


def _fund(user, amount, channel=TreasuryMovement.CASH):
    with transaction.atomic():
        return record_movement(category=TreasuryMovement.CAPITAL_IN, channel=channel, amount=Decimal(amount), user=user)


def _today_range():
    today = timezone.localdate()
    tz = timezone.get_current_timezone()
    return datetime.combine(today, time.min, tzinfo=tz), datetime.combine(today + timedelta(days=1), time.min, tzinfo=tz)


class ShiftReliefTests(TestCase):
    """§22.2.1: alivio del cajón durante el turno."""

    def setUp(self):
        self.admin = _user('dueno', 'Administrador')
        self.session = CashSession.objects.create(user=self.admin, initial_amount=Decimal('1000.00'))

    def test_relief_moves_cash_without_duplicating(self):
        movement = shift_relief(amount=Decimal('400.00'), user=self.admin)

        expense = CashExpense.objects.get()
        self.assertEqual(expense.kind, CashExpense.KIND_TREASURY_TRANSFER)
        self.assertEqual(movement.cash_expense, expense)
        self.assertEqual((movement.direction, movement.channel, movement.category),
                         ('IN', 'CASH', TreasuryMovement.SHIFT_RELIEF))
        self.assertEqual(movement.related_session, self.session)
        self.assertEqual(compute_expected(self.session)['expected_cash'], Decimal('600.00'))
        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('400.00'))

    def test_relief_is_not_an_expense_in_net_profit(self):
        shift_relief(amount=Decimal('400.00'), user=self.admin)

        report = net_profit(*_today_range())

        self.assertEqual(report['expenses'], Decimal('0.00'))
        self.assertEqual(report['net_profit'], Decimal('0.00'))

    def test_relief_requires_open_session(self):
        self.session.is_open = False
        self.session.save()

        with self.assertRaises(TreasuryError):
            shift_relief(amount=Decimal('100'), user=self.admin)
        self.assertFalse(TreasuryMovement.objects.exists())

    def test_relief_view_for_manager(self):
        self.client.force_login(_user('encargado', 'Encargados'))

        self.client.post(reverse('finance:treasury_relief'), {'amount': '250', 'description': 'Sobre 1'})

        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('250.00'))


class ShiftCloseTransferTests(TestCase):
    """§22.2.2: rendición automática al cerrar el turno."""

    def setUp(self):
        self.admin = _user('dueno', 'Administrador')
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.qr = PaymentMethod.objects.create(name='QR', is_digital=True)
        self.session = CashSession.objects.create(user=self.admin, initial_amount=Decimal('5000.00'))
        Sale.objects.create(user=self.admin, total_amount=Decimal('10000.00'), payment_method=self.cash, cash_session=self.session)
        Sale.objects.create(user=self.admin, total_amount=Decimal('3000.00'), payment_method=self.qr, cash_session=self.session)

    def test_close_renders_cash_minus_float_and_digital(self):
        session = close_session(user=self.admin, declared_cash=Decimal('15000.00'), declared_digital=Decimal('3000.00'),
                                next_shift_float=Decimal('4000.00'))

        self.assertEqual(session.next_shift_float, Decimal('4000.00'))
        cash = TreasuryMovement.objects.get(category=TreasuryMovement.SHIFT_CLOSE_CASH)
        digital = TreasuryMovement.objects.get(category=TreasuryMovement.SHIFT_CLOSE_DIGITAL)
        self.assertEqual((cash.amount, cash.channel, cash.related_session), (Decimal('11000.00'), 'CASH', session))
        self.assertEqual((digital.amount, digital.channel), (Decimal('3000.00'), 'DIGITAL'))
        account = TreasuryAccount.get()
        self.assertEqual((account.cash_balance, account.digital_balance), (Decimal('11000.00'), Decimal('3000.00')))

    def test_float_defaults_to_initial_amount(self):
        session = close_session(user=self.admin, declared_cash=Decimal('15000.00'), declared_digital=Decimal('0'))

        self.assertEqual(session.next_shift_float, Decimal('5000.00'))
        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('10000.00'))

    def test_short_drawer_renders_nothing_in_cash(self):
        close_session(user=self.admin, declared_cash=Decimal('3000.00'), declared_digital=Decimal('0'))

        self.assertFalse(TreasuryMovement.objects.filter(category=TreasuryMovement.SHIFT_CLOSE_CASH).exists())

    def test_float_above_counted_cash_is_rejected(self):
        with self.assertRaises(CashError):
            close_session(user=self.admin, declared_cash=Decimal('1000.00'), declared_digital=Decimal('0'),
                          next_shift_float=Decimal('2000.00'))

        self.session.refresh_from_db()
        self.assertTrue(self.session.is_open)
        self.assertFalse(TreasuryMovement.objects.exists())

    def test_session_cannot_transfer_twice(self):
        session = close_session(user=self.admin, declared_cash=Decimal('15000.00'), declared_digital=Decimal('0'))

        with self.assertRaises(IntegrityError), transaction.atomic():
            record_movement(category=TreasuryMovement.SHIFT_CLOSE_CASH, channel=TreasuryMovement.CASH,
                            amount=Decimal('1'), user=self.admin, related_session=session)

    def test_close_view_takes_next_shift_float(self):
        self.client.force_login(self.admin)

        self.client.post(reverse('finance:close_cash'), {
            'declared_cash': '15000', 'declared_digital': '3000', 'next_shift_float': '2000',
        })

        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('13000.00'))
        report = self.client.get(reverse('finance:cash_session_report', args=[self.session.id]))
        self.assertContains(report, 'Rendición de Turno (Efectivo)')

    def test_cashier_close_form_offers_float_without_expected(self):
        cajero = _user('cajero', 'Cajeros')
        self.client.force_login(cajero)

        response = self.client.get(reverse('finance:close_cash'))

        self.assertContains(response, 'name="next_shift_float"')
        self.assertContains(response, 'value="5000.00"')
        self.assertNotContains(response, 'id="expected-box"')

    def test_transfers_are_neutral_for_net_profit(self):
        close_session(user=self.admin, declared_cash=Decimal('15000.00'), declared_digital=Decimal('3000.00'))

        report = net_profit(*_today_range())

        self.assertEqual(report['net_sales'], Decimal('13000.00'))
        self.assertEqual(report['expenses'] + report['treasury_expenses'], Decimal('0.00'))


class TreasurySupplierPaymentTests(TestCase):
    """§22.3: origen único para pagos a proveedores."""

    def setUp(self):
        self.admin = _user('dueno', 'Administrador')
        self.encargado = _user('encargado', 'Encargados')
        self.supplier = Supplier.objects.create(name='Frigorífico', balance=Decimal('10000.00'))
        self.session = CashSession.objects.create(user=self.admin, initial_amount=Decimal('20000.00'))

    def test_petty_cash_payment_does_not_touch_treasury(self):
        _fund(self.admin, '5000')

        register_supplier_payment(supplier=self.supplier, amount=Decimal('3000'), source='CAJA_CHICA', user=self.encargado)

        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('5000.00'))
        self.assertEqual(CashExpense.objects.get().kind, CashExpense.KIND_SUPPLIER_PAYMENT)
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('7000.00'))

    def test_treasury_payment_does_not_touch_shift(self):
        _fund(self.admin, '5000')

        movement = register_supplier_payment(supplier=self.supplier, amount=Decimal('3000'),
                                             source='CAJA_GRANDE_EFECTIVO', user=self.admin)

        self.assertFalse(CashExpense.objects.exists())
        self.assertEqual(compute_expected(self.session)['expected_cash'], Decimal('20000.00'))
        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('2000.00'))
        self.assertEqual(movement.treasury_movement.category, TreasuryMovement.SUPPLIER_PAYMENT)
        self.assertEqual(SupplierAccountMovement.objects.filter(movement_type='CREDIT').count(), 1)
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('7000.00'))
        self.assertEqual(net_profit(*_today_range())['treasury_expenses'], Decimal('0.00'))

    def test_treasury_payment_is_admin_only(self):
        _fund(self.admin, '5000')

        with self.assertRaises(SupplierError):
            register_supplier_payment(supplier=self.supplier, amount=Decimal('100'), source='CAJA_GRANDE_EFECTIVO', user=self.encargado)
        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('5000.00'))

    def test_insufficient_treasury_balance_keeps_debt(self):
        with self.assertRaises(SupplierError):
            register_supplier_payment(supplier=self.supplier, amount=Decimal('100'), source='CAJA_GRANDE_DIGITAL', user=self.admin)

        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('10000.00'))
        self.assertFalse(SupplierAccountMovement.objects.exists())

    def test_treasury_panel_supplier_payment(self):
        _fund(self.admin, '5000', TreasuryMovement.DIGITAL)
        self.client.force_login(self.admin)

        self.client.post(reverse('finance:treasury_supplier_payment'), {
            'supplier': self.supplier.pk, 'amount': '1500', 'source': 'CAJA_GRANDE_DIGITAL',
        })

        self.assertEqual(TreasuryAccount.get().digital_balance, Decimal('3500.00'))
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.balance, Decimal('8500.00'))

    def test_account_page_hides_treasury_sources_from_manager(self):
        self.client.force_login(self.encargado)

        response = self.client.get(reverse('suppliers:supplier_account', args=[self.supplier.pk]))

        self.assertNotContains(response, 'CAJA_GRANDE_EFECTIVO')
        self.assertContains(response, 'CAJA_CHICA')


class TreasuryManualMovementTests(TestCase):
    """§22.3 categorías propias y §22.4 Ganancia Neta sin doble conteo."""

    def setUp(self):
        self.admin = _user('dueno', 'Administrador')
        _fund(self.admin, '50000')

    def test_operating_expenses_reduce_net_profit(self):
        register_manual_movement(category='PAYROLL', channel='CASH', amount=Decimal('8000'), user=self.admin)
        register_manual_movement(category='FIXED_EXPENSE', channel='CASH', amount=Decimal('2000'), user=self.admin)
        register_manual_movement(category='OWNER_DRAW', channel='CASH', amount=Decimal('5000'), user=self.admin)

        report = net_profit(*_today_range())

        self.assertEqual(report['treasury_expenses'], Decimal('10000.00'))
        self.assertEqual(report['net_profit'], Decimal('-10000.00'))  # el retiro del dueño no resta
        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('35000.00'))

    def test_out_cannot_leave_negative_balance(self):
        with self.assertRaises(TreasuryError):
            register_manual_movement(category='ADMIN_EXPENSE', channel='DIGITAL', amount=Decimal('1'), user=self.admin)
        self.assertEqual(TreasuryMovement.objects.count(), 1)

    def test_automatic_categories_cannot_be_entered_manually(self):
        for category in ('SHIFT_CLOSE_CASH', 'SHIFT_RELIEF', 'SUPPLIER_PAYMENT', 'BOGUS'):
            with self.assertRaises(TreasuryError):
                register_manual_movement(category=category, channel='CASH', amount=Decimal('1'), user=self.admin)

    def test_manual_movement_is_admin_only(self):
        with self.assertRaises(TreasuryError):
            register_manual_movement(category='CAPITAL_IN', channel='CASH', amount=Decimal('1'), user=_user('enc', 'Encargados'))

    def test_float_to_pos_adds_to_expected_cash(self):
        session = CashSession.objects.create(user=self.admin, initial_amount=Decimal('0'))

        register_manual_movement(category='FLOAT_TO_POS', channel='CASH', amount=Decimal('3000'), user=self.admin)

        self.assertEqual(compute_expected(session)['expected_cash'], Decimal('3000.00'))
        self.assertEqual(TreasuryAccount.get().cash_balance, Decimal('47000.00'))
        self.assertEqual(net_profit(*_today_range())['net_profit'], Decimal('0.00'))

    def test_float_to_pos_requires_open_session_and_cash(self):
        with self.assertRaises(TreasuryError):
            register_manual_movement(category='FLOAT_TO_POS', channel='CASH', amount=Decimal('1'), user=self.admin)
        CashSession.objects.create(user=self.admin, initial_amount=Decimal('0'))
        with self.assertRaises(TreasuryError):
            register_manual_movement(category='FLOAT_TO_POS', channel='DIGITAL', amount=Decimal('1'), user=self.admin)

    def test_ledger_keeps_running_balances(self):
        register_manual_movement(category='CAPITAL_IN', channel='DIGITAL', amount=Decimal('700'), user=self.admin)
        movement = register_manual_movement(category='PAYROLL', channel='CASH', amount=Decimal('1000'), user=self.admin)

        self.assertEqual((movement.cash_balance_after, movement.digital_balance_after), (Decimal('49000.00'), Decimal('700.00')))


class TreasuryAccessTests(TestCase):
    """§22.1: la Caja Grande es exclusiva del Administrador y del superusuario."""

    def setUp(self):
        self.admin = _user('dueno', 'Administradores')
        self.urls = [reverse('finance:treasury_dashboard'), reverse('finance:treasury_movement_create'),
                     reverse('finance:treasury_supplier_payment')]

    def test_cashier_and_manager_are_redirected(self):
        for user in (_user('cajero', 'Cajeros'), _user('encargado', 'Encargados'), _user('staff', is_staff=True)):
            self.client.force_login(user)
            for url in self.urls:
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302, (user.username, url))
            self.client.post(reverse('finance:treasury_movement_create'), {
                'category': 'CAPITAL_IN', 'channel': 'CASH', 'amount': '100'})
            dashboard = self.client.get(reverse('dashboard'))
            self.assertNotContains(dashboard, reverse('finance:treasury_dashboard'))
        self.assertFalse(TreasuryMovement.objects.exists())

    def test_admin_and_superuser_see_panel(self):
        root = User.objects.create_superuser(username='root', password='pass12345')
        for user in (self.admin, root):
            self.client.force_login(user)
            response = self.client.get(reverse('finance:treasury_dashboard'))
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, 'Efectivo en Caja Fuerte')
            self.assertContains(response, reverse('finance:treasury_dashboard'))

    def test_panel_registers_and_filters(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('finance:treasury_movement_create'), {
            'category': 'CAPITAL_IN', 'channel': 'DIGITAL', 'amount': '1234.50', 'description': 'Saldo inicial'})
        self.client.post(reverse('finance:treasury_movement_create'), {
            'category': 'CAPITAL_IN', 'channel': 'CASH', 'amount': '100'})

        response = self.client.get(reverse('finance:treasury_dashboard'), {'channel': 'DIGITAL'})

        self.assertEqual(TreasuryAccount.get().digital_balance, Decimal('1234.50'))
        self.assertEqual([m.amount for m in response.context['movements']], [Decimal('1234.50')])
        self.assertContains(response, 'Saldo inicial')
