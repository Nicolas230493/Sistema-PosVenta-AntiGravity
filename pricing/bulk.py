"""
SPEC-34 (archivo SPEC_33_ACTUALIZACION_DE_PRECIOS.md): actualización de precios por categoría o por
producto, con vista previa, redondeo, motivo obligatorio y "deshacer lote".

Todo el cálculo vive acá (calcular_precio). La vista previa firma un token con lo que se vio; al
aplicar, el servidor recalcula desde cero con los % recibidos y no confía en precios del navegador.
"""
import hashlib
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation

from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

MONEY = Decimal('0.01')
PERCENT_MIN = Decimal('-90')
PERCENT_MAX = Decimal('500')
BIG_CHANGE = Decimal('50')

TARGETS = {'venta': 'Precio de venta', 'costo': 'Costo', 'ambos': 'Venta y costo'}
ROUNDINGS = {'centavos': 'Sin redondeo (centavos)', 'peso': 'Al peso', '10': 'A $10', '50': 'A $50', '100': 'A $100'}
_STEPS = {'peso': Decimal('1'), '10': Decimal('10'), '50': Decimal('50'), '100': Decimal('100')}
DIRECTIONS = {'arriba': 'Hacia arriba', 'cercano': 'Al más cercano'}

TOKEN_SALT = 'spec34.price-preview'
TOKEN_MAX_AGE = 12 * 3600

ALERT_TEXTS = {
    'loss': 'Precio menor o igual al costo: venderías a pérdida.',
    'big': 'Variación mayor al 50 %.',
    'promo': 'Tiene un pack, precio especial o combo vigente: la promo no cambia sola.',
    'price_list': 'Está en una lista de precios: la lista no cambia.',
    'blocked': 'El precio nuevo quedaría en $0 o negativo: no se puede aplicar.',
}
RED_ALERTS = {'loss', 'blocked'}


class PriceUpdateError(Exception):
    pass


class StalePrices(PriceUpdateError):
    """Algún producto cambió de precio o costo desde la vista previa."""

    def __init__(self, products):
        self.products = products
        super().__init__("Cambiaron desde la vista previa: " + ', '.join(products)
                         + ". Generá la vista previa de nuevo; no se aplicó ningún cambio.")


class RevertBlocked(PriceUpdateError):
    def __init__(self, products):
        self.products = products
        super().__init__("No se puede deshacer: estos productos tuvieron otro cambio de precio o costo "
                         "después del lote: " + ', '.join(products) + ". No se revirtió nada.")


# ---------------------------------------------------------------- Cálculo

def calcular_precio(actual, porcentaje, redondeo, direccion):
    """
    Precio nuevo a partir del actual guardado, redondeado una sola vez. Siempre Decimal.
    redondeo: 'centavos' | 'peso' | '10' | '50' | '100'; direccion: 'arriba' | 'cercano'.
    """
    actual, porcentaje = Decimal(actual), Decimal(porcentaje)
    bruto = actual * (Decimal(1) + porcentaje / Decimal(100))
    if redondeo == 'centavos':
        return bruto.quantize(MONEY, rounding=ROUND_HALF_UP)
    step = _STEPS.get(redondeo)
    if step is None:
        raise PriceUpdateError("Redondeo inválido.")
    if direccion not in DIRECTIONS:
        raise PriceUpdateError("Dirección de redondeo inválida.")
    mode = ROUND_CEILING if direccion == 'arriba' else ROUND_HALF_UP
    return ((bruto / step).quantize(Decimal(1), rounding=mode) * step).quantize(MONEY)


def parse_percent(value):
    """Acepta coma ("8,5") y negativos. Rango −90 % a +500 %."""
    text = str(value if value is not None else '').strip().replace('%', '').replace(' ', '').replace(',', '.')
    try:
        percent = Decimal(text)
    except InvalidOperation:
        raise PriceUpdateError(f"Porcentaje inválido: «{value}».")
    if not percent.is_finite():
        raise PriceUpdateError(f"Porcentaje inválido: «{value}».")
    if percent < PERCENT_MIN or percent > PERCENT_MAX:
        raise PriceUpdateError(f"El porcentaje tiene que estar entre {PERCENT_MIN} % y +{PERCENT_MAX} % (llegó {value}).")
    return percent.quantize(MONEY, rounding=ROUND_HALF_UP)


def _check_options(target, rounding, direction):
    if target not in TARGETS:
        raise PriceUpdateError("Elegí qué precio cambia (venta, costo o ambos).")
    if rounding not in ROUNDINGS:
        raise PriceUpdateError("Redondeo inválido.")
    if direction not in DIRECTIONS:
        raise PriceUpdateError("Dirección de redondeo inválida.")


# ---------------------------------------------------------------- Selección

def _ids(values):
    result = []
    for value in values or ():
        try:
            result.append(int(value))
        except (TypeError, ValueError):
            raise PriceUpdateError("Selección inválida.")
    return result


def select_products(categories=(), supplier=None, products=()):
    """
    Categorías (con el filtro de proveedor, si hay) + productos sueltos. Sin duplicados y sin
    desactivados. Solo proveedor = todo lo activo de ese proveedor.
    """
    from django.db.models import Q
    from products.models import Product

    category_ids, product_ids = _ids(categories), _ids(products)
    supplier_id = _ids([supplier])[0] if supplier not in (None, '') else None
    if not category_ids and not product_ids and supplier_id is None:
        raise PriceUpdateError("Elegí al menos una categoría, un proveedor o un producto.")
    by_group = Q()
    if category_ids:
        by_group = Q(category_id__in=category_ids)
    if supplier_id is not None:
        by_group &= Q(supplier_id=supplier_id)
    query = Q(pk__in=product_ids)
    if category_ids or supplier_id is not None:
        query |= by_group
    return list(
        Product.objects.filter(query, active=True).select_related('category', 'supplier')
        .distinct().order_by('category__name', 'name', 'pk')
    )


# ---------------------------------------------------------------- Vista previa

def _alert_sources(product_ids, today):
    """
    Productos con una promo de precio fijo vigente (pack "N por $X", precio especial o combo, SPEC-37) y
    productos en listas de precios activas.
    """
    from products.models import Product, ProductPrice
    from sales.models import Promotion, PromotionComboItem

    promos = Promotion.objects.filter(active=True, promo_type__in=('FIXED_QTY', 'SPECIAL_PRICE'),
                                      start_date__lte=today, end_date__gte=today)
    promo_products = set(Promotion.products.through.objects.filter(promotion__in=promos, product_id__in=product_ids)
                         .values_list('product_id', flat=True))
    promo_categories = set(Promotion.categories.through.objects.filter(promotion__in=promos)
                           .values_list('category_id', flat=True))
    if promo_categories:
        promo_products |= set(Product.objects.filter(pk__in=product_ids, category_id__in=promo_categories)
                              .values_list('pk', flat=True))
    if promos.filter(applies_to_all=True).exists():
        promo_products |= set(product_ids)
    promo_products |= set(PromotionComboItem.objects.filter(
        promotion__active=True, promotion__promo_type='COMBO', promotion__start_date__lte=today,
        promotion__end_date__gte=today, product_id__in=product_ids).values_list('product_id', flat=True))
    listed = set(ProductPrice.objects.filter(product_id__in=product_ids, price_list__active=True)
                 .values_list('product_id', flat=True))
    return promo_products, listed


def preview_row(product, percent, *, general, target, rounding, direction, today=None,
                promo_ids=frozenset(), list_ids=frozenset()):
    touches_price = target in ('venta', 'ambos')
    touches_cost = target in ('costo', 'ambos')
    old_price, old_cost = product.price, product.cost_price or Decimal('0')
    new_price = calcular_precio(old_price, percent, rounding, direction) if touches_price else old_price
    new_cost = calcular_precio(old_cost, percent, rounding, direction) if touches_cost and old_cost > 0 else old_cost
    alerts = []
    blocked = (touches_price and new_price <= 0) or (touches_cost and old_cost > 0 and new_cost <= 0)
    if blocked:
        alerts.append('blocked')
    if new_price > 0 and new_cost > 0 and new_price <= new_cost:
        alerts.append('loss')
    if abs(percent) > BIG_CHANGE:
        alerts.append('big')
    if product.pk in promo_ids:
        alerts.append('promo')
    if product.pk in list_ids:
        alerts.append('price_list')
    margin = ((new_price - new_cost) / new_price * 100).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP) \
        if new_price > 0 else None
    return {
        'product': product,
        'percent': percent,
        'is_custom': percent != general,
        'old_price': old_price, 'new_price': new_price,
        'old_cost': old_cost, 'new_cost': new_cost,
        'diff': new_price - old_price if touches_price else new_cost - old_cost,
        'margin': margin,
        'alerts': alerts,
        'alert_texts': [ALERT_TEXTS[a] for a in alerts],
        'alert_items': [{'code': a, 'text': ALERT_TEXTS[a], 'red': a in RED_ALERTS} for a in alerts],
        'severity': 'red' if RED_ALERTS & set(alerts) else ('amber' if alerts else ''),
        'blocked': blocked,
    }


def build_rows(products, *, general, target, rounding, direction, percents=None, removed=()):
    _check_options(target, rounding, direction)
    percents = percents or {}
    removed = set(removed)
    today = timezone.localdate()
    keep = [p for p in products if p.pk not in removed]
    promo_ids, list_ids = _alert_sources([p.pk for p in keep], today)
    rows = []
    for product in keep:
        raw = percents.get(product.pk)
        percent = general if raw in (None, '') else parse_percent(raw)
        rows.append(preview_row(product, percent, general=general, target=target, rounding=rounding,
                                direction=direction, today=today, promo_ids=promo_ids, list_ids=list_ids))
    return rows


def summarize(rows, target):
    key = 'new_price' if target in ('venta', 'ambos') else 'new_cost'
    old = 'old_price' if key == 'new_price' else 'old_cost'
    return {
        'count': len(rows),
        'up': sum(1 for r in rows if r[key] > r[old]),
        'down': sum(1 for r in rows if r[key] < r[old]),
        'alerts': sum(1 for r in rows if r['alerts']),
        'blocked': sum(1 for r in rows if r['blocked']),
    }


# ---------------------------------------------------------------- Token

def make_token(*, products, general_percent, target, rounding, direction, filters, reason):
    _check_options(target, rounding, direction)
    payload = {
        'p': [[p.pk, str(p.price), str(p.cost_price or Decimal('0'))] for p in products],
        'g': str(general_percent), 't': target, 'r': rounding, 'd': direction,
        'f': filters or {}, 'reason': (reason or '')[:200],
        'n': timezone.now().isoformat(),
    }
    return signing.dumps(payload, salt=TOKEN_SALT, compress=True)


def read_token(token):
    try:
        return signing.loads(token or '', salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.SignatureExpired:
        raise PriceUpdateError("La vista previa venció. Generala de nuevo.")
    except signing.BadSignature:
        raise PriceUpdateError("La vista previa no es válida. Generala de nuevo.")


def token_hash(token):
    return hashlib.sha256((token or '').encode()).hexdigest()


def token_products(payload):
    from products.models import Product
    ids = [row[0] for row in payload['p']]
    by_id = Product.objects.select_related('category', 'supplier').in_bulk(ids)
    return [by_id[i] for i in ids if i in by_id]


def parse_row_inputs(post, payload):
    """% por fila (`pct_<id>`) y filas quitadas (`remove_<id>`). Cualquier otro dato se ignora."""
    percents, removed = {}, set()
    for product_id, _, _ in payload['p']:
        value = post.get(f'pct_{product_id}')
        if value not in (None, ''):
            percents[product_id] = value
        if post.get(f'remove_{product_id}') in ('on', '1', 'true'):
            removed.add(product_id)
    return percents, removed


# ---------------------------------------------------------------- Aplicar

def _save_product(product, update_fields):
    product.save(update_fields=update_fields)


def _log(action, *, user, batch, count, reason):
    from core.capabilities import owner_kind
    from core.models import ActivityLog
    ActivityLog.objects.create(
        user=user, module='Productos', action=action,
        details=(f"Lote #{batch.pk} | {count} producto{'s' if count != 1 else ''} | Motivo: {batch.reason}"
                 f" | {TARGETS[batch.target]} {batch.general_percent} % | Por: {user.username} ({owner_kind(user)})"
                 + (f" | {reason}" if reason else '')),
    )


def apply_batch(*, user, token, percents, removed, reason):
    """Devuelve (lote, creado). Todo o nada; el mismo token se aplica una sola vez."""
    from core.capabilities import is_owner_or_superadmin
    from products.models import PriceLog, PriceUpdateBatch, PriceUpdateItem, Product
    from products.signals import mark_cost_logged, price_change_batch, price_change_reason

    if not is_owner_or_superadmin(user):
        raise PermissionDenied("Solo el Dueño y el Superadmin actualizan precios en lote.")
    reason = (reason or '').strip()[:200]
    if not reason:
        raise PriceUpdateError("El motivo es obligatorio: queda en el historial de precios de cada producto.")
    payload = read_token(token)
    digest = token_hash(token)
    existing = PriceUpdateBatch.objects.filter(token_hash=digest).first()
    if existing:
        return existing, False

    general = parse_percent(payload['g'])
    target, rounding, direction = payload['t'], payload['r'], payload['d']
    removed = {int(r) for r in removed}
    seen = {pid: (Decimal(price), Decimal(cost)) for pid, price, cost in payload['p'] if pid not in removed}
    if not seen:
        raise PriceUpdateError("No quedó ningún producto en la lista.")

    with transaction.atomic():
        locked = {p.pk: p for p in Product.objects.select_for_update().filter(pk__in=list(seen)).order_by('pk')}
        stale = []
        for pid, (price, cost) in seen.items():
            product = locked.get(pid)
            if product is None or not product.active or product.price != price or (product.cost_price or 0) != cost:
                stale.append(product.name if product else f'#{pid}')
        if stale:
            raise StalePrices(stale)
        products = [locked[pid] for pid in seen]
        rows = build_rows(products, general=general, target=target, rounding=rounding, direction=direction,
                          percents={pid: v for pid, v in percents.items() if pid in seen})
        blocked = [r['product'].name for r in rows if r['blocked']]
        if blocked:
            raise PriceUpdateError("Hay precios que quedarían en $0 o negativos: " + ', '.join(blocked)
                                   + ". Corregí el % o quitá esas filas.")
        try:
            with transaction.atomic():
                batch = PriceUpdateBatch.objects.create(
                    created_by=user, reason=reason, target=target, general_percent=general,
                    rounding=rounding, rounding_direction=direction, filters=payload.get('f') or {},
                    token_hash=digest,
                )
        except IntegrityError:
            return PriceUpdateBatch.objects.get(token_hash=digest), False

        history_reason = f"{reason} (Lote #{batch.pk})"
        with price_change_batch(batch, user), price_change_reason(history_reason):
            for row in rows:
                product = row['product']
                fields = []
                if row['new_price'] != product.price:
                    product.price = row['new_price']
                    fields.append('price')
                if row['new_cost'] != product.cost_price:
                    product.cost_price = row['new_cost']
                    fields.append('cost_price')
                if fields:
                    _save_product(mark_cost_logged(product), fields)
                if 'cost_price' in fields:
                    PriceLog.objects.create(product=product, old_price=row['old_cost'], new_price=row['new_cost'],
                                            price_type='COST', reason=history_reason, user=user, batch=batch)
                PriceUpdateItem.objects.create(
                    batch=batch, product=product, percent=row['percent'], is_custom=row['is_custom'],
                    old_price=row['old_price'], new_price=row['new_price'],
                    old_cost=row['old_cost'], new_cost=row['new_cost'],
                )
        _log('PRECIOS_LOTE_APLICADO', user=user, batch=batch, count=len(rows), reason='')
    return batch, True


# ---------------------------------------------------------------- Deshacer

def revert_conflicts(batch):
    """Productos del lote que tuvieron otro cambio de precio (o de costo, si el lote lo tocó) después."""
    from products.models import PriceLog

    types = (['SALE'] if batch.touches_price else []) + (['COST'] if batch.touches_cost else [])
    conflicts = []
    for item in batch.items.select_related('product'):
        product = item.product
        changed = (batch.touches_price and product.price != item.new_price) or \
                  (batch.touches_cost and product.cost_price != item.new_cost)
        later = PriceLog.objects.filter(product=product, price_type__in=types, date__gt=batch.created_at) \
            .exclude(batch=batch).exists()
        if changed or later:
            conflicts.append(product.name)
    return conflicts


def revert_batch(*, batch, user):
    from core.capabilities import is_owner_or_superadmin
    from products.models import PriceLog, PriceUpdateBatch, Product
    from products.signals import mark_cost_logged, price_change_batch, price_change_reason

    if not is_owner_or_superadmin(user):
        raise PermissionDenied("Solo el Dueño y el Superadmin deshacen lotes.")
    with transaction.atomic():
        batch = PriceUpdateBatch.objects.select_for_update().get(pk=batch.pk)
        if batch.reverted_at:
            raise PriceUpdateError(f"El lote #{batch.pk} ya fue revertido.")
        items = list(batch.items.all())
        locked = {p.pk: p for p in Product.objects.select_for_update().filter(
            pk__in=[i.product_id for i in items]).order_by('pk')}
        conflicts = revert_conflicts(batch)
        if conflicts:
            raise RevertBlocked(conflicts)
        reason = f"Reversión del lote #{batch.pk}"
        with price_change_batch(batch, user), price_change_reason(reason):
            for item in items:
                product = locked[item.product_id]
                fields = []
                if batch.touches_price and product.price != item.old_price:
                    product.price = item.old_price
                    fields.append('price')
                if batch.touches_cost and product.cost_price != item.old_cost:
                    product.cost_price = item.old_cost
                    fields.append('cost_price')
                if fields:
                    _save_product(mark_cost_logged(product), fields)
                if 'cost_price' in fields:
                    PriceLog.objects.create(product=product, old_price=item.new_cost, new_price=item.old_cost,
                                            price_type='COST', reason=reason, user=user, batch=batch)
        batch.reverted_at = timezone.now()
        batch.reverted_by = user
        batch.save(update_fields=['reverted_at', 'reverted_by'])
        _log('PRECIOS_LOTE_REVERTIDO', user=user, batch=batch, count=len(items), reason=reason)
    return batch


# ---------------------------------------------------------------- Exportar

EXPORT_HEADERS = ['SKU', 'Producto', 'Categoría', 'Precio actual', '%', 'Personalizado', 'Precio nuevo',
                  'Diferencia', 'Costo actual', 'Costo nuevo', 'Margen nuevo %', 'Alertas']


def export_values(row):
    product = row['product']
    return [
        product.sku or '', product.name, product.category.name if product.category else '',
        row['old_price'], row['percent'], 'Sí' if row['is_custom'] else '', row['new_price'], row['diff'],
        row['old_cost'], row['new_cost'], row['margin'] if row['margin'] is not None else '',
        ' · '.join(row['alert_texts']),
    ]


def item_rows(batch):
    rows = []
    for item in batch.items.select_related('product__category'):
        new_price, new_cost = item.new_price, item.new_cost
        rows.append({
            'product': item.product, 'percent': item.percent, 'is_custom': item.is_custom,
            'old_price': item.old_price, 'new_price': new_price, 'old_cost': item.old_cost, 'new_cost': new_cost,
            'diff': (new_price - item.old_price) if batch.touches_price else (new_cost - item.old_cost),
            'margin': ((new_price - new_cost) / new_price * 100).quantize(Decimal('0.1')) if new_price > 0 else None,
            'alerts': [], 'alert_texts': [], 'severity': '', 'blocked': False,
        })
    return rows


def export_response(rows, *, title, filename, fmt):
    from io import BytesIO
    from django.http import HttpResponse

    if fmt == 'xlsx':
        from openpyxl import Workbook
        from core.exports import safe_row

        wb = Workbook()
        ws = wb.active
        ws.title = 'Precios'
        ws.append([title])
        ws.append(EXPORT_HEADERS)
        for row in rows:
            ws.append(safe_row([float(v) if isinstance(v, Decimal) else v for v in export_values(row)]))
        buffer = BytesIO()
        wb.save(buffer)
        response = HttpResponse(buffer.getvalue(),
                                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename="{filename}.xlsx"'
        return response
    if fmt == 'pdf':
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

        def money(value):
            return f"${value:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')

        buffer = BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                                topMargin=12 * mm, bottomMargin=12 * mm)
        styles = getSampleStyleSheet()
        data = [['SKU', 'Producto', 'Categoría', 'Actual', '%', 'Nuevo', 'Dif.', 'Costo nuevo', 'Margen']]
        for row in rows:
            product = row['product']
            data.append([
                product.sku or '', Paragraph(product.name, styles['BodyText']),
                product.category.name if product.category else '', money(row['old_price']),
                f"{row['percent']}{' *' if row['is_custom'] else ''}", money(row['new_price']), money(row['diff']),
                money(row['new_cost']), f"{row['margin']} %" if row['margin'] is not None else '',
            ])
        table = Table(data, repeatRows=1, colWidths=[24 * mm, 70 * mm, 40 * mm, 26 * mm, 16 * mm, 26 * mm,
                                                     24 * mm, 26 * mm, 20 * mm])
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1e293b')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTSIZE', (0, 0), (-1, -1), 8),
            ('ALIGN', (3, 1), (-1, -1), 'RIGHT'),
            ('GRID', (0, 0), (-1, -1), 0.25, colors.HexColor('#94a3b8')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ]))
        doc.build([Paragraph(title, styles['Title']),
                   Paragraph('* = porcentaje personalizado', styles['Italic']), table])
        response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{filename}.pdf"'
        return response
    raise PriceUpdateError("Formato de exportación inválido.")
