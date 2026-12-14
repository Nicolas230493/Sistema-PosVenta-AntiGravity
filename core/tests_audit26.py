"""
SPEC-AUDIT-26: el auditor detecta los bugs que dice detectar.
Cada test rompe un dato a propósito y comprueba que salga el hallazgo; sobre datos sanos no debe haberlo.
"""
import logging
from decimal import Decimal as D
from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from core.audit import layer1_finance, layer2_stock, layer3_frontend
from core.audit.findings import CRITICO, AuditReport
from core.audit.sandbox import Fixtures


def codes(report):
    return {f.code for f in report.findings}


class Layer1DataTests(TestCase):
    def setUp(self):
        self.fx = Fixtures()

    def run_layer(self):
        report = AuditReport()
        layer1_finance.run(report)
        return report

    def test_clean_data_has_no_data_findings(self):
        found = codes(self.run_layer())
        data_codes = {c for c in found if c not in ('L1-PROMO-PARIDAD',)}
        self.assertEqual(data_codes, set())

    def test_pos_engine_covers_every_promotion_type(self):
        # SPEC-37: el motor JS (static/js/pos-pricing.js) maneja los 12 tipos, algunos por listas de tipos
        from core.audit.dyn_finance import check_pos_promotions_parity
        report = AuditReport()
        check_pos_promotions_parity(report)
        self.assertNotIn('L1-PROMO-PARIDAD', codes(report))

    def test_sale_total_mismatch(self):
        from sales.models import Sale
        Sale.objects.filter(pk=self.fx.sale.pk).update(total_amount=D('1.00'))
        found = codes(self.run_layer())
        self.assertIn('L1-TOTAL', found)
        self.assertIn('L1-PAGOS', found)

    def test_closed_session_altered(self):
        from finance.models import CashSession
        CashSession.objects.filter(pk=self.fx.closed_session.pk).update(expected_cash=D('999.99'))
        self.assertIn('L1-TURNO-ALTERADO', codes(self.run_layer()))

    def test_treasury_balance_edited_by_hand(self):
        from finance.models import TreasuryAccount, TreasuryMovement
        from finance.treasury import register_manual_movement
        register_manual_movement(category=TreasuryMovement.CAPITAL_IN, channel=TreasuryMovement.CASH,
                                 amount=D('100'), user=self.fx.admin)
        TreasuryAccount.objects.filter(pk=1).update(cash_balance=D('5000'))
        self.assertIn('L1-TESORERIA-SALDO', codes(self.run_layer()))

    def test_orphan_relief(self):
        from finance.models import CashExpense
        CashExpense.objects.create(session=self.fx.session, amount=D('50'), description='x',
                                   kind=CashExpense.KIND_TREASURY_TRANSFER)
        self.assertIn('L1-RETIRO-HUERFANO', codes(self.run_layer()))

    def test_impossible_customer_balances(self):
        from customers.models import Customer
        Customer.objects.filter(pk=self.fx.customer.pk).update(balance=D('-10'))
        Customer.objects.filter(pk=self.fx.default_customer.pk).update(points=5)
        found = codes(self.run_layer())
        self.assertIn('L1-DEUDA-NEGATIVA', found)
        self.assertIn('L1-CONSUMIDOR-FINAL', found)

    def test_profit_formula_categories(self):
        from finance.models import TreasuryMovement
        with mock.patch.object(TreasuryMovement, 'OPERATING_EXPENSE_CATEGORIES',
                               TreasuryMovement.OPERATING_EXPENSE_CATEGORIES + (TreasuryMovement.OWNER_DRAW,)):
            self.assertIn('L1-GN-CATEGORIAS', codes(self.run_layer()))


class Layer2DataTests(TestCase):
    def setUp(self):
        self.fx = Fixtures()

    def test_negative_stock_and_missing_cancel_movement(self):
        from products.models import Product
        from sales.models import Sale
        Product.objects.filter(pk=self.fx.kg_product.pk).update(stock=D('-1.500'))
        Sale.objects.filter(pk=self.fx.sale.pk).update(status=Sale.STATUS_CANCELLED, is_cancelled=True)
        report = AuditReport()
        layer2_stock.check_stock_data(report)
        found = codes(report)
        self.assertIn('L2-STOCK-NEGATIVO', found)
        self.assertIn('L2-ANULACION-SIN-STOCK', found)

    def test_clean_stock_data(self):
        report = AuditReport()
        layer2_stock.check_stock_data(report)
        self.assertEqual(codes(report), set())


class Layer3ScannerTests(TestCase):
    def test_unlocalize_dom_and_url(self):
        html = (
            '{% extends "base.html" %}{% block content %}'
            '<div id="box" data-price="{{ product.price }}" data-ok="{{ product.price|unlocalize }}"></div>'
            '<a href="{% url \'no_existe:ruta\' %}">x</a>'
            '<script>const total = {{ sale.total_amount }}; document.getElementById("box");'
            'document.getElementById("desaparecido");</script>{% endblock %}'
        )
        templates = {'x/prueba.html': ('templates/x/prueba.html', html), 'base.html': ('templates/base.html', '<body></body>')}
        report = AuditReport()
        layer3_frontend.check_unlocalize(report, templates)
        layer3_frontend.check_urls(report, templates)
        with mock.patch.object(layer3_frontend, 'project_files', return_value=[]):
            layer3_frontend.check_dom(report, templates)
        titles = [f.title for f in report.findings]
        self.assertEqual(sum(f.code == 'L3-UNLOCALIZE' for f in report.findings), 2)
        self.assertIn('L3-URL', codes(report))
        self.assertTrue(any('#desaparecido' in t for t in titles))
        self.assertFalse(any('#box' in t for t in titles))

    def test_real_templates_render_urls(self):
        report = AuditReport()
        layer3_frontend.run(report)
        self.assertNotIn('L3-URL', codes(report))


class DynamicLayersTests(TestCase):
    """Las capas dinámicas corren sobre la base de test: no deben encontrar fallas CRÍTICAS."""

    def test_security_and_offline_have_no_critical(self):
        from core.audit import dyn_finance, dyn_stock, layer4_security, layer5_offline
        fx = Fixtures()
        report = AuditReport()
        logging.disable(logging.CRITICAL)  # los payloads rotos dejan trazas esperadas en el log
        try:
            for module in (dyn_finance, dyn_stock, layer4_security, layer5_offline):
                module.run(report, fx)
        finally:
            logging.disable(logging.NOTSET)
        critical = [f"{f.code}: {f.title}" for f in report.findings if f.severity == CRITICO]
        self.assertEqual(critical, [])
        self.assertTrue(report.extras['access_matrix']['rows'])


class CommandTests(TestCase):
    def test_exit_code_follows_fail_on(self):
        # Sin la lista de aceptados, la capa 2 siempre trae avisos BAJO (tope de balanza, packs)
        with mock.patch('core.audit.findings.ACCEPTED', []), self.assertRaises(SystemExit) as ctx:
            call_command('audit_system_bugs', '--layers', '2', '--no-sandbox', '--quiet', '--fail-on', 'BAJO')
        self.assertEqual(ctx.exception.code, 1)
        # Solo hallazgos estáticos BAJO..ALTO en la capa 2 de este código: con --fail-on CRÍTICO no falla
        call_command('audit_system_bugs', '--layers', '2', '--no-sandbox', '--quiet', '--fail-on', 'CRITICO')
