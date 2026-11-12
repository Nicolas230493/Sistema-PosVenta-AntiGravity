"""
SPEC-STRESS-24 §24.2: genera 6 meses de operación multirrubro sobre una base EFÍMERA.

La operación pasa por las vistas y servicios reales del sistema (POS, /api/sales/sync/, apertura,
alivio y cierre ciego de caja, recepción y pago de OC, Caja Grande, cobros de cuenta corriente,
apartados, anulaciones, desactivación de productos). Solo los datos maestros (catálogo, clientes,
listas de precios, promociones) se cargan directo con el ORM, como lo haría un importador.

El tiempo se simula reemplazando django.utils.timezone.now por un reloj controlado, de modo que
auto_now_add, los filtros por fecha y la ventana offline de 7 días se comporten como en 6 meses reales.

Uso:
    STRESS_DB_PATH=/ruta/fuera/del/repo.sqlite3 python stress/generate_dataset.py --out resultados.json
    STRESS_DATABASE_URL=postgres://... python stress/generate_dataset.py --out resultados.json
"""
import argparse
import json
import math
import os
import random
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, time as dtime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'stress.settings_stress')

import django  # noqa: E402
from django.utils import timezone as dj_tz  # noqa: E402

_real_now = dj_tz.now


class SimClock:
    """Reloj simulado: todo el código que llama a timezone.now() ve la hora de la simulación."""

    def __init__(self):
        self.t = None

    def now(self):
        return self.t or _real_now()


clock = SimClock()
dj_tz.now = clock.now
django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth.hashers import make_password  # noqa: E402
from django.contrib.auth.models import User  # noqa: E402
from django.contrib.messages import get_messages  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection  # noqa: E402
from django.test import Client  # noqa: E402

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, ensure_role_group  # noqa: E402
from core.management.commands.seed_initial_data import BASE_PAYMENT_METHODS  # noqa: E402
from customers.models import Customer  # noqa: E402
from finance.models import CashSession, PaymentMethod, TreasuryAccount, TreasuryMovement  # noqa: E402
from finance.services import compute_expected  # noqa: E402
from products.models import (Category, InventoryMovement, PriceList, Product, ProductPrice,  # noqa: E402
                             PurchaseOrder, PurchaseOrderDetail)
from sales.models import Promotion, Sale  # noqa: E402
from sales.services import _price_for_product, load_active_promotions, price_line  # noqa: E402
from suppliers.models import Supplier  # noqa: E402

from stress import catalog  # noqa: E402

SEED = 24
TOTAL_SALES = 10_000
TURNS = 180
PURCHASE_ORDERS = 300
CUSTOMERS = 200
FORCED_ADJUST_RATE = 0.17
FLOAT = Decimal('30000.00')
# Auditoría 12-11 §11: por entorno (STRESS_PASSWORD), nunca fija en el repo. benchmark.py usa la misma.
PASSWORD = os.getenv('STRESS_PASSWORD', '')
Q3 = Decimal('0.001')
Q2 = Decimal('0.01')
TZ = None


def money(v):
    return Decimal(v).quantize(Q2, rounding=ROUND_HALF_UP)


class Stats:
    def __init__(self):
        self.ok = Counter()
        self.errors = Counter()
        self.error_samples = defaultdict(list)
        self.timings = defaultdict(list)

    def error(self, op, msg):
        self.errors[op] += 1
        if len(self.error_samples[op]) < 5:
            self.error_samples[op].append(str(msg)[:200])


stats = Stats()


def at(day0, day, hh, mm=0, ss=0):
    d = day0 + timedelta(days=day)
    return datetime.combine(d, dtime(hh, mm, ss), tzinfo=TZ)


def request(client, op, method, url, data=None, ajax=False, json_body=None):
    """Llama a una vista real y clasifica el resultado por mensajes de error o JSON."""
    t0 = time.perf_counter()
    if json_body is not None:
        resp = client.post(url, data=json.dumps(json_body), content_type='application/json')
    elif method == 'POST':
        resp = client.post(url, data or {}, **({'HTTP_X_POS_AJAX': '1'} if ajax else {}))
    else:
        resp = client.get(url, data or {})
    stats.timings[op].append(time.perf_counter() - t0)
    if resp.status_code >= 500 or resp.status_code in (403, 404):
        stats.error(op, f'HTTP {resp.status_code}')
        return resp
    if resp.status_code == 302 and '/login/' in resp.get('Location', ''):
        stats.error(op, 'sesión vencida (redirige a login)')
        return resp
    if ajax:
        body = resp.json()
        if body.get('ok'):
            stats.ok[op] += 1
        else:
            stats.error(op, body.get('error'))
        return resp
    if json_body is None:
        errs = [m.message for m in get_messages(resp.wsgi_request) if m.level_tag == 'error']
        if errs:
            stats.error(op, errs[0])
            return resp
    stats.ok[op] += 1
    return resp


# --------------------------------------------------------------------------------------------
# Datos maestros
# --------------------------------------------------------------------------------------------

def bootstrap(rng, day0):
    clock.t = at(day0, 0, 7, 0)
    call_command('migrate', verbosity=0)
    for name, is_digital in BASE_PAYMENT_METHODS:
        PaymentMethod.objects.get_or_create(name=name, defaults={'is_digital': is_digital})
    for role in (ROLE_ADMIN, ROLE_MANAGER, ROLE_CASHIER):
        ensure_role_group(role)
    TreasuryAccount.get()
    Customer.objects.get_or_create(dni_cuit='00000000', defaults={'full_name': 'Consumidor Final'})

    if not PASSWORD:
        raise SystemExit("Definí STRESS_PASSWORD en el entorno (la misma la usa stress/benchmark.py para entrar).")
    pw = make_password(PASSWORD)
    users = {'admin': [], 'manager': [], 'cashier': []}
    for role, group, count, staff in (('admin', ROLE_ADMIN, 2, True), ('manager', ROLE_MANAGER, 2, False),
                                      ('cashier', ROLE_CASHIER, 6, False)):
        for i in range(1, count + 1):
            u = User.objects.create(username=f'stress_{role}{i}', password=pw, is_staff=staff,
                                    first_name=rng.choice(catalog.FIRST_NAMES))
            u.groups.add(ensure_role_group(group))
            users[role].append(u)

    suppliers = {name: Supplier.objects.create(name=name, phone=f'11{rng.randint(40000000, 69999999)}')
                 for name in catalog.SUPPLIERS}
    categories = {code: Category.objects.create(name=name) for code, name, _, _ in catalog.CATEGORIES}
    return users, suppliers, categories


def ean13(first12):
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(first12))
    return first12 + str((10 - total % 10) % 10)


def build_catalog(rng, suppliers, categories):
    """500 SKUs: unitarios con EAN-13 779..., pesables con PLU de balanza, fraccionables por litro/metro."""
    real_today = _real_now().astimezone(TZ).date()
    products, plu = [], 1001
    cat_meta = {code: (tax, sups) for code, _, tax, sups in catalog.CATEGORIES}
    used_barcodes, used_names = set(), Counter()
    for code, (count, templates) in catalog.TEMPLATES.items():
        tax, sups = cat_meta[code]
        made = 0
        while made < count:
            base, unit, cmin, cmax, expires, shelf, variants = templates[made % len(templates)]
            variant = variants[(made // len(templates)) % len(variants)]
            name = base.format(v=variant)
            used_names[name] += 1
            if used_names[name] > 1:
                name = f"{name} {rng.choice(['Marca A', 'Marca B', 'Premium', 'Económico', 'Granja', 'Selección'])} {used_names[name]}"
            cost = money(rng.uniform(cmin, cmax))
            markup = Decimal(str(round(rng.uniform(1.28, 1.75), 2)))
            p = Product(
                name=name[:200], unit=unit, category=categories[code], supplier=suppliers[rng.choice(sups)],
                cost_price=cost, price=money(cost * markup), tax_rate=Decimal(tax),
                sku=f'{code}-{made + 1:04d}',
            )
            if unit == 'kg':
                p.plu = plu
                plu += 1
            elif unit not in catalog.FRACTIONAL_UNITS:
                while True:
                    bc = ean13('779' + ''.join(str(rng.randint(0, 9)) for _ in range(9)))
                    if bc not in used_barcodes:
                        used_barcodes.add(bc)
                        break
                p.barcode = bc
            if expires:
                # Lotes con vencimiento: algunos dentro de la ventana de alerta (7 días)
                p.expiry_date = real_today + timedelta(days=rng.randint(-2, 6) if rng.random() < 0.18
                                                       else rng.randint(7, max(8, shelf * 3)))
            p._cat = code
            products.append(p)
            made += 1
    rng.shuffle(products)
    # Rotación tipo Zipf por ranking aleatorio, ponderada por rubro
    for rank, p in enumerate(products, start=1):
        p._weight = catalog.CATEGORY_ROTATION[p._cat] / rank ** 0.85
    total_w = sum(p._weight for p in products)
    lines_total = TOTAL_SALES * 3.4
    for p in products:
        mean_qty = {'kg': 0.85, 'litro': 2.0, 'm': 6.0}.get(p.unit, 1.4)
        p._demand = lines_total * p._weight / total_w * mean_qty  # cantidad esperada en 6 meses
        initial = p._demand * rng.uniform(0.25, 0.45)
        weekly = p._demand / 26
        if p.unit in catalog.FRACTIONAL_UNITS:
            p.stock = Decimal(initial).quantize(Q3)
            p.min_stock = Decimal(max(weekly, 1)).quantize(Q3)
        else:
            p.stock = Decimal(math.ceil(initial))
            p.min_stock = Decimal(max(2, math.ceil(weekly)))
    created = Product.objects.bulk_create(products)
    for p, src in zip(created, products):
        p._cat, p._weight, p._demand = src._cat, src._weight, src._demand
    # 50 productos "históricos": rotación baja, se venden al principio y se desactivan en el día 120
    low = sorted(created, key=lambda p: p._weight)[:150]
    historic = set(p.id for p in rng.sample(low, 50))
    return created, historic


def build_price_lists_and_promos(rng, products, categories, day0):
    mayorista = PriceList.objects.create(name='Mayorista')
    gastronomico = PriceList.objects.create(name='Comercios / Gastronómico')
    rows = []
    for p in rng.sample(products, 260):
        rows.append(ProductPrice(product=p, price_list=mayorista, price=money(p.price * Decimal('0.88'))))
    for p in rng.sample([p for p in products if p._cat in ('ALM', 'BEB', 'FIA', 'CAR', 'VER', 'PAN', 'LIM')], 160):
        rows.append(ProductPrice(product=p, price_list=gastronomico, price=money(p.price * Decimal('0.92'))))
    ProductPrice.objects.bulk_create(rows)

    start, end = day0, dj_tz.localdate() + timedelta(days=400)
    golosinas = [p for p in products if p._cat == 'GOL' and p.unit == 'unidad']
    promos = [
        Promotion.objects.create(name='2x1 Alfajores', promo_type='FIXED_QTY', fixed_qty=2,
                                 fixed_price=money(golosinas[0].price), start_date=start, end_date=end),
        Promotion.objects.create(name='3x2 Gaseosas', promo_type='FIXED_QTY', fixed_qty=3,
                                 fixed_price=money([p for p in products if p._cat == 'BEB'][0].price * 2),
                                 start_date=start, end_date=end),
        Promotion.objects.create(name='Miércoles Lácteos -15%', promo_type='DAY_DISCOUNT', day_of_week=2,
                                 discount_percentage=Decimal('15'), start_date=start, end_date=end),
        Promotion.objects.create(name='Limpieza -10%', promo_type='PERCENT', discount_percentage=Decimal('10'),
                                 start_date=start, end_date=end),
    ]
    promos[0].products.set(golosinas[:4])
    promos[1].products.set([p for p in products if p._cat == 'BEB'][:3])
    promos[2].categories.add(categories['LAC'])
    promos[3].categories.add(categories['LIM'])
    return mayorista, gastronomico


def build_customers(rng, mayorista, gastronomico):
    customers = []
    for i in range(CUSTOMERS):
        if i < 120:
            kind, plist = 'minorista', None
            name = f'{rng.choice(catalog.FIRST_NAMES)} {rng.choice(catalog.LAST_NAMES)}'
            # Auditoría 12-11 §3: un Cajero solo fía a clientes con límite fijado (0 = solo Encargado/Admin)
            limit = Decimal(rng.choice([50000, 80000, 80000, 150000])) if i < 60 else Decimal('0')
        elif i < 170:
            kind, plist = 'mayorista', mayorista
            name = f'{rng.choice(catalog.LAST_NAMES)} Hnos. (mayorista)'
            limit = Decimal(rng.choice([300000, 500000, 800000]))
        else:
            kind, plist = 'comercio', gastronomico
            name = f'{rng.choice(catalog.BUSINESS_NAMES)} {rng.choice(catalog.LAST_NAMES)}'
            limit = Decimal(rng.choice([500000, 1000000, 1500000]))
        c = Customer(full_name=f'{name} #{i + 1}', dni_cuit=str(20000000 + i * 7919), phone=f'11{rng.randint(40000000, 69999999)}',
                     price_list=plist, limite_credito=limit)
        c._kind = kind
        c._fiado = i < 60 or i >= 120  # cuenta corriente activa
        customers.append(c)
    created = Customer.objects.bulk_create(customers)
    for c, src in zip(created, customers):
        c._kind, c._fiado = src._kind, src._fiado
    return created


# --------------------------------------------------------------------------------------------
# Operación diaria
# --------------------------------------------------------------------------------------------

class Sim:
    def __init__(self, rng, users, products, historic, customers, suppliers, day0):
        self.rng = rng
        self.users = users
        self.products = products
        self.by_id = {p.id: p for p in products}
        self.historic = historic
        self.deactivated = False
        self.customers = customers
        self.fiado_customers = [c for c in customers if c._fiado]
        self.suppliers = list(suppliers.values())
        self.day0 = day0
        self.clients = {u.username: Client() for role in users.values() for u in role}
        self.methods = {m.name: m for m in PaymentMethod.objects.all()}
        self.digital = [self.methods['Transferencia'], self.methods['Mercado Pago'], self.methods['Débito/Crédito']]
        self.reservations = []
        self.sales_done = 0
        self.forced_adjust_sales = 0
        self.burst_sizes = []
        self.burst_status = Counter()
        self.next_float = FLOAT
        self.mix = Counter()
        self._rebuild_weights()

    def _rebuild_weights(self):
        pool = [p for p in self.products if not (self.deactivated and p.id in self.historic)]
        self.pool = pool
        self.cum = []
        acc = 0
        for p in pool:
            # Los históricos rotan un poco más mientras existen, para que tengan ventas en el BI
            acc += p._weight * (4 if p.id in self.historic else 1)
            self.cum.append(acc)

    def client(self, user):
        return self.clients[user.username]

    def login_all(self):
        # Las sesiones vencen a las 2 semanas del reloj simulado: se renuevan cada turno
        for role in self.users.values():
            for u in role:
                self.clients[u.username].force_login(u)

    def pick_product(self):
        r = self.rng.random() * self.cum[-1]
        lo, hi = 0, len(self.cum) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if self.cum[mid] < r:
                lo = mid + 1
            else:
                hi = mid
        return self.pool[lo]

    def qty_for(self, p):
        rng = self.rng
        if p.unit == 'kg':
            hi = 3.5 if p._cat == 'CAR' else (2.5 if p._cat == 'VER' else 1.2)
            return Decimal(str(round(rng.uniform(0.12, hi), 3)))
        if p.unit in ('litro', 'lt'):
            return Decimal(str(round(rng.uniform(0.5, 5), 3)))
        if p.unit == 'm':
            return Decimal(str(round(rng.uniform(1, 25) * 2) / 2))
        r = rng.random()
        return Decimal(1 if r < 0.68 else (2 if r < 0.88 else rng.randint(3, 6)))

    def build_cart(self, forced):
        n = min(9, max(1, int(self.rng.expovariate(1 / 3.0)) + 1))
        lines = {}
        for _ in range(n):
            p = self.pick_product()
            lines[p.id] = (p, self.qty_for(p))
        if forced:
            # SPEC-INV-02: la venta supera el stock teórico (fraccionado en el momento / mercadería sin fichar)
            low = list(Product.objects.filter(active=True, stock__lt=4).values_list('id', 'stock')[:300])
            if low:
                pid, stock = self.rng.choice(low)
                p = self.by_id[pid]
            else:
                p = self.pick_product()
                stock = Product.objects.values_list('stock', flat=True).get(pk=p.id)
            extra = self.qty_for(p) if p.unit in catalog.FRACTIONAL_UNITS else Decimal(self.rng.randint(1, 3))
            lines[p.id] = (p, (max(stock, Decimal('0')) + extra).quantize(Q3 if p.unit in catalog.FRACTIONAL_UNITS else Decimal('1')))
        return [{'id': p.id, 'name': p.name, 'qty': str(q), 'weight': str(q) if p.unit in catalog.FRACTIONAL_UNITS else None}
                for p, q in lines.values()]

    def server_total(self, cart, customer, discount, surcharge, points):
        """Total con la misma lógica de precios del servidor (lista del cliente + promociones)."""
        today = dj_tz.localdate()
        promos = load_active_promotions(today)
        price_list = customer.price_list_id if customer else None
        total = Decimal('0')
        for item in cart:
            p = self.by_id[item['id']]
            qty = Decimal(item['qty']).quantize(Q3)
            total += price_line(p, qty, _price_for_product(p, price_list), promos, today)[1]
        return (total - Decimal(discount).quantize(Q2, rounding=ROUND_HALF_UP) - Decimal(points)
                + Decimal(surcharge).quantize(Q2, rounding=ROUND_HALF_UP)).quantize(Q2)

    def sale_payload(self, forced, allow_reserve=True):
        rng = self.rng
        cart = self.build_cart(forced)
        customer = None
        if rng.random() < 0.28:
            customer = rng.choice(self.fiado_customers if rng.random() < 0.6 else self.customers)
        discount = surcharge = Decimal('0')
        points = 0
        data = {'cart': cart, 'customer_id': customer.id if customer else None, 'status': Sale.STATUS_COMPLETED}
        r = rng.random()
        if allow_reserve and r < 0.03:
            kind = 'reserva'
            total = self.server_total(cart, customer, discount, surcharge, points)
            data['status'] = Sale.STATUS_RESERVED
            sena = money(total * Decimal(str(rng.choice([0, 0.2, 0.3, 0.5]))))
            data['payments'] = [{'method_id': self.methods['Efectivo'].id, 'amount': str(sena)}] if sena > 0 else None
        elif customer and customer._fiado and r < 0.13:
            kind = 'cuenta_corriente'
            total = self.server_total(cart, customer, discount, surcharge, points)
            if rng.random() < 0.4 and total > 2:
                cash = money(total * Decimal('0.3'))
                data['payments'] = [{'method_id': self.methods['Efectivo'].id, 'amount': str(cash)},
                                    {'method_id': self.methods['Cuenta Corriente'].id, 'amount': str(total - cash)}]
                kind = 'cuenta_corriente_parcial'
            else:
                data['payment_method_id'] = self.methods['Cuenta Corriente'].id
        elif r < 0.23:
            kind = 'mixta'
            if rng.random() < 0.3:
                discount = money(rng.uniform(100, 600))
            total = self.server_total(cart, customer, discount, surcharge, points)
            if total <= Decimal('1.00'):
                data['payment_method_id'] = self.methods['Efectivo'].id
            else:
                digital = money(total * Decimal(str(rng.uniform(0.3, 0.7))))
                data['payments'] = [{'method_id': self.methods['Efectivo'].id, 'amount': str(total - digital)},
                                    {'method_id': rng.choice(self.digital).id, 'amount': str(digital), 'reference': f'OP{rng.randint(10000, 99999)}'}]
        elif r < 0.45:
            kind = 'digital'
            method = rng.choice(self.digital)
            if method.name == 'Débito/Crédito' and rng.random() < 0.3:
                surcharge = money(rng.uniform(200, 900))
            data['payment_method_id'] = method.id
        else:
            kind = 'efectivo'
            if rng.random() < 0.04:
                discount = money(rng.uniform(50, 300))
            data['payment_method_id'] = self.methods['Efectivo'].id
        if customer and rng.random() < 0.02 and kind in ('efectivo', 'digital'):
            pts = Customer.objects.values_list('points', flat=True).get(pk=customer.id)
            if pts >= 100:
                points = rng.randint(50, min(pts, 300))
        data['discount_amount'] = str(discount)
        data['surcharge_amount'] = str(surcharge)
        data['points_redeemed'] = points
        self.mix[kind] += 1
        return data

    # --- turno ---------------------------------------------------------------------------

    def run_turn(self, day, n_sales, burst_size):
        rng = self.rng
        self.login_all()
        cashier = self.users['cashier'][day % len(self.users['cashier'])]
        cashier2 = self.users['cashier'][(day + 3) % len(self.users['cashier'])]
        manager = self.users['manager'][day % 2]
        admin = self.users['admin'][0]

        clock.t = at(self.day0, day, 7, 45)
        self.purchase_orders_for_day(day, admin)

        clock.t = at(self.day0, day, 8, 0)
        request(self.client(cashier), 'apertura_caja', 'POST', '/finance/open/', {'amount': str(self.next_float)})
        session = CashSession.get_active()

        # Horarios de las ventas del turno; la ráfaga offline toma un bloque contiguo
        seconds = sorted(rng.sample(range(8 * 3600 + 600, 20 * 3600 + 2700), n_sales))
        burst_from = rng.randint(0, n_sales - burst_size) if burst_size else -1
        events = []
        for i, s in enumerate(seconds):
            events.append((s, 'sale', i))
        if burst_size:
            events.append((seconds[burst_from + burst_size - 1] + 120, 'burst', burst_from))
        events.append((14 * 3600 + rng.randint(0, 1800), 'relief', None))
        if rng.random() < 0.3:
            events.append((rng.randint(9 * 3600, 19 * 3600), 'expense', None))
        for _ in range(rng.randint(0, 3)):
            events.append((rng.randint(9 * 3600, 20 * 3600), 'customer_payment', None))
        events.append((rng.randint(9 * 3600, 12 * 3600), 'reservations', None))
        events.sort(key=lambda e: e[0])

        burst_entries = []
        for s, kind, idx in events:
            clock.t = at(self.day0, day, 0) + timedelta(seconds=s)
            if kind == 'sale':
                forced = rng.random() < FORCED_ADJUST_RATE
                if burst_size and burst_from <= idx < burst_from + burst_size:
                    payload = self.sale_payload(forced, allow_reserve=False)
                    burst_entries.append({
                        'client_uuid': str(uuid.UUID(int=rng.getrandbits(128), version=4)),
                        'items': payload['cart'], 'customer_id': payload['customer_id'],
                        'payment_method_id': payload.get('payment_method_id'), 'payments': payload.get('payments'),
                        'status': payload['status'], 'discount_amount': payload['discount_amount'],
                        'surcharge_amount': payload['surcharge_amount'], 'points_redeemed': payload['points_redeemed'],
                        'created_at': clock.t.isoformat(),
                    })
                    self.forced_adjust_sales += forced
                    continue
                payload = self.sale_payload(forced)
                seller = cashier if rng.random() < 0.7 else cashier2
                post = {
                    'cart_data': json.dumps(payload['cart']),
                    'customer_id': payload['customer_id'] or '',
                    'payment_method': payload.get('payment_method_id') or '',
                    'payments_data': json.dumps(payload['payments']) if payload.get('payments') else '',
                    'sale_status': payload['status'],
                    'discount_amount': payload['discount_amount'],
                    'surcharge_amount': payload['surcharge_amount'],
                    'points_redeemed': payload['points_redeemed'],
                    'client_uuid': str(uuid.UUID(int=rng.getrandbits(128), version=4)),
                }
                resp = request(self.client(seller), 'venta_pos', 'POST', '/pos/', post, ajax=True)
                body = resp.json() if resp['Content-Type'].startswith('application/json') else {}
                if body.get('ok'):
                    self.sales_done += 1
                    self.forced_adjust_sales += forced
                    if payload['status'] == Sale.STATUS_RESERVED:
                        self.reservations.append((body['sale_id'], day))
                    elif rng.random() < 0.006:
                        self.cancel_sale(manager, body['sale_id'], 'Error de carga del cajero')
            elif kind == 'burst':
                # Reintento de red: el equipo reenvía algunas ventas ya enviadas (idempotencia)
                dupes = rng.sample(burst_entries, max(1, len(burst_entries) // 20))
                payload = {'sales': burst_entries + dupes}
                resp = request(self.client(cashier), 'sync_rafaga', 'POST', '/api/sales/sync/', json_body=payload)
                if resp.status_code == 200:
                    for r in resp.json()['results']:
                        self.burst_status[r['status']] += 1
                        if r['status'] == 'created':
                            self.sales_done += 1
                        elif r['status'] == 'error':
                            stats.error('sync_venta', r.get('error'))
                self.burst_sizes.append(len(burst_entries))
            elif kind == 'relief':
                exp = compute_expected(CashSession.objects.get(pk=session.pk))
                avail = exp['expected_cash'] - self.next_float
                if avail > 150000:
                    amount = money(avail * Decimal(str(rng.uniform(0.5, 0.8))))
                    request(self.client(manager), 'alivio_caja', 'POST', '/finance/relief/',
                            {'amount': str(amount), 'description': 'Alivio de mediodía'})
            elif kind == 'expense':
                request(self.client(manager), 'gasto_caja', 'POST', '/finance/expense/',
                        {'amount': str(money(rng.uniform(1500, 15000))),
                         'description': rng.choice(['Flete', 'Artículos de limpieza', 'Viáticos', 'Hielo', 'Bolsas'])})
            elif kind == 'customer_payment':
                debtor = Customer.objects.filter(balance__gt=1000).order_by('?').first()
                if debtor:
                    amount = money(debtor.balance * Decimal(str(rng.choice([0.3, 0.5, 0.75, 1]))))
                    method = self.methods['Efectivo'] if rng.random() < 0.6 else self.methods['Transferencia']
                    request(self.client(cashier), 'cobro_cuenta_corriente', 'POST', f'/customers/{debtor.id}/payment/',
                            {'amount': str(amount), 'payment_method': method.id, 'notes': 'Entrega parcial'})
            elif kind == 'reservations':
                self.process_reservations(day, cashier, manager)

        # Pago de OC chicas desde Caja Chica durante el turno (SPEC-FIN-22 §22.3)
        clock.t = at(self.day0, day, 20, 50)
        for order in PurchaseOrder.objects.filter(status='RECEIVED', total_amount__lt=90000).order_by('?')[:rng.randint(0, 1)]:
            request(self.client(admin), 'pago_oc_caja_chica', 'POST', f'/products/purchase-orders/{order.id}/status/',
                    {'status': 'PAID', 'source': 'CAJA_CHICA'})

        # Cierre ciego: el cajero cuenta; a veces hay diferencias
        clock.t = at(self.day0, day, 21, 0)
        request(self.client(cashier), 'cierre_form', 'GET', '/finance/close/')
        exp = compute_expected(CashSession.objects.get(pk=session.pk))
        declared = exp['expected_cash']
        if rng.random() < 0.12:
            declared = max(Decimal('0'), declared + money(rng.uniform(-2500, 1500)))
        next_float = min(FLOAT, declared)
        request(self.client(cashier), 'cierre_caja', 'POST', '/finance/close/', {
            'declared_cash': str(declared), 'declared_digital': str(exp['expected_digital']),
            'next_shift_float': str(next_float), 'notes': '',
        })
        self.next_float = next_float
        self.treasury_for_day(day, admin)
        if day == 120 and not self.deactivated:
            clock.t = at(self.day0, day, 22, 30)
            for pid in sorted(self.historic):
                request(self.client(admin), 'desactivar_producto', 'POST', f'/products/{pid}/delete/')
            self.deactivated = True
            self._rebuild_weights()

    def cancel_sale(self, manager, sale_id, reason):
        request(self.client(manager), 'anulacion_venta', 'POST', f'/pos/{sale_id}/cancel/', {'reason': reason})

    def process_reservations(self, day, cashier, manager):
        pending = []
        for sale_id, created_day in self.reservations:
            if created_day >= day:
                pending.append((sale_id, created_day))
                continue
            r = self.rng.random()
            if r < 0.6:
                sale = Sale.objects.get(pk=sale_id)
                due = sale.balance_due
                if due > 0:
                    request(self.client(cashier), 'entrega_apartado', 'POST', f'/pos/reservations/{sale_id}/complete/',
                            {'payments_data': json.dumps([{'method_id': self.methods['Efectivo'].id, 'amount': str(due)}])})
                    continue
            elif r < 0.68:
                self.cancel_sale(manager, sale_id, 'El cliente no retiró el pedido')
                continue
            if day - created_day < 20:
                pending.append((sale_id, created_day))
        self.reservations = pending

    def purchase_orders_for_day(self, day, admin):
        """~300 OC en 180 días: recepción real (CPP + deuda) con cantidades enteras y fraccionarias."""
        rng = self.rng
        n = self.oc_plan[day]
        for _ in range(n):
            supplier = rng.choice(self.suppliers)
            candidates = [p for p in self.pool if p.supplier_id == supplier.id]
            if not candidates:
                continue
            stocks = dict(Product.objects.filter(id__in=[p.id for p in candidates]).values_list('id', 'stock'))
            candidates.sort(key=lambda p: float(stocks[p.id]) / max(p._demand, 0.001))
            chosen = candidates[:rng.randint(4, 10)]
            order = PurchaseOrder.objects.create(supplier=supplier, status='ORDERED', notes='OC generada por SPEC-STRESS-24')
            inflation = Decimal(str(1 + 0.025 * day / 30))  # ~2.5% mensual
            details = []
            for p in chosen:
                qty = p._demand / 180 * rng.uniform(18, 35)
                if p.unit in catalog.FRACTIONAL_UNITS:
                    qty = Decimal(str(round(max(qty, 1.0), 3)))
                else:
                    qty = Decimal(max(1, math.ceil(qty)))
                base_cost = Product.objects.values_list('cost_price', flat=True).get(pk=p.id)
                cost = money(base_cost * inflation / Decimal(str(1 + 0.025 * max(day - 15, 0) / 30)) * Decimal(str(rng.uniform(0.95, 1.08))))
                details.append(PurchaseOrderDetail(order=order, product=p, quantity=qty, estimated_cost=max(cost, Decimal('1'))))
            PurchaseOrderDetail.objects.bulk_create(details)
            request(self.client(admin), 'recepcion_oc', 'POST', f'/products/purchase-orders/{order.id}/status/',
                    {'status': 'RECEIVED', 'due_date': (clock.t.date() + timedelta(days=rng.choice([15, 30, 45]))).isoformat()})
            self.oc_count += 1

    def treasury_for_day(self, day, admin):
        """Caja Grande: pagos a proveedores, sueldos, gastos fijos y retiros del dueño."""
        rng = self.rng
        c = self.client(admin)
        d = (self.day0 + timedelta(days=day))
        clock.t = at(self.day0, day, 21, 30)
        if day == 0:
            request(c, 'tesoreria_movimiento', 'POST', '/finance/treasury/movement/',
                    {'category': 'CAPITAL_IN', 'channel': 'CASH', 'amount': '3000000', 'description': 'Aporte inicial'})
            request(c, 'tesoreria_movimiento', 'POST', '/finance/treasury/movement/',
                    {'category': 'CAPITAL_IN', 'channel': 'DIGITAL', 'amount': '5000000', 'description': 'Saldo bancario inicial'})
        # Órdenes recibidas: parte se paga completa desde Caja Grande
        for order in PurchaseOrder.objects.filter(status='RECEIVED').order_by('?')[:rng.randint(0, 2)]:
            source = rng.choice(['CAJA_GRANDE_DIGITAL', 'CAJA_GRANDE_DIGITAL', 'CAJA_GRANDE_EFECTIVO'])
            request(c, 'pago_oc_caja_grande', 'POST', f'/products/purchase-orders/{order.id}/status/',
                    {'status': 'PAID', 'source': source})
        if d.weekday() == 4:  # viernes: pagos parciales a cuenta corriente de proveedores
            for sup in Supplier.objects.filter(balance__gt=50000).order_by('?')[:3]:
                request(c, 'pago_proveedor_parcial', 'POST', '/finance/treasury/supplier-payment/', {
                    'supplier': sup.id, 'amount': str(money(sup.balance * Decimal(str(rng.uniform(0.3, 0.7))))),
                    'source': rng.choice(['CAJA_GRANDE_DIGITAL', 'CAJA_GRANDE_EFECTIVO']), 'notes': 'Pago a cuenta',
                })
        monthly = []
        if d.day == 1:
            monthly += [('PAYROLL', 'CASH', 3600000, 'Sueldos del mes'), ('FIXED_EXPENSE', 'DIGITAL', 650000, 'Alquiler'),
                        ('FIXED_EXPENSE', 'DIGITAL', 180000, 'Luz, gas e internet'), ('OWNER_DRAW', 'CASH', 400000, 'Retiro del dueño')]
        if d.day == 15:
            monthly += [('PAYROLL', 'CASH', 900000, 'Adelantos de quincena'), ('ADMIN_EXPENSE', 'DIGITAL', 95000, 'Contador y sistema'),
                        ('FIXED_EXPENSE', 'DIGITAL', 120000, 'Ingresos Brutos / Monotributo')]
        for category, channel, amount, desc in monthly:
            request(c, 'tesoreria_movimiento', 'POST', '/finance/treasury/movement/',
                    {'category': category, 'channel': channel, 'amount': str(amount), 'description': desc})


def plan_sales(rng):
    """10.000 ventas en 180 turnos: más los sábados, ráfagas offline de 50-100 en ~20% de los turnos."""
    weights = [1.0 + (0.45 if (i % 7) == 5 else 0.0) + (-0.25 if (i % 7) == 6 else 0.0) + rng.uniform(-0.15, 0.15)
               for i in range(TURNS)]
    total_w = sum(weights)
    counts = [int(TOTAL_SALES * w / total_w) for w in weights]
    for i in rng.sample(range(TURNS), TOTAL_SALES - sum(counts)):
        counts[i] += 1
    bursts = [0] * TURNS
    for i in rng.sample(range(TURNS), 36):
        bursts[i] = min(counts[i] - 5, rng.randint(50, 100))
    oc = [0] * TURNS
    for _ in range(PURCHASE_ORDERS):
        oc[rng.randrange(TURNS)] += 1
    return counts, bursts, oc


def main():
    global TZ
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    parser.add_argument('--days', type=int, default=TURNS, help='Turnos a simular (pruebas rápidas)')
    args = parser.parse_args()

    TZ = dj_tz.get_current_timezone()
    db = settings.DATABASES['default']
    print(f"Base efímera: {db['ENGINE']} {db.get('NAME')}")
    rng = random.Random(SEED)
    real_today = _real_now().astimezone(TZ).date()
    day0 = real_today - timedelta(days=TURNS + 1)

    t_start = time.perf_counter()
    users, suppliers, categories = bootstrap(rng, day0)
    products, historic = build_catalog(rng, suppliers, categories)
    mayorista, gastronomico = build_price_lists_and_promos(rng, products, categories, day0)
    customers = build_customers(rng, mayorista, gastronomico)
    counts, bursts, oc_plan = plan_sales(rng)

    sim = Sim(rng, users, products, historic, customers, suppliers, day0)
    sim.oc_plan = oc_plan
    sim.oc_count = 0
    for day in range(args.days):
        t0 = time.perf_counter()
        sim.run_turn(day, counts[day], bursts[day])
        if day % 10 == 0 or day == args.days - 1:
            print(f"día {day + 1:3d}/{args.days}  ventas {sim.sales_done:6d}  OC {sim.oc_count:3d}  "
                  f"errores {sum(stats.errors.values()):4d}  ({time.perf_counter() - t0:.1f}s el turno)", flush=True)
    clock.t = None
    elapsed = time.perf_counter() - t_start

    adjusted_sales = (InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN')
                      .values('reference').distinct().count())
    sales_total = Sale.objects.count()
    result = {
        'engine': db['ENGINE'], 'seconds': round(elapsed, 1), 'days': args.days,
        'counts': {
            'usuarios': User.objects.count(), 'proveedores': Supplier.objects.count(),
            'categorias': Category.objects.count(), 'productos': Product.objects.count(),
            'productos_activos': Product.objects.filter(active=True).count(),
            'productos_pesables_plu': Product.objects.filter(plu__isnull=False).count(),
            'productos_fraccionables': Product.objects.filter(unit__in=catalog.FRACTIONAL_UNITS).count(),
            'productos_con_vencimiento': Product.objects.filter(expiry_date__isnull=False).count(),
            'productos_bajo_minimo': sum(1 for s, m in Product.objects.filter(active=True).values_list('stock', 'min_stock') if s <= m),
            'clientes': Customer.objects.count(), 'precios_por_lista': ProductPrice.objects.count(),
            'ordenes_compra': PurchaseOrder.objects.count(),
            'ordenes_compra_por_estado': dict(Counter(PurchaseOrder.objects.values_list('status', flat=True))),
            'ventas': sales_total,
            'ventas_por_estado': dict(Counter(Sale.objects.values_list('status', flat=True))),
            'turnos_caja': CashSession.objects.count(),
            'turnos_abiertos': CashSession.objects.filter(is_open=True).count(),
            'movimientos_inventario': dict(Counter(InventoryMovement.objects.values_list('movement_type', flat=True))),
            'ventas_con_auto_ajuste': adjusted_sales,
            'ventas_con_auto_ajuste_pct': round(adjusted_sales * 100 / max(sales_total, 1), 1),
            'movimientos_tesoreria': dict(Counter(TreasuryMovement.objects.values_list('category', flat=True))),
        },
        'mezcla_ventas': dict(sim.mix),
        'rafagas_offline': {'cantidad': len(sim.burst_sizes), 'min': min(sim.burst_sizes or [0]),
                            'max': max(sim.burst_sizes or [0]), 'resultados': dict(sim.burst_status)},
        'operaciones_ok': dict(stats.ok),
        'operaciones_error': dict(stats.errors),
        'errores_ejemplo': dict(stats.error_samples),
        'tiempo_medio_ms_generador': {k: round(sum(v) / len(v) * 1000, 1) for k, v in stats.timings.items()},
    }
    if db['ENGINE'].endswith('sqlite3'):
        result['db_size_mb'] = round(Path(db['NAME']).stat().st_size / 1e6, 1)
    else:
        with connection.cursor() as cur:
            cur.execute('SELECT pg_database_size(current_database())')
            result['db_size_mb'] = round(cur.fetchone()[0] / 1e6, 1)
    Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


if __name__ == '__main__':
    main()
