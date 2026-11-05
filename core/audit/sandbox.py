"""
SPEC-AUDIT-26: pruebas dinámicas en una base temporal.

Se crea una base nueva con las migraciones (igual que `manage.py test`), se cargan datos mínimos
y cada prueba corre en una transacción que se revierte. Al final la base se destruye.
Los datos reales nunca se tocan.
"""
import contextlib
import logging
from datetime import timedelta
from decimal import Decimal

from django.db import connection, transaction
from django.utils import timezone

D = Decimal


class _Rollback(Exception):
    pass


@contextlib.contextmanager
def isolated():
    """Bloque que siempre se revierte (como un TestCase)."""
    try:
        with transaction.atomic():
            yield
            raise _Rollback
    except _Rollback:
        pass


class _Capture(logging.Handler):
    """Errores que las vistas registran con logger.exception (fallos atrapados por un except genérico)."""

    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.layer = 0
        self.records = []

    def emit(self, record):
        if record.name.startswith('django.'):
            return
        exc = record.exc_info[1] if record.exc_info else None
        self.records.append((self.layer, record.name, record.getMessage(), exc))


def _report_captured(report, capture):
    from .findings import MEDIO

    seen = set()
    for layer, logger_name, message, exc in capture.records:
        key = (logger_name, type(exc).__name__, str(exc))
        if key in seen:
            continue
        seen.add(key)
        tb = exc.__traceback__ if exc else None
        while tb and tb.tb_next:
            tb = tb.tb_next
        where = f"{tb.tb_frame.f_code.co_filename}" if tb else ''
        from .utils import rel
        report.add(layer or 5, MEDIO, 'EXCEPCION', f'Excepción no controlada: {type(exc).__name__ if exc else "error"}',
                   detail=f"{message} → {type(exc).__name__}: {exc}" if exc else message,
                   file=rel(where) if where else logger_name.replace('.', '/') + '.py',
                   line=tb.tb_lineno if tb else 0,
                   fix='Un dato inválido debe producir un error de validación con mensaje, no una excepción atrapada por el except genérico.')


def run(report, layers, log=print):
    from django.test.utils import setup_test_environment, teardown_test_environment

    old_name = connection.settings_dict['NAME']
    capture = _Capture()
    root = logging.getLogger()
    root.addHandler(capture)
    # Los 404/405/400 esperados del recorrido de rutas no se imprimen en consola
    noisy = [logging.getLogger(name) for name in ('django.request', 'django.server')]
    levels = [lg.level for lg in noisy]
    for lg in noisy:
        lg.setLevel(logging.ERROR)
    setup_test_environment()
    try:
        log('Creando base temporal para las pruebas dinámicas (migraciones)…')
        connection.creation.create_test_db(verbosity=0, autoclobber=True, serialize=False, keepdb=False)
        try:
            fx = Fixtures()
            if 1 in layers:
                capture.layer = 1
                log('Capa 1 (dinámica): fórmula de Ganancia Neta…')
                from . import dyn_finance
                dyn_finance.run(report, fx)
            if 2 in layers:
                capture.layer = 2
                log('Capa 2 (dinámica): stock, desposte, devoluciones y balanza…')
                from . import dyn_stock
                dyn_stock.run(report, fx)
            if 4 in layers:
                capture.layer = 4
                log('Capa 4: matriz de acceso por rol…')
                from . import layer4_security
                layer4_security.run(report, fx)
            if 5 in layers:
                capture.layer = 5
                log('Capa 5: sincronización offline…')
                from . import layer5_offline
                layer5_offline.run(report, fx)
        finally:
            connection.creation.destroy_test_db(old_name, verbosity=0)
    finally:
        root.removeHandler(capture)
        for lg, level in zip(noisy, levels):
            lg.setLevel(level)
        teardown_test_environment()
    _report_captured(report, capture)


class Fixtures:
    """Datos mínimos del sistema en la base temporal."""

    def __init__(self):
        from django.contrib.auth.models import User

        from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role
        from customers.models import Customer
        from finance.models import CashSession, PaymentMethod
        from products.models import Category, Product, PurchaseOrder
        from products.signals import set_current_user
        from sales.services import DEFAULT_CUSTOMER_DNI
        from suppliers.models import Supplier

        set_current_user(None)

        def user(username, role=None, superuser=False):
            u = User.objects.create_user(username=username, is_superuser=superuser, is_staff=superuser)
            u.set_unusable_password()
            u.save()
            if role:
                set_user_role(u, role)
            return u

        self.cashier = user('audit_cajero', ROLE_CASHIER)
        self.manager = user('audit_encargado', ROLE_MANAGER)
        self.admin = user('audit_admin', ROLE_ADMIN)
        self.superuser = user('audit_super', superuser=True)
        self.roles = {'Cajero': self.cashier, 'Encargado': self.manager, 'Administrador': self.admin}

        self.cash = PaymentMethod.objects.get_or_create(name='Efectivo', defaults={'is_digital': False})[0]
        self.digital = PaymentMethod.objects.get_or_create(name='Débito', defaults={'is_digital': True})[0]
        self.current_account = PaymentMethod.objects.get_or_create(name='Cuenta Corriente', defaults={'is_digital': False})[0]

        self.default_customer = Customer.objects.get_or_create(
            dni_cuit=DEFAULT_CUSTOMER_DNI, defaults={'full_name': 'Consumidor Final'})[0]
        self.customer = Customer.objects.create(full_name='Cliente Auditoría', dni_cuit='20111222', limite_credito=D('0'))

        self.category = Category.objects.create(name='Auditoría')
        self.supplier = Supplier.objects.create(name='Proveedor Auditoría')
        self.unit_product = Product.objects.create(
            sku='AUDUNI', barcode='7790000000017', name='Gaseosa auditoría', unit='unidad', price=D('1500.00'),
            cost_price=D('900.00'), stock=D('5'), category=self.category, supplier=self.supplier)
        self.kg_product = Product.objects.create(
            sku='AUDKG', name='Nalga auditoría', unit='kg', price=D('9000.00'), cost_price=D('6000.00'),
            stock=D('10.000'), plu=123, category=self.category, supplier=self.supplier)
        self.litre_product = Product.objects.create(
            sku='AUDLT', name='Aceite suelto auditoría', unit='litro', price=D('3000.00'), cost_price=D('2000.00'),
            stock=D('20.000'), plu=124, category=self.category)
        self.inactive_product = Product.objects.create(
            sku='AUDOFF', name='Producto inactivo auditoría', unit='unidad', price=D('100.00'), cost_price=D('50.00'),
            stock=D('10'), active=False)
        self.purchase_order = PurchaseOrder.objects.create(supplier=self.supplier, total_amount=D('1000'))

        closed = CashSession.objects.create(user=self.cashier, initial_amount=D('1000'), is_open=False,
                                            end_date=timezone.now() - timedelta(hours=1), expected_cash=D('1000'),
                                            expected_digital=D('0'), declared_cash=D('1000'), declared_digital=D('0'))
        self.closed_session = closed
        self.session = CashSession.objects.create(user=self.cashier, initial_amount=D('1000'))

        from sales.models import Sale
        from sales.services import create_sale
        self.sale, _ = create_sale(user=self.cashier, cart=[{'id': self.unit_product.id, 'qty': 1}],
                                   payment_method_id=self.cash.id)
        self.reservation, _ = create_sale(user=self.cashier, cart=[{'id': self.unit_product.id, 'qty': 1}],
                                          customer_id=self.customer.id, status=Sale.STATUS_RESERVED,
                                          payments=[{'method_id': self.cash.id, 'amount': '500'}])

    def pk_for(self, url_name):
        """Objeto existente para rutas con <int:pk>."""
        app, _, name = url_name.partition(':')
        if app == 'products':
            if 'category' in name:
                return self.category.pk
            if 'purchase_order' in name:
                return self.purchase_order.pk
            return self.unit_product.pk
        if app == 'customers':
            return self.customer.pk
        if app == 'suppliers':
            return self.supplier.pk
        if app == 'sales':
            return self.reservation.pk if 'reservation' in name else self.sale.pk
        if app == 'finance':
            return self.closed_session.pk
        if app == 'users':
            return self.cashier.pk
        return self.unit_product.pk

    def cart(self, *lines):
        return [{'id': p.id, 'qty': str(q), 'weight': str(q) if p.unit == 'kg' else None} for p, q in lines]


def client_for(user):
    from django.test import Client

    client = Client(raise_request_exception=True)
    if user is not None:
        client.force_login(user)
    return client


def refresh(obj):
    obj.refresh_from_db()
    return obj

