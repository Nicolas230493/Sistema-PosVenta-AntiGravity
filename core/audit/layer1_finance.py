"""
SPEC-AUDIT-26 Capa 1: integridad contable sobre los datos reales (solo lectura).
La prueba dinámica de la fórmula de Ganancia Neta está en sandbox_checks.
"""
import inspect
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Count

from .findings import ALTO, BAJO, CRITICO, MEDIO
from .utils import line_of as _line

LAYER = 1
MONEY = Decimal('0.01')
ZERO = Decimal('0.00')
SAMPLE = 10


def _d(value):
    return Decimal(str(value if value is not None else 0))


def _money(value):
    return _d(value).quantize(MONEY, rounding=ROUND_HALF_UP)


def _sample(ids):
    ids = list(ids)
    shown = ', '.join(f"#{i}" for i in ids[:SAMPLE])
    return shown + (f" … (+{len(ids) - SAMPLE})" if len(ids) > SAMPLE else '')


def run(report):
    check_sale_totals(report)
    check_cash_sessions(report)
    check_treasury_ledger(report)
    check_customers(report)
    check_suppliers(report)
    check_profit_formula_static(report)
    from .dyn_finance import check_pos_promotions_parity
    check_pos_promotions_parity(report)


# ---------------------------------------------------------------- ventas
def sale_total_issues():
    """
    Datos de los controles de ventas (los usan check_sale_totals y los chequeos venta.* de la SPEC-38).
    Devuelve un dict con: bad_lines [sale_id], mismatch [(sale_id, esperado, total)], empty [sale_id],
    unpaid [(sale_id, pagado, total)], overpaid_reserved [sale_id], no_method [sale_id], count.
    """
    from sales.models import Sale, SaleDetail, SalePayment

    lines = defaultdict(lambda: ZERO)
    bad_lines = []
    for detail_id, sale_id, qty, price, subtotal in SaleDetail.objects.values_list(
            'id', 'sale_id', 'quantity', 'price', 'subtotal').iterator():
        expected = (_d(qty) * _d(price)).quantize(MONEY, rounding=ROUND_HALF_UP)
        if _money(subtotal) != expected:
            bad_lines.append(sale_id)
        lines[sale_id] += _money(subtotal)

    paid = defaultdict(lambda: ZERO)
    for sale_id, amount in SalePayment.objects.values_list('sale_id', 'amount').iterator():
        paid[sale_id] += _money(amount)

    mismatch, empty, unpaid, overpaid_reserved, no_method = [], [], [], [], []
    sales = Sale.objects.values_list(
        'id', 'status', 'total_amount', 'discount_amount', 'points_discount', 'surcharge_amount', 'payment_method_id')
    count = 0
    for sale_id, status, total, discount, points, surcharge, method_id in sales.iterator():
        count += 1
        total = _money(total)
        if sale_id not in lines:
            if status != Sale.STATUS_CANCELLED:
                empty.append(sale_id)
            continue
        expected = lines[sale_id] - _money(discount) - _money(points) + _money(surcharge)
        if expected != total:
            mismatch.append((sale_id, expected, total))
        if status == Sale.STATUS_COMPLETED:
            if sale_id in paid:
                if paid[sale_id] != total:
                    unpaid.append((sale_id, paid[sale_id], total))
            elif not method_id:
                no_method.append(sale_id)
        elif status == Sale.STATUS_RESERVED and paid.get(sale_id, ZERO) > total:
            overpaid_reserved.append(sale_id)
    return {'bad_lines': bad_lines, 'mismatch': mismatch, 'empty': empty, 'unpaid': unpaid,
            'overpaid_reserved': overpaid_reserved, 'no_method': no_method, 'count': count, 'lines': lines,
            'paid': paid}


def check_sale_totals(report):
    issues = sale_total_issues()
    bad_lines, mismatch, empty = issues['bad_lines'], issues['mismatch'], issues['empty']
    unpaid, overpaid_reserved, no_method, count = (issues['unpaid'], issues['overpaid_reserved'],
                                                   issues['no_method'], issues['count'])
    report.check(LAYER, 'Renglones vs. total de cada venta', count)

    if bad_lines:
        report.add(LAYER, ALTO, 'L1-SUBTOTAL', 'Renglones cuyo subtotal no es round(cantidad × precio, 2)',
                   detail=f"{len(bad_lines)} renglones en las ventas {_sample(sorted(set(bad_lines)))}.",
                   file='sales/models.py', line=_line('sales/models.py', 'def save', after='class SaleDetail'),
                   reproduce='SELECT id FROM sales_saledetail WHERE ROUND(quantity*price, 2) <> subtotal;',
                   fix='SaleDetail.save() ya recalcula el subtotal: buscar escrituras con .update() o bulk_create que lo salteen.')
    if mismatch:
        sid, exp, tot = mismatch[0]
        report.add(LAYER, CRITICO, 'L1-TOTAL', 'Ventas cuyo total no coincide con sus renglones',
                   detail=(f"{len(mismatch)} ventas: {_sample(m[0] for m in mismatch)}. Ejemplo #{sid}: "
                           f"renglones − descuentos + recargo = ${exp}, Sale.total_amount = ${tot}."),
                   file='sales/services.py', line=_line('sales/services.py', 'final_total = total_items'),
                   reproduce=f"Comparar Σ SaleDetail.subtotal − discount_amount − points_discount + surcharge_amount con total_amount de la venta #{sid}.",
                   fix='Revisar quién modificó la venta o sus renglones fuera de create_sale (admin, scripts, devoluciones).')
    if unpaid:
        sid, p, tot = unpaid[0]
        report.add(LAYER, CRITICO, 'L1-PAGOS', 'Ventas completadas cuyos pagos no suman el total',
                   detail=f"{len(unpaid)} ventas: {_sample(u[0] for u in unpaid)}. Ejemplo #{sid}: pagos ${p} vs. total ${tot}.",
                   file='sales/services.py', line=_line('sales/services.py', 'def _validate_payments_total'),
                   reproduce=f"Σ SalePayment.amount de la venta #{sid} ≠ total_amount.",
                   fix='Toda venta COMPLETED debe tener Σ pagos == total. Revisar el flujo que la generó.')
    if overpaid_reserved:
        report.add(LAYER, ALTO, 'L1-SENA', 'Apartados con seña mayor al total',
                   detail=f"Ventas {_sample(overpaid_reserved)}.",
                   file='sales/services.py', line=_line('sales/services.py', 'def _validate_payments_total'),
                   fix='La seña nunca puede superar el total del pedido.')
    if empty:
        report.add(LAYER, MEDIO, 'L1-SIN-RENGLONES', 'Ventas activas sin renglones',
                   detail=f"{len(empty)} ventas: {_sample(empty)}.",
                   reproduce='Ventas con status COMPLETED/RESERVED y ningún SaleDetail.',
                   fix='Una venta sin renglones no debería existir: revisar cargas manuales desde el admin.')
    if no_method:
        report.add(LAYER, MEDIO, 'L1-SIN-COBRO', 'Ventas completadas sin pagos ni medio de pago',
                   detail=f"{len(no_method)} ventas: {_sample(no_method)}. No entran en el arqueo de ningún turno.",
                   fix='Asignar el medio de pago o anular la venta.')


# ---------------------------------------------------------------- caja chica / doble caja
def check_cash_sessions(report):
    from finance.models import CashExpense, CashSession, TreasuryMovement
    from finance.services import compute_expected

    open_ids = list(CashSession.objects.filter(is_open=True).values_list('id', flat=True))
    if len(open_ids) > 1:
        report.add(LAYER, CRITICO, 'L1-CAJAS-ABIERTAS', 'Más de una caja abierta a la vez',
                   detail=f"Sesiones abiertas: {_sample(open_ids)}.", file='finance/models.py',
                   line=_line('finance/models.py', 'unique_open_cash_session'),
                   fix='Debe existir una sola sesión abierta (restricción unique_open_cash_session).')

    # Rendiciones duplicadas por turno y canal
    dup = (TreasuryMovement.objects.filter(category__in=[TreasuryMovement.SHIFT_CLOSE_CASH, TreasuryMovement.SHIFT_CLOSE_DIGITAL])
           .values('related_session_id', 'category').annotate(n=Count('id')).filter(n__gt=1))
    dup = list(dup)
    if dup:
        report.add(LAYER, CRITICO, 'L1-RENDICION-DUP', 'Turnos rendidos más de una vez a Caja Grande',
                   detail='; '.join(f"Caja #{d['related_session_id']} {d['category']} ×{d['n']}" for d in dup[:SAMPLE]),
                   file='finance/treasury.py', line=_line('finance/treasury.py', 'def transfer_session_close'),
                   fix='Anular el asiento duplicado con un contraasiento y verificar que la restricción unique_shift_close_transfer exista en la base.')

    # Retiros a Caja Grande sin su asiento espejo, y retiros repetidos (doble clic)
    orphan = list(CashExpense.objects.filter(kind=CashExpense.KIND_TREASURY_TRANSFER, treasury_movement__isnull=True)
                  .values_list('id', flat=True))
    if orphan:
        report.add(LAYER, CRITICO, 'L1-RETIRO-HUERFANO', 'Retiros de Caja Chica que no ingresaron a Caja Grande',
                   detail=f"CashExpense TREASURY_TRANSFER sin TreasuryMovement: {_sample(orphan)}. El dinero salió del cajón y no figura en la caja fuerte.",
                   file='finance/treasury.py', line=_line('finance/treasury.py', 'def shift_relief'),
                   fix='Los retiros deben crearse solo con treasury.shift_relief (asiento espejo en la misma transacción).')
    transfers = defaultdict(list)
    for exp_id, session_id, amount, date in CashExpense.objects.filter(kind=CashExpense.KIND_TREASURY_TRANSFER).values_list(
            'id', 'session_id', 'amount', 'date').order_by('session_id', 'date'):
        transfers[(session_id, _money(amount))].append((exp_id, date))
    repeated = []
    for (session_id, amount), rows in transfers.items():
        for (id_a, date_a), (id_b, date_b) in zip(rows, rows[1:]):
            if date_a and date_b and date_b - date_a <= timedelta(seconds=10):
                repeated.append(f"Caja #{session_id} ${amount} (#{id_a}/#{id_b})")
    if repeated:
        report.add(LAYER, MEDIO, 'L1-RETIRO-DOBLE', 'Retiros a Caja Grande repetidos con segundos de diferencia',
                   detail='; '.join(repeated[:SAMPLE]) + '. Posible doble envío del formulario.',
                   file='finance/views.py', line=_line('finance/views.py', 'def treasury_relief'),
                   fix='Deshabilitar el botón al enviar y/o exigir un token de idempotencia en el POST.')

    altered, missing, wrong, count = shift_close_issues()
    missing_transfer = [f"Caja #{sid} {cat} (debía rendir ${want})" for sid, cat, want in missing]
    wrong_transfer = [f"Caja #{sid} {cat}: rindió ${have}, correspondía ${want}" for sid, cat, have, want in wrong]
    report.check(LAYER, 'Turnos cerrados: esperado congelado y rendición', count)

    if altered:
        sid, cash, new_cash, dig, new_dig = altered[0]
        report.add(LAYER, ALTO, 'L1-TURNO-ALTERADO', 'Turnos cerrados cuyo esperado cambió después del cierre',
                   detail=(f"{len(altered)} turnos: {_sample(a[0] for a in altered)}. Ejemplo Caja #{sid}: "
                           f"efectivo congelado ${cash} → hoy da ${new_cash}; digital ${dig} → ${new_dig}."),
                   file='finance/services.py', line=_line('finance/services.py', 'def session_sale_payments'),
                   reproduce=f"compute_expected(CashSession.objects.get(pk={sid})) vs. expected_cash/expected_digital guardados.",
                   fix=('Un turno cerrado es inmutable (SPEC-FIX-25): algún movimiento posterior (anulación, cobro de '
                        'cliente con fecha dentro del turno, venta con cash_session vieja) se sigue contando en él. '
                        'Si son turnos anteriores a SPEC-FIX-25 la diferencia es histórica.'))
    if missing_transfer:
        report.add(LAYER, ALTO, 'L1-RENDICION-FALTA', 'Turnos cerrados sin rendición a Caja Grande',
                   detail='; '.join(missing_transfer[:SAMPLE]) + (f" (+{len(missing_transfer) - SAMPLE})" if len(missing_transfer) > SAMPLE else ''),
                   file='finance/treasury.py', line=_line('finance/treasury.py', 'def transfer_session_close'),
                   fix='El cierre debe rendir efectivo (declarado − fondo) y digital (esperado) en la misma transacción.')
    if wrong_transfer:
        report.add(LAYER, ALTO, 'L1-RENDICION-MONTO', 'Rendiciones de turno con monto distinto al cierre',
                   detail='; '.join(wrong_transfer[:SAMPLE]),
                   file='finance/treasury.py', line=_line('finance/treasury.py', 'def transfer_session_close'),
                   fix='Rendición efectivo = declarado − fondo próximo turno; digital = esperado digital.')


def shift_close_issues():
    """Turnos cerrados: esperado alterado, rendición faltante [(id, categoría, monto)] y rendición distinta."""
    from finance.models import CashSession, TreasuryMovement
    from finance.services import compute_expected

    # Turnos cerrados: el esperado congelado debe seguir dando lo mismo; la rendición debe coincidir
    first_treasury = TreasuryMovement.objects.order_by('date').values_list('date', flat=True).first()
    closes = defaultdict(dict)
    for session_id, category, amount in TreasuryMovement.objects.filter(
            category__in=[TreasuryMovement.SHIFT_CLOSE_CASH, TreasuryMovement.SHIFT_CLOSE_DIGITAL]).values_list(
            'related_session_id', 'category', 'amount'):
        closes[session_id][category] = _money(amount)

    altered, wrong_transfer, missing_transfer = [], [], []
    closed = CashSession.objects.filter(is_open=False, expected_cash__isnull=False).select_related('user')
    count = 0
    for session in closed.iterator():
        count += 1
        recomputed = compute_expected(session)
        if recomputed['expected_cash'] != _money(session.expected_cash) or (
                session.expected_digital is not None and recomputed['expected_digital'] != _money(session.expected_digital)):
            altered.append((session.id, session.expected_cash, recomputed['expected_cash'],
                            session.expected_digital, recomputed['expected_digital']))
        if session.declared_cash is None or session.next_shift_float is None:
            continue
        if first_treasury is None or (session.end_date and session.end_date < first_treasury):
            continue
        want_cash = max(ZERO, _money(session.declared_cash) - _money(session.next_shift_float))
        want_digital = _money(session.expected_digital or 0)
        got = closes.get(session.id, {})
        for category, want in ((TreasuryMovement.SHIFT_CLOSE_CASH, want_cash),
                               (TreasuryMovement.SHIFT_CLOSE_DIGITAL, want_digital)):
            have = got.get(category)
            if want > 0 and have is None:
                missing_transfer.append((session.id, category, want))
            elif have is not None and have != want:
                wrong_transfer.append((session.id, category, have, want))
    return altered, missing_transfer, wrong_transfer, count


def treasury_ledger_state():
    """(cuenta, Σ efectivo, Σ digital, primer corte de la cadena, movimiento que dejó saldo negativo, cantidad)."""
    from finance.models import TreasuryAccount, TreasuryMovement

    account = TreasuryAccount.objects.filter(pk=1).first()
    cash = digital = ZERO
    broken = negative = None
    count = 0
    for mov in TreasuryMovement.objects.order_by('id').iterator():
        count += 1
        signed = _money(mov.amount) if mov.direction == TreasuryMovement.IN else -_money(mov.amount)
        if mov.channel == TreasuryMovement.CASH:
            cash += signed
        else:
            digital += signed
        if broken is None and (cash != _money(mov.cash_balance_after) or digital != _money(mov.digital_balance_after)):
            broken = (mov.id, cash, mov.cash_balance_after, digital, mov.digital_balance_after)
        if negative is None and (cash < 0 or digital < 0):
            negative = (mov.id, cash, digital)
    return account, cash, digital, broken, negative, count


def treasury_balance_drift():
    """None si el saldo de Caja Grande coincide con su libro mayor; si no, los dos pares de saldos."""
    account, cash, digital, _broken, _negative, count = treasury_ledger_state()
    if account and count and (_money(account.cash_balance) != cash or _money(account.digital_balance) != digital):
        return {'cash_balance': _money(account.cash_balance), 'digital_balance': _money(account.digital_balance),
                'ledger_cash': cash, 'ledger_digital': digital}
    return None


def check_treasury_ledger(report):
    account, cash, digital, broken, negative, count = treasury_ledger_state()
    if negative:
        mid, neg_cash, neg_digital = negative
        report.add(LAYER, ALTO, 'L1-TESORERIA-NEGATIVA', 'Caja Grande quedó con saldo negativo',
                   detail=f"Tras el movimiento #{mid}: efectivo ${neg_cash}, digital ${neg_digital}.",
                   file='finance/treasury.py', line=_line('finance/treasury.py', 'def record_movement'),
                   fix='record_movement rechaza egresos sin saldo: revisar asientos cargados por fuera del servicio.')
    report.check(LAYER, 'Libro mayor de Caja Grande', count)
    if broken:
        mid, c, ca, d, da = broken
        report.add(LAYER, ALTO, 'L1-TESORERIA-CADENA', 'El saldo resultante de Caja Grande no sigue la suma de movimientos',
                   detail=f"Primer corte en el movimiento #{mid}: suma efectivo ${c} vs. guardado ${ca}; digital ${d} vs. ${da}.",
                   file='finance/treasury.py', line=_line('finance/treasury.py', 'def record_movement'),
                   fix='Todo cambio de saldo debe pasar por record_movement (bloqueo + asiento con saldo resultante).')
    if account and count and (_money(account.cash_balance) != cash or _money(account.digital_balance) != digital):
        report.add(LAYER, CRITICO, 'L1-TESORERIA-SALDO', 'El saldo de Caja Grande no coincide con su libro mayor',
                   detail=(f"TreasuryAccount: efectivo ${account.cash_balance}, digital ${account.digital_balance}; "
                           f"Σ movimientos: efectivo ${cash}, digital ${digital}."),
                   file='finance/models.py', line=_line('finance/models.py', 'class TreasuryAccount'),
                   fix='Alguien editó el saldo a mano (admin) o hubo un movimiento fuera de record_movement.')


def customer_balance_drift():
    """[(cliente_id, saldo, saldo de la cuenta corriente)] distintos, y cuántos se revisaron."""
    from customers.models import CurrentAccount, Customer

    last = {}
    for customer_id, balance_after in CurrentAccount.objects.order_by('customer_id', 'date', 'id').values_list(
            'customer_id', 'balance_after'):
        last[customer_id] = _money(balance_after)
    drift = [(cid, _money(bal), last[cid]) for cid, bal in Customer.objects.filter(id__in=list(last)).values_list('id', 'balance')
             if _money(bal) != last[cid]]
    return drift, len(last)


def supplier_balance_drift():
    """[(proveedor_id, saldo, saldo de la cuenta)] distintos, y cuántos se revisaron."""
    from suppliers.models import Supplier, SupplierAccountMovement as Mov

    last = {}
    for supplier_id, balance_after in Mov.objects.order_by('supplier_id', 'date', 'id').values_list('supplier_id', 'balance_after'):
        last[supplier_id] = _money(balance_after)
    drift = [(sid, _money(bal), last[sid]) for sid, bal in Supplier.objects.filter(id__in=list(last)).values_list('id', 'balance')
             if _money(bal) != last[sid]]
    return drift, len(last)


# ---------------------------------------------------------------- clientes
def check_customers(report):
    from customers.models import CurrentAccount, Customer
    from sales.services import DEFAULT_CUSTOMER_DNI

    negative = list(Customer.objects.filter(balance__lt=0).values_list('id', flat=True))
    if negative:
        report.add(LAYER, ALTO, 'L1-DEUDA-NEGATIVA', 'Clientes con deuda negativa',
                   detail=f"Clientes {_sample(negative)}. El comercio le debería dinero al cliente sin que exista saldo a favor.",
                   file='customers/views.py', line=_line('customers/views.py', 'def customer_payment'),
                   fix='Un pago no puede superar la deuda (o debe registrarse como saldo a favor explícito).')
    neg_points = list(Customer.objects.filter(points__lt=0).values_list('id', flat=True))
    if neg_points:
        report.add(LAYER, ALTO, 'L1-PUNTOS-NEGATIVOS', 'Clientes con puntos negativos',
                   detail=f"Clientes {_sample(neg_points)}.", file='sales/services.py',
                   line=_line('sales/services.py', 'def _add_points'),
                   fix='_add_points nunca baja de cero: revisar ediciones manuales.')
    cf = Customer.objects.filter(dni_cuit=DEFAULT_CUSTOMER_DNI).first()
    if cf and (cf.points or cf.balance):
        report.add(LAYER, MEDIO, 'L1-CONSUMIDOR-FINAL', 'El Consumidor Final tiene puntos o deuda',
                   detail=f"Cliente #{cf.id}: {cf.points} puntos, saldo ${cf.balance}.",
                   file='sales/services.py', line=_line('sales/services.py', 'def points_earned'),
                   fix='Consumidor Final no acumula puntos ni puede fiar: poner ambos en cero.')

    drift, checked = customer_balance_drift()
    report.check(LAYER, 'Saldo de clientes vs. cuenta corriente', checked)
    if drift:
        cid, bal, led = drift[0]
        report.add(LAYER, MEDIO, 'L1-CC-CLIENTE', 'Saldo del cliente distinto del último movimiento de su cuenta corriente',
                   detail=f"{len(drift)} clientes: {_sample(d[0] for d in drift)}. Ejemplo #{cid}: saldo ${bal}, cuenta corriente ${led}.",
                   file='customers/forms.py',
                   fix='El saldo solo debe cambiar con un movimiento de cuenta corriente (no editarlo en el formulario/admin).')


# ---------------------------------------------------------------- proveedores
def check_suppliers(report):
    from finance.models import CashExpense, TreasuryMovement
    from products.models import PurchaseOrder
    from suppliers.models import Supplier, SupplierAccountMovement as Mov

    dup = list(Mov.objects.filter(movement_type=Mov.CREDIT, purchase_order__status='PAID')
               .values('purchase_order_id').annotate(n=Count('id')).filter(n__gt=1))
    if dup:
        report.add(LAYER, CRITICO, 'L1-OC-PAGO-DUP', 'Órdenes de compra PAGADAS con más de un pago',
                   detail='; '.join(f"OC #{d['purchase_order_id']} ×{d['n']}" for d in dup[:SAMPLE]),
                   file='suppliers/services.py',
                   fix='Una OC pagada debe tener un único movimiento CREDIT: revertir el duplicado.')
    paid_no_mov = list(PurchaseOrder.objects.filter(status='PAID').exclude(
        account_movements__movement_type=Mov.CREDIT).values_list('id', flat=True))
    if paid_no_mov and Mov.objects.filter(purchase_order__isnull=False).exists():
        report.add(LAYER, BAJO, 'L1-OC-PAGADA-SIN-PAGO', 'Órdenes de compra PAGADAS sin movimiento de pago asociado',
                   detail=f"OC {_sample(paid_no_mov)}. Pueden ser anteriores a la cuenta corriente de proveedores.",
                   fix='Verificar que el pago figure en la cuenta del proveedor.')

    no_cash = list(Mov.objects.filter(movement_type=Mov.CREDIT, payment_source=Mov.SOURCE_CASH, cash_expense__isnull=True)
                   .values_list('id', flat=True))
    no_treasury = list(Mov.objects.filter(movement_type=Mov.CREDIT, payment_source__in=Mov.TREASURY_SOURCES,
                                          treasury_movement__isnull=True).values_list('id', flat=True))
    if no_cash or no_treasury:
        report.add(LAYER, ALTO, 'L1-PAGO-SIN-SALIDA', 'Pagos a proveedor que no descontaron dinero de ninguna caja',
                   detail=f"Caja Chica sin egreso: {_sample(no_cash) or '—'}; Caja Grande sin asiento: {_sample(no_treasury) or '—'}.",
                   file='suppliers/services.py',
                   fix='El pago debe crear el CashExpense o TreasuryMovement en la misma transacción.')
    orphan_exp = list(CashExpense.objects.filter(kind=CashExpense.KIND_SUPPLIER_PAYMENT, supplier_movement__isnull=True)
                      .values_list('id', flat=True))
    orphan_tm = list(TreasuryMovement.objects.filter(category=TreasuryMovement.SUPPLIER_PAYMENT, supplier_movement__isnull=True)
                     .values_list('id', flat=True))
    if orphan_exp or orphan_tm:
        report.add(LAYER, MEDIO, 'L1-PAGO-HUERFANO', 'Egresos "Pago a Proveedor" sin movimiento en la cuenta del proveedor',
                   detail=f"CashExpense: {_sample(orphan_exp) or '—'}; TreasuryMovement: {_sample(orphan_tm) or '—'}. La deuda del proveedor no bajó.",
                   file='suppliers/services.py',
                   fix='Registrar los pagos a proveedor solo desde su cuenta corriente.')

    drift, checked = supplier_balance_drift()
    report.check(LAYER, 'Saldo de proveedores vs. cuenta corriente', checked)
    if drift:
        sid, bal, led = drift[0]
        report.add(LAYER, MEDIO, 'L1-CC-PROVEEDOR', 'Saldo del proveedor distinto de su cuenta corriente',
                   detail=f"{len(drift)} proveedores: {_sample(d[0] for d in drift)}. Ejemplo #{sid}: saldo ${bal}, cuenta ${led}.",
                   file='suppliers/services.py', fix='El saldo solo debe cambiar con movimientos de su cuenta.')
    negative = list(Supplier.objects.filter(balance__lt=0).values_list('id', flat=True))
    if negative:
        report.add(LAYER, MEDIO, 'L1-PROVEEDOR-NEGATIVO', 'Proveedores con saldo negativo (se les pagó de más)',
                   detail=f"Proveedores {_sample(negative)}.", file='suppliers/services.py',
                   fix='Validar que un pago no supere la deuda, o registrarlo como anticipo explícito.')


# ---------------------------------------------------------------- ganancia neta (estático)
def check_profit_formula_static(report):
    from finance import services
    from finance.models import TreasuryMovement as TM

    forbidden = {TM.SUPPLIER_PAYMENT, TM.OWNER_DRAW, TM.FLOAT_TO_POS, TM.SHIFT_CLOSE_CASH, TM.SHIFT_CLOSE_DIGITAL,
                 TM.SHIFT_RELIEF, TM.CAPITAL_IN, TM.OTHER_IN}
    leaked = forbidden & set(TM.OPERATING_EXPENSE_CATEGORIES)
    if leaked:
        report.add(LAYER, CRITICO, 'L1-GN-CATEGORIAS', 'Movimientos no operativos restan en la Ganancia Neta',
                   detail=f"OPERATING_EXPENSE_CATEGORIES incluye {sorted(leaked)}.",
                   file='finance/models.py', line=_line('finance/models.py', 'OPERATING_EXPENSE_CATEGORIES'),
                   fix='Solo PAYROLL, PURCHASE_EXPENSE, FIXED_EXPENSE y ADMIN_EXPENSE son gasto operativo.')
    source = inspect.getsource(services.net_profit)
    if 'KIND_EXPENSE' not in source:
        report.add(LAYER, CRITICO, 'L1-GN-EGRESOS', 'La Ganancia Neta no filtra los egresos de caja por tipo',
                   detail='net_profit() no usa CashExpense.KIND_EXPENSE: pagos a proveedor y retiros a Caja Grande restarían como gasto.',
                   file='finance/services.py', line=_line('finance/services.py', 'def net_profit'),
                   fix='Filtrar CashExpense por kind=KIND_EXPENSE.')
    report.check(LAYER, 'Fórmula de Ganancia Neta (categorías)', 1)
