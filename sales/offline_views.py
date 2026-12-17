import json
import logging
import secrets
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, RequestDataTooBig
from django.db import OperationalError, transaction
from django.http import Http404, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_http_methods

from core.access import action_required, allows
from core.decorators import es_arqueo_ciego
from finance.models import CashSession

from . import offline
from .models import OfflineConflict, OfflineContext, OfflineOperation, POSTerminal

logger = logging.getLogger(__name__)

CODE_LABELS = {
    'CASH_SESSION_CLOSED': 'Caja ya cerrada', 'TERMINAL_REVOKED': 'Terminal revocada',
    'CONTEXT_REVOKED': 'Autorización revocada', 'CONTEXT_EXPIRED': 'Autorización vencida',
    'OPERATOR_MISMATCH': 'Usuario sin permiso', 'PRICE_CONFLICT': 'Precio distinto al vigente',
    'STOCK_CONFLICT': 'Stock insuficiente', 'PRODUCT_DISABLED': 'Producto deshabilitado',
    'PAYMENT_CONFLICT': 'Medio de pago deshabilitado', 'IDEMPOTENCY_CONFLICT': 'Reenvío con otro contenido',
    'SALE_REJECTED': 'Venta rechazada por una regla', 'INVALID_SALE_DATA': 'Datos inválidos',
    'LEGACY_CONTEXT_MISSING': 'Cola anterior sin origen verificado',
}
DECISION_LABELS = {
    'REVIEW': 'Revisión solicitada', 'REJECT': 'Rechazada', 'EXTERNAL': 'Resuelta por otro circuito',
    'ACCEPT': 'Registrada como venta',
}


def enabled():
    if not settings.SECURE_OFFLINE_ENABLED:
        raise Http404


def body(request):
    if int(request.META.get('CONTENT_LENGTH') or 0) > offline.MAX_BODY:
        raise ValueError
    raw = request.body
    if len(raw) > offline.MAX_BODY:
        raise ValueError
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError
    return data


@never_cache
@action_required('manage_terminals')
@require_http_methods(['GET', 'POST'])
def terminals(request):
    enabled()
    if request.method == 'POST':
        with transaction.atomic():
            revoke = request.POST.get('revoke')
            if revoke:
                try:
                    terminal_uuid = UUID(revoke)
                except ValueError:
                    raise Http404
                terminal = get_object_or_404(POSTerminal.objects.select_for_update(), uuid=terminal_uuid)
                if not terminal.revoked_at:
                    terminal.revoked_at = timezone.now()
                    terminal.save(update_fields=['revoked_at'])
                    contexts = OfflineContext.objects.filter(terminal=terminal, revoked_at__isnull=True)
                    for ctx in contexts.iterator():
                        offline.audit(request.user, 'Contexto revocado', context=ctx)
                    contexts.update(revoked_at=terminal.revoked_at)
                    offline.audit(request.user, 'Terminal revocada', terminal=terminal.pk)
                return redirect('sales:offline_terminals')
            name = request.POST.get('name', '').strip()
            if not name or len(name) > 100:
                return render(request, 'sales/offline_terminals.html', {'terminals': POSTerminal.objects.select_related('registered_by').order_by('revoked_at', 'name')}, status=400)
            secret = secrets.token_urlsafe(32)
            terminal = POSTerminal.objects.create(
                name=name, credential_digest=offline.digest(secret), registered_by=request.user,
            )
            offline.audit(request.user, 'Terminal registrada', terminal=terminal.pk)
        messages.success(request, f'Terminal «{terminal.name}» registrada en este navegador.')
        response = redirect('sales:offline_terminals')
        response.set_cookie(
            offline.TERMINAL_COOKIE, f'{terminal.uuid}.{secret}', max_age=365 * 86400,
            secure=not settings.DEBUG, httponly=True, samesite='Strict',
        )
        return response
    return render(request, 'sales/offline_terminals.html', {'terminals': POSTerminal.objects.select_related('registered_by').order_by('revoked_at', 'name')})


@never_cache
@action_required('sell')
@require_POST
def context(request):
    enabled()
    terminal = offline.terminal_for(request)
    if not terminal or terminal.revoked_at:
        offline.audit(request.user, 'Contexto denegado', terminal=terminal.pk if terminal else None)
        return JsonResponse({'code': 'TERMINAL_REVOKED' if terminal else 'TERMINAL_MISMATCH'}, status=403)
    if not settings.OFFLINE_CONTEXT_ISSUANCE_ENABLED:
        return JsonResponse({'code': 'CONTEXT_ISSUANCE_PAUSED'}, status=409)
    ctx = offline.issue_context(request.user, terminal)
    if ctx is None:
        return JsonResponse({'code': 'CASH_SESSION_CLOSED'}, status=409)
    return JsonResponse({
        'offline_context_id': str(ctx.uuid), 'operator_id': ctx.operator_id,
        'terminal_id': str(terminal.uuid), 'cash_session_id': ctx.cash_session_id,
        'terminal_name': terminal.name, 'operator_name': request.user.get_username(),
        'expires_at': ctx.expires_at.isoformat(), 'csrf_token': get_token(request),
    })


@never_cache
@action_required('sync_offline')
@require_POST
def sync(request, *, live=False):
    enabled()
    try:
        batch = body(request)['operations']
        if not isinstance(batch, list) or not 1 <= len(batch) <= (1 if live else offline.BATCH_LIMIT):
            raise ValueError
    except (ValueError, TypeError, KeyError, RequestDataTooBig, RecursionError):
        return JsonResponse({'code': 'INVALID_SCHEMA'}, status=400)

    terminal = offline.terminal_for(request)
    results = []
    for raw in batch:
        op_id = str(raw.get('operation_id', ''))[:36] if isinstance(raw, dict) else ''
        try:
            if not live and isinstance(raw, dict) and raw.get('schema_version') == 1:
                if not terminal:
                    raise PermissionDenied('TERMINAL_MISMATCH')
                item = offline.archive_legacy(request.user, terminal, raw)
            else:
                item = offline.synchronize(request.user, terminal, raw, live=live)
            if item.get('sale_id') and live and item['code'] == 'SYNCED':
                from .views import _grant_receipt
                sale = OfflineOperation.objects.get(operation_id=op_id).sale
                _grant_receipt(request, sale)
                request.session['last_sale_id'] = sale.pk
            results.append(item)
            if item.get('status') in ('CONFLICT', 'REJECTED'):
                _diag_sync(request, f"Venta offline en {item['status'].lower()}: {item.get('code', '')}", item.get('code', ''))
        except offline.LiveRejected as error:
            offline.audit(request.user, f'Venta en línea rechazada: {error.code}', terminal=terminal.pk if terminal else None,
                          operation=op_id)
            results.append({'operation_id': op_id, 'status': 'REJECTED', 'code': error.code, 'detail': error.detail})
            _diag_sync(request, f"Venta en línea rechazada: {error.code}", error.code)
        except PermissionDenied as error:
            offline.audit(request.user, str(error), terminal=terminal.pk if terminal else None)
            results.append({'operation_id': op_id, 'status': 'REJECTED', 'code': str(error)})
            _diag_sync(request, f"Sincronización rechazada: {error}", str(error))
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            results.append({'operation_id': op_id, 'status': 'REJECTED', 'code': 'INVALID_SCHEMA'})
            _diag_sync(request, 'Sincronización rechazada: INVALID_SCHEMA', 'INVALID_SCHEMA')
        except OperationalError:
            logger.exception('Error temporal de sincronización de POS')
            _diag_sync(request, 'Error temporal de sincronización (base ocupada)', 'TEMPORARY_ERROR')
            results.append({'operation_id': op_id, 'status': 'RETRY_PENDING', 'code': 'TEMPORARY_ERROR'})
    return JsonResponse({'results': results})


def _diag_sync(request, message, code):
    """SPEC-38 §3.3: las fallas de sincronización quedan en el Centro de diagnóstico, agrupadas por código."""
    from diagnostics.capture import record_process_error
    from diagnostics.models import ErrorEvent
    record_process_error(ErrorEvent.CAT_SYNC, message, key=f"seguro:{code}", request=request)


@never_cache
@action_required('sync_offline')
@require_POST
def heartbeat(request):
    enabled()
    terminal = offline.terminal_for(request)
    try:
        data = body(request)
        uid = UUID(str(data['offline_context_id']))
        pending = data['pending']
        if isinstance(pending, bool) or not isinstance(pending, int) or not 0 <= pending <= 5000:
            raise ValueError
    except (ValueError, TypeError, KeyError, RequestDataTooBig, RecursionError):
        return JsonResponse({'code': 'INVALID_SCHEMA'}, status=400)
    if not terminal or terminal.revoked_at:
        raise PermissionDenied
    with transaction.atomic():
        ctx = get_object_or_404(OfflineContext, uuid=uid, terminal=terminal, operator=request.user)
        cash = CashSession.objects.select_for_update().get(pk=ctx.cash_session_id)
        if not cash.is_open or ctx.revoked_at or ctx.expires_at <= timezone.now():
            return JsonResponse({'code': 'CONTEXT_INACTIVE'}, status=409)
        OfflineContext.objects.filter(pk=ctx.pk).update(last_seen_at=timezone.now(), announced_pending=pending)
    return JsonResponse({'ok': True})


@never_cache
@action_required('sync_offline')
@require_POST
def conflict_status(request):
    enabled()
    terminal = offline.terminal_for(request)
    if not terminal:
        raise PermissionDenied
    try:
        ids = body(request)['conflicts']
        if not isinstance(ids, list) or not 1 <= len(ids) <= offline.BATCH_LIMIT:
            raise ValueError
        ids = [offline.identifier(value) for value in ids]
    except (ValueError, TypeError, KeyError, RequestDataTooBig, RecursionError):
        return JsonResponse({'code': 'INVALID_SCHEMA'}, status=400)
    resolved = OfflineConflict.objects.filter(
        pk__in=ids, operation__terminal=terminal, operation__context__operator=request.user,
        resolved_at__isnull=False,
    ).values_list('pk', flat=True)
    return JsonResponse({'resolved': list(resolved)})


def reconciliation_access(user, *, resolve=False):
    permission = 'change_offlineconflict' if resolve else 'view_offlineconflict'
    return allows(user, 'resolve_sync_conflicts') or (
        allows(user, 'view_other_sales') and user.has_perm(f'sales.{permission}')
    )


@never_cache
@require_http_methods(['GET', 'POST'])
def reconciliation(request):
    enabled()
    if not reconciliation_access(request.user):
        raise PermissionDenied
    if request.method == 'POST':
        if not reconciliation_access(request.user, resolve=True):
            raise PermissionDenied
        decision = request.POST.get('decision')
        notes = request.POST.get('notes', '').strip()
        reference = request.POST.get('reference', '').strip()
        if decision not in ('REVIEW', 'REJECT', 'EXTERNAL', 'ACCEPT'):
            messages.error(request, 'Elegí una decisión válida.')
            return redirect('sales:offline_conflicts')
        if not 1 <= len(notes) <= 2000:
            messages.error(request, 'Escribí el motivo de la decisión (hasta 2000 caracteres).')
            return redirect('sales:offline_conflicts')
        if len(reference) > 120 or decision == 'EXTERNAL' and not reference:
            messages.error(request, 'Para "Resuelta por otro circuito" indicá la referencia (hasta 120 caracteres).')
            return redirect('sales:offline_conflicts')
        try:
            conflict_id = offline.identifier(request.POST.get('conflict'))
        except ValueError:
            raise Http404
        if decision == 'ACCEPT':
            # Registrar la venta es decisión del Administrador (mueve caja, stock y cuenta corriente)
            if not allows(request.user, 'resolve_sync_conflicts'):
                raise PermissionDenied
            get_object_or_404(OfflineConflict, pk=conflict_id)
            try:
                sale = offline.accept_conflict(request.user, conflict_id, notes)
            except offline.AcceptError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, f'Venta #{sale.pk} registrada en la Caja #{sale.cash_session_id}.')
            return redirect('sales:offline_conflicts')
        with transaction.atomic():
            item = get_object_or_404(OfflineConflict.objects.select_for_update(), pk=conflict_id)
            if item.resolved_at:
                return redirect('sales:offline_conflicts')
            item.notes = notes
            item.history.append({
                'at': timezone.now().isoformat(), 'actor_id': request.user.pk,
                'decision': decision, 'notes': notes, 'reference': reference,
            })
            if decision != 'REVIEW':
                item.resolution = decision
                item.reference = reference
                item.resolved_at = timezone.now()
                item.resolved_by = request.user
            item.save()
            offline.audit(request.user, f'Conciliación {decision}', context=item.operation.context,
                          terminal=item.operation.terminal_id or item.operation.intake_terminal_id,
                          operation=item.operation.operation_id)
            if decision != 'REVIEW' and not item.operation.sale_id:
                OfflineOperation.objects.filter(pk=item.operation_id).update(status='RESOLVED', processed_at=timezone.now())
        return redirect('sales:offline_conflicts')

    items = OfflineConflict.objects.select_related(
        'operation__context__operator', 'operation__context__cash_session', 'operation__terminal',
        'operation__intake_terminal', 'operation__sale', 'resolved_by',
    ).order_by('resolved_at', '-id')
    for key, field in {'operator': 'operation__context__operator_id', 'terminal': 'operation__terminal_id',
                       'cash': 'operation__context__cash_session_id'}.items():
        value = request.GET.get(key)
        if value and value.isascii() and value.isdecimal() and len(value) <= 18:
            items = items.filter(**{field: int(value)})
    if request.GET.get('code'):
        items = items.filter(code=request.GET['code'][:40])
    if request.GET.get('state') in ('open', 'resolved'):
        items = items.filter(resolved_at__isnull=request.GET['state'] == 'open')
    from django.utils.dateparse import parse_date
    try:
        day = parse_date(request.GET.get('date', ''))
    except ValueError:
        day = None
    if day:
        items = items.filter(detected_at__date=day)
    conflicts = list(items[:100])
    can_accept = allows(request.user, 'resolve_sync_conflicts')
    for item in conflicts:
        operation = item.operation
        context = operation.context
        item.label = CODE_LABELS.get(item.code, item.code)
        item.detail = operation.error_detail if item.submitted_hash == operation.payload_hash else ''
        item.payload_view = item.submitted_payload or operation.payload
        item.can_accept = (
            can_accept and not item.resolved_at and not operation.sale_id and context is not None
            and item.code in offline.ACCEPTABLE_CODES and item.submitted_hash == operation.payload_hash
            and context.cash_session.is_open
        )
        item.cash_closed = context is not None and not context.cash_session.is_open
        item.resolution_label = DECISION_LABELS.get(item.resolution, item.resolution)
        item.history_view = [
            {**event, 'label': DECISION_LABELS.get(event.get('decision'), event.get('decision'))}
            for event in item.history
        ]
    return render(request, 'sales/offline_conflicts.html', {
        'conflicts': conflicts, 'show_payload': not es_arqueo_ciego(request.user),
        'can_resolve': reconciliation_access(request.user, resolve=True),
        'open_count': OfflineConflict.objects.filter(resolved_at__isnull=True).count(),
        'code_choices': sorted(CODE_LABELS.items(), key=lambda pair: pair[1]),
    })
