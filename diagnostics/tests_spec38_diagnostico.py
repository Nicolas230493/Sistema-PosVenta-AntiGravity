"""
SPEC-38 — Centro de diagnóstico: detectar errores y arreglarlos. Pruebas T1–T27.

Van en diagnostics/ (convención del proyecto: las pruebas por spec viven en la app) y no en tests/.
"""
import json
import shutil
import subprocess
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock, skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.capabilities import MANAGER, invalidate_cache
from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
from core.models import ActivityLog, RoleCapability
from customers.models import CurrentAccount, Customer
from diagnostics.capture import record_process_error
from diagnostics.checks import registry
from diagnostics.models import CheckRun, ErrorEvent, Finding, FixLog
from diagnostics.report import technical_report
from diagnostics.runner import FixError, apply_bulk, apply_fix, ignore_finding, preview_fix, run_checks
from diagnostics.sanitize import sanitize_text
from diagnostics.version import get_version
from finance.models import CashSession, PaymentMethod, PosDevice, TreasuryAccount
from products.barcodes import resolve_code
from products.models import Category, InventoryMovement, Product
from sales.models import Promotion, Sale, SaleDetail, SalePayment

User = get_user_model()
D = Decimal
NODE = shutil.which('node')
CLIENT_JS = Path(settings.BASE_DIR) / 'static' / 'js' / 'client-errors.js'


def _user(username, role=None, **extra):
    user = User.objects.create_user(username=username, password='pass12345', **extra)
    if role:
        set_user_role(user, role)
    return user


class DiagBase(TestCase):
    def setUp(self):
        cache.clear()
        self.superadmin = _user('root', is_superuser=True, is_staff=True)
        self.owner = _user('dueno', ROLE_ADMIN)
        self.manager = _user('encargado', ROLE_MANAGER)
        self.cashier = _user('cajero', ROLE_CASHIER)
        self.cat = Category.objects.create(name='Bebidas')

    def product(self, name='7Up 1.5 L', stock='30', price='2700', **extra):
        extra.setdefault('category', self.cat)
        return Product.objects.create(name=name, price=D(price), cost_price=D(extra.pop('cost', '1000')),
                                      stock=D(stock), **extra)

    def move(self, product, qty, kind='IN', reference='Compra'):
        return InventoryMovement.objects.create(product=product, quantity=D(qty), movement_type=kind,
                                                reference=reference)

    def check_run(self, *codes):
        run_checks(codes=list(codes) or None)
        return Finding.objects.filter(check_code__in=codes) if codes else Finding.objects.all()

    def open_findings(self, code):
        return Finding.objects.filter(check_code=code, status__in=Finding.VISIBLE_STATUSES)


# ====================================================================== Captura
@override_settings(ROOT_URLCONF='diagnostics.tests_urls', DEBUG=False)
class CaptureTests(DiagBase):
    def test_t1_server_error_shows_code_without_traceback(self):
        self.client.force_login(self.owner)
        response = self.client.get('/__boom__/')
        self.assertEqual(response.status_code, 500)
        html = response.content.decode()
        event = ErrorEvent.objects.get()
        self.assertRegex(event.code, r'^E-[0-9A-F]{4,}$')
        self.assertIn(event.code, html)
        self.assertNotIn('Traceback', html)
        self.assertNotIn('ZeroDivisionError', html)
        self.assertEqual(event.count, 1)
        self.assertEqual(event.category, ErrorEvent.CAT_SERVER)
        self.assertEqual(event.user, self.owner)
        self.assertEqual(event.version, get_version())
        self.assertIn('ZeroDivisionError', event.traceback)

    def test_t2_same_exception_is_grouped(self):
        self.client.force_login(self.owner)
        for _ in range(5):
            self.client.get('/__boom__/')
        self.assertEqual(ErrorEvent.objects.count(), 1)
        self.assertEqual(ErrorEvent.objects.get().count, 5)

    def test_t3_sanitizer_removes_secrets(self):
        self.client.force_login(self.owner)
        pem = '-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----'
        self.client.post('/__boom_secret__/', {
            'password': 'Clave-Super-Secreta-1', 'csrfmiddlewaretoken': 'tok-csrf-ABCDEF123456',
            'token': 'tok-api-ZYXWVU987654', 'dni': '30111222', 'pem': pem,
        })
        event = ErrorEvent.objects.get()
        stored = json.dumps({f.name: str(getattr(event, f.name)) for f in ErrorEvent._meta.fields}, ensure_ascii=False)
        for secret in ('Clave-Super-Secreta-1', 'tok-csrf-ABCDEF123456', 'tok-api-ZYXWVU987654',
                       'MIIEvQIBADANBgkqhkiG9w0BAQEFAASC', '30111222'):
            self.assertNotIn(secret, stored)
        self.assertIn('REDACTED', event.message + event.traceback)

    def test_t3_sanitize_text_masks_documents_cards_and_tokens(self):
        text = sanitize_text('dni 30111222 tarjeta 4509 9535 6623 3704 Authorization: Bearer abc.def.ghi sessionid=xyz123')
        for secret in ('30111222', '4509 9535 6623 3704', 'abc.def.ghi', 'xyz123'):
            self.assertNotIn(secret, text)

    def test_404_internal_link_logged_as_warning_external_ignored(self):
        self.client.force_login(self.owner)
        self.client.get('/no-existe/', HTTP_REFERER='http://testserver/products/')
        self.client.get('/wp-login.php', HTTP_REFERER='http://bots.example.com/')
        self.client.get('/otra-que-no-existe/')
        event = ErrorEvent.objects.get()
        self.assertEqual(event.category, ErrorEvent.CAT_BROKEN_LINK)
        self.assertEqual(event.severity, ErrorEvent.SEV_WARNING)
        self.assertIn('/no-existe/', event.url)

    def test_t4_client_error_saved_with_device_and_version_and_rate_limited(self):
        self.client.force_login(self.cashier)
        url = reverse('diagnostics:client_error')
        payload = {'message': 'TypeError: x is undefined', 'stack': 'at pos.js:10', 'url': '/pos/?q=juan',
                   'device_id': 'dev-123', 'version': '2.0.0', 'kind': 'js', 'event_id': 'ev-1',
                   'cart': [{'name': 'no se guarda'}]}
        response = self.client.post(url, json.dumps(payload), content_type='application/json')
        self.assertEqual(response.status_code, 201)
        event = ErrorEvent.objects.get()
        self.assertEqual(event.category, ErrorEvent.CAT_CLIENT)
        self.assertEqual(event.device_id, 'dev-123')
        self.assertEqual(event.version, '2.0.0')
        self.assertEqual(event.url, '/pos/')          # sin la búsqueda (puede tener datos de clientes)
        self.assertNotIn('no se guarda', json.dumps(event.extra))

        statuses = []
        for i in range(100):
            payload.update(event_id=f'ev-flood-{i}', message=f'Error distinto {i}')
            statuses.append(self.client.post(url, json.dumps(payload), content_type='application/json').status_code)
        self.assertGreater(statuses.count(429), 70)
        self.assertLess(ErrorEvent.objects.count(), 31)

    def test_t4_client_error_requires_login(self):
        response = self.client.post(reverse('diagnostics:client_error'), '{}', content_type='application/json')
        self.assertIn(response.status_code, (302, 401, 403))
        self.assertFalse(ErrorEvent.objects.exists())

    def test_t5_same_queued_event_is_not_counted_twice(self):
        self.client.force_login(self.cashier)
        url = reverse('diagnostics:client_error')
        payload = {'message': 'Fallo offline', 'device_id': 'dev-9', 'event_id': 'cola-1', 'kind': 'js'}
        for _ in range(2):
            self.client.post(url, json.dumps(payload), content_type='application/json')
        self.assertEqual(ErrorEvent.objects.get().count, 1)

    @skipUnless(NODE, 'node no está instalado')
    def test_t5_js_queue_offline_then_flush_without_duplicates(self):
        script = r"""
        const path = process.argv[1];
        const sent = [];
        const store = new Map();
        globalThis.window = globalThis;
        globalThis.navigator = { onLine: false, userAgent: 'node' };
        globalThis.localStorage = { getItem: () => 'dev-node', setItem() {} };
        globalThis.location = { pathname: '/pos/', search: '?q=1', origin: 'http://x' };
        globalThis.document = { querySelector: () => null };
        globalThis.addEventListener = () => {};
        globalThis.fetch = async (url, opts) => { sent.push(JSON.parse(opts.body)); return { ok: true, status: 201 }; };
        globalThis.IMPULSO_CLIENT_ERROR_URL = '/api/diagnostico/client-error/';
        globalThis.IMPULSO_VERSION = '2.0.0';
        const api = require(path);
        api._setStore({
            async all() { return [...store.values()]; },
            async put(item) { store.set(item.event_id, item); },
            async remove(id) { store.delete(id); },
        });
        (async () => {
            await api.report('js', 'Error A');
            await api.report('js', 'Error A');      // mismo error en el mismo minuto: no se repite
            await api.report('js', 'Error B');
            const queued = store.size;
            navigator.onLine = true;
            await api.flush();
            await api.flush();                      // segunda vez: la cola ya está vacía
            console.log(JSON.stringify({ queued, sent: sent.length, left: store.size,
                                         messages: sent.map(s => s.message), device: sent[0].device_id }));
        })();
        """
        result = subprocess.run([NODE, '-e', script, str(CLIENT_JS)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(data['queued'], 2)
        self.assertEqual(data['sent'], 2)
        self.assertEqual(data['left'], 0)
        self.assertEqual(sorted(data['messages']), ['Error A', 'Error B'])
        self.assertEqual(data['device'], 'dev-node')

    def test_process_failure_recorded_with_category(self):
        event = record_process_error(ErrorEvent.CAT_SYNC, 'Venta offline rechazada: SESSION_CLOSED', key='SESSION_CLOSED')
        record_process_error(ErrorEvent.CAT_SYNC, 'Venta offline rechazada: SESSION_CLOSED', key='SESSION_CLOSED')
        event.refresh_from_db()
        self.assertEqual(event.count, 2)
        self.assertEqual(event.category, ErrorEvent.CAT_SYNC)

    def test_retention_purges_old_events(self):
        old = record_process_error(ErrorEvent.CAT_TASK, 'viejo', key='viejo')
        ErrorEvent.objects.filter(pk=old.pk).update(last_seen=timezone.now() - timedelta(days=91))
        record_process_error(ErrorEvent.CAT_TASK, 'nuevo', key='nuevo')
        call_command('diagnostico', '--solo', 'usuario.superadmin', stdout=StringIO())
        self.assertEqual(list(ErrorEvent.objects.values_list('message', flat=True)), ['nuevo'])


# ====================================================================== Chequeos
class CheckTests(DiagBase):
    def test_t6_stock_kardex_fix(self):
        p = self.product(stock='30')
        self.move(p, '28')
        self.check_run('stock.kardex')
        finding = self.open_findings('stock.kardex').get()
        self.assertEqual(finding.severity, 'critico')
        self.assertIn('30', finding.message)
        self.assertIn('28', finding.message)
        preview = preview_fix(finding, option='kardex')
        self.assertIn('−2', ' '.join(preview['lines']))
        apply_fix(finding, user=self.owner, reason='Conté y son 28', option='kardex')
        p.refresh_from_db()
        self.assertEqual(p.stock, D('28'))
        self.assertTrue(InventoryMovement.objects.filter(product=p, reference__startswith='Corrección por diagnóstico').exists())
        finding.refresh_from_db()
        self.assertEqual(finding.status, Finding.FIXED)
        self.check_run('stock.kardex')
        self.assertFalse(self.open_findings('stock.kardex').exists())

    def test_t6_stock_kardex_keep_stock_option(self):
        p = self.product(stock='30')
        self.move(p, '28')
        self.check_run('stock.kardex')
        apply_fix(self.open_findings('stock.kardex').get(), user=self.owner, reason='El stock está bien', option='stock')
        p.refresh_from_db()
        self.assertEqual(p.stock, D('30'))
        self.check_run('stock.kardex')
        self.assertFalse(self.open_findings('stock.kardex').exists())

    def test_t6_kardex_reads_negative_adjustments(self):
        p = self.product(stock='8')
        self.move(p, '10')
        self.move(p, '2', kind='ADJ', reference='Ajuste Negativo (-2)')
        self.check_run('stock.kardex')
        self.assertFalse(self.open_findings('stock.kardex').exists())

    def test_t7_fix_twice_creates_one_adjustment(self):
        p = self.product(stock='30')
        self.move(p, '28')
        self.check_run('stock.kardex')
        finding = self.open_findings('stock.kardex').get()
        apply_fix(finding, user=self.owner, reason='uno', option='kardex')
        with self.assertRaises(FixError):
            apply_fix(finding, user=self.owner, reason='dos', option='kardex')
        self.assertEqual(InventoryMovement.objects.filter(reference__startswith='Corrección por diagnóstico').count(), 1)
        self.assertEqual(FixLog.objects.count(), 1)

    def test_stock_negativo(self):
        p = self.product(stock='0')
        Product.objects.filter(pk=p.pk).update(stock=D('-3'))
        self.move(p, '3', kind='OUT', reference='Venta #1')
        self.check_run('stock.negativo')
        finding = self.open_findings('stock.negativo').get()
        apply_fix(finding, user=self.owner, reason='Llevar a cero', option='cero')
        p.refresh_from_db()
        self.assertEqual(p.stock, D('0'))
        self.check_run('stock.negativo', 'stock.kardex')
        self.assertFalse(Finding.objects.filter(status__in=Finding.VISIBLE_STATUSES).exists())

    def test_t8_barcode_dup_keeps_chosen_product(self):
        keep = self.product('Coca 1.5 L', barcode='7790895000997')
        other = self.product('Coca vieja', barcode='0007790895000997')
        self.check_run('producto.barcode_dup')
        finding = self.open_findings('producto.barcode_dup').get()
        apply_fix(finding, user=self.owner, reason='La vieja ya no se vende', option=str(keep.pk))
        other.refresh_from_db()
        keep.refresh_from_db()
        self.assertIsNone(other.barcode)
        self.assertEqual(keep.barcode, '7790895000997')
        self.assertEqual(resolve_code('7790895000997')['product'], keep)

    def test_plu_dup(self):
        config = __import__('core.models', fromlist=['ConfiguracionSistema']).ConfiguracionSistema.get_config()
        config.balanza_digitos_plu = 4
        config.save()
        a = self.product('Queso', unit='kg', plu=123)
        b = self.product('Jamón', unit='kg', plu=10123)
        self.check_run('producto.plu_dup')
        finding = self.open_findings('producto.plu_dup').get()
        apply_fix(finding, user=self.owner, reason='El jamón tiene otro PLU', option=str(a.pk))
        b.refresh_from_db()
        self.assertIsNone(b.plu)

    def test_product_price_iva_and_loss(self):
        self.product('Sin precio', price='0')
        self.product('A pérdida', price='900', cost='1000')
        bad_iva = self.product('IVA raro', tax_rate=D('19'))
        self.check_run('producto.sin_precio', 'producto.perdida', 'producto.iva')
        self.assertEqual(self.open_findings('producto.sin_precio').count(), 1)
        self.assertEqual(self.open_findings('producto.perdida').count(), 2)   # el de $0 también
        finding = self.open_findings('producto.iva').get()
        self.assertEqual(finding.fix_kind, 'auto')
        apply_fix(finding, user=self.owner, reason='Es 21')
        bad_iva.refresh_from_db()
        self.assertEqual(bad_iva.tax_rate, D('21'))

    def test_vencido_activo(self):
        self.product('Yogur', expiry_date=timezone.localdate() - timedelta(days=2), stock='5')
        self.check_run('producto.vencido_activo')
        self.assertEqual(self.open_findings('producto.vencido_activo').count(), 1)

    def _promo(self, **kw):
        today = timezone.localdate()
        data = dict(name='Promo', promo_type='PERCENT', discount_percentage=D('10'),
                    start_date=today - timedelta(days=10), end_date=today + timedelta(days=10), active=True)
        data.update(kw)
        return Promotion.objects.create(**data)

    def test_t9_promo_auto_fixes(self):
        expired = self._promo(name='Vieja', end_date=timezone.localdate() - timedelta(days=1))
        invalid = self._promo(name='2x1 queso', promo_type='FIXED_QTY', fixed_qty=2, fixed_price=D('1000'))
        invalid.products.add(self.product('Queso', unit='kg'))
        self.check_run('promo.vencida_activa', 'promo.invalida')
        for code, promo in (('promo.vencida_activa', expired), ('promo.invalida', invalid)):
            finding = self.open_findings(code).get()
            self.assertEqual(finding.fix_kind, 'auto')
            apply_fix(finding, user=self.owner, reason='Desactivar')
            promo.refresh_from_db()
            self.assertFalse(promo.active)

    def test_promo_superpuesta(self):
        p = self.product()
        a = self._promo(name='A', combinable=False)
        b = self._promo(name='B', combinable=False)
        a.products.add(p)
        b.products.add(p)
        self.check_run('promo.superpuesta')
        finding = self.open_findings('promo.superpuesta').get()
        apply_fix(finding, user=self.owner, reason='Queda A', option=str(a.pk))
        b.refresh_from_db()
        self.assertFalse(b.active)

    def _bad_sale(self):
        method = PaymentMethod.objects.create(name='Efectivo')
        p = self.product()
        sale = Sale.objects.create(user=self.cashier, total_amount=D('8100'), payment_method=method)
        SaleDetail.objects.create(sale=sale, product=p, quantity=D('3'), price=D('2800'))
        SalePayment.objects.create(sale=sale, payment_method=method, amount=D('8100'))
        return sale

    def test_t10_venta_totales_is_manual_and_untouched(self):
        sale = self._bad_sale()
        self.check_run('venta.totales')
        finding = self.open_findings('venta.totales').get()
        self.assertEqual(finding.fix_kind, 'manual')
        self.assertEqual(finding.severity, 'critico')
        with self.assertRaises(FixError):
            apply_fix(finding, user=self.owner, reason='intento')
        sale.refresh_from_db()
        self.assertEqual(sale.total_amount, D('8100'))
        self.client.force_login(self.owner)
        html = self.client.get(reverse('diagnostics:centro')).content.decode()
        self.assertNotIn(reverse('diagnostics:fix', args=[finding.pk]), html)
        self.assertIn('Copiar reporte técnico', html)

    def test_venta_sin_lineas(self):
        Sale.objects.create(user=self.cashier, total_amount=D('100'))
        self.check_run('venta.sin_lineas')
        self.assertEqual(self.open_findings('venta.sin_lineas').get().fix_kind, 'manual')

    def test_t11_tesoreria_saldo(self):
        from django.db import transaction
        from finance.models import TreasuryMovement
        from finance.treasury import record_movement
        with transaction.atomic():
            record_movement(category=TreasuryMovement.CAPITAL_IN, channel=TreasuryMovement.CASH,
                            amount=D('1000'), user=self.owner)
        TreasuryAccount.objects.filter(pk=1).update(cash_balance=D('1500'))
        movements = list(TreasuryMovement.objects.values())
        self.check_run('tesoreria.saldo')
        finding = self.open_findings('tesoreria.saldo').get()
        self.assertEqual(finding.severity, 'critico')
        self.assertEqual(finding.fix_kind, 'manual')
        with self.assertRaises(FixError):
            apply_fix(finding, user=self.owner, reason='x')
        self.assertEqual(list(TreasuryMovement.objects.values()), movements)

    def test_cliente_y_proveedor_saldo_y_limite(self):
        c = Customer.objects.create(full_name='Juana Pérez', balance=D('500'), limite_credito=D('100'))
        CurrentAccount.objects.create(customer=c, amount=D('300'), entry_type='DEBT', balance_after=D('300'))
        self.check_run('cliente.saldo', 'cliente.limite')
        self.assertEqual(self.open_findings('cliente.saldo').count(), 1)
        self.assertEqual(self.open_findings('cliente.limite').count(), 1)

    def test_t12_caja_turno_viejo_y_offline_pendiente(self):
        session = CashSession.objects.create(user=self.cashier, initial_amount=D('0'))
        CashSession.objects.filter(pk=session.pk).update(start_date=timezone.now() - timedelta(hours=30))
        PosDevice.objects.create(device_id='caja-2', label='Caja 2', pending_sales=3,
                                 pending_since=timezone.now() - timedelta(hours=13),
                                 last_seen=timezone.now() - timedelta(hours=13))
        PosDevice.objects.create(device_id='caja-3', pending_sales=1, pending_since=timezone.now(),
                                 last_seen=timezone.now())
        self.check_run('caja.turno_viejo', 'caja.offline_pendiente')
        self.assertEqual(self.open_findings('caja.turno_viejo').count(), 1)
        finding = self.open_findings('caja.offline_pendiente').get()
        self.assertIn('Caja 2', finding.message)
        apply_fix(finding, user=self.owner, reason='Avisar', option='avisar')
        self.assertIsNotNone(PosDevice.objects.get(device_id='caja-2').reminder_requested_at)

    def test_t12_fiscal_checks_report_not_applicable_without_electronic_invoicing(self):
        run = run_checks(codes=['fiscal.sin_cae', 'fiscal.rechazados', 'fiscal.certificado'])
        self.assertEqual({row['code'] for row in run.not_applicable},
                         {'fiscal.sin_cae', 'fiscal.rechazados', 'fiscal.certificado'})
        self.assertFalse(run.failed_checks)

    @override_settings(BACKUP_DIR='/tmp/no-se-usa', DIAG_PRODUCTION=True)
    def test_t13_sistema_backup(self):
        self.check_run('sistema.backup')
        finding = self.open_findings('sistema.backup').get()
        self.assertEqual(finding.severity, 'critico')
        with mock.patch('diagnostics.checks.sistema.create_backup', return_value='/tmp/no-se-usa/b.sqlite3.gz') as fake:
            apply_fix(finding, user=self.superadmin, reason='Backup ya')
        fake.assert_called_once()
        self.check_run('sistema.backup')
        self.assertFalse(self.open_findings('sistema.backup').exists())

    def test_t14_failing_check_does_not_stop_others(self):
        p = self.product(stock='30')
        self.move(p, '28')
        with mock.patch('diagnostics.checks.inventario.StockNegativo.run', side_effect=RuntimeError('se rompió')):
            run = run_checks(codes=['stock.negativo', 'stock.kardex'])
        self.assertEqual(run.failed_checks[0]['code'], 'stock.negativo')
        self.assertIn('No se pudo revisar', run.failed_checks[0]['title'])
        self.assertEqual(self.open_findings('stock.kardex').count(), 1)

    def test_t15_migrated_audit_checks_match_old_command(self):
        self._bad_sale()
        from finance.models import TreasuryMovement
        from finance.treasury import record_movement
        from django.db import transaction
        with transaction.atomic():
            record_movement(category=TreasuryMovement.CAPITAL_IN, channel=TreasuryMovement.CASH,
                            amount=D('1000'), user=self.owner)
        TreasuryAccount.objects.filter(pk=1).update(cash_balance=D('1500'))
        out = StringIO()
        with self.assertRaises(SystemExit):
            call_command('audit_system_bugs', '--layers', '1', '--no-sandbox', '--json', '-', stdout=out)
        old_codes = {f['code'] for f in json.loads(out.getvalue())['findings']}
        run_checks(codes=registry.codes_for_audit_layer(1))
        new_codes = set()
        for finding in Finding.objects.filter(status__in=Finding.VISIBLE_STATUSES):
            new_codes.update(finding.audit_codes)
        self.assertTrue({'L1-TOTAL', 'L1-TESORERIA-SALDO'} <= old_codes)
        self.assertEqual(old_codes, new_codes)

    def test_new_check_has_explanation_and_test(self):
        for check in registry.all_checks():
            self.assertTrue(check.title and check.explanation, check.code)
            self.assertIn(check.severity, ('critico', 'importante', 'aviso', 'info'), check.code)
            self.assertIn(check.fix_kind, ('auto', 'guided', 'manual'), check.code)


# ====================================================================== Estados
class StateTests(DiagBase):
    def test_t16_ignore_until_data_changes(self):
        p = self.product('Sin precio', price='0')
        self.check_run('producto.sin_precio')
        finding = self.open_findings('producto.sin_precio').get()
        ignore_finding(finding, user=self.owner, reason='Es un regalo, va sin precio')
        self.check_run('producto.sin_precio')
        self.assertFalse(self.open_findings('producto.sin_precio').exists())
        Product.objects.filter(pk=p.pk).update(name='Sin precio (renombrado)')
        self.check_run('producto.sin_precio')
        finding.refresh_from_db()
        self.assertEqual(finding.status, Finding.REOPENED)

    def test_t16_ignore_requires_reason(self):
        self.product('Sin precio', price='0')
        self.check_run('producto.sin_precio')
        with self.assertRaises(FixError):
            ignore_finding(self.open_findings('producto.sin_precio').get(), user=self.owner, reason='  ')

    def test_t17_resolved_error_reopens_in_later_version(self):
        with mock.patch('diagnostics.capture.get_version', return_value='2.0.3'):
            event = record_process_error(ErrorEvent.CAT_TASK, 'Backup falló', key='backup')
        event.mark_resolved(user=self.superadmin, version='2.0.3')
        with mock.patch('diagnostics.capture.get_version', return_value='2.0.3'):
            record_process_error(ErrorEvent.CAT_TASK, 'Backup falló', key='backup')
        event.refresh_from_db()
        self.assertEqual(event.status, ErrorEvent.RESOLVED)
        with mock.patch('diagnostics.capture.get_version', return_value='2.0.4'):
            record_process_error(ErrorEvent.CAT_TASK, 'Backup falló', key='backup')
        event.refresh_from_db()
        self.assertEqual(event.status, ErrorEvent.REOPENED)

    def test_t18_fix_creates_fixlog_and_activity(self):
        p = self.product(stock='30')
        self.move(p, '28')
        self.check_run('stock.kardex')
        apply_fix(self.open_findings('stock.kardex').get(), user=self.owner, reason='Conteo ok', option='kardex')
        log = FixLog.objects.get()
        self.assertEqual(log.user, self.owner)
        self.assertEqual(log.reason, 'Conteo ok')
        self.assertEqual(D(str(log.before['stock'])), D('30'))
        self.assertEqual(D(str(log.after['stock'])), D('28'))
        activity = ActivityLog.objects.get(module='Diagnóstico')
        self.assertIn('stock.kardex', activity.action + activity.details)
        self.assertIn('Conteo ok', activity.details)

    def test_t18_fix_requires_reason(self):
        p = self.product(stock='30')
        self.move(p, '28')
        self.check_run('stock.kardex')
        with self.assertRaises(FixError):
            apply_fix(self.open_findings('stock.kardex').get(), user=self.owner, reason='', option='kardex')

    def _promos(self, n):
        today = timezone.localdate()
        for i in range(n):
            Promotion.objects.create(name=f'Vieja {i}', promo_type='PERCENT', discount_percentage=D('5'),
                                     start_date=today - timedelta(days=30), end_date=today - timedelta(days=1))

    def test_t19_bulk_over_20_offers_backup(self):
        self._promos(21)
        self.check_run('promo.vencida_activa')
        self.client.force_login(self.owner)
        response = self.client.get(reverse('diagnostics:bulk', args=['promo.vencida_activa']))
        self.assertContains(response, 'backup')
        self.assertContains(response, '21')

    def test_t19_bulk_is_all_or_nothing(self):
        self._promos(3)
        self.check_run('promo.vencida_activa')
        findings = list(self.open_findings('promo.vencida_activa'))
        from diagnostics.checks.promos import PromoVencidaActiva
        original = PromoVencidaActiva.apply

        calls = {'n': 0}

        def flaky(self_, finding, **kw):
            calls['n'] += 1
            if calls['n'] == 3:
                raise RuntimeError('falla el tercero')
            return original(self_, finding, **kw)
        with mock.patch.object(PromoVencidaActiva, 'apply', flaky):
            with self.assertRaises(FixError):
                apply_bulk(findings, user=self.owner, reason='Limpieza')
        self.assertEqual(Promotion.objects.filter(active=True).count(), 3)
        self.assertFalse(FixLog.objects.exists())
        apply_bulk(findings, user=self.owner, reason='Limpieza')
        self.assertEqual(Promotion.objects.filter(active=True).count(), 0)
        self.assertEqual(FixLog.objects.count(), 3)


# ====================================================================== Permisos y pantallas
class ScreenTests(DiagBase):
    def setUp(self):
        super().setUp()
        p = self.product(stock='30')
        self.move(p, '28')                                   # Inventario
        self.product('Sin precio', price='0')
        c = Customer.objects.create(full_name='Juana Pérez', dni_cuit='30111222', phone='3815551234',
                                    balance=D('500'))
        CurrentAccount.objects.create(customer=c, amount=D('300'), entry_type='DEBT', balance_after=D('300'))
        record_process_error(ErrorEvent.CAT_TASK, 'Falla de prueba', key='prueba',
                             traceback_text='Traceback (most recent call last):\n  File "x.py"')
        run_checks()

    def test_t20_owner_and_superadmin_open_centro(self):
        for user in (self.owner, self.superadmin):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('diagnostics:centro')).status_code, 200)
        for user in (self.cashier, self.manager):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('diagnostics:centro')).status_code, 302)

    def _grant_manager(self):
        RoleCapability.objects.update_or_create(role=MANAGER, code='diagnostico.ver', defaults={'enabled': True})
        invalidate_cache()

    def test_t21_manager_with_permission_sees_only_inventory_and_promos(self):
        self._grant_manager()
        self.client.force_login(self.manager)
        response = self.client.get(reverse('diagnostics:centro'))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('stock.kardex', html)
        self.assertNotIn('cliente.saldo', html)
        self.assertNotIn('sistema.', html)
        api = self.client.get(reverse('diagnostics:findings_api')).json()
        areas = {f['area'] for f in api['findings']}
        self.assertTrue(areas <= {'inventario', 'promociones'})
        hidden = Finding.objects.filter(check_code='cliente.saldo').first()
        self.assertEqual(self.client.get(reverse('diagnostics:finding_report', args=[hidden.pk])).status_code, 404)
        self.assertNotEqual(self.client.get(reverse('diagnostics:centro') + '?tab=errores').status_code, 500)
        self.assertNotIn('Falla de prueba', self.client.get(reverse('diagnostics:centro') + '?tab=errores').content.decode())

    def test_t21_manager_cannot_fix(self):
        self._grant_manager()
        self.client.force_login(self.manager)
        finding = Finding.objects.filter(check_code='stock.kardex').first()
        response = self.client.post(reverse('diagnostics:fix', args=[finding.pk]), {'reason': 'x', 'option': 'kardex'})
        self.assertNotEqual(response.status_code, 200)
        self.assertFalse(FixLog.objects.exists())

    def test_t22_traceback_only_for_superadmin(self):
        url = reverse('diagnostics:centro') + '?tab=errores'
        self.client.force_login(self.owner)
        html = self.client.get(url).content.decode()
        self.assertIn('Falla de prueba', html)
        self.assertNotIn('most recent call last', html)
        event = ErrorEvent.objects.get(message__contains='Falla de prueba')
        self.assertNotIn('most recent call last', self.client.get(reverse('diagnostics:error_report', args=[event.pk])).content.decode())
        self.client.force_login(self.superadmin)
        self.assertIn('most recent call last', self.client.get(url).content.decode())

    def test_t23_dashboard_banner_only_with_critical_and_for_owner(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse('dashboard')), 'problemas críticos')
        self.client.force_login(self.manager)
        self.assertNotContains(self.client.get(reverse('dashboard')), 'problemas críticos')
        Finding.objects.filter(severity='critico').update(status=Finding.FIXED)
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(reverse('dashboard')), 'problemas críticos')

    def test_centro_fix_flow_through_screens(self):
        self.client.force_login(self.owner)
        finding = Finding.objects.get(check_code='stock.kardex')
        preview = self.client.get(reverse('diagnostics:fix', args=[finding.pk]) + '?option=kardex')
        self.assertContains(preview, 'Esto va a pasar')
        response = self.client.post(reverse('diagnostics:fix', args=[finding.pk]),
                                    {'option': 'kardex', 'reason': 'Conteo', 'confirm': '1'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FixLog.objects.count(), 1)
        self.assertContains(self.client.get(reverse('diagnostics:centro') + '?tab=historial'), 'Conteo')

    def test_revisar_ahora_and_ignore_screen(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse('diagnostics:run')).status_code, 302)
        finding = Finding.objects.get(check_code='producto.sin_precio')
        self.client.post(reverse('diagnostics:ignore', args=[finding.pk]), {'reason': 'Es un regalo'})
        finding.refresh_from_db()
        self.assertEqual(finding.status, Finding.IGNORED)

    def test_version_visible_in_menu(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse('dashboard')), get_version())


# ====================================================================== Herramientas
class ToolTests(DiagBase):
    def _call(self, *args):
        out = StringIO()
        try:
            call_command('diagnostico', *args, stdout=out)
            code = 0
        except SystemExit as exc:
            code = exc.code
        return code, out.getvalue()

    def test_t24_json_and_exit_codes(self):
        code, out = self._call('--json', '--solo', 'producto.sin_precio')
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)['counts']['critico'], 0)
        p = self.product(stock='30')
        self.move(p, '28')
        code, out = self._call('--json', '--solo', 'stock.kardex')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['counts']['critico'], 1)

    def test_t25_fix_safe_only_with_confirm(self):
        today = timezone.localdate()
        promo = Promotion.objects.create(name='Vieja', promo_type='PERCENT', discount_percentage=D('5'),
                                         start_date=today - timedelta(days=9), end_date=today - timedelta(days=1))
        p = self.product(stock='30')
        self.move(p, '28')
        self._call('--arreglar-seguros', '--solo', 'promo.vencida_activa,stock.kardex')
        promo.refresh_from_db()
        self.assertTrue(promo.active)
        self.assertFalse(FixLog.objects.exists())
        self._call('--arreglar-seguros', '--confirmar', '--solo', 'promo.vencida_activa,stock.kardex')
        promo.refresh_from_db()
        p.refresh_from_db()
        self.assertFalse(promo.active)
        self.assertEqual(p.stock, D('30'))                    # stock.kardex es guiado: no se toca
        self.assertEqual(FixLog.objects.count(), 1)

    def test_solo_auditoria_alias(self):
        out = StringIO()
        try:
            call_command('diagnostico', '--solo-auditoria', '--layers', '3', '--no-sandbox', stdout=out)
        except SystemExit:
            pass
        self.assertIn('Controles ejecutados', out.getvalue())

    def test_t26_health(self):
        response = self.client.get('/health/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok', 'db': 'ok', 'version': get_version()})
        with mock.patch('diagnostics.views.connection') as conn:
            conn.cursor.side_effect = DatabaseError('caída')
            response = self.client.get('/health/')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['db'], 'error')

    def test_t27_technical_report_without_personal_data(self):
        c = Customer.objects.create(full_name='Juana Pérez', dni_cuit='30111222', phone='3815551234',
                                    balance=D('500'))
        CurrentAccount.objects.create(customer=c, amount=D('300'), entry_type='DEBT', balance_after=D('300'))
        self.check_run('cliente.saldo')
        finding = self.open_findings('cliente.saldo').get()
        with mock.patch('diagnostics.report.get_commit', return_value='a1b2c3d'):
            text = technical_report(finding=finding)
        self.assertIn(get_version(), text)
        self.assertIn('a1b2c3d', text)
        self.assertIn('cliente.saldo', text)
        self.assertIn(f'id={c.pk}', text)
        self.assertIn('500', text)
        for personal in ('Juana', 'Pérez', '30111222', '3815551234'):
            self.assertNotIn(personal, text)
