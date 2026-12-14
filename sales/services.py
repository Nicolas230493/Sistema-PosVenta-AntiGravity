"""Lógica de negocio de ventas compartida por el POS online y la sincronización offline."""
import json
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.access import allows, require_action
from core.capabilities import CATALOG_BY_CODE, has_cap, log_offline_revoked, require_cap, revoked_at
from pricing.offline import (
    FLAG_LEGACY, FLAG_PROMO, REVIEW_FLAGS, clamp_sale_time, evaluate_line, parse_client_time, read_catalog_stamp,
)
from core.models import ActivityLog
from customers.models import CurrentAccount, Customer
from finance.models import CashExpense, CashSession, PaymentMethod
from products.models import InventoryMovement, Product, ProductPrice

from .models import Promotion, Sale, SaleDetail, SaleLinePromotion, SalePayment, SalePromotion
from .promotions.engine import CartLine, SaleContext, price_sale, spec_from_model
from .promotions.loader import attach_relations, load_promotions

QTY_PLACES = Decimal('0.001')
MONEY = Decimal('0.01')
DEFAULT_CUSTOMER_DNI = '00000000'
CURRENT_ACCOUNT_METHOD = 'Cuenta Corriente'
CASH_METHOD = 'Efectivo'
# Fidelización: 1 punto por cada $1000
PESOS_PER_POINT = Decimal('1000')
# Ventana aceptada para la fecha local informada por un cliente offline
MAX_OFFLINE_AGE = timedelta(days=7)


class SaleError(Exception):
    """Error de validación de una venta (mensaje apto para mostrar al cajero)."""


class OfflineSaleConflict(SaleError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _decimal(value, default='0'):
    try:
        return Decimal(str(value if value not in (None, '') else default))
    except InvalidOperation:
        raise SaleError(f"Valor numérico inválido: {value}")


def load_active_promotions(today):
    """
    SPEC-FIX-25 R3 / SPEC-37: promociones vigentes con sus relaciones precargadas (sales/promotions/loader.py).
    """
    return load_promotions(today)


def price_line(product, qty, unit_price, active_promos, today):
    """
    Compatibilidad (stress y pruebas viejas): precio de un renglón solo, con las promociones automáticas
    vigentes. Devuelve (precio_unitario, subtotal, ahorro). La cuenta está en sales/promotions/engine.py.
    """
    from datetime import datetime, time as dtime
    line = CartLine(key=0, product_id=product.id, category_id=product.category_id,
                    fractional=bool(getattr(product, 'is_fractional', False)),
                    qty=Decimal(qty).quantize(QTY_PLACES), list_price=Decimal(unit_price))
    when = datetime.combine(today, timezone.localtime().time()) if not isinstance(today, datetime) else today
    result = price_sale([line], [spec_from_model(p, i + 1) for i, p in enumerate(active_promos)], SaleContext(when=when),
                        with_available=False)
    r = result.lines[0]
    return r.unit, r.subtotal, r.savings


def _apply_server_promotions(product, qty, unit_price, active_promos, today):
    """Precio unitario con promociones (compatibilidad; el subtotal exacto lo da price_line)."""
    return price_line(product, qty, unit_price, active_promos, today)[0]


def _list_price(product, price_list_id):
    """Precio del producto en la lista elegida, o None si no tiene (se cobra el precio general)."""
    if price_list_id and price_list_id != 'default':
        return ProductPrice.objects.filter(
            product=product,
            price_list_id=price_list_id,
            price_list__active=True
        ).values_list('price', flat=True).first()
    return None


def _price_for_product(product, price_list_id):
    custom_price = _list_price(product, price_list_id)
    return custom_price if custom_price is not None else product.price


def _offline_total_diff(total_shown, final_total):
    """SPEC-35: total grabado menos el que vio el cliente (None si el equipo no lo mandó)."""
    try:
        shown = Decimal(str(total_shown)).quantize(MONEY, rounding=ROUND_HALF_UP)
    except (InvalidOperation, TypeError, ValueError):
        return None
    return final_total - shown


def _fit_payments_to_total(parsed_payments, final_total, status):
    """
    SPEC-35: una venta offline revalorizada nunca se pierde por no cuadrar los pagos con el total
    grabado (la diferencia queda registrada en offline_total_diff).
    - Si el total subió, la diferencia va al último medio que no sea Cuenta Corriente (para no pasar
      el límite de crédito del cliente); si todos lo son, al último.
    - Si bajó, se descuenta desde el último medio hacia el primero, quitando los que quedan en $0.
    - Un pedido con seña solo se ajusta si la seña supera el nuevo total.
    """
    if not parsed_payments or status not in (Sale.STATUS_COMPLETED, Sale.STATUS_RESERVED):
        return parsed_payments
    paid = sum((amount for _, amount, _ in parsed_payments), Decimal('0.00'))
    diff = final_total - paid
    if not diff or (status == Sale.STATUS_RESERVED and diff > 0):
        return parsed_payments
    payments = list(parsed_payments)
    if diff > 0:
        index = next((i for i in range(len(payments) - 1, -1, -1)
                      if payments[i][0].name != CURRENT_ACCOUNT_METHOD), len(payments) - 1)
        method, amount, reference = payments[index]
        payments[index] = (method, amount + diff, reference)
        return payments
    remaining = -diff
    for index in range(len(payments) - 1, -1, -1):
        if remaining <= 0:
            break
        method, amount, reference = payments[index]
        taken = min(amount, remaining)
        payments[index] = (method, amount - taken, reference)
        remaining -= taken
    kept = [p for p in payments if p[1] > 0]
    return kept or payments[:1]


def _item_quantity(item, product):
    """Cantidad vendida: peso en kg para productos fraccionables, unidades para el resto."""
    raw = item.get('weight') if getattr(product, 'is_fractional', False) and item.get('weight') not in (None, '') else item.get('qty')
    qty = _decimal(raw).quantize(QTY_PLACES)
    if qty <= 0:
        raise SaleError("La cantidad vendida debe ser mayor a cero.")
    if getattr(product, 'is_discrete', False) and (qty % Decimal('1')) != Decimal('0'):
        raise SaleError(f"El producto '{product.name}' se vende por unidad entera y no admite decimales.")
    return qty


def apply_stock_for_sale(product, qty, sale, user):
    """
    SPEC-INV-02 §3.2: descuenta stock sin bloquear nunca la venta.
    `product` debe haberse obtenido con select_for_update() dentro de transaction.atomic().
    Devuelve el ajuste automático generado (Decimal('0') en el caso A).
    """
    current = product.stock
    adjustment = Decimal('0')

    if current >= qty:
        product.stock = current - qty
    else:
        adjustment = qty - max(current, Decimal('0'))
        InventoryMovement.objects.create(
            product=product,
            quantity=adjustment,
            movement_type='AUTO_ADJUST_IN',
            reference=f"Venta #{sale.id}",
            reason=f"Auto-ajuste dinámico en POS por venta #{sale.id} (Stock previo: {current})",
            user=user,
        )
        product.stock = Decimal('0.000')

    # Solo el stock: evita el SELECT del control de precios (products.signals) por renglón
    product.save(update_fields=['stock'])
    InventoryMovement.objects.create(
        product=product,
        quantity=qty,
        movement_type='OUT',
        reference=f"Venta #{sale.id}",
        user=user,
    )
    return adjustment


def parse_payments(payments, payment_method_id=None, default_amount=None):
    """
    SPEC-POS-08 §8.1: acepta `payments: [{"method_id": 1, "amount": 3000, "reference": "..."}]`
    (lista o JSON). Si no hay lista y llega un único `payment_method_id`, se cobra todo con él.
    Devuelve [(PaymentMethod, Decimal amount, reference)].
    """
    if isinstance(payments, str):
        if not payments.strip():
            payments = None
        else:
            try:
                payments = json.loads(payments)
            except ValueError:
                raise SaleError("Datos de pago inválidos.")

    if payments is None:
        if not payment_method_id:
            raise SaleError("Debe seleccionar un método de pago.")
        payments = [{'method_id': payment_method_id, 'amount': default_amount}]
    if not isinstance(payments, list):
        raise SaleError("Datos de pago inválidos.")

    parsed = []
    for entry in payments:
        if not isinstance(entry, dict):
            raise SaleError("Datos de pago inválidos.")
        method_id = entry.get('method_id') or entry.get('payment_method_id') or entry.get('payment_method')
        method = PaymentMethod.objects.filter(id=method_id).first() if method_id else None
        if not method:
            raise SaleError("Método de pago inexistente.")
        amount = _decimal(entry.get('amount')).quantize(MONEY)
        if amount < 0:
            raise SaleError("Los montos de pago no pueden ser negativos.")
        if amount == 0:
            continue
        parsed.append((method, amount, str(entry.get('reference') or '')[:100]))
    return parsed


def _validate_payments_total(payments, total, status):
    paid = sum((amount for _, amount, _ in payments), Decimal('0.00'))
    if status == Sale.STATUS_COMPLETED and paid != total:
        raise SaleError(f"La suma de los pagos (${paid}) debe ser igual al total de la venta (${total}).")
    if status == Sale.STATUS_RESERVED and paid > total:
        raise SaleError(f"La seña (${paid}) no puede superar el total del pedido (${total}).")
    return paid


def is_default_customer(customer):
    return customer is not None and customer.dni_cuit == DEFAULT_CUSTOMER_DNI


def points_earned(sale):
    """SPEC-FIX-25 BUG-01/05: puntos que genera una venta completada (Consumidor Final no suma)."""
    if not sale.customer_id or is_default_customer(sale.customer):
        return 0
    return max(int(sale.total_amount / PESOS_PER_POINT), 0)


def _add_points(customer_id, points):
    """Suma (o resta) puntos con un UPDATE atómico, sin bajar de cero."""
    if points > 0:
        Customer.objects.filter(pk=customer_id).update(points=F('points') + points)
    elif points < 0:
        customer = Customer.objects.select_for_update().get(pk=customer_id)
        customer.points = max(customer.points + points, 0)
        customer.save(update_fields=['points'])


def can_override_prices(user):
    """Auditoría 12-11 §1: Encargado y Administrador aplican cualquier descuento o lista de precios."""
    return user is not None and allows(user, 'override_prices')


def _denied_text(code):
    return f"No tenés permiso para {CATALOG_BY_CODE[code].label.lower()}. Pedile al Dueño que lo habilite."


def _missing_sale_capabilities(user, *, status, discount_amount, surcharge_amount, points_redeemed, payments,
                               chose_promos=False, removed_promos=False):
    """SPEC-33: funciones del POS que usa la venta y el usuario no tiene."""
    used = ['pos.vender']
    if chose_promos:
        used.append('pos.promo_elegir')
    if removed_promos:
        used.append('pos.promo_quitar')
    if discount_amount > 0 or surcharge_amount > 0:
        used.append('pos.descuento_recargo')
    if points_redeemed > 0:
        used.append('pos.canje_puntos')
    if status == Sale.STATUS_RESERVED:
        used.append('pos.pedido_sena')
    if any(method.name == CURRENT_ACCOUNT_METHOD for method, _, _ in payments):
        used.append('pos.fiado')
    return [code for code in used if not has_cap(user, code)]


def cashier_max_discount_percent():
    try:
        return Decimal(str(getattr(settings, 'POS_CASHIER_MAX_DISCOUNT_PERCENT', '10')))
    except InvalidOperation:
        return Decimal('10')


def _check_price_list(user, customer, price_list_id):
    """Un Cajero cobra con la lista General o con la del cliente, no con otra más barata."""
    if can_override_prices(user) or price_list_id in (None, '', 'default'):
        return
    if not customer or str(price_list_id) != str(customer.price_list_id):
        raise SaleError("Solo un Encargado o Administrador puede cobrar con una lista de precios distinta "
                        "a la del cliente.")


def _check_manual_discount(user, discount_amount, items_total):
    """El descuento manual de un Cajero no supera POS_CASHIER_MAX_DISCOUNT_PERCENT del subtotal."""
    if discount_amount <= 0 or can_override_prices(user):
        return
    percent = cashier_max_discount_percent()
    limit = (items_total * percent / Decimal('100')).quantize(MONEY, rounding=ROUND_HALF_UP)
    if discount_amount > limit:
        raise SaleError(f"El descuento manual (${discount_amount}) supera el máximo de tu rol "
                        f"({percent.normalize()}% = ${limit}). Pedile a un Encargado que cobre la venta.")


def _check_current_account(customer, amount, user=None):
    if not customer or customer.dni_cuit == DEFAULT_CUSTOMER_DNI:
        raise SaleError("No se puede fiar al Consumidor Final.")
    if customer.limite_credito <= 0:
        # Auditoría 12-11 §3: límite 0 significa "sin tope", así que solo Encargado o Administrador
        # pueden fiar sin límite. Un Cajero necesita que le hayan fijado el límite al cliente.
        if user is not None and not allows(user, 'manage_customer_credit'):
            raise SaleError(f"{customer.full_name} no tiene límite de crédito: un Encargado o Administrador "
                            "tiene que fijarlo en la ficha del cliente para poder fiarle.")
        return
    if (customer.balance + amount) > customer.limite_credito:
        raise SaleError(f"Límite de crédito excedido. Saldo actual: ${customer.balance}, Límite: ${customer.limite_credito}")


def _register_payments(sale, payments, session, user):
    """Crea los SalePayment y debita en cuenta corriente lo que se fía. Dentro de transaction.atomic()."""
    for method, amount, reference in payments:
        SalePayment.objects.create(
            sale=sale, payment_method=method, amount=amount, reference=reference,
            cash_session=session, user=user,
        )
        if method.name == CURRENT_ACCOUNT_METHOD:
            customer = Customer.objects.select_for_update().get(pk=sale.customer_id)
            _check_current_account(customer, amount, user)
            customer.balance += amount
            customer.save(update_fields=['balance'])
            CurrentAccount.objects.create(
                customer=customer,
                amount=amount,
                entry_type='DEBT',
                reference=f"Venta #{sale.id}",
                balance_after=customer.balance,
            )


def sale_current_account_amount(sale):
    """Monto fiado de una venta (por SalePayment; ventas previas por Sale.payment_method)."""
    payments = sale.payments.all()
    if payments.exists():
        return sum((p.amount for p in payments if p.payment_method.name == CURRENT_ACCOUNT_METHOD), Decimal('0.00'))
    if sale.payment_method and sale.payment_method.name == CURRENT_ACCOUNT_METHOD:
        return sale.total_amount
    return Decimal('0.00')


def complete_reservation(*, sale, user, payments):
    """
    SPEC-POS-08 §8.2: cobra el saldo de un apartado (RESERVED -> COMPLETED).
    Los pagos impactan en el turno abierto actual.
    """
    require_action(user, 'sell')
    require_cap(user, 'pos.pedido_sena')
    with transaction.atomic():
        session = CashSession.get_active(for_update=True)
        if not session:
            raise SaleError("No hay una caja abierta. Abra la caja para cobrar el pedido.")
        sale = Sale.objects.select_for_update().get(pk=sale.pk)
        if sale.user_id != user.pk:
            require_action(user, 'view_other_sales')
        if sale.status != Sale.STATUS_RESERVED:
            raise SaleError(f"La venta #{sale.id} no es un pedido pendiente.")

        balance = sale.balance_due
        parsed = parse_payments(payments)
        paid = sum((amount for _, amount, _ in parsed), Decimal('0.00'))
        if paid != balance:
            raise SaleError(f"El pago (${paid}) debe cubrir exactamente el saldo pendiente (${balance}).")

        if not has_cap(user, 'pos.fiado') and any(m.name == CURRENT_ACCOUNT_METHOD for m, _, _ in parsed):
            raise SaleError(_denied_text('pos.fiado'))
        _register_payments(sale, parsed, session, user)
        sale.status = Sale.STATUS_COMPLETED
        sale.save(update_fields=['status', 'is_cancelled'])
        # SPEC-FIX-25 BUG-05: los puntos se acreditan recién al completar el pedido
        _add_points(sale.customer_id, points_earned(sale))
        ActivityLog.objects.create(
            user=user,
            action=f"Pedido #{sale.id} entregado y cobrado",
            module="Ventas",
            details=f"Saldo cobrado: ${paid} | Total: ${sale.total_amount}",
        )
    return sale


def cancel_sale(*, sale, user, reason, refund_deposit=True):
    """
    SPEC-AUD-STOCK-06 §6.2.7: Anular una venta revierte exactamente las cantidades
    al Product.stock y crea movimientos SALE_CANCEL_IN dentro de la misma transacción atómica.
    SPEC-FIX-25 BUG-04: un turno cerrado es inmutable. Con `refund_deposit` el efectivo cobrado
    en turnos anteriores se devuelve como egreso del turno abierto actual (lo cobrado en el
    turno actual deja de contarse en él). Sin `refund_deposit` el comercio retiene lo cobrado
    y no se toca ninguna caja.
    """
    require_cap(user, 'ventas.anular')
    if not reason or not str(reason).strip():
        raise SaleError("Debe indicar el motivo de la anulación.")
    with transaction.atomic():
        session = CashSession.get_active(for_update=True)
        sale = Sale.objects.select_for_update(of=('self',)).select_related('customer').get(pk=sale.pk)
        if sale.is_cancelled:
            raise SaleError("Esta venta ya fue anulada previamente.")
        was_completed = sale.status == Sale.STATUS_COMPLETED

        earlier_cash = Decimal('0.00')
        earlier_digital = Decimal('0.00')
        if refund_deposit:
            earlier = sale.payments.select_related('payment_method').filter(cash_session__isnull=False)
            if session:
                earlier = earlier.exclude(cash_session=session)
            for payment in earlier:
                if payment.payment_method.name == CASH_METHOD:
                    earlier_cash += payment.amount
                elif payment.payment_method.is_digital:
                    earlier_digital += payment.amount
            if earlier_cash > 0 and not session:
                raise SaleError("No hay una caja abierta: abra la caja para devolver el efectivo cobrado.")

        sale.status = Sale.STATUS_CANCELLED
        sale.is_cancelled = True
        sale.refund_on_cancel = bool(refund_deposit)
        sale.cancel_reason = str(reason).strip()
        sale.cancelled_at = timezone.now()
        sale.cancelled_by = user
        sale.save()

        if earlier_cash > 0:
            from finance.services import refresh_session_totals
            CashExpense.objects.create(
                session=session,
                amount=earlier_cash,
                description=f"Devolución por anulación Venta #{sale.id}",
                kind=CashExpense.KIND_REFUND,
            )
            refresh_session_totals(session)

        # Revertir saldo de cuenta corriente por lo fiado en esta venta
        cc_amount = sale_current_account_amount(sale)
        if cc_amount > 0 and sale.customer:
            customer = Customer.objects.select_for_update().get(pk=sale.customer_id)
            customer.balance = max(Decimal('0.00'), customer.balance - cc_amount)
            customer.save(update_fields=['balance'])
            CurrentAccount.objects.create(
                customer=customer,
                amount=cc_amount,
                entry_type='CREDIT',
                reference=f"Anulación Venta #{sale.id}",
                balance_after=customer.balance,
            )

        # Revertir puntos: se devuelven los canjeados y se quitan los ganados (solo si estaba completada)
        if sale.customer_id:
            points = sale.points_redeemed - (points_earned(sale) if was_completed else 0)
            _add_points(sale.customer_id, points)

        # Revertir stock de cada producto
        for detail in sale.details.select_related('product').all():
            if detail.product:
                product = Product.objects.select_for_update().get(pk=detail.product_id)
                product.stock += detail.quantity
                product.save(update_fields=['stock'])

                InventoryMovement.objects.create(
                    product=product,
                    quantity=detail.quantity,
                    movement_type='SALE_CANCEL_IN',
                    reference=f"Anulación Venta #{sale.id}",
                    reason=f"Anulación Venta #{sale.id}: {sale.cancel_reason}",
                    user=user,
                )

        if not refund_deposit:
            money = f"Cobrado retenido por el comercio: ${sale.amount_paid}"
        else:
            money = f"Efectivo devuelto de turnos anteriores: ${earlier_cash}"
            if earlier_digital > 0:
                money += f" | A devolver por medio digital: ${earlier_digital}"
        ActivityLog.objects.create(
            user=user,
            action=f"Anulación Venta #{sale.id}",
            module="Ventas",
            details=f"Motivo: {sale.cancel_reason} | Monto: ${sale.total_amount} | {money}"
        )
    return sale


def _split_proportionally(amount, capacities):
    """Reparte `amount` entre los baldes según su capacidad, al centavo; el último absorbe el redondeo."""
    keys = [k for k, cap in capacities.items() if cap > 0]
    total = sum((capacities[k] for k in keys), Decimal('0'))
    result = {k: Decimal('0.00') for k in capacities}
    if total <= 0:
        return result
    remaining = amount
    for i, key in enumerate(keys):
        if i == len(keys) - 1:
            share = remaining
        else:
            share = min((amount * capacities[key] / total).quantize(MONEY, rounding=ROUND_HALF_UP), remaining)
        share = min(share, capacities[key])
        result[key] = share
        remaining -= share
    return result


def _paid_by_bucket(sale):
    """Lo cobrado en la venta por balde: efectivo, digital, otro medio y cuenta corriente."""
    buckets = {'cash': Decimal('0.00'), 'digital': Decimal('0.00'), 'other': Decimal('0.00'), 'current_account': Decimal('0.00')}

    def bucket_of(method):
        if method is None:
            return 'other'
        if method.name == CASH_METHOD:
            return 'cash'
        if method.name == CURRENT_ACCOUNT_METHOD:
            return 'current_account'
        return 'digital' if method.is_digital else 'other'

    payments = list(sale.payments.select_related('payment_method'))
    if payments:
        for payment in payments:
            buckets[bucket_of(payment.payment_method)] += payment.amount
    else:
        buckets[bucket_of(sale.payment_method)] += sale.total_amount
    return buckets


def process_return(*, sale, user, quantities, reason=''):
    """
    SPEC-27: devolución parcial o total de una venta completada.
    `quantities`: {id de SaleDetail: cantidad a devolver}.

    - Importe: lo que el cliente pagó por esos productos. El subtotal del renglón se prorratea con los
      descuentos, puntos y recargos de la venta (total cobrado / suma de subtotales), y nunca se
      reintegra más de lo cobrado.
    - Medio: el mismo con que se cobró, en proporción a lo que queda sin reintegrar en cada uno.
      Efectivo: egreso del turno abierto. Digital: resta del digital esperado del turno.
      Cuenta corriente: baja la deuda, sin dejarla negativa; si el cliente ya la pagó, el resto se
      le devuelve en efectivo.
    - Puntos: se descuentan los que generó la parte devuelta.
    Devuelve el SaleReturn creado. Lanza SaleError ante datos inválidos.
    """
    from finance.services import refresh_session_totals

    from .models import SaleReturn, SaleReturnDetail

    require_cap(user, 'ventas.devolver')
    with transaction.atomic():
        active_cash = CashSession.get_active(for_update=True)
        sale = Sale.objects.select_for_update(of=('self',)).select_related('customer', 'payment_method').get(pk=sale.pk)
        if sale.is_cancelled:
            raise SaleError("No se pueden realizar devoluciones de una venta anulada.")
        if sale.status != Sale.STATUS_COMPLETED:
            raise SaleError("Un pedido con seña pendiente no admite devoluciones: anúlelo o complételo primero.")

        details = list(sale.details.select_related('product'))
        previous = list(sale.returns.all())
        # Tope por producto: lo vendido menos lo ya devuelto
        available = {}
        for d in details:
            available[d.product_id] = available.get(d.product_id, Decimal('0')) + d.quantity
        for row in SaleReturnDetail.objects.filter(sale_return__sale=sale).values('product_id').annotate(total=Sum('quantity')):
            available[row['product_id']] = available.get(row['product_id'], Decimal('0')) - row['total']

        items_total = sum((d.subtotal for d in details), Decimal('0'))
        factor = (sale.total_amount / items_total) if items_total > 0 else Decimal('0')

        lines = []
        gross = Decimal('0')
        for detail in details:
            product_name = detail.product.name if detail.product else "Producto eliminado"
            raw = quantities.get(detail.id, quantities.get(str(detail.id)))
            try:
                qty = Decimal(str(raw)).quantize(QTY_PLACES) if raw not in (None, '') else Decimal('0')
            except InvalidOperation:
                raise SaleError(f"Cantidad inválida para {product_name}")
            if qty < 0:
                raise SaleError("La cantidad a devolver no puede ser negativa.")
            if qty == 0:
                continue
            if detail.product is None:
                raise SaleError("No se puede devolver un producto que ya fue eliminado del sistema.")
            if detail.product.is_discrete and qty % 1 != 0:
                raise SaleError(f"{product_name} se vende por unidad entera: la devolución no admite decimales.")
            left = available.get(detail.product_id, Decimal('0'))
            if qty > left:
                raise SaleError(f"No se puede devolver más de lo vendido ({product_name}): quedan {max(left, Decimal('0')).normalize()} por devolver")
            available[detail.product_id] = left - qty
            gross += detail.subtotal * qty / detail.quantity
            lines.append((detail, qty))
        if not lines:
            raise SaleError("Debe seleccionar al menos un producto para devolver")

        already_returned = sum((r.total_amount for r in previous), Decimal('0'))
        amount = min((gross * factor).quantize(MONEY, rounding=ROUND_HALF_UP), sale.total_amount - already_returned)
        amount = max(amount, Decimal('0.00'))

        # Reparto por medio de cobro, según lo que queda sin reintegrar en cada uno
        paid = _paid_by_bucket(sale)
        for r in previous:
            paid['cash'] -= r.refund_cash
            paid['digital'] -= r.refund_digital
            paid['other'] -= r.refund_other
            paid['current_account'] -= r.refund_current_account
        split = _split_proportionally(amount, {k: max(v, Decimal('0')) for k, v in paid.items()})
        leftover = amount - sum(split.values(), Decimal('0'))
        if leftover > 0:  # ventas viejas sin pagos coherentes: se reintegra en efectivo
            split['cash'] += leftover

        customer = None
        if split['current_account'] > 0:
            if not sale.customer_id:
                split['cash'] += split['current_account']
                split['current_account'] = Decimal('0.00')
            else:
                customer = Customer.objects.select_for_update().get(pk=sale.customer_id)
                debt = max(customer.balance, Decimal('0.00'))
                if split['current_account'] > debt:
                    split['cash'] += split['current_account'] - debt
                    split['current_account'] = debt

        session = None
        if split['cash'] > 0 or split['digital'] > 0 or split['other'] > 0:
            session = active_cash
            if not session:
                raise SaleError("No hay una caja abierta: abrí la caja para reintegrarle el dinero al cliente.")

        # Puntos que generó la parte devuelta
        points_removed = 0
        if sale.customer_id and not is_default_customer(sale.customer):
            before = max(int((sale.total_amount - already_returned) / PESOS_PER_POINT), 0)
            after = max(int((sale.total_amount - already_returned - amount) / PESOS_PER_POINT), 0)
            points_removed = before - after

        sale_return = SaleReturn.objects.create(
            sale=sale, reason=reason or '', total_amount=amount, user=user, cash_session=session,
            refund_cash=split['cash'], refund_digital=split['digital'], refund_other=split['other'],
            refund_current_account=split['current_account'], points_removed=points_removed,
        )

        names = []
        for detail, qty in lines:
            SaleReturnDetail.objects.create(sale_return=sale_return, product=detail.product, quantity=qty,
                                            price_at_return=detail.price)
            product = Product.objects.select_for_update().get(pk=detail.product_id)
            product.stock += qty
            product.save(update_fields=['stock'])
            InventoryMovement.objects.create(
                product=product, quantity=qty, movement_type='SALE_CANCEL_IN',
                reference=f"Devolución Venta #{sale.id}",
                reason=f"Devolución parcial/total #{sale_return.id}: {reason or 'Sin motivo'}",
                user=user,
            )
            names.append(f"{detail.product.name} ({qty.normalize()})")

        if split['cash'] > 0:
            CashExpense.objects.create(
                session=session, amount=split['cash'], kind=CashExpense.KIND_REFUND,
                description=f"Devolución #{sale_return.id} de Venta #{sale.id}",
            )
        if session:
            refresh_session_totals(session)

        if customer and split['current_account'] > 0:
            customer.balance -= split['current_account']
            customer.save(update_fields=['balance'])
            CurrentAccount.objects.create(
                customer=customer, amount=split['current_account'], entry_type='CREDIT',
                reference=f"Devolución #{sale_return.id}", balance_after=customer.balance,
            )
        if points_removed:
            _add_points(sale.customer_id, -points_removed)

        money = [f"{label}: ${split[key]}" for key, label in (
            ('cash', 'efectivo'), ('digital', 'digital'), ('other', 'otro medio'), ('current_account', 'cuenta corriente'))
            if split[key] > 0]
        ActivityLog.objects.create(
            user=user,
            action=f"Devolución procesada #{sale_return.id} de Venta #{sale.id}",
            module="Ventas",
            details=f"{', '.join(names)} | Reintegro ${amount} ({'; '.join(money) or 'sin importe'})",
        )
    return sale_return


def _parse_client_created_at(value):
    if not value:
        return None
    dt = parse_datetime(str(value))
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    now = timezone.now()
    if dt > now or now - dt > MAX_OFFLINE_AGE:
        return None
    return dt


def parse_client_uuid(value):
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise SaleError("client_uuid inválido.")


def _id_set(value):
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except ValueError:
            raise SaleError("Datos de promociones inválidos.")
    try:
        return {int(v) for v in (value or [])}
    except (TypeError, ValueError):
        raise SaleError("Datos de promociones inválidos.")


def parse_chosen_promos(value):
    """SPEC-37: [{'id': 3, 'proof': 'DNI 12.345.678'}] (lista o JSON) → {3: 'DNI 12.345.678'}."""
    if value is None:
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except ValueError:
            raise SaleError("Datos de promociones inválidos.")
    if not isinstance(value, (list, tuple)):
        raise SaleError("Datos de promociones inválidos.")
    chosen = {}
    for entry in value:
        if not isinstance(entry, dict):
            raise SaleError("Datos de promociones inválidos.")
        try:
            pid = int(entry.get('id'))
        except (TypeError, ValueError):
            raise SaleError("Datos de promociones inválidos.")
        chosen[pid] = str(entry.get('proof') or '').strip()[:120]
    return chosen


class _PromoList(list):
    invalid = False


def coupon_problem(promo, code, customer, day):
    """Motivo por el que un cupón no se puede usar (None si se puede). Cuenta los usos en ventas no anuladas."""
    if promo is None or promo.promo_type != 'COUPON':
        return f"El cupón {code} no existe."
    if not promo.active:
        return f"El cupón {code} está desactivado."
    if day < promo.start_date:
        return f"Cupón válido desde el {promo.start_date:%d/%m}."
    if day > promo.end_date:
        return f"Cupón vencido el {promo.end_date:%d/%m}."
    uses = SalePromotion.objects.filter(promotion=promo, sale__is_cancelled=False)
    if promo.max_uses is not None and uses.count() >= promo.max_uses:
        return f"El cupón {code} está agotado ({promo.max_uses} uso{'s' if promo.max_uses != 1 else ''})."
    if promo.one_per_customer:
        if not customer or is_default_customer(customer):
            return f"El cupón {code} es de un uso por cliente: elegí el cliente antes de cobrar."
        if uses.filter(customer=customer).exists():
            return f"Este cliente ya usó el cupón {code}."
    return None


def _promotions_for_sale(day, chosen, coupon_code, customer, when, *, strict):
    """
    Promos vigentes del día más las elegidas y el cupón, validados. Con `strict` (venta con conexión) una
    elegida inexistente o un cupón inválido rechaza la venta; sin `strict` se ignoran y la lista queda
    marcada (invalid = True) para la revisión offline.
    """
    promos = _PromoList(load_promotions(day))
    known = {p.id for p in promos}
    missing = [pid for pid in chosen if pid not in known]
    if missing:
        extra = {p.id: p for p in Promotion.objects.filter(pk__in=missing)}
        for pid in missing:
            promo = extra.get(pid)
            if promo is None or not promo.active:
                if strict:
                    raise SaleError(f"La promo elegida (#{pid}) no existe o está desactivada.")
            elif strict:
                raise SaleError(f"La promo «{promo.name}» no está vigente hoy.")
            chosen.pop(pid, None)
            promos.invalid = True
    for promo in promos:
        if promo.id in chosen and promo.mode != Promotion.MODE_CHOOSE:
            chosen.pop(promo.id)
    if coupon_code:
        promo = Promotion.objects.select_for_update().filter(coupon_code__iexact=coupon_code).first()
        problem = coupon_problem(promo, coupon_code, customer, day)
        if problem:
            if strict:
                raise SaleError(problem)
            return _invalid([p for p in promos if (p.coupon_code or '').upper() != coupon_code])
    return promos


def _invalid(promos):
    result = _PromoList(promos)
    result.invalid = True
    return result


def _record_promotions(sale, details, priced, ctx, coupon_code, customer):
    """SPEC-37 §5.2: SaleLinePromotion por línea y promo; SalePromotion por promo (ticket, cupón, respaldo)."""
    rows = []
    for detail, line in zip(details, priced.lines):
        for pid, amount in line.alloc.items():
            if amount:
                rows.append(SaleLinePromotion(sale=sale, detail=detail, promotion_id=pid, amount=amount))
    SaleLinePromotion.objects.bulk_create(rows)
    coupon_ids = set()
    if ctx.coupons:
        coupon_ids = set(Promotion.objects.filter(coupon_code__iexact=coupon_code).values_list('id', flat=True))
    SalePromotion.objects.bulk_create([
        SalePromotion(
            sale=sale, promotion_id=pid, name=priced.names.get(pid, '')[:100], amount=amount,
            chosen=pid in ctx.chosen or pid in coupon_ids, proof=ctx.chosen.get(pid, ''),
            coupon_code=coupon_code if pid in coupon_ids else '',
            customer=customer if customer and not is_default_customer(customer) else None,
        )
        for pid, amount in priced.per_promo.items()
    ])


def create_sale(*, user, cart, payment_method_id=None, payments=None, customer_id=None, price_list_id=None,
                discount_amount=0, surcharge_amount=0, points_redeemed=0,
                client_uuid=None, client_created_at=None, status=Sale.STATUS_COMPLETED, offline=False,
                verified_context=None, client_total=None, allow_stock_adjustment=False,
                accept_declared_prices=False, valuation=None, chosen_promos=None, coupon_code=None,
                removed_promos=None):
    """
    Registra una venta completa (o un apartado con seña). Idempotente por `client_uuid`.
    `payments` (SPEC-POS-08) tiene prioridad; si no llega, se cobra todo con `payment_method_id`.
    Devuelve (sale, created). Lanza SaleError ante datos inválidos.
    `accept_declared_prices` (solo la conciliación offline, con el visto bueno de un Administrador):
    usa el precio unitario con el que el equipo cobró en lugar del vigente.
    `valuation` (SPEC-35, solo la sincronización offline clásica): {'client_time', 'catalog_stamp',
    'total_shown'} o {'legacy': True}. Valoriza con el precio, las promociones y el costo vigentes
    cuando se hizo la venta (pricing/offline.py). Las ventas con conexión no lo usan.
    SPEC-37: `chosen_promos` ([{'id', 'proof'}] o JSON), `coupon_code` y `removed_promos` (automáticas
    quitadas) son las promos que eligió el cajero. Se validan acá: con conexión, una que no vale rechaza la
    venta con el motivo; offline, se graba sin ella y se marca para revisión (PROMO_NO_VALIDA).
    """
    # SPEC-33 §6: una venta ya hecha offline se acepta aunque después le hayan quitado el permiso
    require_action(user, 'sync_offline' if offline else 'sell')
    if verified_context is not None and verified_context.operator_id != user.pk:
        raise OfflineSaleConflict('OPERATOR_MISMATCH')
    client_uuid = parse_client_uuid(client_uuid)
    if client_uuid:
        existing = Sale.objects.filter(client_uuid=client_uuid).first()
        if existing:
            if verified_context is not None:
                raise OfflineSaleConflict('IDEMPOTENCY_CONFLICT')
            if existing.user_id != user.pk:
                raise SaleError("La referencia de venta ya está en uso.")
            return existing, False

    if isinstance(cart, str):
        try:
            cart = json.loads(cart)
        except ValueError:
            raise SaleError("Datos del carrito inválidos.")
    if not cart:
        raise SaleError("El carrito está vacío.")
    if not isinstance(cart, list) or not all(isinstance(item, dict) for item in cart):
        raise SaleError("Datos del carrito inválidos.")

    # A centavos, igual que el POS (static/js/pos-pricing.js)
    discount_amount = _decimal(discount_amount).quantize(MONEY, rounding=ROUND_HALF_UP)
    surcharge_amount = _decimal(surcharge_amount).quantize(MONEY, rounding=ROUND_HALF_UP)
    try:
        points_redeemed = int(points_redeemed or 0)
    except (TypeError, ValueError):
        raise SaleError("Cantidad de puntos inválida.")

    if discount_amount < 0 or surcharge_amount < 0:
        raise SaleError("Descuentos y recargos no pueden ser negativos.")
    if points_redeemed < 0:
        raise SaleError("Los puntos a canjear no pueden ser negativos.")
    status = status or Sale.STATUS_COMPLETED
    if status not in (Sale.STATUS_COMPLETED, Sale.STATUS_RESERVED):
        raise SaleError("Estado de venta inválido.")
    # Un apartado puede registrarse sin seña; una venta completada siempre requiere cobro
    has_payment_input = payments not in (None, '') or bool(payment_method_id)
    if has_payment_input:
        # Validación temprana de métodos (los montos se validan contra el total más abajo)
        parse_payments(payments, payment_method_id, default_amount='0')
    elif status == Sale.STATUS_COMPLETED:
        raise SaleError("Debe seleccionar un método de pago.")

    if customer_id:
        customer = Customer.objects.filter(id=customer_id).first()
        if not customer:
            raise SaleError("Cliente inexistente.")
    else:
        customer = Customer.objects.filter(dni_cuit=DEFAULT_CUSTOMER_DNI).first()

    # SPEC-CRM-10 §10.1: sin lista explícita se aplica la del segmento del cliente
    if price_list_id in (None, '') and customer and customer.price_list_id:
        price_list_id = customer.price_list_id
    _check_price_list(user, customer, price_list_id)

    points_discount = Decimal(points_redeemed)
    if points_redeemed > 0:
        if not customer or is_default_customer(customer):
            raise SaleError("Debe seleccionar un cliente para canjear puntos (Consumidor Final no acumula ni canjea).")
        if customer.points < points_redeemed:
            raise SaleError(f"El cliente no tiene suficientes puntos ({customer.points}).")

    # Una venta offline se cobró con las promociones del momento en que se hizo, no del de la sincronización
    created_at = _parse_client_created_at(client_created_at)
    promo_at = timezone.localtime(created_at) if created_at else timezone.localtime()
    chosen = parse_chosen_promos(chosen_promos)
    coupon_code = str(coupon_code or '').strip().upper()[:40]
    removed = _id_set(removed_promos)

    try:
        with transaction.atomic():
            session = (
                CashSession.get_active(for_update=True) if verified_context is None
                else CashSession.objects.select_for_update().filter(
                    pk=verified_context.cash_session_id, is_open=True,
                ).first()
            )
            if not session:
                raise SaleError("No hay una caja abierta. Abra la caja para registrar ventas.")

            # SPEC-35 §3.3: hora de la venta acotada; promociones del momento en que se vendió
            revalue = offline and verified_context is None and valuation is not None and not valuation.get('legacy')
            offline_flags = [FLAG_LEGACY] if (offline and verified_context is None and valuation is not None
                                              and valuation.get('legacy')) else []
            catalog_at = reported_at = None
            if revalue:
                reported_at = parse_client_time(valuation.get('client_time'))
                catalog_at = read_catalog_stamp(valuation.get('catalog_stamp'), user)
                effective_at, offline_flags = clamp_sale_time(
                    reported_at, received=timezone.now(), session_start=session.start_date, catalog_at=catalog_at,
                )
                created_at = effective_at
                promo_at = timezone.localtime(effective_at)
            line_costs = []

            sale_items = []
            cart_lines = []
            total_items = Decimal('0.00')
            total_tax = Decimal('0.00')

            # Una sola instancia por producto: si el carrito trae varias líneas del mismo producto
            # (p. ej. una venta sincronizada desde el modo offline), cada descuento de stock parte
            # del stock ya descontado por la línea anterior en vez de una copia vieja.
            locked_products = {}
            remaining_stock = {}
            for item in cart:
                try:
                    product_id = int(item['id'])
                    product = locked_products.get(product_id)
                    if product is None:
                        product = locked_products[product_id] = Product.objects.select_for_update().get(pk=product_id)
                except (KeyError, ValueError, TypeError, Product.DoesNotExist):
                    raise SaleError(f"Producto inexistente en el carrito: {item.get('name') or item.get('id')}")

                if not product.active and (not offline or product.price <= 0):
                    if verified_context is not None:
                        raise OfflineSaleConflict('PRODUCT_DISABLED')
                    raise SaleError(f"El producto '{product.name}' no está habilitado para la venta.")
                qty = _item_quantity(item, product)
                original_price = _price_for_product(product, price_list_id)
                if verified_context is not None:
                    declared_price = Decimal(item['unit_price_snapshot'])
                    if accept_declared_prices:
                        original_price = declared_price
                    elif declared_price != original_price:
                        raise OfflineSaleConflict('PRICE_CONFLICT')
                    remaining = remaining_stock.get(product_id, product.stock) - qty
                    if remaining < 0 and not allow_stock_adjustment:
                        raise OfflineSaleConflict('STOCK_CONFLICT')
                    remaining_stock[product_id] = remaining
                line_cost = product.cost_price
                if revalue:
                    original_price, line_cost, line_flags = evaluate_line(
                        product, item, effective_at=effective_at, catalog_at=catalog_at,
                        list_price=_list_price(product, price_list_id), session_start=session.start_date,
                    )
                    offline_flags += [f for f in line_flags if f not in offline_flags]
                line_costs.append(line_cost)
                cart_lines.append(CartLine(key=len(cart_lines), product_id=product.id, category_id=product.category_id,
                                           fractional=bool(product.is_fractional), qty=qty, list_price=original_price))
                sale_items.append((product, qty))

            # SPEC-37: promociones (automáticas y elegidas) con el motor único
            # Solo los medios (y sus montos si es un pago mixto): con un medio, toda la venta va por él
            early_payments = parse_payments(payments, payment_method_id, default_amount='1') if has_payment_input else []
            itemized = len(early_payments) > 1
            promo_ctx = SaleContext(
                when=promo_at,
                payments=[(m.id, a if itemized else None) for m, a, _ in early_payments],
                chosen=dict(chosen), customer_group=(customer.promo_group if customer else '') or '',
                removed=removed, adjust=surcharge_amount - discount_amount - points_discount,
            )
            promo_models = _promotions_for_sale(promo_at.date(), chosen, coupon_code, customer, promo_at,
                                                strict=not offline)
            if coupon_code and coupon_code in {(p.coupon_code or '').upper() for p in promo_models}:
                promo_ctx.coupons = {coupon_code}
            specs = [spec_from_model(p) for p in promo_models]
            priced = price_sale(cart_lines, specs, promo_ctx, with_available=False)
            if priced.dropped:
                names = {p.id: p.name for p in promo_models}
                if not offline:
                    pid, reason = next(iter(priced.dropped.items()))
                    raise SaleError(f"La promo «{names.get(pid, pid)}» {reason}.")
                for pid in priced.dropped:
                    promo_ctx.chosen.pop(pid, None)
                    if pid in {p.id for p in promo_models if (p.coupon_code or '').upper() == coupon_code}:
                        promo_ctx.coupons = set()
                priced = price_sale(cart_lines, specs, promo_ctx, with_available=False)
                offline_flags = offline_flags + ([FLAG_PROMO] if FLAG_PROMO not in offline_flags else [])
            if getattr(promo_models, 'invalid', None):
                offline_flags = offline_flags + ([FLAG_PROMO] if FLAG_PROMO not in offline_flags else [])
            total_promo_disc = priced.savings
            priced_items = []
            for (product, qty), line in zip(sale_items, priced.lines):
                subtotal = line.subtotal
                tax_rate = product.tax_rate
                tax_item = (subtotal - (subtotal / (1 + (tax_rate / 100)))).quantize(Decimal('0.01'))
                total_items += subtotal
                total_tax += tax_item
                priced_items.append((product, qty, line.unit, tax_rate, tax_item, subtotal))
            sale_items = priced_items

            _check_manual_discount(user, discount_amount, total_items)
            final_total = total_items - discount_amount - points_discount + surcharge_amount
            if final_total < 0:
                raise SaleError("El total de la venta no puede ser negativo.")

            final_total = final_total.quantize(MONEY)
            if verified_context is not None and final_total != client_total:
                raise OfflineSaleConflict('PRICE_CONFLICT')
            parsed_payments = parse_payments(payments, payment_method_id, default_amount=final_total) if has_payment_input else []
            total_diff = None
            if revalue:
                total_diff = _offline_total_diff(valuation.get('total_shown'), final_total)
                parsed_payments = _fit_payments_to_total(parsed_payments, final_total, status)
            if verified_context is not None and any(not method.active for method, _, _ in parsed_payments):
                raise OfflineSaleConflict('PAYMENT_CONFLICT')
            _validate_payments_total(parsed_payments, final_total, status)
            revoked = _missing_sale_capabilities(
                user, status=status, discount_amount=discount_amount, surcharge_amount=surcharge_amount,
                points_redeemed=points_redeemed, payments=parsed_payments,
                chose_promos=bool(promo_ctx.chosen or promo_ctx.coupons), removed_promos=bool(removed),
            )
            if revoked and not offline:
                raise SaleError(_denied_text(revoked[0]))
            if revoked:
                # §6: se acepta lo que se vendió offline ANTES de que le quitaran el permiso. Lo vendido
                # después (o sin hora creíble) se rechaza igual que una venta con conexión. La hora no
                # puede ser anterior a la apertura de la caja ni posterior a ahora.
                now = timezone.now()
                sale_time = min(max(created_at or now, session.start_date), now)
                late = [code for code in revoked
                        if (when := revoked_at(user, code)) is None or sale_time >= when]
                if late:
                    raise SaleError(_denied_text(late[0]))
            for method, amount, _ in parsed_payments:
                if method.name == CURRENT_ACCOUNT_METHOD:
                    _check_current_account(customer, amount, user)
            # Método principal: el de mayor monto (compatibilidad con reportes por Sale.payment_method)
            main_method = max(parsed_payments, key=lambda p: p[1])[0] if parsed_payments else (
                PaymentMethod.objects.filter(id=payment_method_id).first() if payment_method_id else None
            )

            sale = Sale.objects.create(
                user=user,
                customer=customer,
                cash_session=session,
                client_uuid=client_uuid,
                total_amount=final_total,
                tax_amount=total_tax,
                discount_amount=discount_amount,
                points_redeemed=points_redeemed,
                points_discount=points_discount,
                promo_discount=total_promo_disc,
                surcharge_amount=surcharge_amount,
                payment_method=main_method,
                status=status,
                offline_flags=offline_flags,
                client_created_at=reported_at,
                effective_at=created_at if revalue else None,
                offline_total_diff=total_diff,
            )
            if REVIEW_FLAGS & set(offline_flags):
                ActivityLog.objects.create(
                    user=user, module='Ventas', action='VENTA_OFFLINE_REVALORIZADA',
                    details=(f"Venta #{sale.id} | Marcas: {', '.join(offline_flags)} | Hora informada: "
                             f"{reported_at.isoformat() if reported_at else '-'} | Hora usada: {created_at.isoformat() if created_at else '-'} | "
                             f"Total grabado ${final_total} | Diferencia con lo mostrado: ${total_diff if total_diff is not None else '-'}"),
                )

            if created_at:
                Sale.objects.filter(pk=sale.pk).update(fecha_hora=created_at)
                sale.fecha_hora = created_at

            if discount_amount > 0:
                # Auditoría 12-11 §1: todo descuento manual queda en la auditoría con quién lo hizo
                ActivityLog.objects.create(
                    user=user,
                    action=f"Descuento manual ${discount_amount} - Venta #{sale.id}",
                    module="Ventas",
                    details=f"Subtotal ${total_items.quantize(MONEY)} | Total cobrado ${final_total}",
                )

            if status == Sale.STATUS_COMPLETED:
                _add_points(customer.id if customer else None, points_earned(sale))
            if points_redeemed > 0:
                _add_points(customer.id, -points_redeemed)
                ActivityLog.objects.create(
                    user=user,
                    action=f"Canje de {points_redeemed} puntos - Venta #{sale.id}",
                    module="Fidelización",
                    details=f"Cliente: {customer.full_name}, Descuento: ${points_discount}"
                )

            if revoked:
                log_offline_revoked(user=user, sale=sale, codes=revoked)

            # Después del canje de puntos: _register_payments relee el cliente con bloqueo
            _register_payments(sale, parsed_payments, session, user)

            details = []
            for (product, qty, price, tax_rate, tax_item, subtotal), line_cost in zip(sale_items, line_costs):
                detail = SaleDetail(
                    sale=sale,
                    product=product,
                    quantity=qty,
                    peso_kg=qty if product.unit == 'kg' else None,
                    price=price,
                    # SPEC-35: en una venta offline, el costo vigente cuando se vendió
                    unit_cost=line_cost,
                    tax_rate=tax_rate,
                    tax_amount=tax_item,
                    subtotal=subtotal,
                )
                detail.keep_subtotal = True
                detail.save()
                details.append(detail)
                apply_stock_for_sale(product, qty, sale, user)
            _record_promotions(sale, details, priced, promo_ctx, coupon_code, customer)
    except IntegrityError:
        # Carrera por el mismo client_uuid (p. ej. reintento durante un micro-corte)
        if client_uuid:
            existing = Sale.objects.filter(client_uuid=client_uuid).first()
            if existing:
                if verified_context is not None:
                    raise OfflineSaleConflict('IDEMPOTENCY_CONFLICT')
                if existing.user_id != user.pk:
                    raise SaleError("La referencia de venta ya está en uso.")
                return existing, False
        raise

    return sale, True
