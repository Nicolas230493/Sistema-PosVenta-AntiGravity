"""
Auditoría de seguridad 12-11: descuentos y listas de precios del Cajero, fiado sin límite,
productos / bajas / costos solo para Encargado o Administrador, contraseñas validadas,
exportaciones sin fórmulas, arqueo ciego en reportes, CSP y superusuario con clave conocida.
"""
import json
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from core.exports import safe_cell
from core.models import ActivityLog
from customers.models import Customer
from finance import escenarios_arqueo as esc
from finance.models import CashSession, PaymentMethod
from products.models import PriceList, Product, ProductPrice
from sales.services import SaleError, create_sale
from suppliers.models import Supplier

PASSWORD = 'Clave-Segura-2026!'


def _user(username, role=None, **extra):
    user = User.objects.create_user(username=username, password=PASSWORD, **extra)
    if role:
        set_user_role(user, role)
    return user


class SaleBase(TestCase):
    def setUp(self):
        self.cajero = _user('cajera_sec', ROLE_CASHIER)
        self.encargado = _user('encargado_sec', ROLE_MANAGER)
        self.efectivo = PaymentMethod.objects.create(name='Efectivo')
        self.cc = PaymentMethod.objects.create(name='Cuenta Corriente')
        self.pollo, _ = esc.preparar_productos(Product)
        CashSession.objects.create(user=self.cajero, initial_amount=Decimal('0'))
        self.cart = json.dumps([{'id': self.pollo.id, 'qty': 2}])
        self.subtotal = self.pollo.price * 2

    def sell(self, user, **kwargs):
        kwargs.setdefault('payment_method_id', self.efectivo.id)
        return create_sale(user=user, cart=self.cart, **kwargs)[0]


class ManualDiscountTests(SaleBase):
    def test_cashier_discount_up_to_the_cap_is_accepted_and_logged(self):
        discount = (self.subtotal * Decimal('0.10')).quantize(Decimal('0.01'))
        sale = self.sell(self.cajero, discount_amount=str(discount))
        self.assertEqual(sale.total_amount, self.subtotal - discount)
        self.assertTrue(ActivityLog.objects.filter(action__startswith='Descuento manual', user=self.cajero).exists())

    def test_cashier_cannot_give_away_the_sale(self):
        with self.assertRaisesMessage(SaleError, 'supera el máximo de tu rol'):
            self.sell(self.cajero, discount_amount=str(self.subtotal))

    def test_manager_has_no_cap(self):
        sale = self.sell(self.encargado, discount_amount=str(self.subtotal))
        self.assertEqual(sale.total_amount, Decimal('0.00'))

    @override_settings(POS_CASHIER_MAX_DISCOUNT_PERCENT='0')
    def test_cap_is_configurable(self):
        with self.assertRaises(SaleError):
            self.sell(self.cajero, discount_amount='1')


class PriceListTests(SaleBase):
    def setUp(self):
        super().setUp()
        self.mayorista = PriceList.objects.create(name='Mayorista')
        ProductPrice.objects.create(product=self.pollo, price_list=self.mayorista, price=Decimal('1'))
        self.cliente = Customer.objects.create(full_name='Cliente común', dni_cuit='30111222')

    def test_cashier_cannot_pick_a_cheaper_list(self):
        with self.assertRaisesMessage(SaleError, 'lista de precios distinta'):
            self.sell(self.cajero, customer_id=self.cliente.id, price_list_id=str(self.mayorista.id))

    def test_cashier_uses_the_customers_own_list(self):
        self.cliente.price_list = self.mayorista
        self.cliente.save()
        sale = self.sell(self.cajero, customer_id=self.cliente.id, price_list_id=str(self.mayorista.id))
        self.assertEqual(sale.total_amount, Decimal('2.00'))

    def test_manager_can_pick_any_list(self):
        sale = self.sell(self.encargado, customer_id=self.cliente.id, price_list_id=str(self.mayorista.id))
        self.assertEqual(sale.total_amount, Decimal('2.00'))

    def test_cashier_cannot_assign_a_price_list_to_a_customer(self):
        self.client.force_login(self.cajero)
        self.client.post(reverse('customers:customer_update', args=[self.cliente.pk]), {
            'full_name': 'Cliente común', 'dni_cuit': '30111222', 'price_list': self.mayorista.id,
            'limite_credito': '999999'})
        self.cliente.refresh_from_db()
        self.assertIsNone(self.cliente.price_list_id)
        self.assertEqual(self.cliente.limite_credito, 0)


class CreditLimitTests(SaleBase):
    def setUp(self):
        super().setUp()
        self.cliente = Customer.objects.create(full_name='Fiado', dni_cuit='27333444')

    def fiar(self, user):
        return self.sell(user, customer_id=self.cliente.id, payment_method_id=self.cc.id)

    def test_cashier_cannot_lend_without_a_limit(self):
        with self.assertRaisesMessage(SaleError, 'no tiene límite de crédito'):
            self.fiar(self.cajero)

    def test_cashier_lends_within_the_limit(self):
        self.cliente.limite_credito = self.subtotal
        self.cliente.save()
        self.fiar(self.cajero)
        self.cliente.refresh_from_db()
        self.assertEqual(self.cliente.balance, self.subtotal)

    def test_manager_lends_without_a_limit(self):
        self.fiar(self.encargado)
        self.cliente.refresh_from_db()
        self.assertEqual(self.cliente.balance, self.subtotal)

    def test_manager_sets_the_limit_and_quick_create_still_works(self):
        self.client.force_login(self.encargado)
        self.client.post(reverse('customers:customer_update', args=[self.cliente.pk]), {
            'full_name': 'Fiado', 'dni_cuit': '27333444', 'limite_credito': '50000'})
        self.cliente.refresh_from_db()
        self.assertEqual(self.cliente.limite_credito, Decimal('50000'))
        # El alta rápida del POS no manda el límite
        self.client.post(reverse('customers:customer_create'), {'full_name': 'Nuevo POS'})
        self.assertEqual(Customer.objects.get(full_name='Nuevo POS').limite_credito, 0)


class ProductPermissionTests(TestCase):
    def setUp(self):
        self.cajero = _user('cajero_prod', ROLE_CASHIER)
        self.encargado = _user('encargado_prod', ROLE_MANAGER)
        self.product = Product.objects.create(name='Pechuga', price=Decimal('5000'), cost_price=Decimal('3000'),
                                              stock=Decimal('10'), unit='kg')
        self.supplier = Supplier.objects.create(name='Granja')

    def test_cashier_cannot_create_or_edit_products(self):
        self.client.force_login(self.cajero)
        for url in (reverse('products:product_create'), reverse('products:product_update', args=[self.product.pk])):
            self.assertRedirects(self.client.get(url), reverse('dashboard'), fetch_redirect_response=False)
        self.client.post(reverse('products:product_create'), {'name': 'Pechuga barata', 'price': '1', 'unit': 'kg'})
        self.assertFalse(Product.objects.filter(name='Pechuga barata').exists())

    def test_cashier_cannot_register_stock_losses(self):
        self.client.force_login(self.cajero)
        self.client.post(reverse('products:stock_loss_create'),
                         {'product': self.product.pk, 'quantity': '5', 'reason': 'ROTURA'})
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, Decimal('10'))

    def test_cashier_remito_keeps_the_current_cost(self):
        self.client.force_login(self.cajero)
        self.client.post(reverse('suppliers:supplier_remito_entry'), {
            'supplier': self.supplier.pk, 'product': self.product.pk, 'quantity': '10', 'cost_price': '1'})
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock, self.product.cost_price), (Decimal('20'), Decimal('3000')))

    def test_cashier_reception_keeps_the_current_cost(self):
        self.client.force_login(self.cajero)
        response = self.client.post(reverse('products:stock_reception'), {
            'supplier_id': self.supplier.pk, 'invoice_number': 'R-1',
            'items_data': json.dumps([{'product_id': self.product.pk, 'qty': '10', 'cost': '1'}])})
        self.assertEqual(response.status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual((self.product.stock, self.product.cost_price), (Decimal('20'), Decimal('3000')))

    def test_cashier_reception_sets_the_first_cost_of_a_product_without_cost(self):
        nuevo = Product.objects.create(name='Galletitas', price=Decimal('0'), cost_price=Decimal('0'), stock=0)
        self.client.force_login(self.cajero)
        self.client.post(reverse('products:stock_reception'), {
            'supplier_id': self.supplier.pk, 'invoice_number': 'R-3',
            'items_data': json.dumps([{'product_id': nuevo.pk, 'qty': '12', 'cost': '700'}])})
        nuevo.refresh_from_db()
        self.assertEqual(nuevo.cost_price, Decimal('700.00'))

    def test_manager_reception_updates_the_cost(self):
        self.client.force_login(self.encargado)
        self.client.post(reverse('products:stock_reception'), {
            'supplier_id': self.supplier.pk, 'invoice_number': 'R-2',
            'items_data': json.dumps([{'product_id': self.product.pk, 'qty': '10', 'cost': '1000'}])})
        self.product.refresh_from_db()
        self.assertEqual(self.product.cost_price, Decimal('2000.00'))


class PasswordValidationTests(TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser('root_sec', password=PASSWORD)
        self.client.force_login(self.root)

    def test_weak_password_is_rejected_on_create(self):
        self.client.post(reverse('users:user_create'), {
            'username': 'cajero_debil', 'password': '1234', 'role': ROLE_CASHIER, 'is_active': 'on'})
        self.assertFalse(User.objects.filter(username='cajero_debil').exists())

    def test_strong_password_is_accepted(self):
        self.client.post(reverse('users:user_create'), {
            'username': 'cajero_fuerte', 'password': 'Mostrador-Norte-77', 'role': ROLE_CASHIER, 'is_active': 'on'})
        self.assertTrue(User.objects.get(username='cajero_fuerte').check_password('Mostrador-Norte-77'))

    def test_weak_password_is_rejected_on_change(self):
        user = _user('cajero_cambio', ROLE_CASHIER)
        self.client.post(reverse('users:user_change_password', args=[user.pk]), {'password': 'cajero_cambio'})
        user.refresh_from_db()
        self.assertTrue(user.check_password(PASSWORD))


class ExportFormulaTests(TestCase):
    def test_safe_cell(self):
        for raw in ('=HYPERLINK("http://x")', '+1+1', '-2+3', '@SUM(A1)', '\tx'):
            self.assertEqual(safe_cell(raw), "'" + raw)
        for raw in ('Pollo', '---', '', -5, Decimal('-1.5'), None):
            self.assertEqual(safe_cell(raw), raw)

    def test_inventory_csv_neutralizes_formulas(self):
        Product.objects.create(name='=CMD("calc")', price=Decimal('1'), cost_price=Decimal('1'), stock=Decimal('1'))
        self.client.force_login(_user('enc_csv', ROLE_MANAGER))
        response = self.client.get(reverse('products:export_inventory_csv'))
        content = b''.join(response.streaming_content).decode('utf-8-sig')  # CSV en tandas (14-12)
        self.assertIn("'=CMD", content)


class BlindReportsTests(TestCase):
    def test_blind_manager_cannot_download_sales_detail(self):
        self.client.force_login(_user('enc_ciego', ROLE_MANAGER))
        for name in ('finance:fiscal_reports', 'products:export_advanced_excel', 'sales:export_consolidated_report'):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302, name)

    def test_admin_still_can(self):
        self.client.force_login(_user('dueno_ciego', ROLE_ADMIN))
        self.assertEqual(self.client.get(reverse('finance:fiscal_reports')).status_code, 200)


class HeadersTests(TestCase):
    def test_csp_header(self):
        response = self.client.get(reverse('login'))
        csp = response.headers.get('Content-Security-Policy', '')
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn('https://cdn.jsdelivr.net', csp)

    def test_cdn_assets_have_sri(self):
        content = self.client.get(reverse('login')).content.decode()
        self.assertIn('integrity="sha384-', content)


class WeakSuperuserTests(TestCase):
    def test_known_password_is_rotated(self):
        User.objects.create_superuser('admin', password='123456')
        with mock.patch.dict('os.environ', {'DJANGO_SUPERUSER_USERNAME': 'admin', 'DJANGO_SUPERUSER_PASSWORD': ''}):
            call_command('ensure_superuser', stdout=StringIO())
        self.assertFalse(User.objects.get(username='admin').check_password('123456'))
