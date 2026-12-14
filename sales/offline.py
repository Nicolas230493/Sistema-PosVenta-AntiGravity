"""Context and reconciliation for the secure offline POS protocol."""

import hashlib
import json
import re
import secrets
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from core.access import allows
from core.models import ActivityLog
from finance.models import CashSession

from .models import OfflineConflict, OfflineContext, OfflineOperation, POSTerminal
from .services import OfflineSaleConflict, SaleError, create_sale

TERMINAL_COOKIE = 'impulso_pos_terminal'
SCHEMA_VERSION = 2
BATCH_LIMIT = 20
MAX_BODY = 256_000

# Texto para el cajero y para el panel de conciliación
MESSAGES = {
    'CASH_SESSION_CLOSED': 'La caja en la que se cobró ya está cerrada.',
    'TERMINAL_REVOKED': 'La terminal fue dada de baja.',
    'CONTEXT_REVOKED': 'La autorización offline de esta terminal fue revocada.',
    'CONTEXT_EXPIRED': 'La autorización offline venció antes de sincronizar.',
    'OPERATOR_MISMATCH': 'El usuario ya no tiene permiso para vender.',
    'PRICE_CONFLICT': 'El precio o el total no coinciden con los vigentes (recargá el POS).',
    'STOCK_CONFLICT': 'No hay stock suficiente.',
    'PRODUCT_DISABLED': 'Uno de los productos está deshabilitado para la venta.',
    'PAYMENT_CONFLICT': 'Uno de los medios de pago está deshabilitado.',
    'IDEMPOTENCY_CONFLICT': 'La venta ya se registró con otro contenido.',
    'INVALID_SALE_DATA': 'Los datos de la venta no son válidos.',
}
# Conflictos que un Administrador puede registrar como venta desde el panel (la caja tiene que seguir abierta)
ACCEPTABLE_CODES = frozenset({
    'PRICE_CONFLICT', 'STOCK_CONFLICT', 'PRODUCT_DISABLED', 'PAYMENT_CONFLICT',
    'CONTEXT_EXPIRED', 'SALE_REJECTED', 'INVALID_SALE_DATA',
})


class LiveRejected(Exception):
    """Venta en línea rechazada: no se guarda nada y el cajero corrige el carrito."""

    def __init__(self, code, detail):
        self.code = code
        self.detail = detail
        super().__init__(code)


class AcceptError(Exception):
    """El conflicto no se puede registrar como venta (mensaje para el panel)."""


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def audit(user, event, *, context=None, terminal=None, operation=None):
    fields = []
    if context:
        fields.extend((f'operador={context.operator_id}', f'caja={context.cash_session_id}'))
        terminal = context.terminal_id
    if terminal:
        fields.append(f'terminal={terminal}')
    if operation:
        fields.append(f'operación={operation}')
    ActivityLog.objects.create(user=user, module='POS Offline', action=event, details=' '.join(fields))


def terminal_for(request):
    cookie = request.COOKIES.get(TERMINAL_COOKIE, '')
    if not cookie or len(cookie) > 120:
        return None
    try:
        terminal_id, secret = cookie.split('.', 1)
        terminal = POSTerminal.objects.filter(uuid=UUID(terminal_id)).first()
    except ValueError:
        return None
    if terminal and secrets.compare_digest(terminal.credential_digest, digest(secret)):
        return terminal
    return None


@transaction.atomic
def issue_context(user, terminal):
    terminal = POSTerminal.objects.select_for_update().get(pk=terminal.pk)
    session = CashSession.get_active(for_update=True)
    if terminal.revoked_at or not session:
        return None
    now = timezone.now()
    context = OfflineContext.objects.filter(
        operator=user, terminal=terminal, cash_session=session,
        expires_at__gt=now, revoked_at__isnull=True, schema_version=SCHEMA_VERSION,
    ).order_by('-id').first()
    if context is None:
        context = OfflineContext.objects.create(
            operator=user, terminal=terminal, cash_session=session,
            expires_at=now + timedelta(hours=settings.OFFLINE_CONTEXT_HOURS), schema_version=SCHEMA_VERSION,
        )
        audit(user, 'Contexto emitido', context=context)
    terminal.last_seen_at = now
    terminal.save(update_fields=['last_seen_at'])
    return context


def identifier(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not re.fullmatch(r'[0-9]{1,18}', str(value)):
        raise ValueError
    normalized = int(value)
    if normalized < 1:
        raise ValueError
    return normalized


def amount(value, places=2):
    try:
        if isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,8})?', str(value)):
            raise ValueError
        result = Decimal(str(value))
        normalized = result.quantize(Decimal(1).scaleb(-places))
        if result != normalized:
            raise ValueError
        return str(normalized)
    except InvalidOperation as error:
        raise ValueError from error


def commercial_payload(raw):
    items = raw['items']
    payments = raw.get('payments', [])
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise ValueError
    if not isinstance(payments, list) or len(payments) > 12:
        raise ValueError
    rows = [{
        'id': identifier(item['id']),
        'qty': amount(item['qty'], 3),
        'weight': amount(item['weight'], 3) if item.get('weight') not in (None, '', 0) else None,
        'unit_price_snapshot': amount(item['unit_price_snapshot']),
    } for item in items]
    payment_rows = []
    for payment in payments:
        reference = payment.get('reference', '')
        if not isinstance(reference, str) or len(reference) > 100 or re.search(r'(?:\d[ -]?){13,}', reference):
            raise ValueError
        payment_rows.append({
            'method_id': identifier(payment['method_id']),
            'amount': amount(payment['amount']), 'reference': reference,
        })
    price_list = raw.get('price_list')
    date = raw.get('created_at_client', '')
    if not isinstance(date, str) or len(date) > 40:
        raise ValueError
    status = raw.get('sale_status', 'COMPLETED')
    if status not in ('COMPLETED', 'RESERVED'):
        raise ValueError
    points = str(raw.get('points_redeemed', 0))
    if not re.fullmatch(r'[0-9]{1,9}', points):
        raise ValueError
    # SPEC-37: promos elegidas en el cobro, cupón y automáticas quitadas
    chosen = raw.get('chosen_promos') or []
    if not isinstance(chosen, list) or len(chosen) > 20:
        raise ValueError
    chosen_rows = []
    for entry in chosen:
        proof = entry.get('proof', '') if isinstance(entry, dict) else None
        if not isinstance(proof, str) or len(proof) > 120:
            raise ValueError
        chosen_rows.append({'id': identifier(entry['id']), 'proof': proof})
    coupon = raw.get('coupon_code') or ''
    if not isinstance(coupon, str) or not re.fullmatch(r'[A-Za-z0-9_-]{0,40}', coupon):
        raise ValueError
    removed = raw.get('removed_promos') or []
    if not isinstance(removed, list) or len(removed) > 20:
        raise ValueError
    return {
        'items': rows, 'payments': payment_rows,
        'client_total': amount(raw['client_total']),
        'customer_id': identifier(raw['customer_id']) if raw.get('customer_id') else None,
        'price_list': identifier(price_list) if price_list not in (None, '', 'default') else 'default',
        'discount_amount': amount(raw.get('discount_amount', 0)),
        'surcharge_amount': amount(raw.get('surcharge_amount', 0)),
        'points_redeemed': int(points), 'sale_status': status, 'created_at_client': date,
        'chosen_promos': chosen_rows, 'coupon_code': coupon.upper(), 'removed_promos': [identifier(x) for x in removed],
    }


def conflict(operation, code, *, submitted_hash=None, submitted_payload=None):
    item, _ = OfflineConflict.objects.get_or_create(
        operation=operation, code=code, submitted_hash=submitted_hash or operation.payload_hash,
        defaults={'submitted_payload': submitted_payload},
    )
    return item


def result(operation, code):
    response = {
        'operation_id': str(operation.operation_id), 'status': operation.status, 'code': code,
        'sale_id': operation.sale_id,
        'original_operator_id': operation.context.operator_id if operation.context_id else None,
        'original_cash_session_id': operation.context.cash_session_id if operation.context_id else None,
        'processed_at': operation.processed_at.isoformat(),
        'detail': operation.error_detail,
    }
    if operation.error_code:
        item = operation.conflicts.filter(code=operation.error_code, submitted_hash=operation.payload_hash).first()
        if item:
            response['conflict_id'] = item.pk
    return response


@transaction.atomic
def synchronize(user, terminal, raw, *, live=False):
    op_id = UUID(str(raw['operation_id']))
    if op_id.version != 4 or raw['schema_version'] != SCHEMA_VERSION or raw.get('operation_type') != 'SALE':
        raise ValueError
    context_id = UUID(str(raw['offline_context_id']))
    context = OfflineContext.objects.select_related('operator').filter(uuid=context_id).first()
    if context is None or context.schema_version != SCHEMA_VERSION:
        raise PermissionDenied('INVALID_CONTEXT')
    if not terminal or terminal.pk != context.terminal_id or str(terminal.uuid) != raw.get('terminal_id'):
        raise PermissionDenied('TERMINAL_MISMATCH')
    if user.pk != context.operator_id or identifier(raw.get('operator_id')) != context.operator_id:
        raise PermissionDenied('OPERATOR_MISMATCH')
    if identifier(raw.get('cash_session_id')) != context.cash_session_id:
        raise PermissionDenied('INVALID_CONTEXT')

    payload = commercial_payload(raw)
    fingerprint = digest(json.dumps([str(context.uuid), payload], sort_keys=True, separators=(',', ':')))
    operation, created = OfflineOperation.objects.select_for_update().get_or_create(
        operation_id=op_id, defaults={
            'context': context, 'terminal': terminal, 'synced_by': user, 'payload': payload,
            'payload_hash': fingerprint, 'status': 'PENDING',
        },
    )
    if not created:
        if operation.context_id != context.pk:
            raise PermissionDenied('INVALID_CONTEXT')
        if operation.payload_hash != fingerprint:
            item = conflict(operation, 'IDEMPOTENCY_CONFLICT', submitted_hash=fingerprint, submitted_payload=payload)
            audit(user, 'IDEMPOTENCY_CONFLICT', context=context, operation=op_id)
            return {
                'operation_id': str(op_id), 'status': 'RESOLVED' if item.resolved_at else 'CONFLICT',
                'code': 'IDEMPOTENCY_CONFLICT', 'conflict_id': item.pk,
                'detail': MESSAGES['IDEMPOTENCY_CONFLICT'],
            }
        audit(user, 'Reintento de operación', context=context, operation=op_id)
        return result(operation, 'ALREADY_PROCESSED' if operation.sale_id else operation.error_code)

    audit(user, 'Operación recibida', context=context, operation=op_id)
    terminal = POSTerminal.objects.select_for_update().get(pk=terminal.pk)
    cash = CashSession.objects.select_for_update().get(pk=context.cash_session_id)
    context = OfflineContext.objects.select_for_update().select_related('operator').get(pk=context.pk)
    code = ''
    if not cash.is_open:
        code = 'CASH_SESSION_CLOSED'
    elif terminal.revoked_at:
        code = 'TERMINAL_REVOKED'
    elif context.revoked_at:
        code = 'CONTEXT_REVOKED'
    elif context.expires_at <= timezone.now():
        code = 'CONTEXT_EXPIRED'
    elif not allows(context.operator, 'sync_offline'):
        code = 'OPERATOR_MISMATCH'

    detail = MESSAGES.get(code, '')
    if not code:
        try:
            with transaction.atomic():
                operation.sale = _register(context, op_id, payload, live=live)
        except OfflineSaleConflict as error:
            code, detail = error.code, MESSAGES.get(error.code, '')
        except SaleError as error:
            code, detail = 'SALE_REJECTED', str(error)[:300]
        except (InvalidOperation, ValueError, OverflowError):
            code, detail = 'INVALID_SALE_DATA', MESSAGES['INVALID_SALE_DATA']
    if code and live:
        # El cajero está frente al cliente: se revierte todo (también la operación) y corrige el carrito.
        raise LiveRejected(code, detail)
    operation.status = 'CONFLICT' if code else 'SYNCED'
    operation.error_code = code
    operation.error_detail = detail
    operation.save(update_fields=['status', 'error_code', 'error_detail', 'sale', 'processed_at'])
    if code:
        conflict(operation, code)
    audit(user, code or 'SYNCED', context=context, operation=op_id)
    return result(operation, code or 'SYNCED')


def _register(context, op_id, payload, *, live=False, accept=False):
    """
    Registra la venta de una operación verificada. La venta diferida (y la aceptada en la conciliación)
    ya ocurrió: el faltante de stock se ajusta y queda auditado (SPEC-INV-02, AUTO_ADJUST_IN) y un
    producto desactivado después de cachear el catálogo se acepta, igual que la sincronización anterior.
    """
    sale, _ = create_sale(
        user=context.operator, cart=payload['items'], payments=payload['payments'],
        customer_id=payload['customer_id'], price_list_id=payload['price_list'],
        discount_amount=payload['discount_amount'], surcharge_amount=payload['surcharge_amount'],
        points_redeemed=payload['points_redeemed'], status=payload['sale_status'],
        client_uuid=op_id, verified_context=context, client_total=Decimal(payload['client_total']),
        allow_stock_adjustment=True, offline=not live,
        accept_declared_prices=accept,
        chosen_promos=payload.get('chosen_promos') or [], coupon_code=payload.get('coupon_code') or '',
        removed_promos=payload.get('removed_promos') or [],
        client_created_at=(payload.get('created_at_client') or None) if accept else None,
    )
    return sale


@transaction.atomic
def accept_conflict(user, conflict_id, notes):
    """
    Conciliación: un Administrador registra como venta una operación en conflicto, con los precios con
    los que se cobró y en la caja original (que tiene que seguir abierta). No reabre cajas cerradas.
    """
    item = OfflineConflict.objects.select_for_update().select_related('operation').get(pk=conflict_id)
    operation = OfflineOperation.objects.select_for_update().get(pk=item.operation_id)
    if item.resolved_at:
        raise AcceptError('El caso ya está resuelto.')
    if operation.sale_id:
        raise AcceptError('La operación ya tiene una venta registrada.')
    if not operation.context_id:
        raise AcceptError('La operación no tiene un origen verificado: no se puede registrar como venta.')
    if item.code not in ACCEPTABLE_CODES or item.submitted_hash != operation.payload_hash:
        raise AcceptError('Este tipo de conflicto no se puede registrar como venta.')
    context = OfflineContext.objects.select_related('operator').get(pk=operation.context_id)
    cash = CashSession.objects.select_for_update().get(pk=context.cash_session_id)
    if not cash.is_open:
        raise AcceptError(f'La Caja #{cash.pk} ya se cerró: registrá la resolución por otro circuito.')
    try:
        with transaction.atomic():
            sale = _register(context, operation.operation_id, operation.payload, accept=True)
    except PermissionDenied:
        raise AcceptError('El usuario que hizo la venta ya no tiene permiso para vender.')
    except SaleError as error:
        raise AcceptError(MESSAGES.get(getattr(error, 'code', ''), '') or str(error))
    except (InvalidOperation, ValueError, OverflowError, KeyError):
        raise AcceptError(MESSAGES['INVALID_SALE_DATA'])
    operation.sale = sale
    operation.status = 'SYNCED'
    operation.save(update_fields=['sale', 'status', 'processed_at'])
    now = timezone.now()
    item.history.append({'at': now.isoformat(), 'actor_id': user.pk, 'decision': 'ACCEPT',
                         'notes': notes, 'reference': f'Venta #{sale.pk}'})
    item.notes, item.reference, item.resolution = notes, f'Venta #{sale.pk}', 'ACCEPT'
    item.resolved_at, item.resolved_by = now, user
    item.save()
    audit(user, f'Conciliación ACCEPT: Venta #{sale.pk}', context=context, operation=operation.operation_id)
    return sale


@transaction.atomic
def archive_legacy(user, terminal, raw):
    """Preserve an unverified entry for review. It has no attributable commercial owner."""
    op_id = UUID(str(raw.get('client_uuid') or raw['operation_id']))
    items = raw.get('items') or raw.get('cart')
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise ValueError
    clean = {
        'items': [{
            key: row[key] for key in ('id', 'qty', 'weight', 'price') if key in row
        } for row in items],
        **{key: raw[key] for key in (
            'created_at', 'total_amount', 'customer_id', 'price_list', 'payment_method_id',
            'discount_amount', 'surcharge_amount', 'points_redeemed', 'status',
        ) if key in raw},
    }
    payments = raw.get('payments') or []
    if not isinstance(payments, list) or len(payments) > 12:
        raise ValueError
    clean['payments'] = [{key: row[key] for key in ('method_id', 'amount') if key in row} for row in payments]
    if any(
        value is not None and (not isinstance(value, (str, int, float)) or len(str(value)) > 50)
        for row in [*clean['items'], *clean['payments'], {k: v for k, v in clean.items() if k not in ('items', 'payments')}]
        for value in row.values()
    ):
        raise ValueError
    fingerprint = digest(json.dumps(clean, sort_keys=True, separators=(',', ':')))
    operation, created = OfflineOperation.objects.select_for_update().get_or_create(
        operation_id=op_id, defaults={
            'intake_terminal': terminal, 'synced_by': user, 'payload': clean,
            'payload_hash': fingerprint, 'status': 'CONFLICT', 'error_code': 'LEGACY_CONTEXT_MISSING',
        },
    )
    if operation.context_id or operation.intake_terminal_id != terminal.pk:
        raise PermissionDenied('INVALID_CONTEXT')
    if not created and operation.payload_hash != fingerprint:
        conflict(operation, 'IDEMPOTENCY_CONFLICT', submitted_hash=fingerprint, submitted_payload=clean)
        audit(user, 'IDEMPOTENCY_CONFLICT', terminal=terminal.pk, operation=op_id)
        return {'operation_id': str(op_id), 'status': 'CONFLICT', 'code': 'IDEMPOTENCY_CONFLICT'}
    if created:
        conflict(operation, 'LEGACY_CONTEXT_MISSING')
        audit(user, 'LEGACY_CONTEXT_MISSING', terminal=terminal.pk, operation=op_id)
    return result(operation, 'LEGACY_CONTEXT_MISSING')
