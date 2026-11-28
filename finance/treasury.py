"""
SPEC-FIN-22: Caja Grande / Tesorería.

Toda variación de saldo de la Caja Grande pasa por `record_movement`, que bloquea la cuenta,
actualiza el saldo del canal y deja el asiento con el saldo resultante. El dinero entre Caja
Chica y Caja Grande viaja con asientos espejo (CashExpense TREASURY_TRANSFER <-> SHIFT_RELIEF,
cierre de turno <-> SHIFT_CLOSE_*), neutros para la Ganancia Neta.
"""
from decimal import Decimal

from django.db import models, transaction

from core.capabilities import has_cap

from .models import CashExpense, CashSession, TreasuryAccount, TreasuryMovement

ZERO = Decimal('0.00')


class TreasuryError(Exception):
    """Error de validación de Caja Grande (mensaje apto para el usuario)."""


def direction_for(category):
    return TreasuryMovement.IN if category in TreasuryMovement.IN_CATEGORIES else TreasuryMovement.OUT


def record_movement(*, category, channel, amount, user, description='', related_session=None, cash_expense=None):
    """
    Asienta un movimiento y actualiza el saldo. Debe llamarse dentro de transaction.atomic().
    Un egreso no puede dejar el canal en negativo: el dinero tiene que haber entrado antes.
    """
    if amount is None or amount <= 0:
        raise TreasuryError("El monto debe ser mayor a cero.")
    if channel not in (TreasuryMovement.CASH, TreasuryMovement.DIGITAL):
        raise TreasuryError("Canal inválido.")

    TreasuryAccount.get()
    account = TreasuryAccount.objects.select_for_update().get(pk=1)
    direction = direction_for(category)
    field = 'cash_balance' if channel == TreasuryMovement.CASH else 'digital_balance'
    balance = getattr(account, field)
    if direction == TreasuryMovement.OUT:
        if amount > balance:
            label = 'efectivo' if channel == TreasuryMovement.CASH else 'saldo digital'
            raise TreasuryError(
                f"Saldo insuficiente en Caja Grande ({label} disponible: ${balance}). "
                "Registrá antes el ingreso o aporte que lo cubre."
            )
        balance -= amount
    else:
        balance += amount
    setattr(account, field, balance)
    account.save(update_fields=[field, 'updated_at'])

    return TreasuryMovement.objects.create(
        direction=direction,
        channel=channel,
        category=category,
        amount=amount,
        description=description[:255],
        related_session=related_session,
        cash_expense=cash_expense,
        cash_balance_after=account.cash_balance,
        digital_balance_after=account.digital_balance,
        user=user,
    )


def register_manual_movement(*, category, channel, amount, user, description=''):
    """Asientos cargados por el Administrador desde el panel (aportes, sueldos, gastos, retiros, fondeo)."""
    from .services import refresh_session_totals

    if not has_cap(user, 'tesoreria.operar'):
        raise TreasuryError("Solo el Administrador opera la Caja Grande.")
    valid = {value for value, _ in TreasuryMovement.CATEGORIES} - set(TreasuryMovement.AUTOMATIC_CATEGORIES)
    if category not in valid:
        raise TreasuryError("Categoría inválida para un movimiento manual.")

    with transaction.atomic():
        session = None
        if category == TreasuryMovement.FLOAT_TO_POS:
            # El fondeo entra al cajón del turno abierto: suma al efectivo esperado del cajero
            if channel != TreasuryMovement.CASH:
                raise TreasuryError("El fondeo a Caja Chica solo puede ser en efectivo.")
            session = CashSession.objects.select_for_update().filter(is_open=True).order_by('-id').first()
            if not session:
                raise TreasuryError("No hay un turno de Caja Chica abierto para recibir el fondeo.")
        movement = record_movement(
            category=category, channel=channel, amount=amount, user=user,
            description=description, related_session=session,
        )
        if session:
            refresh_session_totals(session)
    return movement


def shift_relief(*, amount, user, description=''):
    """§22.2.1: alivio del cajón durante el turno. Sale de Caja Chica y entra a la caja fuerte."""
    from .services import refresh_session_totals

    if amount is None or amount <= 0:
        raise TreasuryError("El retiro debe ser mayor a cero.")
    with transaction.atomic():
        session = CashSession.objects.select_for_update().filter(is_open=True).order_by('-id').first()
        if not session:
            raise TreasuryError("Debes tener una caja abierta para retirar efectivo.")
        label = description or "Retiro a Caja Grande"
        expense = CashExpense.objects.create(
            session=session, amount=amount, description=label, kind=CashExpense.KIND_TREASURY_TRANSFER,
        )
        movement = record_movement(
            category=TreasuryMovement.SHIFT_RELIEF, channel=TreasuryMovement.CASH, amount=amount,
            user=user, description=f"Alivio Caja #{session.id} - {label}",
            related_session=session, cash_expense=expense,
        )
        refresh_session_totals(session)
    return movement


def transfer_session_close(session, user):
    """
    §22.2.2: rendición automática al cerrar el turno (dentro de la transacción del cierre).
    Efectivo = max(0, declarado - fondo que queda); digital = cobros digitales del turno.
    La restricción unique_shift_close_transfer impide rendir dos veces el mismo turno.
    """
    cash = max(ZERO, session.declared_cash - (session.next_shift_float or ZERO))
    digital = session.expected_digital or ZERO
    movements = []
    if cash > 0:
        movements.append(record_movement(
            category=TreasuryMovement.SHIFT_CLOSE_CASH, channel=TreasuryMovement.CASH, amount=cash,
            user=user, description=f"Rendición efectivo Caja #{session.id}", related_session=session,
        ))
    if digital > 0:
        movements.append(record_movement(
            category=TreasuryMovement.SHIFT_CLOSE_DIGITAL, channel=TreasuryMovement.DIGITAL, amount=digital,
            user=user, description=f"Rendición digital Caja #{session.id}", related_session=session,
        ))
    return movements


def session_float_in(session):
    """Fondeos desde Caja Grande recibidos por el turno (suman al efectivo esperado)."""
    return session.treasury_movements.filter(category=TreasuryMovement.FLOAT_TO_POS).aggregate(
        total=models.Sum('amount')
    )['total'] or ZERO


def operating_expenses(start, end):
    """§22.4: gastos operativos y sueldos pagados desde Caja Grande en [start, end)."""
    return TreasuryMovement.objects.filter(
        category__in=TreasuryMovement.OPERATING_EXPENSE_CATEGORIES, date__gte=start, date__lt=end,
    ).aggregate(total=models.Sum('amount'))['total'] or ZERO
