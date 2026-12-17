"""
SPEC-33 (archivo SPEC_32_PERMISOS_POR_ROL.md, renumerada: el 32 ya lo usa el SKU) — Permisos
configurables por rol. Pruebas T1–T23.
"""
import re
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from core.capabilities import (
    CATALOG, CATALOG_BY_CODE, CASHIER, MANAGER, ROLES, UnknownCapability, factory_matrix, has_cap,
    is_owner_or_superadmin, load_matrix, resolve_changes, save_matrix, user_capabilities,
)
from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from core.models import ActivityLog, RoleCapability
from customers.models import Customer
from finance.models import CashSession, PaymentMethod
from products.models import PriceLog, Product
from sales.models import Sale
from sales.services import SaleError, create_sale

User = get_user_model()
BASE = Path(settings.BASE_DIR)

# Tabla del paso 0 (IMPLEMENTADO_SPEC_33.txt): (Cajero, Encargado) que salen de los chequeos de antes
STEP0 = {
    'pos.vender': (1, 1), 'pos.descuento_recargo': (1, 1), 'pos.fiado': (1, 1), 'pos.canje_puntos': (1, 1),
    'pos.pedido_sena': (1, 1), 'pos.promo_elegir': (1, 1), 'pos.promo_quitar': (0, 0),  # SPEC-37
    'promos.ver': (0, 1), 'promos.gestionar': (0, 0), 'ventas.historial': (1, 1), 'ventas.anular': (0, 1), 'ventas.devolver': (0, 1),
    'caja.abrir': (1, 1), 'caja.cerrar': (1, 1), 'caja.gasto': (0, 1), 'caja.retiro_fuerte': (0, 1),
    'caja.pago_proveedor': (0, 1), 'caja.panel': (0, 1), 'caja.reportes_cierre': (0, 1),
    'productos.ver': (1, 1), 'productos.editar': (0, 1), 'productos.borrar': (0, 1),
    'productos.importar': (0, 1), 'productos.exportar': (0, 1),
    'inventario.entrada': (0, 1), 'inventario.ajuste': (0, 1), 'inventario.bajas': (0, 1),
    'inventario.liquidacion': (0, 1),
    'compras.cargar': (0, 1), 'compras.recepcion': (1, 1), 'compras.ordenes': (0, 1),
    'proveedores.gestionar': (0, 1), 'proveedores.ranking': (0, 1),
    'clientes.gestionar': (1, 1), 'clientes.cobrar': (1, 1),
    'precios.cambiar': (0, 0), 'precios.listas': (0, 0),
    'informes.bi': (0, 0), 'informes.ganancia': (0, 0), 'informes.fiscales': (0, 1),
    'tesoreria.ver': (0, 0), 'tesoreria.operar': (0, 0),
    # SPEC-38: Centro de diagnóstico (apagado de fábrica, delegable solo al Encargado)
    'diagnostico.ver': (0, 0),
}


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
        self.owner = _user('dueno', ROLE_ADMIN)
        self.superadmin = _user('superadmin', is_superuser=True, is_staff=True)
        self.manager = _user('encargada', ROLE_MANAGER)
        self.cashier = _user('cajero', ROLE_CASHIER)
        self.nobody = _user('sin_rol')
        self.cash = PaymentMethod.objects.create(name='Efectivo')
        self.cc = PaymentMethod.objects.create(name='Cuenta Corriente')
        self.session = CashSession.objects.create(user=self.cashier, initial_amount=Decimal('1000'))
        self.product = Product.objects.create(sku='BSA-0015', name='7Up 1.5 L', price=Decimal('100.00'),
                                              cost_price=Decimal('60.00'), stock=Decimal('50'))
        self.customer = Customer.objects.create(full_name='Ana Pérez', dni_cuit='20111222',
                                                limite_credito=Decimal('100000'))

    def _sale(self, user=None):
        sale, _ = create_sale(user=user or self.cashier, cart=[{'id': self.product.id, 'qty': 1}],
                              payment_method_id=self.cash.id)
        return sale


# ---------------------------------------------------------------- Valores de fábrica
class FactoryTests(Base):
    def test_t1_matrix_after_migration_matches_step0_table(self):
        self.assertEqual(set(STEP0), set(CATALOG_BY_CODE))
        self.assertEqual(RoleCapability.objects.count(), len(CATALOG) * len(ROLES))
        matrix = load_matrix()
        for code, (c, e) in STEP0.items():
            with self.subTest(code=code):
                self.assertEqual(matrix[CASHIER][code], bool(c))
                self.assertEqual(matrix[MANAGER][code], bool(e))
                self.assertEqual(has_cap(self.cashier, code), bool(c))
                self.assertEqual(has_cap(self.manager, code), bool(e))

    def test_t3_missing_row_uses_catalog_default(self):
        RoleCapability.objects.filter(code='ventas.anular').delete()
        self.assertTrue(has_cap(self.manager, 'ventas.anular'))
        self.assertFalse(has_cap(self.cashier, 'ventas.anular'))
        RoleCapability.objects.all().delete()
        self.assertEqual(load_matrix(), factory_matrix())

    @override_settings(DEBUG=True)
    def test_unknown_code_raises_in_debug(self):
        with self.assertRaises(UnknownCapability):
            has_cap(self.cashier, 'no.existe')

    def test_unknown_code_is_false_in_production(self):
        with self.assertLogs('core.capabilities', 'ERROR'):
            self.assertFalse(has_cap(self.owner, 'no.existe'))


# ---------------------------------------------------------------- Aplicación en el servidor
class ServerEnforcementTests(Base):
    def test_t4_cashier_cancels_after_owner_enables_without_relogin(self):
        sale = self._sale()
        self.client.force_login(self.cashier)
        url = reverse('sales:sale_cancel', args=[sale.pk])
        response = self.client.post(url, {'reason': 'Error de carga'})
        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        sale.refresh_from_db()
        self.assertFalse(sale.is_cancelled)
        with self.assertRaises(PermissionDenied):
            from sales.services import cancel_sale
            cancel_sale(sale=sale, user=self.cashier, reason='x')

        _set(self.owner, CASHIER, 'ventas.anular', True)
        response = self.client.post(url, {'reason': 'Error de carga'})
        self.assertRedirects(response, reverse('sales:sale_list'), fetch_redirect_response=False)
        sale.refresh_from_db()
        self.assertTrue(sale.is_cancelled)

    def test_t5_manager_without_returns_view_service_and_button(self):
        sale = self._sale(self.manager)
        self.client.force_login(self.manager)
        history = self.client.get(reverse('sales:sale_list')).content.decode()
        self.assertIn(reverse('sales:sale_return', args=[sale.pk]), history)

        _set(self.owner, MANAGER, 'ventas.devolver', False)
        response = self.client.get(reverse('sales:sale_return', args=[sale.pk]))
        self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
        from sales.services import process_return
        with self.assertRaises(PermissionDenied):
            process_return(sale=sale, user=self.manager, quantities={}, reason='x')
        history = self.client.get(reverse('sales:sale_list')).content.decode()
        self.assertNotIn(reverse('sales:sale_return', args=[sale.pk]), history)
        self.assertIn(reverse('sales:sale_cancel', args=[sale.pk]), history)
        # API: 403 en JSON
        response = self.client.post(reverse('sales:sale_return', args=[sale.pk]), HTTP_X_POS_AJAX='1')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['capability'], 'ventas.devolver')

    def test_t6_menu_shows_purchases_only_with_capability(self):
        # Auditoría 28-11: «Compras directas» muestra costos y ya no se le puede dar al Cajero
        self.client.force_login(self.manager)
        link = f'href="{reverse("products:purchase_list")}"'
        _set(self.owner, MANAGER, 'compras.cargar', False)
        self.assertNotIn(link, self.client.get(reverse('dashboard')).content.decode())
        _set(self.owner, MANAGER, 'compras.cargar', True)
        self.assertIn(link, self.client.get(reverse('dashboard')).content.decode())

    def test_t7_direct_url_redirects_with_notice(self):
        self.client.force_login(self.cashier)
        response = self.client.get(reverse('products:stock_adjust'), follow=True)
        self.assertRedirects(response, reverse('dashboard'))
        self.assertContains(response, 'No tenés permiso para ajustes de stock. Pedile al Dueño que lo habilite.')

    def test_t8_price_change_with_capability_and_save_barrier(self):
        self.client.force_login(self.manager)
        data = {'name': self.product.name, 'unit': 'unidad', 'price': '150.00', 'cost_price': '60.00', 'tax_rate': '21',
                'stock': '50', 'min_stock': '0'}
        self.client.post(reverse('products:product_update', args=[self.product.pk]), data)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal('100.00'))  # campo deshabilitado: sin cambio

        from products.signals import set_current_user
        set_current_user(self.manager)
        try:
            self.product.price = Decimal('120.00')
            with self.assertRaises(PermissionDenied):
                self.product.save()
        finally:
            set_current_user(None)

        _set(self.owner, MANAGER, 'precios.cambiar', True)
        self.product.refresh_from_db()
        response = self.client.post(reverse('products:product_update', args=[self.product.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal('150.00'))
        log = PriceLog.objects.filter(product=self.product, new_price=Decimal('150.00')).get()
        self.assertEqual(log.user, self.manager)

    def _import(self, text):
        upload = SimpleUploadedFile('p.csv', text.encode('utf-8'), content_type='text/csv')
        return self.client.post(reverse('products:import_inventory_excel'), {'excel_file': upload}, follow=True)

    def test_t9_importer_prices_follow_capability(self):
        self.client.force_login(self.manager)
        response = self._import('codigo;precio\nBSA-0015;999\n')
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal('100.00'))
        self.assertContains(response, 'sin cambio de precio')
        _set(self.owner, MANAGER, 'precios.cambiar', True)
        self._import('codigo;precio\nBSA-0015;999\n')
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal('999.00'))

    def test_t10_price_change_cannot_be_given_to_cashier(self):
        self.client.force_login(self.owner)
        before = list(RoleCapability.objects.values_list('role', 'code', 'enabled').order_by('id'))
        post = {f'cap:{r}:{c}': 'on' for r in ROLES for c, v in load_matrix()[r].items() if v}
        post['cap:cajero:precios.cambiar'] = 'on'
        response = self.client.post(reverse('role_permissions'), post, follow=True)
        self.assertContains(response, 'No se guardó nada')
        self.assertEqual(list(RoleCapability.objects.values_list('role', 'code', 'enabled').order_by('id')), before)
        self.assertFalse(has_cap(self.cashier, 'precios.cambiar'))

    def test_t11_owner_only_functions_cannot_be_delegated(self):
        before = list(RoleCapability.objects.values_list('role', 'code', 'enabled').order_by('id'))
        for actor in (self.owner, self.superadmin):
            self.client.force_login(actor)
            for code in ('usuarios.gestionar', 'permisos.roles', 'configuracion', 'backup.descargar'):
                for role in ROLES:
                    with self.subTest(actor=actor.username, code=code, role=role):
                        response = self.client.post(reverse('role_permissions'), {f'cap:{role}:{code}': 'on'}, follow=True)
                        self.assertContains(response, 'No se guardó nada')
        self.assertEqual(list(RoleCapability.objects.values_list('role', 'code', 'enabled').order_by('id')), before)
        self.client.force_login(self.manager)
        self.assertRedirects(self.client.get(reverse('users:user_list')), reverse('dashboard'), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse('configuracion')), reverse('dashboard'), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse('products:download_backup')), reverse('dashboard'), fetch_redirect_response=False)

    def test_t12_dependencies_cascade_coherently_on_server(self):
        new, notices = resolve_changes({MANAGER: {'tesoreria.operar': True}})
        self.assertTrue(new[MANAGER]['tesoreria.ver'])
        self.assertTrue(notices)
        save_matrix(new, actor=self.owner)
        self.assertTrue(has_cap(self.manager, 'tesoreria.operar'))
        # Apagar el requisito apaga lo que depende de él
        new, notices = resolve_changes({MANAGER: {'tesoreria.ver': False}})
        self.assertFalse(new[MANAGER]['tesoreria.operar'])
        save_matrix(new, actor=self.owner)
        self.assertFalse(has_cap(self.manager, 'tesoreria.operar'))
        # Una fila manipulada en la base sin su requisito tampoco habilita la función
        RoleCapability.objects.filter(role=MANAGER, code='tesoreria.operar').update(enabled=True)
        RoleCapability.objects.filter(role=MANAGER, code='tesoreria.ver').update(enabled=False)
        self.assertFalse(has_cap(self.manager, 'tesoreria.operar'))

    def test_t13_user_with_both_roles_gets_the_union(self):
        from django.contrib.auth.models import Group
        both = _user('ambos', ROLE_CASHIER)
        both.groups.add(Group.objects.get(name=ROLE_MANAGER))
        _set(self.owner, MANAGER, 'caja.gasto', False)
        _set(self.owner, CASHIER, 'caja.gasto', True)
        _set(self.owner, CASHIER, 'pos.fiado', False)
        self.assertTrue(has_cap(both, 'caja.gasto'))
        self.assertTrue(has_cap(both, 'pos.fiado'))
        self.assertTrue(has_cap(both, 'ventas.anular'))

    def test_t14_owner_and_superadmin_have_everything(self):
        new = {role: {code: False for code in CATALOG_BY_CODE} for role in ROLES}
        save_matrix(new, actor=self.owner)
        for user in (self.owner, self.superadmin):
            for cap in CATALOG:
                self.assertTrue(has_cap(user, cap.code), (user.username, cap.code))
        self.assertFalse(has_cap(self.manager, 'pos.vender'))

    def test_t14b_superadmin_without_owner_group(self):
        self.assertFalse(self.superadmin.groups.exists())
        self.assertTrue(is_owner_or_superadmin(self.superadmin))
        self.client.force_login(self.superadmin)
        html = self.client.get(reverse('dashboard')).content.decode()
        for name in ('finance:treasury_dashboard', 'finance:profit_report', 'products:bi_dashboard',
                     'users:user_list', 'role_permissions', 'products:admin_tools'):
            with self.subTest(name=name):
                self.assertIn(f'href="{reverse(name)}"', html)
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_t14c_owner_without_superuser_cannot_use_superadmin_only(self):
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(reverse('products:download_backup')), reverse('dashboard'),
                             fetch_redirect_response=False)
        self.assertNotEqual(self.client.get('/admin/').status_code, 200)
        html = self.client.get(reverse('users:user_create')).content.decode()
        self.assertNotIn('name="is_superuser"', html)

    def test_t15_user_without_role_gets_nothing(self):
        self.assertEqual(user_capabilities(self.nobody), [])
        for cap in CATALOG:
            self.assertFalse(has_cap(self.nobody, cap.code))
        self.client.force_login(self.nobody)
        self.assertEqual(self.client.get(reverse('sales:sale_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('products:stock_adjust')).status_code, 403)


# ---------------------------------------------------------------- Pantalla y auditoría
class ScreenTests(Base):
    def _post_matrix(self, matrix):
        return {f'cap:{r}:{c}': 'on' for r in ROLES for c, v in matrix[r].items() if v}

    def test_t16_only_owner_and_superadmin_open_and_save(self):
        for actor in (self.owner, self.superadmin):
            self.client.force_login(actor)
            self.assertEqual(self.client.get(reverse('role_permissions')).status_code, 200)
            matrix = load_matrix()
            response = self.client.post(reverse('role_permissions'), self._post_matrix(matrix))
            self.assertRedirects(response, reverse('role_permissions'), fetch_redirect_response=False)
        everything = {role: {code: role in CATALOG_BY_CODE[code].delegable_a for code in CATALOG_BY_CODE} for role in ROLES}
        save_matrix(everything, actor=self.owner)
        for user in (self.manager, self.cashier):
            self.client.force_login(user)
            response = self.client.get(reverse('role_permissions'))
            self.assertRedirects(response, reverse('dashboard'), fetch_redirect_response=False)
            self.client.post(reverse('role_permissions'), {'restore': CASHIER})
            self.assertNotIn(f'href="{reverse("role_permissions")}"', self.client.get(reverse('dashboard')).content.decode())
        self.assertTrue(has_cap(self.cashier, 'ventas.anular'))

    def test_t16b_superadmin_and_owner_see_each_others_changes(self):
        self.client.force_login(self.superadmin)
        matrix = load_matrix()
        matrix[CASHIER]['ventas.anular'] = True
        self.client.post(reverse('role_permissions'), self._post_matrix(matrix))
        self.client.force_login(self.owner)
        page = self.client.get(reverse('role_permissions')).content.decode()
        self.assertIn('Último cambio: superadmin', page)
        self.assertRegex(page, r'name="cap:cajero:ventas\.anular"[^>]*checked')
        self.assertTrue(ActivityLog.objects.filter(action='PERMISO_ROL_CAMBIADO', user=self.superadmin).exists())
        matrix[CASHIER]['ventas.anular'] = False
        self.client.post(reverse('role_permissions'), self._post_matrix(matrix))
        self.assertFalse(has_cap(self.cashier, 'ventas.anular'))
        self.client.force_login(self.superadmin)
        self.assertIn('Último cambio: dueno', self.client.get(reverse('role_permissions')).content.decode())

    def test_t17_one_log_entry_per_changed_function(self):
        self.client.force_login(self.owner)
        matrix = load_matrix()
        matrix[CASHIER]['ventas.anular'] = True
        matrix[MANAGER]['ventas.devolver'] = False
        self.client.post(reverse('role_permissions'), self._post_matrix(matrix), REMOTE_ADDR='10.0.0.7')
        logs = ActivityLog.objects.filter(action='PERMISO_ROL_CAMBIADO')
        self.assertEqual(logs.count(), 2)
        cancel = logs.get(details__contains='ventas.anular')
        self.assertIn('Rol: Cajero', cancel.details)
        self.assertIn('Antes: No | Después: Sí', cancel.details)
        self.assertIn('(Dueño)', cancel.details)
        self.assertEqual(cancel.user, self.owner)
        self.assertEqual(cancel.ip_address, '10.0.0.7')
        self.client.force_login(self.superadmin)
        self.client.post(reverse('role_permissions'), self._post_matrix(factory_matrix()))
        self.assertTrue(logs.filter(user=self.superadmin, details__contains='(Superadmin)').exists())

    def test_t18_restore_factory_for_cashier(self):
        _set(self.owner, CASHIER, 'ventas.anular', True)
        _set(self.owner, CASHIER, 'pos.fiado', False)
        _set(self.owner, MANAGER, 'informes.bi', True)
        self.client.force_login(self.owner)
        self.client.post(reverse('role_permissions'), {'restore': CASHIER})
        matrix = load_matrix()
        for code, (c, _) in STEP0.items():
            self.assertEqual(matrix[CASHIER][code], bool(c), code)
        self.assertTrue(matrix[MANAGER]['informes.bi'])  # el otro rol no se toca
        self.assertTrue(ActivityLog.objects.filter(action='PERMISO_ROL_CAMBIADO',
                                                   details__contains='Restaurar valores de fábrica').exists())

    def test_t19_next_request_sees_the_change(self):
        self.client.force_login(self.cashier)
        url = reverse('finance:cash_dashboard')
        self.assertEqual(self.client.get(url).status_code, 302)
        _set(self.owner, CASHIER, 'caja.panel', True)
        self.assertEqual(self.client.get(url).status_code, 200)
        _set(self.owner, CASHIER, 'caja.panel', False)
        self.assertEqual(self.client.get(url).status_code, 302)


# ---------------------------------------------------------------- Offline
@override_settings(SECURE_OFFLINE_ENABLED=False)
class OfflineTests(Base):
    def _entry(self, uuid):
        return {'client_uuid': uuid, 'items': [{'id': self.product.id, 'qty': 1}],
                'customer_id': self.customer.id,
                'payments': [{'method_id': self.cc.id, 'amount': '100.00'}]}

    def test_t20_offline_credit_sale_after_revocation_is_kept_once(self):
        import json
        from django.utils import timezone
        sold_at = timezone.now()  # se vendió offline antes de que el Dueño quitara el permiso
        _set(self.owner, CASHIER, 'pos.fiado', False)
        self.client.force_login(self.cashier)
        entry = dict(self._entry('5b3c9e3e-6d3e-4f6b-9a77-0d3c1b9b2f10'), created_at=sold_at.isoformat())
        body = json.dumps({'sales': [entry]})
        for _ in range(2):
            response = self.client.post(reverse('sales_sync'), body, content_type='application/json')
            self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'][0]['status'], 'duplicate')
        self.assertEqual(Sale.objects.filter(client_uuid='5b3c9e3e-6d3e-4f6b-9a77-0d3c1b9b2f10').count(), 1)
        logs = ActivityLog.objects.filter(action='VENTA_OFFLINE_PERMISO_REVOCADO')
        self.assertEqual(logs.count(), 1)
        self.assertIn('pos.fiado', logs.get().details)
        # El Dueño la ve en el Dashboard
        self.client.force_login(self.owner)
        page = self.client.get(reverse('dashboard')).content.decode()
        self.assertIn('Ventas sincronizadas con permisos revocados (hoy)', page)
        sale = Sale.objects.get(client_uuid='5b3c9e3e-6d3e-4f6b-9a77-0d3c1b9b2f10')
        self.assertIn(f'Venta #{sale.pk}', page)

    def test_t21_same_sale_online_is_rejected(self):
        _set(self.owner, CASHIER, 'pos.fiado', False)
        with self.assertRaisesMessage(SaleError, 'No tenés permiso para cobrar con cuenta corriente'):
            create_sale(user=self.cashier, cart=[{'id': self.product.id, 'qty': 1}], customer_id=self.customer.id,
                        payments=[{'method_id': self.cc.id, 'amount': '100.00'}])
        self.client.force_login(self.cashier)
        response = self.client.post(reverse('sales:pos'), {
            'cart_data': '[{"id": %d, "qty": 1}]' % self.product.id, 'customer_id': self.customer.id,
            'payments_data': '[{"method_id": %d, "amount": "100.00"}]' % self.cc.id,
        }, HTTP_X_POS_AJAX='1')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Sale.objects.exists())
        self.assertFalse(ActivityLog.objects.filter(action='VENTA_OFFLINE_PERMISO_REVOCADO').exists())

    def test_discount_points_and_reservation_online_are_enforced(self):
        _set(self.owner, CASHIER, 'pos.descuento_recargo', False)
        with self.assertRaises(SaleError):
            create_sale(user=self.cashier, cart=[{'id': self.product.id, 'qty': 1}],
                        payment_method_id=self.cash.id, surcharge_amount='5')
        _set(self.owner, CASHIER, 'pos.pedido_sena', False)
        with self.assertRaises(SaleError):
            create_sale(user=self.cashier, cart=[{'id': self.product.id, 'qty': 1}], status=Sale.STATUS_RESERVED)

    def test_pos_receives_capabilities(self):
        _set(self.owner, CASHIER, 'pos.fiado', False)
        self.client.force_login(self.cashier)
        data = self.client.get(reverse('sales:pos_catalog')).json()
        self.assertNotIn('pos.fiado', data['capabilities'])
        self.assertIn('pos.vender', data['capabilities'])
        page = self.client.get(reverse('sales:pos')).content.decode()
        self.assertIn('"pos.vender"', page)
        self.assertNotIn('"pos.fiado"', page)


# ---------------------------------------------------------------- Higiene del código
VIEW_FILES = ['core/views.py', 'customers/views.py', 'products/views.py', 'sales/views.py',
              'sales/offline_views.py', 'suppliers/views.py', 'finance/views.py', 'users/views.py',
              'core/middleware.py', 'core/context_processors.py', 'pricing/views.py']

# Vistas que siguen con @manager_required: chequeos de rol que no son funciones del catálogo (paso 0)
MANAGER_WHITELIST = {'export_advanced_excel', 'export_consolidated_report', 'customer_delete'}
# §4.3: Dueño y Superadmin (y Solo Superadmin)
ADMIN_WHITELIST = {'configuracion_view', 'role_permissions_view', 'download_backup', 'bulk_price_update',
                   'user_list', 'user_create', 'user_edit', 'user_change_password', 'user_delete',
                   # SPEC-34: Actualizar precios (§4.3, Dueño y Superadmin)
                   'price_update', 'batch_list', 'batch_detail', 'batch_export'}


class CodeHygieneTests(TestCase):
    def test_t22_no_direct_group_checks_in_views(self):
        banned = re.compile(r"groups\.filter\(name|is_cajero|is_supervisor|es_encargado_o_admin|"
                            r"permission_required\('sales\.add_sale'")
        for path in VIEW_FILES:
            text = (BASE / path).read_text(encoding='utf-8')
            for number, line in enumerate(text.splitlines(), 1):
                self.assertIsNone(banned.search(line), f'{path}:{number}: {line.strip()}')
            for decorator, allowed in (('manager_required', MANAGER_WHITELIST), ('admin_required', ADMIN_WHITELIST)):
                for match in re.finditer(rf'^@{decorator}\n(?:@.*\n)*def (\w+)', text, re.M):
                    self.assertIn(match.group(1), allowed, f'{path}: {match.group(1)} usa @{decorator}')

    def test_t23_every_code_used_exists_in_catalog(self):
        pattern = re.compile(r"""(?:capability_required|has_cap|require_cap|\|can:|posCan|data-cap=)\(?\s*(?:[\w.]+,\s*)?["']([a-z_]+\.[a-z_]+)["']""")
        found = set()
        for folder in ('core', 'customers', 'finance', 'products', 'sales', 'suppliers', 'users', 'templates', 'static/js'):
            for path in (BASE / folder).rglob('*'):
                if path.suffix not in ('.py', '.html', '.js') or 'tests' in path.name or 'migrations' in path.parts:
                    continue
                for code in pattern.findall(path.read_text(encoding='utf-8', errors='ignore')):
                    found.add((code, str(path.relative_to(BASE))))
        self.assertGreater(len(found), 40)
        for code, path in sorted(found):
            self.assertIn(code, CATALOG_BY_CODE, f'{path}: {code}')
