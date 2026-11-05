"""SPEC-27: permisos por rol, recepción del cajero, alta rápida sin precio y login sin mayúsculas."""
import json
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from products.models import Product, Purchase
from suppliers.models import Supplier


def _user(username, role):
    user = User.objects.create_user(username=username, password='Clave-2026!')
    set_user_role(user, role)
    return user


class RolePermissionTests(TestCase):
    def setUp(self):
        self.cajero = _user('cajero27', ROLE_CASHIER)
        self.encargado = _user('encargado27', ROLE_MANAGER)
        self.dueno = _user('dueno27', ROLE_ADMIN)

    def assertDenied(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302, url)
        self.assertNotIn('/admin/', response['Location'], url)

    def test_cashier_cannot_open_stock_purchases_or_exports(self):
        self.client.force_login(self.cajero)
        for name in ('stock_adjust', 'stock_entry_scanner', 'purchase_list', 'purchase_create', 'order_assistant',
                     'export_inventory_excel', 'export_inventory_csv', 'export_inventory_pdf',
                     'export_advanced_excel', 'category_list'):
            self.assertDenied(reverse(f'products:{name}'))
        self.assertEqual(self.client.get(reverse('products:stock_reception')).status_code, 200)
        page = self.client.get(reverse('products:product_list')).content.decode()
        self.assertNotIn(reverse('products:stock_adjust'), page)

    def test_manager_opens_former_staff_only_screens_but_not_owner_ones(self):
        self.client.force_login(self.encargado)
        for name in ('category_list', 'category_create', 'purchase_order_list', 'supplier_ranking', 'purchase_list'):
            self.assertEqual(self.client.get(reverse(f'products:{name}')).status_code, 200, name)
        for name in ('bi_dashboard', 'download_backup', 'admin_tools'):
            self.assertDenied(reverse(f'products:{name}'))

    def test_owner_opens_bi(self):
        self.client.force_login(self.dueno)
        self.assertEqual(self.client.get(reverse('products:bi_dashboard')).status_code, 200)


class CashierReceptionTests(TestCase):
    def setUp(self):
        self.cajero = _user('cajero27r', ROLE_CASHIER)
        self.client.force_login(self.cajero)
        self.supplier = Supplier.objects.create(name='Distribuidora')

    def test_cashier_quick_create_has_no_price_and_stays_inactive(self):
        response = self.client.post(reverse('products:product_quick_create'), json.dumps(
            {'barcode': '7791234567895', 'name': 'Galletitas', 'unit': 'unidad', 'price': '99999', 'cost_price': '700'}),
            content_type='application/json')
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()['pending_price'])
        product = Product.objects.get(barcode='7791234567895')
        self.assertEqual((product.price, product.active), (Decimal('0.00'), False))
        # Se sigue recibiendo aunque esté desactivado
        found = self.client.get(reverse('products:barcode_lookup'), {'code': '7791234567895'}).json()
        self.assertTrue(found['found'])

    def test_cashier_confirms_reception(self):
        product = Product.objects.create(name='Yerba', sku='YE', price=Decimal('3000'), stock=0)
        response = self.client.post(reverse('products:stock_reception'), {
            'supplier_id': self.supplier.id, 'invoice_number': 'R-1',
            'items_data': json.dumps([{'product_id': product.id, 'qty': '12', 'cost': '1800'}])})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['redirect'], reverse('products:stock_reception'))
        product.refresh_from_db()
        self.assertEqual((product.stock, product.cost_price), (Decimal('12.000'), Decimal('1800.00')))
        self.assertEqual(Purchase.objects.get().total_amount, Decimal('21600.00'))

    def test_reception_error_comes_back_as_message(self):
        response = self.client.post(reverse('products:stock_reception'), {
            'supplier_id': self.supplier.id, 'items_data': json.dumps([{'product_id': 999999, 'qty': '1', 'cost': '1'}])})
        self.assertEqual(response.status_code, 400)
        self.assertIn('inválidos', response.json()['error'])


class CaseInsensitiveLoginTests(TestCase):
    def setUp(self):
        self.user = _user('cajero1', ROLE_CASHIER)

    def test_login_ignores_case_and_spaces(self):
        response = self.client.post(reverse('login'), {'username': ' Cajero1', 'password': 'Clave-2026!'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(int(self.client.session['_auth_user_id']), self.user.pk)

    def test_wrong_password_still_fails(self):
        response = self.client.post(reverse('login'), {'username': 'CAJERO1', 'password': 'otra'})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_login_field_has_no_autocorrect(self):
        page = self.client.get(reverse('login')).content.decode()
        self.assertIn('autocapitalize="none"', page)
        self.assertIn('autocorrect="off"', page)

    def test_user_form_rejects_name_that_only_differs_in_case(self):
        from users.forms import UserForm
        form = UserForm(data={'username': 'CAJERO1', 'role': ROLE_CASHIER, 'password': 'x'})
        self.assertFalse(form.is_valid())
        self.assertIn('username', form.errors)
