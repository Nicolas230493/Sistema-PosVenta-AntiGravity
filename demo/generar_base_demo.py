"""
Base de demostración realista: 532 productos con marcas reales, 17 proveedores, 14 rubros,
clientes (incluido PedidosYa, que se lleva mercadería todos los días en cuenta corriente),
compras a proveedores y 45 días de ventas.

Reutiliza el motor de stress/generate_dataset.py: reloj simulado y operación por las vistas reales
(POS, apertura/cierre de caja, recepción y pago de OC, Caja Grande, cobros de cuenta corriente).

Uso (la base tiene que quedar fuera del repositorio):
    STRESS_DB_PATH=~/impulso-demo/impulso_demo.sqlite3 .venv/bin/python demo/generar_base_demo.py
"""
import json
import math
import os
import random
import secrets
import sys
import uuid
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import stress.generate_dataset as gd  # noqa: E402  (configura Django y el reloj simulado)
from stress.generate_dataset import clock, at, request, money, ean13, stats  # noqa: E402

from django.conf import settings  # noqa: E402
from django.contrib.auth.hashers import make_password  # noqa: E402
from django.contrib.auth.models import User  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.utils import timezone as dj_tz  # noqa: E402

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, ensure_role_group  # noqa: E402
from core.management.commands.seed_initial_data import BASE_PAYMENT_METHODS  # noqa: E402
from core.models import ConfiguracionSistema  # noqa: E402
from customers.models import Customer  # noqa: E402
from finance.models import CashSession, PaymentMethod, TreasuryAccount  # noqa: E402
from finance.services import compute_expected  # noqa: E402
from products.models import (Category, PriceList, Product, ProductPrice, PurchaseOrder,  # noqa: E402
                             PurchaseOrderDetail)
from django.db.models import Sum  # noqa: E402
from sales.models import Promotion, Sale, SaleDetail  # noqa: E402
from suppliers.models import Supplier  # noqa: E402

import catalogo_demo as cat  # noqa: E402

SEED = 2026
DAYS = 45
# Auditoría 12-11 §11: nada de contraseña fija en el repositorio (el usuario "dueno" es superusuario).
# DEMO_PASSWORD en el entorno, o una aleatoria que se imprime al generar la base.
PASSWORD = os.getenv('DEMO_PASSWORD') or secrets.token_urlsafe(12)
FLOAT = Decimal('50000.00')
FRACTIONAL = ('kg', 'litro', 'lt', 'm')
PEDIDOSYA_NAME = 'PedidosYa'


def bootstrap(rng, day0):
    clock.t = at(day0, 0, 7, 0)
    call_command('migrate', verbosity=0)
    for name, is_digital in BASE_PAYMENT_METHODS:
        PaymentMethod.objects.get_or_create(name=name, defaults={'is_digital': is_digital})
    for role in (ROLE_ADMIN, ROLE_MANAGER, ROLE_CASHIER):
        ensure_role_group(role)
    TreasuryAccount.get()
    Customer.objects.get_or_create(dni_cuit='00000000', defaults={'full_name': 'Consumidor Final'})
    config = ConfiguracionSistema.get_config()
    config.nombre_empresa = 'Impulso Smart'
    config.color_primario = '#1c71d8'  # mismo azul que la base real
    config.save()

    pw = make_password(PASSWORD)
    users = {'admin': [], 'manager': [], 'cashier': []}
    for username, first, last, role, group, staff in (
            ('dueno', 'Nicolás', 'Segovia', 'admin', ROLE_ADMIN, True),
            ('encargada', 'Laura', 'Benítez', 'manager', ROLE_MANAGER, False),
            ('cajero1', 'Matías', 'Romero', 'cashier', ROLE_CASHIER, False),
            ('cajera2', 'Florencia', 'Acosta', 'cashier', ROLE_CASHIER, False)):
        u = User.objects.create(username=username, password=pw, is_staff=staff, is_superuser=(username == 'dueno'),
                                first_name=first, last_name=last)
        u.groups.add(ensure_role_group(group))
        users[role].append(u)
    print(f"Usuarios dueno / encargada / cajero1 / cajera2 - contraseña: {PASSWORD}"
          f"{'' if os.getenv('DEMO_PASSWORD') else '  (aleatoria: anotala, no se vuelve a mostrar)'}")
    # Sim usa dos encargados / dos cajeros por rotación
    users['manager'].append(users['manager'][0])

    suppliers = {}
    for name, phone, email, address in cat.SUPPLIERS:
        suppliers[name] = Supplier.objects.create(name=name, phone=phone, email=email, address=address)
    categories = {code: Category.objects.create(name=meta[0], description=f'Rubro {meta[0].lower()}')
                  for code, meta in cat.CATEGORIES.items()}
    return users, suppliers, categories


def build_catalog(rng, suppliers, categories, sales_per_day):
    real_today = gd._real_now().astimezone(gd.TZ).date()
    products, plu, used_bc = [], 1001, set()
    for code, (name, tax, shelf, mmin, mmax, sups, block) in cat.CATEGORIES.items():
        for i, (pname, price, unit) in enumerate(cat.parse(block), start=1):
            price = Decimal(price)
            cost = money(price / Decimal(str(round(rng.uniform(mmin, mmax), 2))))
            p = Product(name=pname, unit=unit, category=categories[code], supplier=suppliers[sups[i % len(sups)]],
                        price=price, cost_price=cost, tax_rate=Decimal(tax), sku=f'{code}-{i:04d}',
                        stock=Decimal('0'), description=f'{name} - {pname}')
            if unit == 'kg':
                p.plu, plu = plu, plu + 1
            elif unit not in FRACTIONAL:
                while True:
                    bc = ean13('779' + ''.join(str(rng.randint(0, 9)) for _ in range(9)))
                    if bc not in used_bc:
                        used_bc.add(bc)
                        break
                p.barcode = bc
            if shelf:
                # Algunos lotes vencen dentro de la ventana de alerta (7 días)
                p.expiry_date = real_today + timedelta(days=rng.randint(-1, 6) if rng.random() < 0.12
                                                       else rng.randint(7, max(10, shelf * 3)))
            p._cat = code
            products.append(p)
    rng.shuffle(products)
    # Rotación: rubro + popularidad (los más baratos y conocidos rotan más)
    for rank, p in enumerate(products, start=1):
        p._weight = cat.ROTATION[p._cat] * rng.uniform(0.3, 1.7) / (1 + float(p.price) / 25000)
    total_w = sum(p._weight for p in products)
    lines_per_day = sales_per_day * 3.0
    for p in products:
        mean_qty = {'kg': 0.9}.get(p.unit, 1.4)
        p._daily = lines_per_day * p._weight / total_w * mean_qty
        weekly = p._daily * 7
        p.min_stock = Decimal(max(weekly * 0.6, 1)).quantize(Decimal('0.001')) if p.unit in FRACTIONAL \
            else Decimal(max(3, math.ceil(weekly * 0.6)))
    created = Product.objects.bulk_create(products)
    for p, src in zip(created, products):
        p._cat, p._weight, p._daily = src._cat, src._weight, src._daily
    return created


def build_price_lists_and_promos(products, categories, day0):
    lists = {
        'mayorista': (PriceList.objects.create(name='Mayorista'), Decimal('0.90'), ('ALM', 'BSA', 'BCA', 'GOL', 'LIM')),
        'gastro': (PriceList.objects.create(name='Comercios / Gastronómico'), Decimal('0.92'),
                   ('ALM', 'BSA', 'BCA', 'LAC', 'FIA', 'CAR', 'VER', 'PAN')),
        'pedidosya': (PriceList.objects.create(name='Convenio PedidosYa'), Decimal('0.93'),
                      tuple(cat.PEDIDOSYA_CATEGORIES)),
    }
    rows = [ProductPrice(product=p, price_list=pl, price=money(p.price * factor))
            for pl, factor, cats in lists.values() for p in products if p._cat in cats]
    ProductPrice.objects.bulk_create(rows)

    start, end = day0, dj_tz.localdate() + timedelta(days=120)
    by_name = {p.name: p for p in products}
    guaymallen = [by_name['Alfajor Guaymallén chocolate'], by_name['Alfajor Guaymallén blanco']]
    p1 = Promotion.objects.create(name='2x1 Alfajores Guaymallén', promo_type='FIXED_QTY', fixed_qty=2,
                                  fixed_price=money(guaymallen[0].price), start_date=start, end_date=end)
    p1.products.set(guaymallen)
    p2 = Promotion.objects.create(name='Miércoles de Lácteos -15%', promo_type='DAY_DISCOUNT', day_of_week=2,
                                  discount_percentage=Decimal('15'), start_date=start, end_date=end)
    p2.categories.add(categories['LAC'])
    p3 = Promotion.objects.create(name='Limpieza -10%', promo_type='PERCENT', discount_percentage=Decimal('10'),
                                  start_date=start, end_date=end)
    p3.categories.add(categories['LIM'])
    return {k: v[0] for k, v in lists.items()}


def build_customers(rng, lists):
    customers = []
    used = set()
    for i in range(36):
        while True:
            name = f'{rng.choice(cat.FIRST_NAMES)} {rng.choice(cat.LAST_NAMES)}'
            if name not in used:
                used.add(name)
                break
        fiado = i < 14
        c = Customer(full_name=name, dni_cuit=str(rng.randint(20_000_000, 45_000_000)),
                     phone=f'11{rng.randint(40000000, 69999999)}',
                     email=f"{name.split()[0].lower()}.{i}@correo-demo.com" if rng.random() < 0.4 else None,
                     address=f'{rng.choice(cat.STREETS)} {rng.randint(100, 9800)}',
                     limite_credito=Decimal(rng.choice([80000, 120000, 200000])) if fiado else Decimal('0'))
        c._kind, c._fiado = 'minorista', fiado
        customers.append(c)
    for name, cuit, plist, limit in cat.COMERCIOS:
        c = Customer(full_name=name, dni_cuit=cuit, phone=f'11{rng.randint(40000000, 69999999)}',
                     address=f'{rng.choice(cat.STREETS)} {rng.randint(100, 9800)}',
                     price_list=lists[plist], limite_credito=Decimal(limit))
        c._kind, c._fiado = 'comercio', True
        customers.append(c)
    created = Customer.objects.bulk_create(customers)
    for c, src in zip(created, customers):
        c._kind, c._fiado = src._kind, src._fiado
    pedidosya = Customer.objects.create(
        full_name=PEDIDOSYA_NAME, dni_cuit='30-71658392-7', phone='1152637400', email='compras.darkstore@pedidosya-demo.com',
        address='Dark Store Caballito - Av. Rivadavia 5100, CABA', price_list=lists['pedidosya'],
        limite_credito=Decimal('8000000'))
    return created, pedidosya


class DemoSim(gd.Sim):
    def __init__(self, rng, users, products, customers, pedidosya, suppliers, day0):
        super().__init__(rng, users, products, set(), customers, suppliers, day0)
        self.pedidosya = pedidosya
        self.py_pool = [p for p in products if p._cat in cat.PEDIDOSYA_CATEGORIES and p.unit not in FRACTIONAL]
        self.py_weights = [p._weight for p in self.py_pool]
        self.oc_count = 0
        self.py_orders = 0

    # --- compras -------------------------------------------------------------------------
    def restock(self, day, admin, initial=False):
        """Pide a cada proveedor lo que está por debajo del objetivo y recibe la mercadería."""
        rng = self.rng
        weekday = (self.day0 + timedelta(days=day)).weekday()
        stocks = dict(Product.objects.values_list('id', 'stock'))
        # Consumo real de los últimos 14 días (ventas + PedidosYa); al principio, la estimación inicial
        since = clock.t - timedelta(days=14)
        sold = dict(SaleDetail.objects.filter(sale__fecha_hora__gte=since).exclude(sale__status=Sale.STATUS_CANCELLED)
                    .values('product').annotate(q=Sum('quantity')).values_list('product', 'q'))
        span = max(1, min(14, day))
        for supplier in self.suppliers:
            mine = [p for p in self.products if p.supplier_id == supplier.id]
            if not mine:
                continue
            perishable = mine[0]._cat in ('LAC', 'CAR', 'VER', 'PAN', 'FIA')
            # Perecederos: lunes, miércoles y viernes. Secos: un día fijo por semana según el proveedor
            if not initial and not (weekday in (0, 2, 4) if perishable else weekday == supplier.id % 6):
                continue
            cover = 5 if perishable else 14
            lines = []
            for p in mine:
                rate = max(p._daily * 2.5 if day < 7 else p._daily, float(sold.get(p.id, 0)) / span)
                target = rate * cover * 1.3 + float(p.min_stock)
                if initial:
                    target *= rng.uniform(0.9, 1.3)
                missing = target - float(stocks[p.id])
                if missing <= max(float(p.min_stock) * 0.5, 0.5):
                    continue
                qty = Decimal(str(round(missing, 3))) if p.unit in FRACTIONAL else Decimal(math.ceil(missing))
                lines.append((p, qty))
            if not lines:
                continue
            order = PurchaseOrder.objects.create(supplier=supplier, status='ORDERED',
                                                 notes='Stock inicial' if initial else 'Reposición semanal')
            inflation = Decimal(str(1 + 0.02 * day / 30))  # ~2% mensual
            PurchaseOrderDetail.objects.bulk_create([
                PurchaseOrderDetail(order=order, product=p, quantity=q,
                                    estimated_cost=money(Product.objects.values_list('cost_price', flat=True).get(pk=p.id)
                                                         * inflation * Decimal(str(rng.uniform(0.97, 1.04)))))
                for p, q in lines])
            # Las órdenes del último día quedan pedidas (aún no llegaron)
            if day >= DAYS - 1 and not initial:
                continue
            request(self.client(admin), 'recepcion_oc', 'POST', f'/products/purchase-orders/{order.id}/status/',
                    {'status': 'RECEIVED', 'due_date': (clock.t.date() + timedelta(days=rng.choice([7, 15, 30]))).isoformat()})
            self.oc_count += 1

    def pay_suppliers(self, day, admin):
        c = self.client(admin)
        acct = TreasuryAccount.get()
        for order in PurchaseOrder.objects.filter(status='RECEIVED').order_by('date'):
            due = order.account_movements.filter(movement_type='DEBIT').values_list('due_date', flat=True).first()
            if due and due > clock.t.date() + timedelta(days=2):
                continue
            acct.refresh_from_db()
            if acct.cash_balance >= order.total_amount + 3000000:
                source = 'CAJA_GRANDE_EFECTIVO'
            elif acct.digital_balance >= order.total_amount + 500000:
                source = 'CAJA_GRANDE_DIGITAL'
            else:
                break
            request(c, 'pago_oc', 'POST', f'/products/purchase-orders/{order.id}/status/',
                    {'status': 'PAID', 'source': source})

    def treasury(self, day, admin):
        c = self.client(admin)
        d = self.day0 + timedelta(days=day)
        moves = []
        if day == 0:
            moves += [('CAPITAL_IN', 'CASH', 6000000, 'Aporte inicial del dueño'),
                      ('CAPITAL_IN', 'DIGITAL', 22000000, 'Saldo bancario inicial')]
        if d.day == 1:
            moves += [('PAYROLL', 'CASH', 2400000, 'Sueldos del mes'), ('FIXED_EXPENSE', 'DIGITAL', 900000, 'Alquiler del local'),
                      ('FIXED_EXPENSE', 'DIGITAL', 260000, 'Luz, gas e internet'), ('OWNER_DRAW', 'CASH', 500000, 'Retiro del dueño')]
        if d.day == 15:
            moves += [('PAYROLL', 'CASH', 700000, 'Adelantos de quincena'), ('ADMIN_EXPENSE', 'DIGITAL', 120000, 'Contador'),
                      ('FIXED_EXPENSE', 'DIGITAL', 180000, 'Ingresos Brutos / Monotributo')]
        for category, channel, amount, desc in moves:
            request(c, 'tesoreria', 'POST', '/finance/treasury/movement/',
                    {'category': category, 'channel': channel, 'amount': str(amount), 'description': desc})

    # --- PedidosYa -----------------------------------------------------------------------
    def pedidosya_order(self, user):
        rng = self.rng
        lines = {}
        for p in rng.choices(self.py_pool, weights=self.py_weights, k=rng.randint(5, 12)):
            lines[p.id] = (p, rng.choice([2, 3, 4, 6, 6, 12]))
        cart = [{'id': p.id, 'name': p.name, 'qty': str(q), 'weight': None} for p, q in lines.values()]
        post = {'cart_data': json.dumps(cart), 'customer_id': self.pedidosya.id,
                'payment_method': self.methods['Cuenta Corriente'].id, 'payments_data': '',
                'sale_status': Sale.STATUS_COMPLETED, 'discount_amount': '0', 'surcharge_amount': '0',
                'points_redeemed': 0, 'client_uuid': str(uuid.UUID(int=rng.getrandbits(128), version=4))}
        resp = request(self.client(user), 'pedido_pedidosya', 'POST', '/pos/', post, ajax=True)
        if resp.json().get('ok'):
            self.py_orders += 1

    # --- día -----------------------------------------------------------------------------
    def run_day(self, day, n_sales):
        rng = self.rng
        self.login_all()
        admin = self.users['admin'][0]
        manager = self.users['manager'][0]
        cashier = self.users['cashier'][day % 2]
        cashier2 = self.users['cashier'][(day + 1) % 2]
        date = self.day0 + timedelta(days=day)

        clock.t = at(self.day0, day, 7, 30)
        if day == 0:
            self.treasury(0, admin)
            self.restock(0, admin, initial=True)
        else:
            self.restock(day, admin)

        clock.t = at(self.day0, day, 8, 0)
        request(self.client(cashier), 'apertura_caja', 'POST', '/finance/open/', {'amount': str(self.next_float)})
        session = CashSession.get_active()

        events = [(s, 'sale') for s in rng.sample(range(8 * 3600 + 600, 21 * 3600), n_sales)]
        # PedidosYa: 2 a 4 retiros por día (más los viernes y sábados)
        for _ in range(rng.randint(2, 4) + (1 if date.weekday() in (4, 5) else 0)):
            events.append((rng.randint(10 * 3600, 20 * 3600 + 1800), 'pedidosya'))
        events.append((14 * 3600 + rng.randint(0, 1800), 'relief'))
        if rng.random() < 0.3:
            events.append((rng.randint(9 * 3600, 19 * 3600), 'expense'))
        for _ in range(rng.randint(0, 2)):
            events.append((rng.randint(9 * 3600, 20 * 3600), 'customer_payment'))
        if date.weekday() == 0:
            events.append((11 * 3600, 'pedidosya_payment'))
        if rng.random() < 0.25:
            events.append((rng.randint(9 * 3600, 12 * 3600), 'loss'))
        events.append((rng.randint(9 * 3600, 12 * 3600), 'reservations'))
        events.sort()

        for s, kind in events:
            clock.t = at(self.day0, day, 0) + timedelta(seconds=s)
            if kind == 'sale':
                payload = self.sale_payload(False)
                seller = cashier if rng.random() < 0.75 else cashier2
                post = {
                    'cart_data': json.dumps(payload['cart']), 'customer_id': payload['customer_id'] or '',
                    'payment_method': payload.get('payment_method_id') or '',
                    'payments_data': json.dumps(payload['payments']) if payload.get('payments') else '',
                    'sale_status': payload['status'], 'discount_amount': payload['discount_amount'],
                    'surcharge_amount': payload['surcharge_amount'], 'points_redeemed': payload['points_redeemed'],
                    'client_uuid': str(uuid.UUID(int=rng.getrandbits(128), version=4)),
                }
                body = request(self.client(seller), 'venta_pos', 'POST', '/pos/', post, ajax=True).json()
                if body.get('ok'):
                    self.sales_done += 1
                    if payload['status'] == Sale.STATUS_RESERVED:
                        self.reservations.append((body['sale_id'], day))
                    elif rng.random() < 0.006:
                        self.cancel_sale(manager, body['sale_id'], 'Error de carga del cajero')
            elif kind == 'pedidosya':
                self.pedidosya_order(cashier)
            elif kind == 'pedidosya_payment':
                debt = Customer.objects.values_list('balance', flat=True).get(pk=self.pedidosya.id)
                if debt > 0:
                    request(self.client(manager), 'cobro_pedidosya', 'POST', f'/customers/{self.pedidosya.id}/payment/',
                            {'amount': str(debt), 'payment_method': self.methods['Transferencia'].id,
                             'notes': 'Liquidación semanal PedidosYa'})
            elif kind == 'relief':
                exp = compute_expected(CashSession.objects.get(pk=session.pk))
                avail = exp['expected_cash'] - self.next_float
                if avail > 200000:
                    request(self.client(manager), 'alivio_caja', 'POST', '/finance/relief/',
                            {'amount': str(money(avail * Decimal('0.7'))), 'description': 'Alivio de mediodía'})
            elif kind == 'expense':
                request(self.client(manager), 'gasto_caja', 'POST', '/finance/expense/',
                        {'amount': str(money(rng.uniform(1500, 12000))),
                         'description': rng.choice(['Flete', 'Artículos de limpieza', 'Hielo', 'Bolsas', 'Cadete'])})
            elif kind == 'customer_payment':
                debtor = (Customer.objects.filter(balance__gt=1000).exclude(pk=self.pedidosya.id).order_by('?').first())
                if debtor:
                    amount = money(debtor.balance * Decimal(str(rng.choice([0.3, 0.5, 1]))))
                    method = self.methods['Efectivo'] if rng.random() < 0.6 else self.methods['Transferencia']
                    request(self.client(cashier), 'cobro_cuenta_corriente', 'POST', f'/customers/{debtor.id}/payment/',
                            {'amount': str(amount), 'payment_method': method.id, 'notes': 'Entrega a cuenta'})
            elif kind == 'loss':
                cands = [p for p in self.products if p._cat in ('VER', 'PAN', 'LAC', 'FIA')]
                p = rng.choice(cands)
                stock = Product.objects.values_list('stock', flat=True).get(pk=p.id)
                qty = Decimal(str(round(rng.uniform(0.3, 1.5), 3))) if p.unit in FRACTIONAL else Decimal(rng.randint(1, 3))
                if stock >= qty:
                    request(self.client(manager), 'baja_stock', 'POST', '/products/stock-loss/',
                            {'product': p.id, 'quantity': str(qty), 'reason': rng.choice(['EXP', 'DAM'])})
            elif kind == 'reservations':
                self.process_reservations(day, cashier, manager)

        clock.t = at(self.day0, day, 21, 15)
        exp = compute_expected(CashSession.objects.get(pk=session.pk))
        declared = exp['expected_cash']
        if rng.random() < 0.1:
            declared = max(Decimal('0'), declared + money(rng.uniform(-2000, 1000)))
        next_float = min(FLOAT, declared)
        request(self.client(cashier), 'cierre_caja', 'POST', '/finance/close/', {
            'declared_cash': str(declared), 'declared_digital': str(exp['expected_digital']),
            'next_shift_float': str(next_float), 'notes': ''})
        self.next_float = next_float

        clock.t = at(self.day0, day, 21, 40)
        self.treasury(day, admin) if day else None
        self.pay_suppliers(day, admin)


def main():
    db_path = Path(os.environ.get('STRESS_DB_PATH', '')).expanduser()
    if not os.environ.get('STRESS_DB_PATH') or db_path.exists():
        sys.exit(f'Definí STRESS_DB_PATH con una ruta nueva (no existente): {db_path}')
    gd.TZ = dj_tz.get_current_timezone()
    print(f"Generando en {settings.DATABASES['default']['NAME']}")
    rng = random.Random(SEED)
    real_today = gd._real_now().astimezone(gd.TZ).date()
    day0 = real_today - timedelta(days=DAYS)

    users, suppliers, categories = bootstrap(rng, day0)
    products = build_catalog(rng, suppliers, categories, sales_per_day=55)
    lists = build_price_lists_and_promos(products, categories, day0)
    customers, pedidosya = build_customers(rng, lists)

    sim = DemoSim(rng, users, products, customers, pedidosya, suppliers, day0)
    for day in range(DAYS):
        wd = (day0 + timedelta(days=day)).weekday()
        n = int(rng.uniform(40, 60) * (1.4 if wd == 5 else 0.7 if wd == 6 else 1.0))
        sim.run_day(day, n)
        if day % 5 == 0 or day == DAYS - 1:
            print(f'día {day + 1:2d}/{DAYS}  ventas {sim.sales_done:5d}  pedidos PedidosYa {sim.py_orders:3d}  '
                  f'OC {sim.oc_count:3d}  errores {sum(stats.errors.values())}', flush=True)
    clock.t = None
    print(json.dumps({'ok': dict(stats.ok), 'errores': dict(stats.errors), 'ejemplos': dict(stats.error_samples),
                      'ventas_por_estado': dict(Counter(Sale.objects.values_list('status', flat=True))),
                      'oc_por_estado': dict(Counter(PurchaseOrder.objects.values_list('status', flat=True)))},
                     indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
