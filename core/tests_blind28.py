"""
SPEC-BLIND-28: prueba E2E del arqueo ciego (SPEC-FIN-06) en los tres casos de mostrador
(A exacto, B faltante, C sobrante con AUTO_ADJUST_IN), Cajero frente a Administrador, y el
interruptor CASHIER_BLIND_MODE / Configuración.

El turno se recorre por las mismas URLs que usa la interfaz: el Cajero abre y vende por el POS,
el Encargado registra el alivio a Caja Grande y el gasto, el Cajero cierra a ciegas y el
Administrador audita el cierre.
"""
import json
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, es_arqueo_ciego, set_user_role
from core.models import ConfiguracionSistema
from finance import escenarios_arqueo as esc
from finance.models import CashSession, PaymentMethod, TreasuryAccount, TreasuryMovement
from products.models import InventoryMovement, Product

# Montos del turno que el Cajero nunca debe ver en modo ciego, en los formatos en que se imprimen
SECRETOS = ('70.000', '70000', '125.000', '125000', '85.000', '85000')


def _user(username, role):
    user = User.objects.create_user(username=username, password='Clave-2026!')
    set_user_role(user, role)
    return user


class ArqueoCiegoBase(TestCase):
    def setUp(self):
        self.cajero = _user('cajera28', ROLE_CASHIER)
        self.encargado = _user('encargado28', ROLE_MANAGER)
        self.dueno = _user('dueno28', ROLE_ADMIN)
        self.efectivo = PaymentMethod.objects.create(name='Efectivo')
        self.transferencia = PaymentMethod.objects.create(name='Transferencia', is_digital=True)
        self.pollo, self.alitas = esc.preparar_productos(Product)

    def turno(self, escenario):
        """Apertura, ventas por el POS, alivio y gasto. Devuelve la sesión abierta."""
        self.client.force_login(self.cajero)
        self.client.post(reverse('finance:open_cash'), {'amount': str(esc.FONDO_INICIAL)})
        for cart, medio in esc.ventas(escenario, self.pollo, self.alitas):
            metodo = self.efectivo if medio == 'efectivo' else self.transferencia
            response = self.client.post(reverse('sales:pos'), {
                'cart_data': json.dumps(cart), 'payment_method': str(metodo.id), 'price_list': 'default',
            }, headers={'X-POS-Ajax': '1'})
            self.assertEqual(response.status_code, 200, response.content)

        self.client.force_login(self.encargado)
        self.client.post(reverse('finance:treasury_relief'), {'amount': str(esc.ALIVIO_CAJA_GRANDE), 'description': 'Sobre 1'})
        self.client.post(reverse('finance:add_expense'), {'amount': str(esc.GASTO), 'description': 'Hielo'})
        return CashSession.get_active()

    def cerrar_como_cajero(self, declarado):
        self.client.force_login(self.cajero)
        return self.client.post(reverse('finance:close_cash'), {
            'declared_cash': str(declarado), 'declared_digital': str(esc.VENTAS_DIGITAL),
            'next_shift_float': str(esc.CAMBIO_PROXIMO_TURNO), 'notes': 'Cierre de prueba',
        })

    def assertNoMuestraMontos(self, response):
        html = response.content.decode()
        for secreto in SECRETOS:
            self.assertNotIn(secreto, html, f"El Cajero ve '{secreto}' en {response.request['PATH_INFO']}")


class EscenariosDeMostradorE2ETests(ArqueoCiegoBase):
    """§28.3: los tres casos reales de un turno, de punta a punta."""

    def recorrer(self, escenario):
        datos = esc.ESCENARIOS[escenario]
        session = self.turno(escenario)

        # --- Lo que ve el Cajero antes de cerrar (modo ciego por defecto) ---
        self.client.force_login(self.cajero)
        dashboard = self.client.get(reverse('dashboard'))
        widget = dashboard.context['cash_widget']
        self.assertTrue(widget['blind'])
        self.assertNotIn('expected_cash', widget)
        self.assertEqual(widget['sales_count'], len(esc.ventas(escenario, self.pollo, self.alitas)))
        self.assertIsNone(dashboard.context['totales']['ventas_hoy'])
        self.assertIsNone(dashboard.context['wa_url'])
        self.assertNoMuestraMontos(dashboard)

        pantalla = self.client.get(reverse('finance:close_cash'))
        self.assertTrue(pantalla.context['blind'])
        self.assertNotIn('expected', pantalla.context)
        self.assertNotContains(pantalla, 'id="expected-box"')
        self.assertNoMuestraMontos(pantalla)
        # El reporte de la caja abierta tampoco: es pantalla de Encargado/Administrador
        self.assertNotEqual(self.client.get(reverse('finance:cash_session_report', args=[session.pk])).status_code, 200)

        # --- Lo que ve el Administrador sobre el mismo turno ---
        self.client.force_login(self.dueno)
        admin_dashboard = self.client.get(reverse('dashboard'))
        admin_widget = admin_dashboard.context['cash_widget']
        # Control positivo: los mismos montos que se le ocultan al Cajero sí se imprimen para el Administrador
        self.assertContains(admin_dashboard, '70.000')
        self.assertContains(admin_dashboard, '125000')  # Ventas Hoy (sin separador de miles)
        self.assertEqual(admin_widget['expected_cash'], esc.EFECTIVO_ESPERADO)
        self.assertEqual(admin_widget['expected_digital'], esc.VENTAS_DIGITAL)
        admin_cierre = self.client.get(reverse('finance:close_cash'))
        self.assertFalse(admin_cierre.context['blind'])
        self.assertEqual(admin_cierre.context['expected']['expected_cash'], esc.EFECTIVO_ESPERADO)
        self.assertContains(admin_cierre, 'id="expected-box"')
        self.assertTrue(any(secreto in admin_cierre.content.decode() for secreto in SECRETOS))

        # --- Cierre a ciegas ---
        self.cerrar_como_cajero(datos['declarado'])
        session.refresh_from_db()
        self.assertFalse(session.is_open)
        self.assertEqual(session.expected_cash, esc.EFECTIVO_ESPERADO)
        self.assertEqual(session.expected_digital, esc.VENTAS_DIGITAL)
        self.assertEqual(session.declared_cash, datos['declarado'])
        self.assertEqual(session.difference, datos['diferencia'])
        self.assertEqual(session.next_shift_float, esc.CAMBIO_PROXIMO_TURNO)

        # Rendición a Caja Grande: lo contado menos el cambio, y lo digital del turno
        rendido = {m.category: m.amount for m in TreasuryMovement.objects.filter(related_session=session)}
        self.assertEqual(rendido[TreasuryMovement.SHIFT_RELIEF], esc.ALIVIO_CAJA_GRANDE)
        self.assertEqual(rendido[TreasuryMovement.SHIFT_CLOSE_CASH], datos['declarado'] - esc.CAMBIO_PROXIMO_TURNO)
        self.assertEqual(rendido[TreasuryMovement.SHIFT_CLOSE_DIGITAL], esc.VENTAS_DIGITAL)
        caja_grande = TreasuryAccount.get()
        self.assertEqual(caja_grande.cash_balance, esc.ALIVIO_CAJA_GRANDE + datos['declarado'] - esc.CAMBIO_PROXIMO_TURNO)
        self.assertEqual(caja_grande.digital_balance, esc.VENTAS_DIGITAL)

        # --- Auditoría del Administrador ---
        self.client.force_login(self.dueno)
        return session, self.client.get(reverse('finance:cash_session_report', args=[session.pk]))

    def test_escenario_a_arqueo_exacto(self):
        session, reporte = self.recorrer('A')
        self.assertEqual(session.difference, Decimal('0.00'))
        self.assertContains(reporte, 'Sin diferencias')
        self.assertContains(reporte, 'kpi is-hero mb-3 text-center is-ok')
        # Exacto: pasan $50.000 físicos y $40.000 digitales a Caja Grande
        self.assertTrue(TreasuryMovement.objects.filter(
            related_session=session, category=TreasuryMovement.SHIFT_CLOSE_CASH, amount=Decimal('50000.00')).exists())
        self.assertFalse(InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN').exists())

    def test_escenario_b_faltante_en_rojo_para_el_administrador(self):
        session, reporte = self.recorrer('B')
        self.assertEqual(session.difference, Decimal('-2500.00'))
        self.assertContains(reporte, 'Faltante $2500.00')
        self.assertContains(reporte, 'kpi is-hero mb-3 text-center is-danger')  # rojo

    def test_escenario_c_sobrante_con_ajustes_forzosos(self):
        session, reporte = self.recorrer('C')
        self.assertEqual(session.difference, Decimal('1200.00'))
        self.assertContains(reporte, 'Sobrante $1200.00')
        ajuste = InventoryMovement.objects.get(movement_type='AUTO_ADJUST_IN', product=self.alitas)
        self.assertEqual(ajuste.quantity, Decimal(esc.KILOS_ALITAS))
        self.assertContains(reporte, 'Ajustes Forzosos del turno')
        self.assertContains(reporte, self.alitas.name)


class InterruptorArqueoCiegoTests(ArqueoCiegoBase):
    """§28.2: CASHIER_BLIND_MODE (servidor) y el modo elegido en Configuración, sin tocar vistas ni plantillas."""

    def test_por_defecto_es_ciego(self):
        self.assertTrue(es_arqueo_ciego(self.cajero))
        self.assertTrue(es_arqueo_ciego(self.encargado))
        self.assertFalse(es_arqueo_ciego(self.dueno))

    @override_settings(CASHIER_BLIND_MODE=False)
    def test_modo_visible_el_cajero_ve_el_esperado(self):
        self.turno('A')
        self.client.force_login(self.cajero)
        pantalla = self.client.get(reverse('finance:close_cash'))
        self.assertFalse(pantalla.context['blind'])
        self.assertEqual(pantalla.context['expected']['expected_cash'], esc.EFECTIVO_ESPERADO)
        self.assertContains(pantalla, 'id="expected-box"')
        dashboard = self.client.get(reverse('dashboard'))
        self.assertEqual(dashboard.context['cash_widget']['expected_cash'], esc.EFECTIVO_ESPERADO)
        self.assertContains(dashboard, 'id="cash-widget-expected"')

    @override_settings(CASHIER_BLIND_MODE=True)
    def test_configuracion_pisa_el_valor_del_servidor(self):
        config = ConfiguracionSistema.get_config()
        config.arqueo_ciego = False
        config.save()
        self.assertFalse(es_arqueo_ciego(self.cajero))
        with override_settings(CASHIER_BLIND_MODE=False):
            config.arqueo_ciego = True
            config.save()
            self.assertTrue(es_arqueo_ciego(self.cajero))
            config.arqueo_ciego = None
            config.save()
            self.assertFalse(es_arqueo_ciego(self.cajero))

    def _config_data(self, modo):
        return {'nombre_empresa': 'Impulso Smart', 'color_primario': '#0ea5e9', 'dias_alerta_vencimiento': 7,
                'balanza_formato': 'peso', 'balanza_digitos_plu': 5, 'arqueo_ciego': modo}

    def test_administrador_cambia_el_modo_desde_configuracion(self):
        self.client.force_login(self.dueno)
        pagina = self.client.get(reverse('configuracion'))
        self.assertContains(pagina, 'Ahora: Ciego')
        self.client.post(reverse('configuracion'), self._config_data('false'))
        self.assertIs(ConfiguracionSistema.get_config().arqueo_ciego, False)
        self.assertFalse(es_arqueo_ciego(self.cajero))
        self.client.post(reverse('configuracion'), self._config_data('unknown'))
        self.assertIsNone(ConfiguracionSistema.get_config().arqueo_ciego)

    def test_cajero_y_encargado_no_pueden_apagar_el_arqueo_ciego(self):
        for user in (self.cajero, self.encargado):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse('configuracion')).status_code, 302)
            self.client.post(reverse('configuracion'), self._config_data('false'))
            self.assertIsNone(ConfiguracionSistema.get_config().arqueo_ciego)
            self.assertTrue(es_arqueo_ciego(self.cajero))


class PrepararEscenarioCommandTests(ArqueoCiegoBase):
    """§28.3: datos listos para probar en el navegador."""

    def test_exige_confirmar_y_no_pisa_una_caja_abierta(self):
        with self.assertRaises(CommandError):
            call_command('preparar_arqueo_ciego', escenario='A', cajero='cajera28')
        CashSession.objects.create(user=self.cajero, initial_amount=Decimal('0'))
        with self.assertRaises(CommandError):
            call_command('preparar_arqueo_ciego', escenario='A', cajero='cajera28', confirmar=True)

    def test_deja_el_turno_listo_y_el_cierre_a_mano_da_el_resultado_esperado(self):
        out = StringIO()
        call_command('preparar_arqueo_ciego', escenario='C', cajero='cajera28', encargado='encargado28',
                     confirmar=True, stdout=out)
        session = CashSession.get_active()
        self.assertIn(f'Caja #{session.id} abierta', out.getvalue())
        self.assertTrue(InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN', product=self.alitas).exists())

        self.client.force_login(self.cajero)
        self.assertNoMuestraMontos(self.client.get(reverse('finance:close_cash')))
        self.cerrar_como_cajero(esc.ESCENARIOS['C']['declarado'])
        session.refresh_from_db()
        self.assertEqual(session.expected_cash, esc.EFECTIVO_ESPERADO)
        self.assertEqual(session.difference, Decimal('1200.00'))
