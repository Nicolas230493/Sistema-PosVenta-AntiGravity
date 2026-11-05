"""
SPEC-AUDIT-26 Capa 2: stock, pesables (3 decimales), balanza EAN-13.
- Escaneo estático de truncamientos en Python, JS y plantillas.
- Paridad de unidades fraccionables entre modelo, servicio de ventas y POS.
- Invariantes de stock sobre los datos reales (solo lectura).
- Casos borde de etiquetas de balanza en Python y en static/js/barcode-tools.js (con node, si está).
"""
import json
import re
import shutil
import subprocess
from collections import defaultdict
from decimal import Decimal

from .findings import ALTO, BAJO, MEDIO
from .utils import base_dir, line_at, line_of, project_files, read, rel, template_files

LAYER = 2
QTY_WORDS = r'(?:qty|quantit|stock|weight|peso|cantidad|kg|merma|loss)'
SAMPLE = 10


def run(report):
    scan_truncation(report)
    check_unit_parity(report)
    check_stock_data(report)
    check_scale_labels(report)


# ---------------------------------------------------------------- truncamientos
PY_PATTERNS = [
    (re.compile(rf'\bint\([^)\n]*{QTY_WORDS}', re.I), 'int() sobre una cantidad'),
    (re.compile(rf'\bround\([^,)\n]*{QTY_WORDS}[^,)\n]*\)', re.I), 'round() sin decimales sobre una cantidad'),
    (re.compile(rf'\bround\([^)\n]*{QTY_WORDS}[^)\n]*,\s*0\s*\)', re.I), 'round(..., 0) sobre una cantidad'),
    (re.compile(rf'^\s*\w*{QTY_WORDS}\w*\s*=\s*models\.(?:Positive)?(?:Small|Big)?IntegerField', re.I | re.M),
     'IntegerField para una cantidad'),
]
JS_PATTERNS = [
    (re.compile(rf'parseInt\([^;\n]*{QTY_WORDS}', re.I), 'parseInt() sobre una cantidad'),
    (re.compile(rf'{QTY_WORDS}[^;\n]*Math\.(?:floor|trunc|ceil)\(', re.I), 'Math.floor/trunc/ceil sobre una cantidad'),
    (re.compile(r'Math\.round\((?![^;\n]*\*\s*1000)[^;\n]*\)', re.I), 'Math.round() a entero'),
    (re.compile(rf'{QTY_WORDS}[^;\n]*\.toFixed\(0\)', re.I), 'toFixed(0) sobre una cantidad'),
    (re.compile(r'function\s+\w*(?:Qty|Quantity|Cantidad)\w*\s*\([^)]*\)\s*\{[^}]*?parseInt\(', re.S),
     'parseInt() dentro de una función de cantidad'),
]
# Usos enteros legítimos ya revisados: (archivo, fragmento de la línea) → motivo
ALLOWED = {
    ('sales/models.py', 'fixed_qty = models.IntegerField'): None,  # se informa aparte como BAJO
}


def _script_blocks(text):
    for match in re.finditer(r'<script\b[^>]*>(.*?)</script>', text, re.S | re.I):
        yield match.start(1), match.group(1)


def scan_truncation(report):
    hits = []
    for path in project_files('.py'):
        text = read(path)
        for pattern, label in PY_PATTERNS:
            for m in pattern.finditer(text):
                hits.append((rel(path), line_at(text, m.start()), label, _line_text(text, m.start())))
    js_sources = [(p, read(p), 0) for p in project_files('.js')]
    for path in template_files():
        text = read(path)
        for offset, block in _script_blocks(text):
            js_sources.append((path, block, text.count('\n', 0, offset)))
    for path, text, base_line in js_sources:
        for pattern, label in JS_PATTERNS:
            for m in pattern.finditer(text):
                line_text = _line_text(text, m.start())
                if label == 'Math.round() a entero' and not re.search(QTY_WORDS, line_text, re.I):
                    continue
                hits.append((rel(path), base_line + line_at(text, m.start()), label, line_text))

    seen = set()
    count = 0
    for file, line, label, text in hits:
        key = (file, line)
        if key in seen:
            continue
        seen.add(key)
        count += 1
        if any(file == f and frag in text for f, frag in ALLOWED):
            continue
        severity, fix = MEDIO, 'Usar Decimal (Python) o Math.round(x * 1000) / 1000 (JS) según la unidad del producto.'
        if 'point' in text.lower() or 'puntos' in text.lower():
            continue
        if 'adjustQty' in text or 'quantity-input' in text:
            fix = 'El ajuste rápido de cantidad debe respetar los decimales del producto pesable (paso 0.001 o 0.1).'
        report.add(LAYER, severity, 'L2-TRUNCA', f'{label}', detail=f"`{text.strip()[:160]}`",
                   file=file, line=line,
                   reproduce='Cargar una cantidad fraccionaria (p. ej. 0,750 kg o 1,5 l) en la pantalla correspondiente.',
                   fix=fix)
    report.check(LAYER, 'Escaneo de truncamientos (int/parseInt/round/IntegerField)', count)

    # Campo entero de promos por pack: aceptable, pero queda documentado
    line = line_of('sales/models.py', 'fixed_qty = models.IntegerField')
    if line:
        report.add(LAYER, BAJO, 'L2-PACK-ENTERO', 'Promoción por pack solo admite cantidades enteras',
                   detail='Promotion.fixed_qty es IntegerField: un "2x1" sobre un producto por kg se evalúa contra kilos enteros (qty // fixed_qty).',
                   file='sales/models.py', line=line,
                   fix='Aceptable para unidades; documentar que las promos por pack no aplican a pesables o validar la unidad al crearlas.')

    # Inputs numéricos de cantidad con paso entero
    for path in template_files():
        text = read(path)
        for m in re.finditer(r'<input\b[^>]*type="number"[^>]*>', text, re.I):
            tag = m.group(0)
            if not re.search(r'name="(?:quantity|qty|cantidad|stock|weight|peso)\w*"', tag, re.I):
                continue
            if 'step=' not in tag:
                report.add(LAYER, MEDIO, 'L2-INPUT-ENTERO', 'Campo de cantidad sin `step`: el navegador solo acepta enteros',
                           detail=f"`{tag[:160]}`", file=rel(path), line=line_at(text, m.start()),
                           reproduce='Escribir 2,5 en el campo y enviar: el navegador lo rechaza ("ingrese un valor válido").',
                           fix='Agregar step="0.001" (o el paso de la unidad) y min="0.001".')


def _line_text(text, offset):
    start = text.rfind('\n', 0, offset) + 1
    end = text.find('\n', offset)
    return text[start:end if end != -1 else None]


# ---------------------------------------------------------------- paridad de unidades
def check_unit_parity(report):
    from products.models import Product

    fractional = set(Product.FRACTIONAL_UNITS)
    for path in list(project_files('.py')) + list(project_files('.js')) + template_files():
        text = read(path)
        file = rel(path)
        # Tuplas de unidades en Python: in ('kg', 'lt', ...)
        for m in re.finditer(r"in\s*[\(\[]((?:\s*'[a-z]+'\s*,?)+)[\)\]]", text):
            units = set(re.findall(r"'([a-z]+)'", m.group(1)))
            if 'kg' in units and units != fractional and units < fractional | set(Product.DISCRETE_UNITS):
                missing = sorted(fractional - units)
                if missing:
                    report.add(LAYER, ALTO, 'L2-UNIDADES', 'Lista de unidades pesables incompleta',
                               detail=f"Usa {sorted(units)}; Product.FRACTIONAL_UNITS = {sorted(fractional)}. Faltan {missing}.",
                               file=file, line=line_at(text, m.start()),
                               reproduce=f"Vender un producto con unidad '{missing[0]}' y cantidad fraccionaria.",
                               fix='Usar Product.FRACTIONAL_UNITS (o product.is_fractional) en lugar de una lista propia.')
        if path.suffix in ('.js', '.html'):
            js = text if path.suffix == '.js' else '\n'.join(b for _, b in _script_blocks(text))
            lines = [line_at(js, m.start()) for m in re.finditer(r"unit\s*===?\s*'kg'", js)]
            if lines and 'dataset.fractional' not in js:
                first = re.search(r"unit\s*===\s*'kg'", text)
                report.add(LAYER, ALTO, 'L2-UNIDADES-JS', "El POS trata como pesable solo la unidad 'kg'",
                           detail=(f"{len(lines)} comparaciones `unit === 'kg'`. Productos en litros o metros "
                                   f"({', '.join(sorted(fractional - {'kg'}))}) se redondean a enteros (Math.round) y una "
                                   "etiqueta de balanza en gramos se toma como unidades."),
                           file=file, line=line_at(text, first.start()) if first else 0,
                           reproduce="Agregar al carrito un producto 'litro' y escribir 0,5 en la cantidad: queda 1 (o se borra la línea con 0,4).",
                           fix='Exponer data-fractional en cada producto (product.is_fractional) y usarlo en lugar de `unit === \'kg\'`.')


# ---------------------------------------------------------------- datos reales
def check_stock_data(report):
    from products.models import InventoryMovement, Product
    from sales.models import Sale, SaleDetail

    negative = list(Product.objects.filter(stock__lt=0).values_list('id', 'name', 'stock')[:50])
    if negative:
        report.add(LAYER, ALTO, 'L2-STOCK-NEGATIVO', 'Productos con stock negativo',
                   detail='; '.join(f"#{i} {n} ({s})" for i, n, s in negative[:SAMPLE]),
                   file='sales/services.py', line=line_of('sales/services.py', 'def apply_stock_for_sale'),
                   fix='Ningún flujo debe dejar stock < 0: la venta sin stock genera AUTO_ADJUST_IN y deja 0. Revisar ajustes manuales y el admin.')

    discrete = Product.objects.filter(unit__in=Product.DISCRETE_UNITS)
    frac = [(i, n, s) for i, n, s in discrete.values_list('id', 'name', 'stock') if s is not None and s % 1]
    if frac:
        report.add(LAYER, MEDIO, 'L2-STOCK-DISCRETO', 'Productos por unidad con stock fraccionario',
                   detail='; '.join(f"#{i} {n} ({s})" for i, n, s in frac[:SAMPLE]),
                   fix='Product.clean() lo impide en formularios; corregir con un ajuste de conteo físico.')
    frac_sold = SaleDetail.objects.filter(product__unit__in=Product.DISCRETE_UNITS).values_list('sale_id', 'quantity')
    frac_sold = [sid for sid, q in frac_sold if q % 1]
    if frac_sold:
        report.add(LAYER, MEDIO, 'L2-VENTA-DISCRETA', 'Ventas de productos por unidad con cantidad fraccionaria',
                   detail=f"Ventas #{', #'.join(map(str, sorted(set(frac_sold))[:SAMPLE]))}.",
                   file='sales/services.py', line=line_of('sales/services.py', 'def _item_quantity'),
                   fix='_item_quantity rechaza decimales en unidades discretas: revisar cargas por fuera del servicio.')

    # Cada renglón vendido debe haber descontado stock (OUT) y cada anulación devolverlo (SALE_CANCEL_IN)
    outs = defaultdict(Decimal)
    for ref, product_id, qty in InventoryMovement.objects.filter(movement_type='OUT', reference__startswith='Venta #').values_list(
            'reference', 'product_id', 'quantity').iterator():
        outs[(ref, product_id)] += qty
    cancels = defaultdict(Decimal)
    for ref, product_id, qty in InventoryMovement.objects.filter(movement_type='SALE_CANCEL_IN', reference__startswith='Anulación Venta #').values_list(
            'reference', 'product_id', 'quantity').iterator():
        cancels[(ref, product_id)] += qty
    sold = defaultdict(Decimal)
    status = dict(Sale.objects.values_list('id', 'status'))
    for sale_id, product_id, qty in SaleDetail.objects.filter(product__isnull=False).values_list('sale_id', 'product_id', 'quantity').iterator():
        sold[(sale_id, product_id)] += qty
    missing_out, missing_cancel = set(), set()
    for (sale_id, product_id), qty in sold.items():
        if outs.get((f"Venta #{sale_id}", product_id), Decimal('0')) != qty:
            missing_out.add(sale_id)
        if status.get(sale_id) == Sale.STATUS_CANCELLED and cancels.get((f"Anulación Venta #{sale_id}", product_id), Decimal('0')) != qty:
            missing_cancel.add(sale_id)
    report.check(LAYER, 'Renglones de venta vs. movimientos de inventario', len(sold))
    if missing_out:
        ids = sorted(missing_out)
        report.add(LAYER, MEDIO, 'L2-SIN-SALIDA', 'Ventas cuyo descuento de stock (OUT) no coincide con lo vendido',
                   detail=f"{len(ids)} ventas: #{', #'.join(map(str, ids[:SAMPLE]))}{' …' if len(ids) > SAMPLE else ''}.",
                   file='sales/services.py', line=line_of('sales/services.py', 'def apply_stock_for_sale'),
                   fix='Toda venta descuenta stock con apply_stock_for_sale. Si son ventas importadas/generadas por script, el kardex quedó incompleto.')
    if missing_cancel:
        ids = sorted(missing_cancel)
        report.add(LAYER, ALTO, 'L2-ANULACION-SIN-STOCK', 'Ventas anuladas que no devolvieron el stock',
                   detail=f"{len(ids)} ventas: #{', #'.join(map(str, ids[:SAMPLE]))}.",
                   file='sales/services.py', line=line_of('sales/services.py', 'def cancel_sale'),
                   fix='cancel_sale crea SALE_CANCEL_IN por renglón: revisar anulaciones hechas por fuera del servicio.')


# ---------------------------------------------------------------- balanza
# (código, plu_digits, modo, unidad del producto, precio, esperado)  — esperado None = la etiqueta no se acepta
def _ean(first12):
    from products.barcodes import ean13_check_digit
    return first12 + str(ean13_check_digit(first12))


def scale_cases():
    return [
        ('peso normal 1,250 kg', _ean('200012301250'), 5, 'peso', 'kg', '1000', Decimal('1.250')),
        ('peso 0,000 kg', _ean('200012300000'), 5, 'peso', 'kg', '1000', None),
        ('importe $12.345 (5 dígitos)', _ean('200012312345'), 5, 'importe', 'kg', '10000', Decimal('1.235')),
        ('importe con precio en cero', _ean('200012312345'), 5, 'importe', 'kg', '0', None),
        ('producto por unidad con etiqueta de peso', _ean('200012300500'), 5, 'peso', 'unidad', '100', None),
        ('producto en litros con etiqueta de peso', _ean('200012300500'), 5, 'peso', 'litro', '100', Decimal('0.500')),
        ('código de 12 dígitos (UPC-A)', '200012301250', 5, 'peso', 'kg', '1000', None),
        ('código de 14 dígitos (GTIN-14)', '2' + _ean('200012301250'), 5, 'peso', 'kg', '1000', None),
        ('dígito verificador incorrecto', _ean('200012301250')[:-1] + str((int(_ean('200012301250')[-1]) + 1) % 10), 5, 'peso', 'kg', '1000', None),
        ('prefijo 30 (no es balanza)', _ean('300012301250'), 5, 'peso', 'kg', '1000', None),
        ('PLU de 4 dígitos', _ean('200123012500'), 4, 'peso', 'kg', '1000', Decimal('12.500')),
    ]


def _python_quantity(code, plu_digits, mode, unit, price):
    from types import SimpleNamespace

    from products.barcodes import parse_scale_barcode, scale_quantity
    from products.models import Product

    label = parse_scale_barcode(code, plu_digits, mode)
    if label is None:
        return None
    product = SimpleNamespace(price=Decimal(price), is_fractional=unit in Product.FRACTIONAL_UNITS)
    qty = scale_quantity(product, label)
    return qty


def check_scale_labels(report):
    py_results = {}
    for name, code, plu_digits, mode, unit, price, expected in scale_cases():
        qty = _python_quantity(code, plu_digits, mode, unit, price)
        py_results[name] = qty
        accepted = qty is not None and qty > 0
        if expected is None and accepted:
            sev = MEDIO
            fix = 'Rechazar la etiqueta (devolver None) cuando la cantidad resultante no es válida para el producto.'
            if 'unidad' in name:
                fix = 'Una etiqueta de peso sobre un producto por unidad no debería aceptarse (hoy interpreta los gramos como unidades).'
            report.add(LAYER, sev, 'L2-BALANZA', f'Etiqueta de balanza aceptada indebidamente: {name}',
                       detail=f"Código {code} → cantidad {qty}.", file='products/barcodes.py',
                       line=line_of('products/barcodes.py', 'def scale_quantity'),
                       reproduce=f"products.barcodes.parse_scale_barcode('{code}', {plu_digits}, '{mode}') + scale_quantity(producto {unit}).",
                       fix=fix)
        elif expected is not None and qty != expected:
            report.add(LAYER, ALTO, 'L2-BALANZA', f'Etiqueta de balanza mal interpretada: {name}',
                       detail=f"Código {code}: esperado {expected}, se obtuvo {qty}.", file='products/barcodes.py',
                       line=line_of('products/barcodes.py', 'def parse_scale_barcode'),
                       fix='Revisar el corte de PLU/valor según balanza_digitos_plu.')
        elif expected is None and qty is not None and qty <= 0:
            report.add(LAYER, BAJO, 'L2-BALANZA-CERO', f'La lectura de balanza no rechaza: {name}',
                       detail=f"Código {code} → cantidad {qty}. resolve_code devuelve el producto con cantidad 0; la venta falla recién al cobrar.",
                       file='products/barcodes.py', line=line_of('products/barcodes.py', 'def scale_quantity'),
                       fix='Devolver None (etiqueta inválida) si el peso o importe es 0.')
    report.check(LAYER, 'Casos borde de etiquetas de balanza (Python)', len(py_results))

    report.add(LAYER, BAJO, 'L2-BALANZA-TOPE', 'Tope de importe en etiquetas de balanza',
               detail='Con PLU de 5 dígitos el campo de valor tiene 5 dígitos: importe máximo $99.999 (con 4 dígitos de PLU, $999.999). Un corte más caro no se puede etiquetar por importe.',
               file='products/barcodes.py', line=line_of('products/barcodes.py', 'def parse_scale_barcode'),
               fix='Documentarlo en la Configuración o usar etiquetas por peso para piezas caras.')

    _check_js_parity(report, py_results)


JS_HARNESS = r"""
const fs = require('fs');
global.window = {};
global.document = { querySelector: () => null, createElement: () => ({}), head: { appendChild() {} } };
global.navigator = {};
eval(fs.readFileSync(process.argv[1], 'utf8'));
const cases = JSON.parse(process.argv[2]);
const out = {};
for (const c of cases) {
  const label = window.ImpulsoBarcode.parseScale(c.code, { pluDigits: c.plu, mode: c.mode });
  if (!label) { out[c.name] = null; continue; }
  // Mismo criterio que templates/sales/pos.html (addScaleLabel): data-fractional o, en versiones viejas, unit === 'kg'
  const isWeighed = c.posUsesFractional ? c.fractional : c.unit === 'kg';
  const q = window.ImpulsoBarcode.scaleQuantity(label, { price: c.price, fractional: isWeighed });
  out[c.name] = q;
}
console.log(JSON.stringify(out));
"""


def _check_js_parity(report, py_results):
    from products.models import Product

    node = shutil.which('node') or shutil.which('nodejs')
    js_file = base_dir() / 'static/js/barcode-tools.js'
    if not node or not js_file.exists():
        report.skip(LAYER, 'Paridad JS de balanza: node no está instalado.')
        return
    pos = read(base_dir() / 'templates/sales/pos.html') or ''
    uses_fractional = "btn.dataset.fractional === '1'" in pos
    cases = [{'name': n, 'code': c, 'plu': p, 'mode': m, 'unit': u, 'price': pr,
              'fractional': u in Product.FRACTIONAL_UNITS, 'posUsesFractional': uses_fractional}
             for n, c, p, m, u, pr, _ in scale_cases()]
    try:
        out = subprocess.run([node, '-e', JS_HARNESS, '--', str(js_file), json.dumps(cases)],
                             capture_output=True, text=True, timeout=20)
        js = json.loads(out.stdout.strip().splitlines()[-1])
    except (subprocess.SubprocessError, ValueError, IndexError, OSError) as e:
        report.skip(LAYER, f'Paridad JS de balanza: no se pudo ejecutar node ({e}).')
        return
    diffs = []
    for name, py_qty in py_results.items():
        js_qty = js.get(name)
        py_val = None if py_qty is None else float(py_qty)
        if (py_val is None) != (js_qty is None) or (py_val is not None and abs(py_val - float(js_qty)) > 0.0005):
            diffs.append(f"{name}: servidor {py_qty} / POS {js_qty}")
    report.check(LAYER, 'Paridad Python ↔ JS de etiquetas de balanza', len(py_results))
    if diffs:
        report.add(LAYER, ALTO, 'L2-BALANZA-PARIDAD', 'El POS (JS) y el servidor leen distinto la misma etiqueta de balanza',
                   detail='; '.join(diffs),
                   file='templates/sales/pos.html', line=line_of('templates/sales/pos.html', "const isWeighed = unit === 'kg'"),
                   reproduce='Escanear en el POS una etiqueta de peso de un producto en litros: el carrito toma 500 unidades en lugar de 0,500.',
                   fix="Usar el mismo criterio de 'fraccionable' que Product.is_fractional (data-fractional en el botón del producto).")
