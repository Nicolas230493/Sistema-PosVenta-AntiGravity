"""
SPEC-PROD-30: backup multi-motor, superusuario sin credenciales por defecto, freno de fuerza bruta,
sesión de 12 h, bloqueo del cierre con ventas offline, arqueo ciego post-cierre, historial de ventas
enmascarado y falsos positivos aceptados en el auditor.
"""
import gzip
import json
import os
import sqlite3
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from ipaddress import ip_network
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core import backup
from core.audit.findings import AuditReport
from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from core.models import ActivityLog, ConfiguracionSistema, LoginThrottle
from customers.models import Customer
from finance import escenarios_arqueo as esc
from finance.models import CashSession, PaymentMethod, PosDevice
from finance.services import CashError, close_session
from products.models import Product
from sales.models import Sale, SalePayment
from sales.services import create_sale

PASSWORD = 'Clave-Segura-2026!'


def _user(username, role=None, **extra):
    user = User.objects.create_user(username=username, password=PASSWORD, **extra)
    if role:
        set_user_role(user, role)
    return user


# ----------------------------------------------------------------------------------------------
# §30.1.1 Backup
# ----------------------------------------------------------------------------------------------
class BackupTests(TestCase):
    """Dentro de una transacción abierta (como TestCase): camino iterdump de SQLite."""
    def setUp(self):
        Product.objects.create(sku='BK-1', name='Yerba respaldo', price=Decimal('1500'), stock=3)
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        for name in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, name))
        os.rmdir(self.dir)

    def test_sqlite_backup_is_a_consistent_gzipped_database(self):
        if backup.connection.vendor != 'sqlite':
            with self.assertRaises(ValueError):
                backup.create_backup(self.dir, backup.FORMAT_SQLITE)
            return
        path = backup.create_backup(self.dir, backup.FORMAT_SQLITE)
        self.assertTrue(path.endswith('.sqlite3.gz'))
        raw = os.path.join(self.dir, 'restaurada.sqlite3')
        with gzip.open(path, 'rb') as src, open(raw, 'wb') as dst:
            dst.write(src.read())
        db = sqlite3.connect(raw)
        try:
            names = [r[0] for r in db.execute("select name from products_product")]
        finally:
            db.close()
        os.remove(raw)
        self.assertIn('Yerba respaldo', names)

    def test_postgres_uses_portable_json_dump(self):
        with mock.patch.object(backup.connection, 'vendor', 'postgresql'):
            self.assertEqual(backup.default_format(), backup.FORMAT_JSON)
            with self.assertRaises(ValueError):
                backup.create_backup(self.dir, backup.FORMAT_SQLITE)
        path = backup.create_backup(self.dir, backup.FORMAT_JSON)
        self.assertTrue(path.endswith('.json.gz'))
        with gzip.open(path, 'rt', encoding='utf-8') as fh:
            data = json.load(fh)
        models = {row['model'] for row in data}
        self.assertIn('products.product', models)
        self.assertNotIn('contenttypes.contenttype', models)
        self.assertNotIn('sessions.session', models)

    def test_command_and_rotation(self):
        old = ['backup_impulso_smart_2026-01-01_000000.json.gz', 'backup_impulso_smart_2026-02-01_000000.json.gz',
               'backup_impulso_smart_2026-03-01_000000.json.gz', 'otro_archivo.gz']
        for name in old:
            open(os.path.join(self.dir, name), 'wb').close()
        out = StringIO()
        call_command('backup_database', output_dir=self.dir, keep=2, stdout=out)
        self.assertIn('Backup creado', out.getvalue())
        remaining = sorted(os.listdir(self.dir))
        # Quedan el nuevo y el de marzo; los viejos se borran; lo que no es un backup no se toca
        self.assertEqual(len([n for n in remaining if n.startswith('backup_impulso_smart_')]), 2)
        self.assertIn('backup_impulso_smart_2026-03-01_000000.json.gz', remaining)
        self.assertIn('otro_archivo.gz', remaining)
        self.assertNotIn('backup_impulso_smart_2026-01-01_000000.json.gz', remaining)

    def test_download_view_only_superuser_and_works_with_any_engine(self):
        cajero = _user('cajero_bk', ROLE_CASHIER)
        self.client.force_login(cajero)
        self.assertEqual(self.client.get(reverse('products:download_backup')).status_code, 302)

        dueno = User.objects.create_superuser('dueno_bk', password=PASSWORD)
        self.client.force_login(dueno)
        response = self.client.get(reverse('products:download_backup'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])
        extension = '.sqlite3.gz' if backup.connection.vendor == 'sqlite' else '.json.gz'
        self.assertIn(extension, response['Content-Disposition'])
        content = b''.join(response.streaming_content)
        self.assertEqual(content[:2], b'\x1f\x8b')  # gzip
        self.assertTrue(ActivityLog.objects.filter(action='Descarga de backup').exists())

        with mock.patch.object(backup.connection, 'vendor', 'postgresql'):
            response = self.client.get(reverse('products:download_backup'))
        self.assertIn('.json.gz', response['Content-Disposition'])
        b''.join(response.streaming_content)


class BackupOutsideTransactionTests(TransactionTestCase):
    """Sin transacción abierta (como una descarga real): API de backup de SQLite."""

    def test_sqlite_backup_api_path(self):
        Product.objects.create(sku='BK-2', name='Arroz respaldo', price=Decimal('800'), stock=2)
        with tempfile.TemporaryDirectory() as tmp:
            if backup.connection.vendor != 'sqlite':
                with self.assertRaises(ValueError):
                    backup.create_backup(tmp, backup.FORMAT_SQLITE)
                return
            path = backup.create_backup(tmp, backup.FORMAT_SQLITE)
            raw = os.path.join(tmp, 'r.sqlite3')
            with gzip.open(path, 'rb') as src, open(raw, 'wb') as dst:
                dst.write(src.read())
            db = sqlite3.connect(raw)
            try:
                names = [r[0] for r in db.execute("select name from products_product")]
            finally:
                db.close()
        self.assertIn('Arroz respaldo', names)


class BackupRestoreRoundTripTests(TransactionTestCase):
    """El volcado JSON se restaura con loaddata en una base vacía."""

    def test_json_backup_restores_with_loaddata(self):
        cajero = _user('cajero_rt', ROLE_CASHIER, id=500)
        Customer.objects.create(full_name='Cliente Restaurado', dni_cuit='30111222')
        product = Product.objects.create(sku='RT-1', name='Fideos restaurados', price=Decimal('900'), stock=4)
        CashSession.objects.create(user=cajero, initial_amount=0)
        method = PaymentMethod.objects.create(name='Efectivo')
        sale, _ = create_sale(user=cajero, cart=[{'id': product.pk, 'qty': 1}], payment_method_id=method.pk)
        log = list(ActivityLog.objects.order_by('pk').values_list('pk', 'action', 'module'))
        with tempfile.TemporaryDirectory() as tmp:
            path = backup.create_backup(tmp, backup.FORMAT_JSON)
            call_command('flush', interactive=False, verbosity=0)
            self.assertFalse(Product.objects.exists())
            call_command('loaddata', path, verbosity=0)
        self.assertTrue(Product.objects.filter(sku='RT-1', name='Fideos restaurados').exists())
        self.assertTrue(Customer.objects.filter(dni_cuit='30111222').exists())
        restored = User.objects.get(username=cajero.username)
        self.assertEqual(restored.pk, cajero.pk)
        self.assertTrue(restored.check_password(PASSWORD))
        self.assertTrue(restored.groups.filter(name=ROLE_CASHIER).exists())
        self.assertEqual(Sale.objects.get(pk=sale.pk).total_amount, Decimal('900'))
        self.assertEqual(SalePayment.objects.get(sale_id=sale.pk).amount, Decimal('900'))
        self.assertEqual(list(ActivityLog.objects.order_by('pk').values_list('pk', 'action', 'module')), log)


# ----------------------------------------------------------------------------------------------
# §30.2.1 Superusuario
# ----------------------------------------------------------------------------------------------
class EnsureSuperuserTests(TestCase):
    def _run(self, env, production):
        with mock.patch.dict(os.environ, env, clear=False), override_settings(IS_PRODUCTION=production):
            for key in ('DJANGO_SUPERUSER_PASSWORD',):
                if key not in env:
                    os.environ.pop(key, None)
            out = StringIO()
            call_command('ensure_superuser', stdout=out)
            return out.getvalue()

    def test_production_without_password_fails_the_build(self):
        with self.assertRaises(CommandError):
            self._run({'DJANGO_SUPERUSER_USERNAME': 'root'}, production=True)
        self.assertFalse(User.objects.filter(username='root').exists())

    def test_production_rejects_default_and_weak_passwords(self):
        for weak in ('admin', '1234', 'password'):
            with self.subTest(weak=weak), self.assertRaises(CommandError):
                self._run({'DJANGO_SUPERUSER_USERNAME': 'root', 'DJANGO_SUPERUSER_PASSWORD': weak}, production=True)

    def test_production_with_strong_password_creates_it(self):
        self._run({'DJANGO_SUPERUSER_USERNAME': 'root', 'DJANGO_SUPERUSER_PASSWORD': PASSWORD}, production=True)
        self.assertTrue(User.objects.get(username='root').check_password(PASSWORD))

    def test_existing_superuser_with_admin_password_gets_replaced(self):
        User.objects.create_superuser('root', password='admin')
        out = self._run({'DJANGO_SUPERUSER_USERNAME': 'root', 'DJANGO_SUPERUSER_PASSWORD': PASSWORD}, production=True)
        user = User.objects.get(username='root')
        self.assertFalse(user.check_password('admin'))
        self.assertTrue(user.check_password(PASSWORD))
        self.assertIn('contraseña por defecto', out)

    def test_development_generates_a_random_password(self):
        out = self._run({'DJANGO_SUPERUSER_USERNAME': 'root'}, production=False)
        user = User.objects.get(username='root')
        self.assertFalse(user.check_password('admin'))
        self.assertIn('contraseña generada', out)

    def test_existing_strong_superuser_is_left_alone(self):
        User.objects.create_superuser('root', password=PASSWORD)
        out = self._run({'DJANGO_SUPERUSER_USERNAME': 'root', 'DJANGO_SUPERUSER_PASSWORD': 'Otra-Clave-2026!'},
                        production=True)
        self.assertTrue(User.objects.get(username='root').check_password(PASSWORD))
        self.assertIn('ya existe', out)


# ----------------------------------------------------------------------------------------------
# §30.2.2 Fuerza bruta y §30.2.3 sesión
# ----------------------------------------------------------------------------------------------
@override_settings(LOGIN_MAX_FAILURES=5, LOGIN_IP_MAX_FAILURES=20, LOGIN_LOCK_MINUTES=15)
class LoginThrottleTests(TestCase):
    def setUp(self):
        self.user = _user('cajera_lt', ROLE_CASHIER)

    def login(self, username='cajera_lt', password=PASSWORD, **extra):
        return self.client.post(reverse('login'), {'username': username, 'password': password}, **extra)

    def test_five_failures_lock_the_user_even_with_the_right_password(self):
        for _ in range(5):
            self.assertEqual(self.login(password='mal').status_code, 200)
        response = self.login()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Demasiados intentos fallidos')
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertTrue(ActivityLog.objects.filter(module='Seguridad', action__contains='user:cajera_lt').exists())
        # Mayúsculas distintas son el mismo usuario (login sin mayúsculas, SPEC-27)
        self.assertContains(self.login(username='CAJERA_LT'), 'Demasiados intentos fallidos')

    def test_lock_expires_and_success_resets_the_counter(self):
        for _ in range(5):
            self.login(password='mal')
        LoginThrottle.objects.filter(key__startswith='user:cajera_lt').update(locked_until=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.login().status_code, 302)
        self.assertFalse(LoginThrottle.objects.filter(key__startswith='user:cajera_lt').exists())

    def test_failures_from_another_ip_do_not_lock_out_the_owner(self):
        """Auditoría 12-11 §6: quien sabe el nombre de usuario no puede dejar afuera al dueño desde otra IP."""
        for _ in range(5):
            self.login(password='mal', REMOTE_ADDR='203.0.113.7')
        self.assertContains(self.login(REMOTE_ADDR='203.0.113.7'), 'Demasiados intentos fallidos')
        self.assertEqual(self.login(REMOTE_ADDR='10.0.0.9').status_code, 302)

    @override_settings(LOGIN_USER_MAX_FAILURES=8)
    def test_distributed_attack_locks_the_user_everywhere(self):
        for i in range(8):
            self.login(password='mal', REMOTE_ADDR=f'198.51.100.{i + 1}')
        self.assertContains(self.login(REMOTE_ADDR='10.0.0.9'), 'Demasiados intentos fallidos')

    @override_settings(
        LOGIN_TRUST_X_FORWARDED_FOR=True, LOGIN_TRUSTED_PROXIES=2,
        LOGIN_TRUSTED_PROXY_NETWORKS=(ip_network('127.0.0.1/32'),),
    )
    def test_client_ip_skips_our_own_proxies(self):
        from core.throttle import client_ip
        from django.test import RequestFactory
        request = RequestFactory().get('/', HTTP_X_FORWARDED_FOR='1.1.1.1, 203.0.113.5, 10.1.1.1')
        self.assertEqual(client_ip(request), '203.0.113.5')

    def test_four_failures_then_success_do_not_lock(self):
        for _ in range(4):
            self.login(password='mal')
        self.assertEqual(self.login().status_code, 302)

    def test_many_users_from_one_ip_lock_the_ip(self):
        for i in range(20):
            self.login(username=f'inventado{i}', password='mal')
        self.assertContains(self.login(), 'Demasiados intentos fallidos')
        # Desde otra IP, el usuario sano entra
        self.assertEqual(self.login(REMOTE_ADDR='10.0.0.9').status_code, 302)

    def test_django_admin_login_is_also_blocked(self):
        admin = User.objects.create_superuser('dueno_lt', password=PASSWORD)
        for _ in range(5):
            self.login(username=admin.username, password='mal')
        self.client.post(reverse('admin:login'), {'username': admin.username, 'password': PASSWORD})
        self.assertNotIn('_auth_user_id', self.client.session)

    @override_settings(
        LOGIN_TRUST_X_FORWARDED_FOR=True,
        LOGIN_TRUSTED_PROXY_NETWORKS=(ip_network('127.0.0.1/32'),),
    )
    def test_garbage_forwarded_header_does_not_break_login(self):
        for _ in range(5):
            self.login(password='mal', HTTP_X_FORWARDED_FOR='<script>, no-es-ip')
        self.assertContains(self.login(HTTP_X_FORWARDED_FOR='nada'), 'Demasiados intentos fallidos')

    def test_session_lasts_twelve_hours_by_default(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 12 * 3600)


# ----------------------------------------------------------------------------------------------
# §30.3.1 Ventas offline pendientes y §30.3.2 arqueo ciego post-cierre
# ----------------------------------------------------------------------------------------------
class CashCloseBase(TestCase):
    def setUp(self):
        self.cajero = _user('cajera30', ROLE_CASHIER)
        self.encargado = _user('encargado30', ROLE_MANAGER)
        self.dueno = _user('dueno30', ROLE_ADMIN)
        self.efectivo = PaymentMethod.objects.create(name='Efectivo')
        self.pollo, _ = esc.preparar_productos(Product)
        self.session = CashSession.objects.create(user=self.cajero, initial_amount=Decimal('1000'))
        create_sale(user=self.cajero, cart=json.dumps([{'id': self.pollo.id, 'qty': 2}]), payment_method_id=self.efectivo.id)
        # esperado = 1000 + 10.000 = 11.000

    def report(self, user, pending, device='equipo-caja-1'):
        self.client.force_login(user)
        return self.client.post(reverse('sales:device_status'), json.dumps(
            {'device_id': device, 'pending': pending, 'label': 'Windows · Chrome'}), content_type='application/json')

    def close(self, user, declared='10900', **extra):
        self.client.force_login(user)
        return self.client.post(reverse('finance:close_cash'), dict(
            {'declared_cash': declared, 'declared_digital': '0'}, **extra), follow=True)


class OfflinePendingCloseTests(CashCloseBase):
    def test_device_report_endpoint(self):
        self.assertEqual(self.report(self.cajero, 3).status_code, 200)
        device = PosDevice.objects.get(device_id='equipo-caja-1')
        self.assertEqual((device.pending_sales, device.user), (3, self.cajero))
        self.report(self.cajero, 0)
        self.assertEqual(PosDevice.objects.get().pending_sales, 0)
        for bad in ({'device_id': 'x', 'pending': 1}, {'device_id': 'equipo-caja-1', 'pending': -1},
                    {'device_id': 'equipo-caja-1', 'pending': 'muchas'}):
            response = self.client.post(reverse('sales:device_status'), json.dumps(bad), content_type='application/json')
            self.assertEqual(response.status_code, 400, bad)
        self.client.logout()
        response = self.client.post(reverse('sales:device_status'), '{}', content_type='application/json')
        self.assertEqual(response.status_code, 302)

    def test_pending_offline_sales_block_the_close(self):
        self.report(self.cajero, 2)
        page = self.close(self.cajero)
        self.session.refresh_from_db()
        self.assertTrue(self.session.is_open)
        self.assertContains(page, 'No se puede cerrar la caja')
        with self.assertRaises(CashError):
            close_session(user=self.cajero, declared_cash=Decimal('10900'), declared_digital=Decimal('0'))
        # La pantalla de cierre lo avisa antes de intentar
        self.client.force_login(self.cajero)
        screen = self.client.get(reverse('finance:close_cash'))
        self.assertContains(screen, 'id="pending-offline-alert"')
        self.assertContains(screen, 'id="close-submit" class="btn btn-danger btn-xl flex-grow-1 fw-bold" disabled')
        self.assertNotContains(screen, 'name="force_pending"')  # solo el Administrador fuerza

    def test_cashier_cannot_force_but_admin_can_and_it_is_logged(self):
        self.report(self.cajero, 2)
        self.close(self.cajero, force_pending='1')
        self.session.refresh_from_db()
        self.assertTrue(self.session.is_open)

        self.close(self.dueno, force_pending='1')
        self.session.refresh_from_db()
        self.assertFalse(self.session.is_open)
        self.assertTrue(ActivityLog.objects.filter(action__startswith='Cierre forzado').exists())

    def test_synced_or_stale_devices_do_not_block(self):
        self.report(self.cajero, 2)
        PosDevice.objects.update(last_seen=timezone.now() - timedelta(hours=13))
        self.close(self.cajero)
        self.session.refresh_from_db()
        self.assertFalse(self.session.is_open)


class BlindAfterCloseTests(CashCloseBase):
    def test_cashier_does_not_see_the_difference_after_closing(self):
        page = self.close(self.cajero)  # declara 10.900: faltante de 100
        self.session.refresh_from_db()
        self.assertEqual(self.session.difference, Decimal('-100.00'))
        html = page.content.decode()
        self.assertIn('El Administrador revisa el resultado del arqueo', html)
        # ("Faltantes Críticos" es la lista de stock del Dashboard: se busca el importe del arqueo)
        # (y "h-100" es una clase CSS: se buscan los importes con su formato)
        for leak in ('Faltante $', 'Sobrante $', 'Sin diferencias', '$100.00', '11000', '11.000'):
            self.assertNotIn(leak, html)

    def test_manager_report_of_closed_session_hides_expected_and_difference(self):
        self.close(self.cajero)
        self.client.force_login(self.encargado)
        report = self.client.get(reverse('finance:cash_session_report', args=[self.session.pk]))
        self.assertContains(report, 'id="blind-closed-note"')
        self.assertNotContains(report, 'Faltante')
        self.assertNotContains(report, '11000')
        self.assertNotContains(report, reverse('finance:whatsapp_report', args=[self.session.pk]))
        for name in ('finance:export_cash_report', 'finance:whatsapp_report'):
            self.assertEqual(self.client.get(reverse(name, args=[self.session.pk])).status_code, 302, name)
        history = self.client.get(reverse('finance:cash_dashboard'))
        self.assertNotContains(history, 'Faltante $')
        self.assertNotContains(history, '>Diferencia<')

    def test_admin_still_sees_everything(self):
        self.close(self.cajero)
        self.client.force_login(self.dueno)
        report = self.client.get(reverse('finance:cash_session_report', args=[self.session.pk]))
        self.assertContains(report, 'Faltante $100.00')
        self.assertContains(self.client.get(reverse('finance:cash_dashboard')), 'Faltante $')

    def test_visible_mode_shows_difference_to_cashier_again(self):
        config = ConfiguracionSistema.get_config()
        config.arqueo_ciego = False
        config.save()
        page = self.close(self.cajero)
        self.assertContains(page, 'Faltante')


class SaleListMaskTests(CashCloseBase):
    def test_cashier_sees_masked_amounts_in_blind_mode(self):
        self.client.force_login(self.cajero)
        page = self.client.get(reverse('sales:sale_list'))
        self.assertContains(page, '$ •••••')
        self.assertNotContains(page, '$10000')
        self.assertNotContains(page, reverse('sales:export_consolidated_report'))

    def test_only_admin_sees_active_cash_amounts_in_blind_mode(self):
        self.client.force_login(self.encargado)
        self.assertContains(self.client.get(reverse('sales:sale_list')), '$ •••••')
        self.client.force_login(self.dueno)
        page = self.client.get(reverse('sales:sale_list'))
        self.assertNotContains(page, '$ •••••')
        self.assertContains(page, '$10000')

    def test_visible_mode_unmasks_for_cashier(self):
        config = ConfiguracionSistema.get_config()
        config.arqueo_ciego = False
        config.save()
        self.client.force_login(self.cajero)
        self.assertContains(self.client.get(reverse('sales:sale_list')), '$10000')


# ----------------------------------------------------------------------------------------------
# §30.4.2 Auditor
# ----------------------------------------------------------------------------------------------
class AuditorAcceptedTests(TestCase):
    def test_known_false_positive_is_accepted_but_other_truncations_are_reported(self):
        report = AuditReport()
        report.add(2, 'MEDIO', 'L2-TRUNCA', 'Math.round() a entero', file='templates/sales/pos.html',
                   detail='`const quantity = item.fractional ? Math.round(value * 1000) / 1000 : Math.round(value);`')
        report.add(2, 'MEDIO', 'L2-TRUNCA', 'Math.round() a entero', file='templates/sales/pos.html',
                   detail='`const kilos = Math.round(peso);`')
        self.assertEqual(len(report.accepted), 1)
        self.assertEqual([f.detail for f in report.findings], ['`const kilos = Math.round(peso);`'])
