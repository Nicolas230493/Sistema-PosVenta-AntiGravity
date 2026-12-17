"""SPEC-38 §4.2 — Inventario y productos."""
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db.models import F, Q
from django.db.models.functions import Upper
from django.utils import timezone

from products.kardex import DIAG_KARDEX_PREFIX, DIAG_STOCK_PREFIX, kardex_balances

from .base import (AREA_INVENTORY, FIX_AUTO, FIX_GUIDED, FIX_MANUAL, MAX_HITS, Check, Hit, money, qty, record, url)
from .registry import register

ZERO = Decimal('0')


def _product_record(product_id, name):
    return record(name, url('products:product_kardex', product_id), 'Product', product_id)


def _fix_error(message):
    from ..runner import FixError
    return FixError(message)


def _locked_product(pk):
    from products.models import Product
    product = Product.objects.select_for_update().filter(pk=pk).first()
    if product is None:
        raise _fix_error('El producto ya no existe.')
    return product


def _movement(product, quantity, reference, reason, user):
    from products.models import InventoryMovement
    return InventoryMovement.objects.create(product=product, quantity=abs(quantity), movement_type='ADJ',
                                            reference=reference[:100], reason=reason[:255], user=user)


def _parse_count(params):
    raw = str((params or {}).get('count', '')).replace(',', '.').strip()
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise _fix_error('Ingresá el conteo físico (un número mayor o igual a cero).')
    if value < 0:
        raise _fix_error('El conteo físico no puede ser negativo.')
    return value


def _signed(value):
    return f"+{qty(value)}" if value >= 0 else qty(value)


def _set_stock(product, new_stock, kardex, user, reason, option):
    """
    Deja stock y kardex iguales con registros nuevos (§2.1): nunca se edita ni se borra un movimiento.
    - option 'kardex': el kardex es el correcto → se corrige el campo stock (movimiento neutro que lo documenta).
    - option 'stock': el stock es el correcto → se registra la diferencia en el kardex.
    - option 'conteo' / 'cero': ambos pasan al valor contado.
    """
    old_stock = product.stock
    movements = []
    if new_stock != kardex:
        diff = new_stock - kardex
        movements.append(_movement(product, diff, f"{DIAG_KARDEX_PREFIX} ({'-' if diff < 0 else '+'}{abs(diff)})",
                                   reason, user))
    if new_stock != old_stock:
        if not movements:
            # El stock cambia sin mover mercadería (el kardex ya tenía el valor real): queda documentado
            movements.append(_movement(product, new_stock - old_stock,
                                       f"{DIAG_STOCK_PREFIX} ({old_stock} -> {new_stock})", reason, user))
        type(product).objects.filter(pk=product.pk).update(stock=new_stock, updated_at=timezone.now())
    return {
        'action': f"Stock de «{product.name}»: {qty(old_stock)} → {qty(new_stock)} ({option})",
        'before': {'product_id': product.pk, 'stock': str(old_stock), 'kardex': str(kardex)},
        'after': {'product_id': product.pk, 'stock': str(new_stock), 'kardex': str(new_stock),
                  'movements': [m.pk for m in movements]},
    }


@register
class StockKardex(Check):
    code = 'stock.kardex'
    title = 'Stock distinto de su kardex'
    explanation = 'El stock actual de un producto no coincide con la suma de sus movimientos (kardex).'
    why = 'El stock que ves no es real: podés quedarte sin mercadería sin saberlo, o pedir de más.'
    area = AREA_INVENTORY
    severity = 'critico'
    fix_kind = FIX_GUIDED
    audit_codes = ()
    bulk_option = 'stock'

    def run(self):
        from products.models import Product
        balances = kardex_balances()
        hits = []
        products = Product.objects.filter(pk__in=list(balances)).values_list('id', 'name', 'stock').order_by('name')
        for pk, name, stock in products.iterator():
            kardex = balances[pk]
            if stock == kardex:
                continue
            diff = kardex - stock
            hits.append(Hit(
                key=f'product:{pk}',
                message=f"«{name}» dice {qty(stock)} en stock, pero sus movimientos suman {qty(kardex)}.",
                records=[_product_record(pk, name)],
                data={'product_id': pk, 'name': name, 'stock': str(stock), 'kardex': str(kardex)},
                tech=f"Product id={pk}: stock {stock} ≠ Σ kardex {kardex} (diferencia {diff})"))
            if len(hits) >= MAX_HITS:
                break
        return hits

    def options(self, finding):
        stock, kardex = finding.data['stock'], finding.data['kardex']
        return [
            {'value': 'kardex', 'label': f"Los movimientos están bien: dejar el stock en {qty(kardex)}", 'input': None},
            {'value': 'stock', 'label': f"El stock está bien: registrar la diferencia en el kardex (queda {qty(stock)})",
             'input': None},
            {'value': 'conteo', 'label': 'Conté la mercadería: usar el conteo físico', 'input': 'number'},
        ]

    def links(self, finding):
        return [('Ver el kardex', url('products:product_kardex', finding.data['product_id']))]

    def _target(self, finding, option, params):
        stock, kardex = Decimal(finding.data['stock']), Decimal(finding.data['kardex'])
        if option == 'kardex':
            return kardex
        if option == 'stock':
            return stock
        return _parse_count(params)

    def preview(self, finding, option=None, params=None):
        option = option or 'kardex'
        stock, kardex = Decimal(finding.data['stock']), Decimal(finding.data['kardex'])
        target = self._target(finding, option, params)
        lines = []
        if target != stock:
            lines.append(f"Ajuste {_signed(target - stock)}: el stock de «{finding.data['name']}» pasa de "
                         f"{qty(stock)} a {qty(target)}.")
        if target != kardex:
            lines.append(f"Se registra en el kardex un movimiento \"Corrección por diagnóstico\" de {_signed(target - kardex)}.")
        elif target != stock:
            lines.append('Queda un movimiento "Corrección por diagnóstico" que documenta el cambio.')
        lines.append('No se borra ni se edita ningún movimiento anterior.')
        return lines

    def apply(self, finding, *, option=None, params=None, user=None):
        option = option or 'kardex'
        product = _locked_product(finding.data['product_id'])
        return _set_stock(product, self._target(finding, option, params), Decimal(finding.data['kardex']),
                          user, params.get('reason', '') if params else '', option)


@register
class StockNegativo(Check):
    code = 'stock.negativo'
    title = 'Stock negativo'
    explanation = 'Un producto tiene stock menor que cero, algo que no debería existir.'
    why = 'Los informes de stock, las reposiciones y el valor del inventario salen mal.'
    area = AREA_INVENTORY
    severity = 'critico'
    fix_kind = FIX_GUIDED
    audit_codes = ('L2-STOCK-NEGATIVO',)
    bulk_option = 'cero'

    def run(self):
        from products.models import Product
        rows = Product.objects.filter(stock__lt=0).values_list('id', 'name', 'stock').order_by('name')[:MAX_HITS]
        return [Hit(key=f'product:{pk}', message=f"«{name}» tiene stock {qty(stock)}.",
                    records=[_product_record(pk, name)], audit_codes=['L2-STOCK-NEGATIVO'],
                    data={'product_id': pk, 'name': name, 'stock': str(stock)},
                    tech=f"Product id={pk}: stock {stock} < 0") for pk, name, stock in rows]

    def options(self, finding):
        return [{'value': 'cero', 'label': 'Ajustar a 0', 'input': None},
                {'value': 'conteo', 'label': 'Conté la mercadería: usar el conteo físico', 'input': 'number'}]

    def preview(self, finding, option=None, params=None):
        target = ZERO if (option or 'cero') == 'cero' else _parse_count(params)
        stock = Decimal(finding.data['stock'])
        return [f"Ajuste {_signed(target - stock)}: el stock de «{finding.data['name']}» pasa de {qty(stock)} a {qty(target)}.",
                'Se registra un movimiento "Corrección por diagnóstico" en el kardex.']

    def apply(self, finding, *, option=None, params=None, user=None):
        from products.kardex import kardex_balances as balances
        product = _locked_product(finding.data['product_id'])
        target = ZERO if (option or 'cero') == 'cero' else _parse_count(params)
        kardex = balances([product.pk]).get(product.pk, product.stock)
        return _set_stock(product, target, kardex, user, (params or {}).get('reason', ''), option or 'cero')


# ------------------------------------------------------------------ códigos duplicados
def _normalized_barcode(code):
    """Mismo producto para el escáner: sin espacios ni guiones y sin ceros a la izquierda (UPC-A = EAN-13 con 0)."""
    digits = re.sub(r'[\s-]', '', code or '')
    return digits.lstrip('0') if digits.isdigit() else digits.upper()


class _KeepOne(Check):
    """Arreglo común a códigos repetidos: se elige qué producto conserva el código; los otros quedan sin él."""
    area = AREA_INVENTORY
    severity = 'critico'
    fix_kind = FIX_GUIDED
    field = ''
    field_label = ''

    def options(self, finding):
        return [{'value': str(p['id']), 'label': f"Lo conserva «{p['name']}» ({p['value']})", 'input': None}
                for p in finding.data['products']]

    def preview(self, finding, option=None, params=None):
        option = option or self.default_option(finding)
        keep = next((p for p in finding.data['products'] if str(p['id']) == str(option)), None)
        if keep is None:
            raise _fix_error('Elegí qué producto conserva el código.')
        others = [p for p in finding.data['products'] if p['id'] != keep['id']]
        return ([f"«{keep['name']}» conserva el {self.field_label} {keep['value']}."]
                + [f"«{p['name']}» queda sin {self.field_label} (aparece en la lista de productos para cargarle otro)."
                   for p in others])

    def apply(self, finding, *, option=None, params=None, user=None):
        from products.models import Product
        self.preview(finding, option)
        keep_id = int(option)
        ids = [p['id'] for p in finding.data['products']]
        current = {p.pk: p for p in Product.objects.select_for_update().filter(pk__in=ids)}
        if keep_id not in current:
            raise _fix_error('El producto elegido ya no existe.')
        others = [pk for pk in ids if pk != keep_id and pk in current]
        before = {str(pk): getattr(current[pk], self.field) for pk in ids if pk in current}
        Product.objects.filter(pk__in=others).update(**{self.field: None}, updated_at=timezone.now())
        after = dict(before, **{str(pk): None for pk in others})
        return {'action': f"{self.field_label.capitalize()} {before[str(keep_id)]}: lo conserva el producto #{keep_id}; "
                          f"quedan sin {self.field_label}: {', '.join(f'#{pk}' for pk in others)}",
                'before': before, 'after': after}


@register
class BarcodeDup(_KeepOne):
    code = 'producto.barcode_dup'
    title = 'Código de barras repetido'
    explanation = 'Dos productos activos tienen el mismo código de barras (aunque uno tenga ceros adelante o espacios).'
    why = 'Al escanear, el POS puede cobrar el producto equivocado.'
    field = 'barcode'
    field_label = 'código de barras'

    def run(self):
        from products.models import Product
        groups = defaultdict(list)
        for pk, name, barcode in Product.objects.filter(active=True, barcode__isnull=False).values_list(
                'id', 'name', 'barcode').order_by('id').iterator():
            if barcode.strip():
                groups[_normalized_barcode(barcode)].append({'id': pk, 'name': name, 'value': barcode})
        hits = []
        for normalized, products in groups.items():
            if len(products) < 2:
                continue
            names = ' y '.join(f"«{p['name']}»" for p in products)
            hits.append(Hit(key=f'barcode:{normalized}', message=f"{names} comparten el código de barras {normalized}.",
                            records=[record(p['name'], url('products:product_update', p['id']), 'Product', p['id'])
                                     for p in products],
                            data={'products': products},
                            tech=f"Products ids={[p['id'] for p in products]} con barcode equivalente {normalized}"))
        return hits[:MAX_HITS]


@register
class PluDup(_KeepOne):
    code = 'producto.plu_dup'
    title = 'PLU de balanza repetido'
    explanation = ('Dos productos se leen con el mismo PLU en la etiqueta de la balanza (con los dígitos de PLU '
                   'configurados, por ejemplo 123 y 10123 con 4 dígitos).')
    why = 'Al escanear una etiqueta de la balanza se cobra el producto equivocado.'
    field = 'plu'
    field_label = 'PLU'

    def run(self):
        from core.models import ConfiguracionSistema
        from products.models import Product
        digits = ConfiguracionSistema.get_config().balanza_digitos_plu or 5
        groups = defaultdict(list)
        for pk, name, plu in Product.objects.filter(active=True, plu__isnull=False).values_list(
                'id', 'name', 'plu').order_by('id'):
            groups[plu % (10 ** digits)].append({'id': pk, 'name': name, 'value': plu})
        hits = []
        for label_plu, products in groups.items():
            if len(products) < 2:
                continue
            names = ' y '.join(f"«{p['name']}» (PLU {p['value']})" for p in products)
            hits.append(Hit(key=f'plu:{label_plu}', message=f"{names} se leen igual en la etiqueta: PLU {label_plu}.",
                            records=[record(p['name'], url('products:product_update', p['id']), 'Product', p['id'])
                                     for p in products],
                            data={'products': products, 'digits': digits},
                            tech=f"Products ids={[p['id'] for p in products]}: PLU % 10^{digits} = {label_plu}"))
        return hits[:MAX_HITS]


@register
class SkuDup(Check):
    code = 'producto.sku_dup'
    title = 'SKU repetido'
    explanation = 'Dos productos tienen el mismo SKU sin distinguir mayúsculas (SPEC-31).'
    why = 'La búsqueda por SKU y las importaciones pueden tomar el producto equivocado.'
    area = AREA_INVENTORY
    severity = 'critico'
    fix_kind = FIX_MANUAL

    def run(self):
        from products.models import Product
        groups = defaultdict(list)
        for pk, sku in Product.objects.filter(sku__isnull=False).annotate(up=Upper('sku')).values_list('id', 'up'):
            groups[sku.strip()].append(pk)
        return [Hit(key=f'sku:{sku}', message=f"El SKU {sku} lo tienen {len(ids)} productos.",
                    records=[record(f"Producto #{pk}", url('products:product_update', pk), 'Product', pk) for pk in ids],
                    data={'sku': sku, 'ids': ids}, tech=f"Products ids={ids} con SKU {sku} (Upper)")
                for sku, ids in groups.items() if len(ids) > 1][:MAX_HITS]


@register
class SkuFormato(Check):
    code = 'producto.sku_formato'
    title = 'SKU fuera de formato'
    explanation = 'Productos con un SKU que no sigue el formato BSA-0015.'
    why = 'Es solo orden: el sistema funciona igual. Sirve para unificar los códigos internos.'
    area = AREA_INVENTORY
    severity = 'info'
    fix_kind = FIX_GUIDED

    def run(self):
        from products.models import Product
        from products.sku import is_valid_sku
        legacy = [(pk, sku) for pk, sku in Product.objects.filter(sku__isnull=False).values_list('id', 'sku')
                  if not is_valid_sku(sku)]
        if not legacy:
            return []
        return [Hit(key='sku-formato', message=f"{len(legacy)} productos tienen el SKU fuera del formato BSA-0015.",
                    data={'count': len(legacy), 'ids': [pk for pk, _ in legacy[:50]]},
                    tech=f"{len(legacy)} SKUs fuera de formato; ver `python manage.py reporte_sku_fuera_de_formato`")]

    def links(self, finding):
        return [('Ver la lista de productos', url('products:product_list'))]


@register
class SinPrecio(Check):
    code = 'producto.sin_precio'
    title = 'Producto activo sin precio'
    explanation = 'Un producto activo tiene precio de venta $0.'
    why = 'Se puede vender gratis por error.'
    area = AREA_INVENTORY
    severity = 'importante'
    fix_kind = FIX_GUIDED

    def run(self):
        from products.models import Product
        rows = Product.objects.filter(active=True, price__lte=0).values_list('id', 'name').order_by('name')[:MAX_HITS]
        return [Hit(key=f'product:{pk}', message=f"«{name}» está activo y su precio es $0.",
                    records=[record(name, url('products:product_update', pk), 'Product', pk)],
                    data={'product_id': pk, 'name': name}, tech=f"Product id={pk}: price = 0")
                for pk, name in rows]

    def links(self, finding):
        return [('Ir a la ficha', url('products:product_update', finding.data['product_id']))]


@register
class Perdida(Check):
    code = 'producto.perdida'
    title = 'Precio de venta menor o igual al costo'
    explanation = 'Un producto activo se vende al costo o por debajo.'
    why = 'Cada venta de ese producto pierde plata.'
    area = AREA_INVENTORY
    severity = 'importante'
    fix_kind = FIX_GUIDED

    def run(self):
        from products.models import Product
        rows = (Product.objects.filter(active=True, cost_price__gt=0, price__lte=F('cost_price'))
                .values_list('id', 'name', 'price', 'cost_price').order_by('name')[:MAX_HITS])
        return [Hit(key=f'product:{pk}', message=f"«{name}» se vende a ${money(price)} y cuesta ${money(cost)}.",
                    records=[record(name, url('products:product_update', pk), 'Product', pk)],
                    data={'product_id': pk, 'name': name, 'price': str(price), 'cost': str(cost)},
                    tech=f"Product id={pk}: price {price} <= cost {cost}") for pk, name, price, cost in rows]

    def links(self, finding):
        return [('Ir a la ficha', url('products:product_update', finding.data['product_id'])),
                ('Actualizar precios', url('products:price_update'))]


VALID_IVA = (Decimal('0'), Decimal('2.5'), Decimal('5'), Decimal('10.5'), Decimal('21'), Decimal('27'))


def default_iva():
    return Decimal(str(getattr(settings, 'DIAG_DEFAULT_IVA', '21')))


@register
class Iva(Check):
    code = 'producto.iva'
    title = 'Alícuota de IVA inválida'
    explanation = 'Un producto tiene una alícuota de IVA vacía o que no existe (válidas: 0, 2,5, 5, 10,5, 21 y 27 %).'
    why = 'Los reportes fiscales salen mal y la factura electrónica la va a rechazar.'
    area = AREA_INVENTORY
    severity = 'importante'
    fix_kind = FIX_AUTO

    def run(self):
        from products.models import Product
        bad = Product.objects.filter(Q(tax_rate__isnull=True) | ~Q(tax_rate__in=VALID_IVA))
        return [Hit(key=f'product:{pk}', message=f"«{name}» tiene IVA {rate if rate is not None else 'vacío'} %.",
                    records=[record(name, url('products:product_update', pk), 'Product', pk)],
                    data={'product_id': pk, 'name': name, 'tax_rate': str(rate)},
                    tech=f"Product id={pk}: tax_rate={rate}")
                for pk, name, rate in bad.values_list('id', 'name', 'tax_rate').order_by('name')[:MAX_HITS]]

    def preview(self, finding, option=None, params=None):
        return [f"El IVA de «{finding.data['name']}» pasa de {finding.data['tax_rate']} % a {default_iva()} %."]

    def apply(self, finding, *, option=None, params=None, user=None):
        product = _locked_product(finding.data['product_id'])
        before = str(product.tax_rate)
        type(product).objects.filter(pk=product.pk).update(tax_rate=default_iva(), updated_at=timezone.now())
        return {'action': f"IVA de «{product.name}»: {before} % → {default_iva()} %",
                'before': {'product_id': product.pk, 'tax_rate': before},
                'after': {'product_id': product.pk, 'tax_rate': str(default_iva())}}


@register
class VencidoActivo(Check):
    code = 'producto.vencido_activo'
    title = 'Producto vencido a la venta'
    explanation = 'Un producto vencido sigue activo, con stock, sin liquidación ni baja.'
    why = 'Se puede vender mercadería vencida.'
    area = AREA_INVENTORY
    severity = 'aviso'
    fix_kind = FIX_GUIDED

    def run(self):
        from products.models import Product
        from sales.models import Promotion
        today = timezone.localdate()
        liquidated = set(Promotion.objects.filter(active=True, name__startswith=Promotion.EXPIRY_PREFIX,
                                                  end_date__gte=today).values_list('products__id', flat=True))
        rows = (Product.objects.filter(active=True, stock__gt=0, expiry_date__lt=today)
                .exclude(pk__in=[pk for pk in liquidated if pk]).values_list('id', 'name', 'expiry_date', 'stock')
                .order_by('expiry_date')[:MAX_HITS])
        return [Hit(key=f'product:{pk}', message=f"«{name}» venció el {expiry:%d/%m/%Y} y tiene {qty(stock)} en stock.",
                    records=[record(name, url('products:product_update', pk), 'Product', pk)],
                    data={'product_id': pk, 'name': name, 'expiry': str(expiry), 'stock': str(stock)},
                    tech=f"Product id={pk}: expiry_date {expiry}, stock {stock}, sin liquidación")
                for pk, name, expiry, stock in rows]

    def links(self, finding):
        return [('Liquidar desde el Dashboard', url('dashboard')),
                ('Dar de baja', url('products:stock_loss_create') + f"?product={finding.data['product_id']}")]
