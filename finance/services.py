"""Lógica de caja y rentabilidad (SPEC-FIN-06)."""
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone

from core.access import require_action
from customers.models import Payment
from products.models import InventoryMovement, StockLoss
from sales.models import Sale, SaleDetail, SalePayment, SaleReturn, SaleReturnDetail

from .models import CashExpense, CashSession, PaymentMethod
from .treasury import TreasuryError, operating_expenses, session_float_in, transfer_session_close

ZERO = Decimal('0.00')
# SPEC-PROD-30 §30.3.1: avisos de equipos con ventas offline que cuentan para bloquear el cierre.
# Un equipo que no avisa hace más de esto se considera fuera de uso (el bloqueo no queda para siempre).
PENDING_DEVICE_WINDOW_HOURS = 12
CASH_METHOD_NAME = 'Efectivo'


class CashError(Exception):
    """Error de validación de caja (mensaje apto para el usuario)."""


def _sum(queryset, field):
    return queryset.aggregate(total=models.Sum(field))['total'] or ZERO


def _money(value):
    return Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def session_sales(session):
    """Ventas de una sesión de caja (por FK; las ventas previas a la FK se asocian por cajero y horario)."""
    legacy = models.Q(cash_session__isnull=True, user=session.user, fecha_hora__gte=session.start_date)
    if session.end_date:
        legacy &= models.Q(fecha_hora__lte=session.end_date)
    return Sale.objects.filter(models.Q(cash_session=session) | legacy)


def session_sale_payments(session):
    """
    Cobros ingresados en el turno (SPEC-POS-08): incluye señas y saldos de apartados
    cobrados en este turno aunque la venta se haya creado en otro.
    SPEC-FIX-25 BUG-04: se excluyen solo los cobros de ventas anuladas DURANTE este turno con
    devolución (el dinero sale del mismo cajón). Si la anulación ocurre después del cierre, el
    turno no cambia: la devolución es un egreso del turno en que se anula.
    """
    legacy = models.Q(cash_session__isnull=True, sale__in=session_sales(session))
    cancelled_here = models.Q(sale__cancelled_at__gte=session.start_date)
    if session.end_date:
        cancelled_here &= models.Q(sale__cancelled_at__lte=session.end_date)
    refunded = models.Q(sale__status=Sale.STATUS_CANCELLED, sale__refund_on_cancel=True) & (
        cancelled_here | models.Q(sale__cancelled_at__isnull=True)
    )
    return SalePayment.objects.filter(
        models.Q(cash_session=session) | legacy
    ).exclude(refunded)


def session_unitemized_sales(session):
    """Ventas completadas sin SalePayment (cargadas fuera del POS): se cobran por Sale.payment_method."""
    return session_sales(session).filter(status=Sale.STATUS_COMPLETED, payments__isnull=True)


def session_customer_payments(session):
    # La caja es única para el comercio: cuenta todo cobro a clientes del turno, lo registre quien lo registre
    payments = Payment.objects.filter(date__gte=session.start_date)
    if session.end_date:
        payments = payments.filter(date__lte=session.end_date)
    return payments


def compute_expected(session):
    """Efectivo y digital esperados del turno, calculados siempre en el servidor."""
    cash_method = PaymentMethod.objects.filter(name=CASH_METHOD_NAME).first()
    payments = session_sale_payments(session)
    unitemized = session_unitemized_sales(session)
    customer_payments = session_customer_payments(session)

    sales_cash = _sum(payments.filter(payment_method=cash_method), 'amount')
    sales_cash += _sum(unitemized.filter(payment_method=cash_method), 'total_amount')
    customer_payments_cash = _sum(customer_payments.filter(payment_method=cash_method), 'amount')
    expenses_total = _sum(session.expenses.all(), 'amount')
    transfers = _sum(session.expenses.filter(kind=CashExpense.KIND_TREASURY_TRANSFER), 'amount')
    # SPEC-FIN-22: el fondeo desde Caja Grande entra al cajón
    float_in = session_float_in(session)
    digital = _sum(payments.filter(payment_method__is_digital=True), 'amount')
    digital += _sum(unitemized.filter(payment_method__is_digital=True), 'total_amount')
    digital += _sum(customer_payments.filter(payment_method__is_digital=True), 'amount')
    # SPEC-27: lo reintegrado por medio digital en devoluciones de este turno
    digital -= _sum(SaleReturn.objects.filter(cash_session=session), 'refund_digital')

    total_cash_in = sales_cash + customer_payments_cash
    # SQLite suma los DecimalField como float (ej. 212085.700000000): se redondea a centavos
    return {
        'cash_in': _money(total_cash_in),
        'expenses': _money(expenses_total),
        'treasury_transfers': _money(transfers),
        'float_in': _money(float_in),
        'expected_cash': _money(session.initial_amount + float_in + total_cash_in - expenses_total),
        'expected_digital': _money(digital),
    }


def refresh_session_totals(session):
    """Recalcula los totales de la sesión. Debe llamarse dentro de transaction.atomic()."""
    expected = compute_expected(session)
    session.total_sales_cash = expected['cash_in']
    session.total_expenses = expected['expenses']
    session.total_sales_digital = expected['expected_digital']
    session.expected_final_amount = expected['expected_cash']
    session.save()
    return expected


def payment_method_summary(session):
    """Cobros de ventas del turno agrupados por medio de pago."""
    totals = {}
    for row in session_sale_payments(session).values('payment_method__name').annotate(total=models.Sum('amount')):
        totals[row['payment_method__name']] = totals.get(row['payment_method__name'], ZERO) + row['total']
    for row in session_unitemized_sales(session).values('payment_method__name').annotate(total=models.Sum('total_amount')):
        totals[row['payment_method__name']] = totals.get(row['payment_method__name'], ZERO) + row['total']
    return [{'payment_method__name': name, 'total': total} for name, total in sorted(totals.items(), key=lambda i: i[0] or '')]


def session_stock_summary(session):
    """Kilos/unidades vendidos vs. auto-ajustes por desposte (SPEC-INV-02, auditoría de turno)."""
    sales = session_sales(session)
    refs = [f"Venta #{sale_id}" for sale_id in sales.values_list('id', flat=True)]
    sold = SaleDetail.objects.filter(sale__in=sales).values(
        'product_id', 'product__name', 'product__unit'
    ).annotate(total=models.Sum('quantity')).order_by('product__name')
    adjustments = dict(
        InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN', reference__in=refs)
        .values_list('product_id').annotate(total=models.Sum('quantity'))
    )
    return [
        {
            'product': row['product__name'] or 'Prod. Eliminado',
            'unit': row['product__unit'] or '',
            'sold': row['total'],
            'auto_adjusted': adjustments.get(row['product_id'], Decimal('0')),
        }
        for row in sold
    ]


def session_forced_adjustments(session):
    """
    SPEC-FIN-06 §6.2 — Panel de Ajustes Forzosos: cada AUTO_ADJUST_IN generado por ventas
    del turno, valuado al precio unitario cobrado en esa venta.
    """
    sales = {f"Venta #{sale_id}": sale_id for sale_id in session_sales(session).values_list('id', flat=True)}
    movements = InventoryMovement.objects.filter(
        movement_type='AUTO_ADJUST_IN', reference__in=list(sales)
    ).select_related('product', 'user').order_by('date')

    prices = {
        (row['sale_id'], row['product_id']): row['price']
        for row in SaleDetail.objects.filter(sale_id__in=sales.values()).values('sale_id', 'product_id', 'price')
    }
    rows = []
    total_amount = ZERO
    for mov in movements:
        sale_id = sales[mov.reference]
        price = prices.get((sale_id, mov.product_id), mov.product.price)
        amount = (mov.quantity * price).quantize(Decimal('0.01'))
        total_amount += amount
        rows.append({
            'date': mov.date,
            'sale_id': sale_id,
            'product': mov.product.name,
            'unit': mov.product.unit,
            'quantity': mov.quantity,
            'unit_price': price,
            'amount': amount,
            'user': mov.user.username if mov.user else '-',
        })
    return rows, total_amount


def devices_with_pending_sales(session=None):
    """Equipos que en las últimas PENDING_DEVICE_WINDOW_HOURS informaron ventas offline sin sincronizar."""
    from datetime import timedelta
    from .models import PosDevice

    if settings.SECURE_OFFLINE_ENABLED:
        if session is None:
            return []
        from types import SimpleNamespace
        from sales.models import OfflineContext

        now = timezone.now()
        cutoff = now - timedelta(seconds=90)
        contexts = OfflineContext.objects.filter(cash_session=session).select_related('terminal', 'operator').order_by('-issued_at')
        issues = []
        seen = set()
        for context in contexts:
            latest = context.terminal_id not in seen
            seen.add(context.terminal_id)
            if context.terminal.revoked_at:
                state = 'Revocada'
            elif context.announced_pending:
                state = 'Pendientes conocidos'
            elif context.last_seen_at is None:
                state = 'Estado desconocido'
            elif context.last_seen_at < cutoff or context.expires_at <= now:
                state = 'Desconectada'
            else:
                continue
            if latest or context.announced_pending:
                issues.append(SimpleNamespace(
                    pending_sales=context.announced_pending, label=context.terminal.name, user=context.operator,
                    last_seen=context.last_seen_at or context.issued_at, state=state,
                ))
        # Ventas de esta caja que llegaron con conflicto: se concilian antes de cerrar (registrarlas
        # después exigiría reabrir la caja). Las rechazadas o resueltas por otro circuito ya no cuentan.
        from sales.models import OfflineConflict
        in_review = OfflineConflict.objects.filter(
            operation__context__cash_session=session, operation__sale__isnull=True, resolved_at__isnull=True,
        ).values('operation').distinct().count()
        if in_review:
            issues.append(SimpleNamespace(
                pending_sales=in_review, label='Conciliación offline', user=None, last_seen=now,
                state='En revisión',
            ))
        return issues

    since = timezone.now() - timedelta(hours=PENDING_DEVICE_WINDOW_HOURS)
    return PosDevice.objects.filter(pending_sales__gt=0, last_seen__gte=since).select_related('user').order_by('-last_seen')


def pending_sales_message(devices):
    if settings.SECURE_OFFLINE_ENABLED:
        detail = ', '.join(f'{device.label}: {device.state}' for device in devices)
        return f'Hay terminales sin confirmar en esta caja ({detail}). Sincronizá o solicitá un cierre excepcional.'
    total = sum(d.pending_sales for d in devices)
    detail = '; '.join(
        f"{d.label or 'equipo'} ({d.user.username if d.user else 'sin usuario'}): {d.pending_sales}" for d in devices)
    return (f"No se puede cerrar la caja: hay {total} venta{'s' if total != 1 else ''} sin conexión todavía sin "
            f"sincronizar ({detail}). Abrí el POS en ese equipo con internet y tocá «Sincronizar ahora»; "
            f"si no, esas ventas entrarían al turno siguiente y el arqueo daría un faltante falso.")


def close_session(*, user, declared_cash, declared_digital, notes='', next_shift_float=None, force_pending=False):
    """
    SPEC-FIN-06 §6.1: cierre ciego. El esperado se calcula aquí, en el POST de cierre;
    la diferencia queda registrada de forma irreversible.
    SPEC-FIN-22 §22.2: en la misma transacción se rinde a Caja Grande el efectivo declarado
    menos el fondo que queda en el cajón (`next_shift_float`, por defecto el monto inicial)
    y los cobros digitales del turno.
    """
    require_action(user, 'close_cash')
    if force_pending:
        require_action(user, 'resolve_sync_conflicts')
    if declared_cash is None or declared_digital is None:
        raise CashError("Debe informar el efectivo contado y el total de comprobantes digitales.")
    if declared_cash < 0 or declared_digital < 0:
        raise CashError("Los montos declarados no pueden ser negativos.")
    if next_shift_float is not None:
        if next_shift_float < 0:
            raise CashError("El fondo para el próximo turno no puede ser negativo.")
        if next_shift_float > declared_cash:
            raise CashError("El fondo para el próximo turno no puede superar el efectivo contado.")

    from core.models import ActivityLog

    # SPEC-PROD-30 §30.3.1: con ventas offline en algún equipo, el cierre se bloquea.
    # Solo el Administrador puede forzarlo (ej. un equipo roto con la cola perdida); queda registrado.
    with transaction.atomic():
        session = CashSession.get_active(for_update=True)
        if not session:
            raise CashError("No se encontró una sesión activa para cerrar.")
        pending = list(devices_with_pending_sales(session))
        if pending and not force_pending:
            if settings.SECURE_OFFLINE_ENABLED:
                raise CashError('Hay terminales sin confirmar en esta caja. Sincronizá o solicitá un cierre excepcional.')
            raise CashError(pending_sales_message(pending))
        if settings.SECURE_OFFLINE_ENABLED and force_pending and not notes.strip():
            raise CashError("Indicá un motivo para el cierre excepcional.")

        session.end_date = timezone.now()
        expected = refresh_session_totals(session)
        session.expected_cash = expected['expected_cash']
        session.expected_digital = expected['expected_digital']
        session.declared_cash = declared_cash
        session.declared_digital = declared_digital
        session.difference = declared_cash - session.expected_cash
        session.real_final_amount = declared_cash
        session.notes = notes
        session.next_shift_float = (
            next_shift_float if next_shift_float is not None else min(session.initial_amount, declared_cash)
        )
        session.is_open = False
        session.save()
        if pending or (settings.SECURE_OFFLINE_ENABLED and force_pending):
            ActivityLog.objects.create(
                user=user, action=f"Cierre forzado de Caja #{session.id} con ventas offline pendientes",
                module="Caja", details=(
                    f'{pending_sales_message(pending)} Motivo: {notes}' if settings.SECURE_OFFLINE_ENABLED
                    else pending_sales_message(pending)
                ))
        try:
            transfers = transfer_session_close(session, user)
        except TreasuryError as e:
            raise CashError(str(e))

        ActivityLog.objects.create(
            user=user,
            action=f"Cierre de Caja #{session.id} - {difference_label(session.difference)}",
            module="Caja",
            details=(
                f"Efectivo declarado ${declared_cash} / esperado ${session.expected_cash} | "
                f"Digital declarado ${declared_digital} / esperado ${session.expected_digital} | "
                f"Fondo próximo turno ${session.next_shift_float} | "
                f"Rendido a Caja Grande: {', '.join(f'{m.get_channel_display()} ${m.amount}' for m in transfers) or 'nada'}"
            ),
        )
    return session


def difference_label(difference):
    if difference is None:
        return "Sin arqueo"
    if difference == 0:
        return "Sin diferencias"
    if difference > 0:
        return f"Sobrante ${difference}"
    return f"Faltante ${abs(difference)}"


def net_profit(start, end):
    """
    SPEC-FIN-06 §6.2:
    Ganancia Neta = Ventas Netas - CMV - Gastos de Caja - Mermas
    SPEC-FIN-22 §22.4: además resta los gastos operativos y sueldos de Caja Grande.

    - Ventas Netas: ventas completadas (sin anuladas ni apartados pendientes) menos devoluciones.
    - CMV: cantidad vendida x costo congelado en SaleDetail.unit_cost, neto de devoluciones.
    - Gastos de Caja: egresos de caja (los pagos a proveedores no son gasto: ya están en el CMV;
      los retiros a Caja Grande son transferencias internas).
    - Gastos de Caja Grande: sueldos, compras de insumos, gastos fijos y de administración.
      No restan los pagos a proveedores, retiros del dueño, rendiciones ni fondeos.
    - Mermas: StockLoss valuadas al costo registrado en la baja.
    `start` y `end` son datetimes aware (intervalo [start, end)).
    """
    sales = Sale.objects.filter(status=Sale.STATUS_COMPLETED, fecha_hora__gte=start, fecha_hora__lt=end)
    gross_sales = _sum(sales, 'total_amount')

    returns = SaleReturn.objects.filter(sale__in=sales)
    returns_total = _sum(returns, 'total_amount')

    cost_expr = models.ExpressionWrapper(
        models.F('quantity') * models.F('unit_cost'), output_field=models.DecimalField(max_digits=20, decimal_places=5)
    )
    cmv = SaleDetail.objects.filter(sale__in=sales).aggregate(total=models.Sum(cost_expr))['total'] or ZERO

    # Costo de lo devuelto: se toma el unit_cost del renglón de venta original
    returned_cost = ZERO
    for row in SaleReturnDetail.objects.filter(sale_return__in=returns).values('sale_return__sale_id', 'product_id', 'quantity'):
        unit_cost = SaleDetail.objects.filter(
            sale_id=row['sale_return__sale_id'], product_id=row['product_id']
        ).values_list('unit_cost', flat=True).first() or ZERO
        returned_cost += row['quantity'] * unit_cost

    expenses = _sum(
        CashExpense.objects.filter(kind=CashExpense.KIND_EXPENSE, date__gte=start, date__lt=end), 'amount'
    )

    loss_cost = models.ExpressionWrapper(
        models.F('quantity') * models.functions.Coalesce('unit_cost', 'product__cost_price'),
        output_field=models.DecimalField(max_digits=20, decimal_places=5),
    )
    losses = StockLoss.objects.filter(date__gte=start, date__lt=end).aggregate(total=models.Sum(loss_cost))['total'] or ZERO

    q = Decimal('0.01')
    net_sales = (gross_sales - returns_total).quantize(q)
    cmv_net = (cmv - returned_cost).quantize(q)
    expenses = expenses.quantize(q)
    losses = losses.quantize(q)
    treasury_expenses = _money(operating_expenses(start, end))
    gross_profit = net_sales - cmv_net
    profit = gross_profit - expenses - treasury_expenses - losses
    return {
        'gross_sales': gross_sales,
        'returns': returns_total,
        'net_sales': net_sales,
        'cmv': cmv_net,
        'gross_profit': gross_profit,
        'expenses': expenses,
        'treasury_expenses': treasury_expenses,
        'losses': losses,
        'net_profit': profit,
        'net_margin': (profit / net_sales * 100).quantize(q) if net_sales > 0 else ZERO,
        'sales_count': sales.count(),
    }
