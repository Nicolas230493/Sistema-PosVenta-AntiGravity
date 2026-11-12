"""SPEC-AUDIT-26 Capa 2 (dinámica): stock no negativo, desposte, pesables, anulaciones, devoluciones y balanza."""
from decimal import Decimal as D

from .findings import ALTO, BAJO, CRITICO, MEDIO
from .sandbox import client_for, isolated, refresh
from .utils import line_of

LAYER = 2


def run(report, fx):
    check_oversell_auto_adjust(report, fx)
    check_fractional_sales(report, fx)
    check_reservation_cancel(report, fx)
    check_returns(report, fx)
    check_scale_resolution(report, fx)


def _movements(product, kind, ref):
    from products.models import InventoryMovement
    return sum((m.quantity for m in InventoryMovement.objects.filter(product=product, movement_type=kind, reference=ref)), D('0'))


def check_oversell_auto_adjust(report, fx):
    from sales.services import create_sale

    with isolated():
        p = fx.unit_product
        p.stock = D('1')
        p.save(update_fields=['stock'])
        sale, _ = create_sale(user=fx.cashier, cart=[{'id': p.id, 'qty': 3}], payment_method_id=fx.cash.id)
        refresh(p)
        ref = f"Venta #{sale.id}"
        adjust, out = _movements(p, 'AUTO_ADJUST_IN', ref), _movements(p, 'OUT', ref)
    report.check(LAYER, 'Venta sin stock suficiente (desposte / AUTO_ADJUST_IN)', 1)
    if p.stock != 0 or adjust != D('2') or out != D('3'):
        report.add(LAYER, CRITICO if p.stock < 0 else ALTO, 'L2-AUTOAJUSTE', 'Venta sobre stock insuficiente sin auto-ajuste correcto',
                   detail=f"Stock previo 1, vendidas 3: stock final {p.stock}, AUTO_ADJUST_IN {adjust}, OUT {out} (esperado 0 / 2 / 3).",
                   file='sales/services.py', line=line_of('sales/services.py', 'def apply_stock_for_sale'),
                   fix='SPEC-INV-02: la venta nunca se bloquea; el faltante entra como AUTO_ADJUST_IN y el stock queda en 0.')


def check_fractional_sales(report, fx):
    from sales.services import SaleError, create_sale

    with isolated():
        kg = fx.kg_product
        sale, _ = create_sale(user=fx.cashier, cart=fx.cart((kg, '0.755'), (kg, '0.250')), payment_method_id=fx.cash.id)
        refresh(kg)
        detail_qty = sum(d.quantity for d in sale.details.all())
        total = sale.total_amount
    report.check(LAYER, 'Venta de pesables con 3 decimales (dos líneas del mismo producto)', 1)
    if kg.stock != D('8.995') or detail_qty != D('1.005') or total != D('9045.00'):
        report.add(LAYER, ALTO, 'L2-PESABLE', 'Venta de pesable con decimales mal registrada',
                   detail=f"Vendidos 0,755 + 0,250 kg a $9000: stock final {kg.stock} (esperado 8.995), cantidad {detail_qty}, total ${total} (esperado $9045.00).",
                   file='sales/services.py', line=line_of('sales/services.py', 'def _item_quantity'),
                   fix='Cantidades en Decimal con 3 decimales en todo el flujo.')

    # Litros: el servidor toma `weight` para litro, pero el POS no lo envía (solo para 'kg')
    with isolated():
        lt = fx.litre_product
        try:
            sale, _ = create_sale(user=fx.cashier, cart=[{'id': lt.id, 'qty': '0.5', 'weight': None}], payment_method_id=fx.cash.id)
            qty = sale.details.first().quantity
        except SaleError as e:
            qty = f"error: {e}"
    if qty != D('0.500'):
        report.add(LAYER, ALTO, 'L2-LITROS', 'Venta de medio litro no queda en 0,500',
                   detail=f"Carrito {{qty: 0.5}} de un producto en litros → cantidad registrada {qty}.",
                   file='sales/services.py', line=line_of('sales/services.py', 'def _item_quantity'),
                   fix='Usar product.is_fractional para decidir entre weight y qty.')

    with isolated():
        try:
            create_sale(user=fx.cashier, cart=[{'id': fx.unit_product.id, 'qty': '1.5'}], payment_method_id=fx.cash.id)
            accepted = True
        except SaleError:
            accepted = False
    if accepted:
        report.add(LAYER, MEDIO, 'L2-UNIDAD-DECIMAL', 'Se aceptó 1,5 unidades de un producto por unidad',
                   file='sales/services.py', line=line_of('sales/services.py', 'def _item_quantity'),
                   fix='Rechazar decimales en unidades discretas.')


def check_reservation_cancel(report, fx):
    from sales.models import Sale
    from sales.services import cancel_sale, create_sale

    with isolated():
        p = fx.kg_product
        start = refresh(p).stock
        sale, _ = create_sale(user=fx.cashier, cart=fx.cart((p, '1.250')), customer_id=fx.customer.id,
                              status=Sale.STATUS_RESERVED, payments=[{'method_id': fx.cash.id, 'amount': '1000'}])
        after_reserve = refresh(p).stock
        cancel_sale(sale=sale, user=fx.manager, reason='Auditoría')
        after_cancel = refresh(p).stock
        back = _movements(p, 'SALE_CANCEL_IN', f"Anulación Venta #{sale.id}")
    report.check(LAYER, 'Apartado con seña y anulación (reversión de stock)', 1)
    if after_reserve != start - D('1.250') or after_cancel != start or back != D('1.250'):
        report.add(LAYER, ALTO, 'L2-ANULACION', 'La anulación de un apartado no devuelve exactamente el stock',
                   detail=f"Stock inicial {start}, tras reservar {after_reserve}, tras anular {after_cancel}, SALE_CANCEL_IN {back}.",
                   file='sales/services.py', line=line_of('sales/services.py', 'def cancel_sale'),
                   fix='cancel_sale debe sumar cada renglón y registrar SALE_CANCEL_IN.')


def check_returns(report, fx):
    from customers.models import Customer
    from finance.services import compute_expected
    from sales.models import SaleReturn
    from sales.services import create_sale

    client = client_for(fx.manager)

    # Devolución parcial de un pesable cobrado en efectivo
    with isolated():
        p = fx.kg_product
        sale, _ = create_sale(user=fx.cashier, cart=fx.cart((p, '2.000')), payment_method_id=fx.cash.id,
                              discount_amount='1000')
        detail = sale.details.first()
        stock_before = refresh(p).stock
        cash_before = compute_expected(fx.session)['expected_cash']
        client.post(f'/pos/{sale.id}/return/', {f'qty_{detail.id}': '2.000', 'reason': 'Auditoría'})
        ret = SaleReturn.objects.filter(sale=sale).first()
        stock_after = refresh(p).stock
        cash_after = compute_expected(fx.session)['expected_cash']
        paid = sale.total_amount
    report.check(LAYER, 'Devolución de venta (stock, efectivo y monto)', 1)
    if ret is None:
        report.skip(LAYER, 'Devolución: la vista no registró la devolución de prueba (revisar el formulario).')
        return
    if stock_after != stock_before + D('2.000'):
        report.add(LAYER, ALTO, 'L2-DEVOLUCION-STOCK', 'La devolución no reincorpora exactamente el stock',
                   detail=f"Stock antes {stock_before}, después {stock_after} (devueltos 2,000 kg).",
                   file='sales/views.py', line=line_of('sales/views.py', 'def sale_return'),
                   fix='Sumar qty_to_return y registrar SALE_CANCEL_IN.')
    if ret.total_amount > paid:
        report.add(1, MEDIO, 'L1-DEVOLUCION-MONTO', 'La devolución reintegra más de lo que el cliente pagó',
                   detail=f"Venta de ${paid} (con $1000 de descuento): la devolución total registra ${ret.total_amount}. "
                          'Se usa precio × cantidad sin prorratear descuentos, puntos ni recargos.',
                   file='sales/views.py', line=line_of('sales/views.py', 'item_return_amount = detail.price * qty_to_return'),
                   reproduce='Vender con descuento manual, devolver todo y comparar SaleReturn.total_amount con Sale.total_amount.',
                   fix='Prorratear (total_amount / Σ subtotales) y topear la devolución en lo cobrado.')
    if cash_after == cash_before:
        report.add(1, ALTO, 'L1-DEVOLUCION-CAJA', 'Las devoluciones en efectivo no salen de la caja',
                   detail=(f"Tras devolver ${ret.total_amount} de una venta cobrada en efectivo, el efectivo esperado del turno "
                           f"sigue en ${cash_after}. El dinero que se entrega al cliente aparece como faltante al cerrar."),
                   file='sales/views.py', line=line_of('sales/views.py', 'def sale_return'),
                   reproduce='Abrir caja, vender en efectivo, devolver desde Historial y cerrar la caja: el arqueo da faltante.',
                   fix='Registrar un CashExpense KIND_REFUND por la parte en efectivo (como cancel_sale) o preguntar el medio de reintegro.')

    # Devolución de una venta fiada que el cliente ya pagó: el saldo no puede quedar negativo
    with isolated():
        c = fx.customer
        # Auditoría 12-11 §3: el Cajero solo fía a clientes con límite de crédito fijado
        Customer.objects.filter(pk=c.pk).update(limite_credito=D('1000000'))
        sale, _ = create_sale(user=fx.cashier, cart=[{'id': fx.unit_product.id, 'qty': 1}], customer_id=c.id,
                              payment_method_id=fx.current_account.id)
        Customer.objects.filter(pk=c.pk).update(balance=D('0'))  # el cliente canceló su deuda
        points_before = refresh(c).points
        detail = sale.details.first()
        client.post(f'/pos/{sale.id}/return/', {f'qty_{detail.id}': '1', 'reason': 'Auditoría'})
        balance = refresh(c).balance
        points_after = c.points
    if points_before > 0 and points_after == points_before:
        report.add(1, BAJO, 'L1-DEVOLUCION-PUNTOS', 'La devolución total no descuenta los puntos que generó la venta',
                   detail=f"El cliente conserva {points_after} puntos de una venta devuelta por completo.",
                   file='sales/views.py', line=line_of('sales/views.py', 'def sale_return'),
                   fix='Restar los puntos proporcionales a lo devuelto (como cancel_sale).')
    if balance < 0:
        report.add(1, MEDIO, 'L1-DEVOLUCION-CC', 'Devolver una venta fiada ya pagada deja la deuda del cliente en negativo',
                   detail=f"Saldo final del cliente: ${balance}.",
                   file='sales/views.py', line=line_of('sales/views.py', 'customer.balance -= cc_amount'),
                   reproduce='Fiar una venta, registrar el pago total del cliente y luego devolver la venta.',
                   fix='Descontar como máximo el saldo deudor actual; el resto es reintegro en efectivo o saldo a favor explícito.')


def check_scale_resolution(report, fx):
    from products.barcodes import ean13_check_digit, resolve_code
    from products.models import Product

    with isolated():
        # Producto por unidad con un EAN-13 propio que empieza con 20: debe ganar el código exacto
        code = '200099900001'
        code += str(ean13_check_digit(code))
        Product.objects.filter(pk=fx.unit_product.pk).update(barcode=code)
        exact = resolve_code(code)
        # Mismo producto escaneado como UPC-A de 12 dígitos (sin el 0 inicial)
        Product.objects.filter(pk=fx.unit_product.pk).update(barcode='0' + '78900000001' + str(ean13_check_digit('078900000001')))
        upc = resolve_code(('078900000001' + str(ean13_check_digit('078900000001')))[1:])
        inactive_code = '2000124012500'[:12]
        Product.objects.filter(pk=fx.litre_product.pk).update(active=False)
        inactive = resolve_code(inactive_code + str(ean13_check_digit(inactive_code)))
    report.check(LAYER, 'Resolución de códigos (prefijo 20, UPC-A, inactivos)', 3)
    if not exact or exact['source'] != 'barcode' or exact['quantity'] is not None:
        report.add(LAYER, ALTO, 'L2-PREFIJO-20', 'Un producto con código propio que empieza con 20 se lee como etiqueta de balanza',
                   detail=f"resolve_code devolvió {exact}.", file='products/barcodes.py',
                   line=line_of('products/barcodes.py', 'def resolve_code'),
                   fix='Buscar primero el código exacto y recién después interpretar la etiqueta.')
    if upc is None:
        report.add(LAYER, BAJO, 'L2-UPC-A', 'Un UPC-A de 12 dígitos no encuentra el producto cargado con su EAN-13 (0 inicial)',
                   detail='Lectores configurados en UPC-A envían 12 dígitos; el producto está guardado con 13.',
                   file='products/barcodes.py', line=line_of('products/barcodes.py', 'def resolve_code'),
                   fix="Si el código tiene 12 dígitos, probar también '0' + código.")
    if inactive is not None:
        report.add(LAYER, MEDIO, 'L2-BALANZA-INACTIVO', 'Una etiqueta de balanza resuelve un producto desactivado',
                   file='products/barcodes.py', line=line_of('products/barcodes.py', 'def resolve_code'),
                   fix='Filtrar active=True también por PLU.')
