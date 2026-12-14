"""
SPEC-37 §5: motor de promociones. Una sola cuenta para la venta (online y offline), la vista previa del
formulario y la lista de "Promos y descuentos" del cobro. Es una función pura: no consulta la base.

La copia en JS (static/js/pos-pricing.js, priceSale) tiene que dar el mismo total al centavo
(sales/tests_pricing_parity.py las compara con Node). Si se cambia una, se cambia la otra.

Orden (§5.2):
 1. Precio especial: reemplaza el precio de lista (o de la lista del cliente) si es menor.
 2. Por cantidad: combos, packs "N por $X", N×M y 2da unidad. Si compiten por el mismo producto, el que
    más ahorra. Las unidades que no completan un pack o combo siguen al paso 3.
 3. Porcentajes (%, día, horario, grupo, cupón): en cascada, en orden de alta. Las no combinables se
    aplican solas si ahorran más que la suma de las combinables.
 4. Por monto de compra y por medio de pago: sobre el subtotal ya descontado, repartido entre las líneas.
 5. (Fuera del motor) canje de puntos, descuento manual y recargo.

Redondeo: mitad para arriba, a centavos. Sin pack ni combo, el precio unitario se redondea y el
subtotal es unitario × cantidad (como siempre); con pack o combo el subtotal es exacto.
El tope por venta se aplica al final de cada paso: se le devuelve a cada línea la parte que se pasa.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal

MONEY = Decimal('0.01')
ZERO = Decimal('0')
HUNDRED = Decimal('100')

PERCENT_TYPES = ('PERCENT', 'DAY_DISCOUNT', 'HAPPY_HOUR', 'GROUP', 'COUPON')
PACK_TYPES = ('FIXED_QTY', 'NXM', 'SECOND_UNIT')
ORDER_TYPES = ('CART_TOTAL', 'PAYMENT_METHOD')
LINE_TYPES = ('SPECIAL_PRICE',) + PACK_TYPES + PERCENT_TYPES

REASON_NOT_CURRENT = 'no está vigente en este momento'
REASON_PAYMENT = 'se quitó: no se está pagando con el medio de la promo'
REASON_PROOF = 'falta el dato de respaldo'
REASON_NOT_APPLICABLE = 'no aplica a esta venta'


def money(value):
    return Decimal(value).quantize(MONEY, rounding=ROUND_HALF_UP)


def split_cents(amount, weights):
    """
    Reparte `amount` (centavos, Decimal) según `weights` (Decimal >= 0), al centavo: cada parte se
    redondea mitad para arriba y la última se lleva la diferencia. Igual que splitCents en JS.
    """
    cents = int((amount * 100).to_integral_value())
    scaled = [int((w * 100).to_integral_value()) for w in weights]
    total = sum(scaled)
    shares = [0] * len(weights)
    if total <= 0 or cents == 0:
        return [ZERO.quantize(MONEY)] * len(weights)
    last = max(i for i, w in enumerate(scaled) if w > 0)
    remaining = cents
    for i, w in enumerate(scaled):
        if w <= 0:
            continue
        if i == last:
            shares[i] = remaining
        else:
            share = _div_round(cents * w, total)
            shares[i] = share
            remaining -= share
    return [Decimal(s) / 100 for s in shares]


def _div_round(a, b):
    """a / b (enteros, b > 0) redondeado mitad para arriba (lejos del cero)."""
    q, r = divmod(abs(a), b)
    if 2 * r >= b:
        q += 1
    return q if a >= 0 else -q


@dataclass
class CartLine:
    key: object
    product_id: int
    category_id: object
    fractional: bool
    qty: Decimal
    list_price: Decimal


@dataclass
class SaleContext:
    when: datetime
    # [(method_id, monto o None)]; un solo medio (o sin montos) = toda la venta con ese medio
    payments: list = field(default_factory=list)
    chosen: dict = field(default_factory=dict)        # {promo_id: dato de respaldo}
    coupons: set = field(default_factory=set)         # códigos en mayúsculas
    customer_group: str = ''
    removed: set = field(default_factory=set)         # automáticas quitadas (pos.promo_quitar)
    adjust: Decimal = ZERO                            # −descuento −puntos +recargo (para el pago mixto)


@dataclass
class PromoSpec:
    id: int
    name: str
    type: str
    mode: str = 'AUTO'
    combinable: bool = True
    all: bool = False
    product_ids: frozenset = frozenset()
    category_ids: frozenset = frozenset()
    excluded_ids: frozenset = frozenset()
    percent: Decimal = ZERO
    qty: int = 0
    pay: int = 0
    price: Decimal = ZERO
    day: object = None
    weekdays: tuple = ()
    start_time: object = None
    end_time: object = None
    start: object = None
    end: object = None
    method_id: object = None
    coupon: str = ''
    group: str = ''
    requires_proof: bool = False
    only_group: bool = False
    min_total: Decimal = ZERO
    cap: object = None
    combo: tuple = ()               # ((product_id, cantidad), ...)

    def targets(self, line):
        if line.product_id in self.excluded_ids:
            return False
        if self.all or line.product_id in self.product_ids:
            return True
        return line.category_id is not None and line.category_id in self.category_ids


def spec_from_model(promo, fallback_id=None):
    """
    PromoSpec de un Promotion cargado con loader.load_promotions (relaciones precargadas). Acepta objetos
    con solo los campos de antes de la SPEC-37 (pruebas y stress): lo que falta toma el valor neutro.
    """
    get = lambda name, default=None: getattr(promo, name, default)  # noqa: E731
    cap = get('max_discount')
    return PromoSpec(
        id=get('id') or fallback_id, name=get('name', '') or '', type=promo.promo_type, mode=get('mode', 'AUTO'),
        combinable=get('combinable', True), all=get('applies_to_all', False),
        product_ids=frozenset(get('target_product_ids', ())), category_ids=frozenset(get('target_category_ids', ())),
        excluded_ids=frozenset(get('excluded_ids', ())),
        percent=Decimal(get('discount_percentage') or 0), qty=int(get('fixed_qty') or 0), pay=int(get('pay_qty') or 0),
        price=Decimal(get('fixed_price') or 0), day=get('day_of_week'), weekdays=tuple(get('weekdays') or ()),
        start_time=get('start_time'), end_time=get('end_time'), start=get('start_date'), end=get('end_date'),
        method_id=get('payment_method_id'), coupon=(get('coupon_code') or '').upper(), group=get('group_name', '') or '',
        requires_proof=get('requires_proof', False), only_group=get('only_group_customers', False),
        min_total=Decimal(get('min_total') or 0), cap=Decimal(cap) if cap is not None else None,
        combo=tuple(get('combo_spec', ())),
    )


def spec_to_json(spec):
    """Para el POS (static/js/pos-pricing.js). Importes como texto: se calculan sin coma flotante."""
    return {
        'id': spec.id, 'name': spec.name, 'type': spec.type, 'mode': spec.mode, 'combinable': spec.combinable,
        'all': spec.all, 'product_ids': sorted(spec.product_ids), 'category_ids': sorted(spec.category_ids),
        'excluded_ids': sorted(spec.excluded_ids), 'discount': str(spec.percent), 'fixed_qty': spec.qty,
        'pay_qty': spec.pay, 'fixed_price': str(spec.price), 'day': spec.day, 'weekdays': list(spec.weekdays),
        'start_time': spec.start_time.strftime('%H:%M:%S') if spec.start_time else None,
        'end_time': spec.end_time.strftime('%H:%M:%S') if spec.end_time else None,
        'start': spec.start.isoformat() if spec.start else None, 'end': spec.end.isoformat() if spec.end else None,
        'method_id': spec.method_id, 'coupon': spec.coupon, 'group': spec.group,
        'requires_proof': spec.requires_proof, 'only_group': spec.only_group, 'min_total': str(spec.min_total),
        'cap': str(spec.cap) if spec.cap is not None else None,
        'combo': [[pid, qty] for pid, qty in spec.combo],
    }


# ---------------------------------------------------------------- vigencia y activación

def is_current(spec, when):
    """Fecha, días de la semana, día (DAY_DISCOUNT) y horario."""
    day = when.date() if isinstance(when, datetime) else when
    if spec.start and day < spec.start:
        return False
    if spec.end and day > spec.end:
        return False
    weekday = day.weekday()
    if spec.weekdays and weekday not in spec.weekdays:
        return False
    if spec.type == 'DAY_DISCOUNT' and (spec.day is None or int(spec.day) != weekday):
        return False
    if spec.start_time and spec.end_time:
        moment = when.time() if isinstance(when, datetime) else time(12)
        if not (spec.start_time <= moment < spec.end_time):
            return False
    return True


def _methods(ctx):
    return {method for method, _ in (ctx.payments or [])}


def _status(spec, ctx):
    """(activa, motivo). Motivo solo cuando el cajero la eligió y no se puede aplicar."""
    picked = spec.coupon in ctx.coupons if spec.type == 'COUPON' else spec.id in ctx.chosen
    if spec.type == 'COUPON' or spec.mode == 'CHOOSE':
        if not picked:
            return False, None
    elif spec.id in ctx.removed:
        return False, None
    reason = None
    if not is_current(spec, ctx.when):
        reason = REASON_NOT_CURRENT
    elif spec.type == 'PAYMENT_METHOD' and spec.method_id not in _methods(ctx):
        reason = REASON_PAYMENT
    elif spec.only_group and spec.group.strip().lower() != (ctx.customer_group or '').strip().lower():
        reason = f'es solo para clientes del grupo {spec.group}'
    elif spec.requires_proof and spec.mode == 'CHOOSE' and not str(ctx.chosen.get(spec.id) or '').strip():
        reason = REASON_PROOF
    if reason:
        return False, (reason if picked else None)
    return True, None


# ---------------------------------------------------------------- precio de una línea

def _pack_for(spec, unit):
    """(tamaño, precio del pack) de un pack, N×M o 2da unidad, con el precio unitario ya ajustado."""
    if spec.type == 'FIXED_QTY':
        return spec.qty, spec.price
    if spec.type == 'NXM':
        return spec.qty, unit * spec.pay
    return 2, unit * (2 - spec.percent / HUNDRED)


def _evaluate_line(line, promos, combo=None):
    """
    Precio de una línea con un conjunto de promos de línea. `combo`: (promo, unidades, importe cobrado)
    si un combo tomó unidades de esta línea. Devuelve (subtotal, {promo_id: ahorro exacto}, unitario):
    el unitario es None con pack o combo (se calcula subtotal / cantidad).
    """
    qty = line.qty
    price = line.list_price
    contrib = {}
    special = None
    for spec in promos:
        if spec.type == 'SPECIAL_PRICE' and spec.price < price and (special is None or spec.price < special.price):
            special = spec
    if special:
        contrib[special.id] = (price - special.price) * qty
        price = special.price
    rest = qty
    fixed_part = ZERO
    packed = False
    if combo:
        combo_spec, units, charged = combo
        contrib[combo_spec.id] = units * price - charged
        rest = qty - units
        fixed_part = charged
        packed = True
    else:
        best = None
        for spec in promos:
            if spec.type not in PACK_TYPES:
                continue
            size, pack_price = _pack_for(spec, price)
            if size <= 0 or qty < size:
                continue
            packs = qty // size
            saving = packs * (size * price - pack_price)
            if saving > 0 and (best is None or saving > best[0]):
                best = (saving, spec, packs, size, pack_price)
        if best:
            saving, spec, packs, size, pack_price = best
            contrib[spec.id] = saving
            rest = qty - packs * size
            fixed_part = packs * pack_price
            packed = True
    for spec in promos:
        if spec.type in PERCENT_TYPES:
            cut = price * (spec.percent / HUNDRED)
            if rest > 0:
                contrib[spec.id] = contrib.get(spec.id, ZERO) + rest * cut
            price -= cut
    if packed:
        return money(fixed_part + rest * price), contrib, None
    unit = money(price)
    return money(unit * qty), contrib, unit


def _allocate(contrib, savings):
    """Reparte el ahorro de la línea (ya redondeado) entre sus promos: cada una a centavos, el resto a la última."""
    alloc = {pid: money(value) for pid, value in contrib.items() if value != 0}
    diff = savings - sum(alloc.values(), ZERO)
    if diff and alloc:
        last = list(alloc)[-1]
        alloc[last] += diff
    return {pid: amount for pid, amount in alloc.items() if amount != 0}


@dataclass
class LineResult:
    key: object
    qty: Decimal
    list_price: Decimal
    subtotal: Decimal = ZERO
    unit: object = None         # None: subtotal / cantidad (pack, combo, tope o descuento por venta)
    savings: Decimal = ZERO
    alloc: dict = field(default_factory=dict)
    exclusive: bool = False     # usó una promo no combinable


@dataclass
class SaleResult:
    lines: list
    total: Decimal
    savings: Decimal
    per_promo: dict
    names: dict
    dropped: dict
    available: list = field(default_factory=list)

    def applied(self):
        return [pid for pid, amount in self.per_promo.items() if amount > 0]


def _combos(lines, specs, base_price, pack_best):
    """Combos que se aplican: {índice de línea: (promo, unidades, importe cobrado)}."""
    first = {}
    for i, line in enumerate(lines):
        first.setdefault(line.product_id, i)
    candidates = []
    for spec in specs:
        if spec.type != 'COMBO' or not spec.combo:
            continue
        idx = [first.get(pid) for pid, _ in spec.combo]
        if any(i is None or lines[i].fractional for i in idx):
            continue
        n = min(lines[i].qty // need for i, (_, need) in zip(idx, spec.combo))
        if n < 1:
            continue
        gross = [n * need * base_price[i] for i, (_, need) in zip(idx, spec.combo)]
        saving = sum(gross, ZERO) - n * spec.price
        if saving <= 0:
            continue
        candidates.append((saving, spec, idx, n, gross))
    candidates.sort(key=lambda c: (-c[0], c[1].id))
    claimed = {}
    for saving, spec, idx, n, gross in candidates:
        if any(i in claimed for i in idx):
            continue
        if saving <= sum((pack_best.get(i, ZERO) for i in idx), ZERO):
            continue
        charged = split_cents(n * spec.price, gross)
        for i, (_, need), part in zip(idx, spec.combo, charged):
            claimed[i] = (spec, n * need, part)
    return claimed


def _price_lines(lines, active, ctx):
    line_specs = [s for s in active if s.type in LINE_TYPES]
    results = []
    # precio luego del precio especial combinable (para valorizar combos) y mejor pack por línea
    base_price, pack_best = {}, {}
    for i, line in enumerate(lines):
        mine = [s for s in line_specs if s.targets(line) and s.combinable]
        price = line.list_price
        for s in mine:
            if s.type == 'SPECIAL_PRICE' and s.price < price:
                price = s.price
        base_price[i] = price
        best = ZERO
        for s in mine:
            if s.type in PACK_TYPES:
                size, pack_price = _pack_for(s, price)
                if size > 0 and line.qty >= size:
                    best = max(best, (line.qty // size) * (size * price - pack_price))
        pack_best[i] = best
    claimed = _combos(lines, [s for s in active if s.type == 'COMBO'], base_price, pack_best)

    for i, line in enumerate(lines):
        mine = [s for s in line_specs if s.targets(line)]
        combo = claimed.get(i)
        if combo:
            options = [[s for s in mine if s.combinable and s.type not in PACK_TYPES]] if combo[0].combinable else [[]]
        else:
            options = [[s for s in mine if s.combinable]] + [[s] for s in mine if not s.combinable]
        best = None
        for option in options:
            subtotal, contrib, unit = _evaluate_line(line, option, combo)
            if best is None or subtotal < best[0]:
                best = (subtotal, contrib, unit, option)
        subtotal, contrib, unit, option = best
        full = money(line.list_price * line.qty)
        savings = full - subtotal
        result = LineResult(key=line.key, qty=line.qty, list_price=line.list_price, subtotal=subtotal,
                            savings=savings, alloc=_allocate(contrib, savings), unit=unit,
                            exclusive=bool(combo and not combo[0].combinable) or any(not s.combinable for s in option))
        results.append(result)
    return results


def _apply_caps(results, specs):
    for spec in specs:
        if spec.cap is None:
            continue
        holders = [r for r in results if r.alloc.get(spec.id)]
        total = sum((r.alloc[spec.id] for r in holders), ZERO)
        if total <= spec.cap:
            continue
        back = split_cents(total - spec.cap, [r.alloc[spec.id] for r in holders])
        for r, amount in zip(holders, back):
            r.alloc[spec.id] -= amount
            r.subtotal += amount
            r.savings -= amount
            r.unit = None


def _order_level(results, lines, active, ctx):
    for spec in [s for s in active if s.type == 'CART_TOTAL'] + [s for s in active if s.type == 'PAYMENT_METHOD']:
        eligible = [r for r, line in zip(results, lines)
                    if spec.targets(line) and r.subtotal > 0 and not r.exclusive and (spec.combinable or not r.alloc)]
        base = sum((r.subtotal for r in eligible), ZERO)
        if base <= 0:
            continue
        if spec.type == 'CART_TOTAL':
            if base < spec.min_total:
                continue
            reach = base
        else:
            amounts = [(m, a) for m, a in (ctx.payments or [])]
            if len(amounts) > 1 and all(a is not None for _, a in amounts):
                others = sum((Decimal(str(a)) for m, a in amounts if m != spec.method_id), ZERO)
                total_now = sum((r.subtotal for r in results), ZERO) + (ctx.adjust or ZERO)
                reach = max(ZERO, min(base, total_now - others))
            else:
                reach = base
        discount = money(reach * spec.percent / HUNDRED)
        if spec.cap is not None:
            discount = min(discount, spec.cap)
        discount = min(discount, base)
        if discount <= 0:
            continue
        for r, amount in zip(eligible, split_cents(discount, [r.subtotal for r in eligible])):
            if amount:
                r.subtotal -= amount
                r.savings += amount
                r.alloc[spec.id] = r.alloc.get(spec.id, ZERO) + amount
                r.unit = None
            if not spec.combinable:
                r.exclusive = True


def _compute(lines, specs, ctx):
    active, dropped = [], {}
    for spec in sorted(specs, key=lambda s: s.id):
        ok, reason = _status(spec, ctx)
        if ok:
            active.append(spec)
        elif reason:
            dropped[spec.id] = reason
    results = _price_lines(lines, active, ctx)
    _apply_caps(results, [s for s in active if s.type in LINE_TYPES or s.type == 'COMBO'])
    _order_level(results, lines, active, ctx)
    per_promo = {}
    for r in results:
        if r.subtotal < 0:
            r.subtotal, r.unit = ZERO, None
        if r.unit is None:
            r.unit = money(r.subtotal / r.qty) if r.qty else ZERO
        for pid, amount in r.alloc.items():
            per_promo[pid] = per_promo.get(pid, ZERO) + amount
    names = {s.id: s.name for s in specs}
    for spec in active:
        picked = spec.coupon in ctx.coupons if spec.type == 'COUPON' else spec.id in ctx.chosen
        if picked and (spec.mode == 'CHOOSE' or spec.type == 'COUPON'):
            if not per_promo.get(spec.id):
                dropped[spec.id] = REASON_NOT_APPLICABLE
    per_promo = {pid: amount for pid, amount in sorted(per_promo.items()) if amount}
    total = sum((r.subtotal for r in results), ZERO)
    savings = sum((r.savings for r in results), ZERO)
    return SaleResult(lines=results, total=total, savings=savings, per_promo=per_promo, names=names, dropped=dropped)


def price_sale(lines, specs, ctx, with_available=True):
    """
    Precio de la venta. `lines`: [CartLine]; `specs`: [PromoSpec] (vigentes en el día; la hora y el
    resto se evalúan acá). Devuelve SaleResult; con `with_available`, también las promos "Para elegir"
    que aplican a la venta y cuánto ahorra cada una (§4.1).
    """
    result = _compute(lines, specs, ctx)
    if with_available:
        for spec in sorted(specs, key=lambda s: s.id):
            if spec.mode != 'CHOOSE' or spec.type == 'COUPON' or spec.id in ctx.chosen:
                continue
            trial = SaleContext(when=ctx.when, payments=ctx.payments, chosen={**ctx.chosen, spec.id: 'x'},
                                coupons=ctx.coupons, customer_group=ctx.customer_group, removed=ctx.removed,
                                adjust=ctx.adjust)
            ok, _ = _status(spec, trial)
            if not ok:
                continue
            other = _compute(lines, specs, trial)
            saving = result.total - other.total
            if saving > 0:
                result.available.append({'id': spec.id, 'name': spec.name, 'saving': saving,
                                         'requires_proof': spec.requires_proof, 'type': spec.type})
    return result

