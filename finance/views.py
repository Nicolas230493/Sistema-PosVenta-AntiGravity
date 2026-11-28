from django.shortcuts import render, redirect, get_object_or_404
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from core.access import action_required
from core.capabilities import capability_required, has_cap, is_owner_or_superadmin
from core.models import ActivityLog
from django.contrib import messages
from django.utils import timezone
from django.db import models
from decimal import Decimal, InvalidOperation
from .models import CashSession, CashExpense, PaymentMethod, TreasuryAccount, TreasuryMovement
from sales.models import Sale, SaleDetail
from products.models import Purchase

from django.http import HttpResponse
from core.decorators import es_arqueo_ciego
from core.exports import safe_dataframe
from .services import (
    CashError, close_session, devices_with_pending_sales, difference_label, net_profit, payment_method_summary,
    refresh_session_totals, session_customer_payments, session_forced_adjustments,
    session_stock_summary,
)
from .treasury import TreasuryError, register_manual_movement, shift_relief
from .utils import generate_cash_report_pdf
from datetime import datetime, time, timedelta

from core.dates import day_range, month_range
import urllib.parse

def _blind_session(user, session):
    """
    SPEC-UI-12 §12.1: quien no es Administrador no ve el esperado de la caja abierta.
    SPEC-PROD-30 §30.3.2: tampoco el esperado ni la diferencia de las cajas cerradas.
    """
    return es_arqueo_ciego(user)


def _deny_blind_report(request, session):
    if session.is_open:
        messages.error(request, "Arqueo ciego: el reporte de la caja abierta solo lo ve el Administrador.")
    else:
        messages.error(request, "Arqueo ciego: el resultado del arqueo (PDF y WhatsApp) solo lo ve el Administrador.")
    return redirect('finance:cash_dashboard')


@capability_required('caja.reportes_cierre')
def export_cash_report(request, pk):
    session = get_object_or_404(CashSession, pk=pk)
    if _blind_session(request.user, session):
        return _deny_blind_report(request, session)

    payments_summary = session_customer_payments(session).values('payment_method__name').annotate(total=models.Sum('amount'))
    expenses = session.expenses.all()
    adjustments, adjustments_total = session_forced_adjustments(session)

    response = HttpResponse(content_type='application/pdf')
    filename = f"Arqueo_Caja_{session.id}.pdf"
    response['Content-Disposition'] = f'attachment; filename={filename}'

    generate_cash_report_pdf(response, session, payment_method_summary(session), payments_summary, expenses,
                             stock_summary=session_stock_summary(session),
                             forced_adjustments=adjustments, forced_adjustments_total=adjustments_total)
    return response


@capability_required('caja.reportes_cierre')
def cash_session_report(request, pk):
    """SPEC-FIN-06: reporte de cierre con diferencia destacada y panel de Ajustes Forzosos."""
    session = get_object_or_404(CashSession, pk=pk)
    if session.is_open:
        with transaction.atomic():
            refresh_session_totals(session)
    adjustments, adjustments_total = session_forced_adjustments(session)
    blind = _blind_session(request.user, session)
    return render(request, 'finance/session_report.html', {
        'session': session,
        'blind': blind,
        'difference_label': difference_label(session.difference),
        'payment_summary': [] if blind else payment_method_summary(session),
        'expenses': session.expenses.all(),
        'adjustments': adjustments,
        'adjustments_total': adjustments_total,
        'stock_summary': session_stock_summary(session),
        'treasury_transfers': session.treasury_movements.filter(category__in=(
            TreasuryMovement.SHIFT_CLOSE_CASH, TreasuryMovement.SHIFT_CLOSE_DIGITAL)),
        # SPEC-35 §3.5: como la diferencia del arqueo, solo para el Dueño y el Superadmin
        'offline_review': _session_offline_review(session) if is_owner_or_superadmin(request.user) else None,
    })


def _session_offline_review(session):
    from pricing.offline import offline_review
    rows = []
    for sale in session.sales.exclude(offline_flags=[]).order_by('fecha_hora'):
        review = offline_review(sale)
        if review:
            rows.append({'sale': sale, **review})
    return {'rows': rows, 'diff_total': sum((r['diff'] or Decimal('0')) for r in rows)}

CASH_DENOMINATIONS = (20000, 10000, 2000, 1000, 500, 200, 100)


@capability_required('caja.panel')
def cash_dashboard(request):
    # SPEC-POS-03: sesión activa global, sin filtrar por fecha ni por usuario
    active_session = CashSession.get_active()
    recent_sessions = CashSession.objects.filter(is_open=False).select_related('user').order_by('-end_date')[:5]
    last_closed = recent_sessions[0] if recent_sessions else None

    # Datos de Rentabilidad (Utilidad Bruta) del día actual para todos los usuarios (Vista Gerencial)
    today = timezone.localdate()
    today_start, today_end = day_range(today)
    # Solo ventas concretadas (sin anuladas ni pedidos con seña pendientes)
    sales_today = Sale.objects.filter(fecha_hora__gte=today_start, fecha_hora__lt=today_end, status=Sale.STATUS_COMPLETED)

    total_revenue = sales_today.aggregate(total=models.Sum('total_amount'))['total'] or Decimal('0.00')

    # Costo congelado en SaleDetail.unit_cost al momento de la venta
    total_cost = SaleDetail.objects.filter(sale__in=sales_today).aggregate(
        total=models.Sum(models.F('quantity') * models.F('unit_cost'), output_field=models.DecimalField())
    )['total'] or Decimal('0.00')

    gross_profit = total_revenue - total_cost
    profit_margin = (gross_profit / total_revenue * 100) if total_revenue > 0 else 0

    # SPEC-UI-12 §12.1: el Encargado opera la caja a ciegas. No recibe el esperado ni sus
    # componentes (ventas en efectivo/digitales del turno, ventas del día) para no poder deducirlo.
    blind = es_arqueo_ciego(request.user)

    other_payments = []
    stock_summary = []
    adjustments = []
    if active_session:
        with transaction.atomic():
            refresh_session_totals(active_session)

    if active_session and not blind:
        other_payments = [
            row for row in payment_method_summary(active_session)
            if row['payment_method__name'] not in ('Efectivo', 'Cuenta Corriente')
        ]
    if active_session:
        stock_summary = session_stock_summary(active_session)
        adjustments, _ = session_forced_adjustments(active_session)

    return render(request, 'finance/dashboard.html', {
        'session': active_session,
        'session_from_previous_day': bool(active_session) and timezone.localtime(active_session.start_date).date() < today,
        'recent_sessions': recent_sessions,
        # SPEC-FIN-22: el fondo que dejó el turno anterior es el monto inicial sugerido
        'suggested_float': last_closed.next_shift_float if last_closed else None,
        'other_payments': other_payments,
        'stock_summary': stock_summary,
        'forced_adjustments': adjustments,
        'blind': blind,
        # Utilidad bruta del día: solo Administrador (misma política que el middleware de roles)
        'profit_stats': None if blind else {
            'revenue': total_revenue,
            'cost': total_cost,
            'profit': gross_profit,
            'margin': profit_margin
        }
    })


def _safe_next(request, default):
    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return next_url
    return default


@capability_required('caja.abrir')
def open_cash(request):
    if request.method == 'POST':
        try:
            amount = Decimal(request.POST.get('amount') or '0.00')
            if amount < 0:
                raise ValueError("El monto inicial no puede ser negativo.")
            with transaction.atomic():
                # Una única caja abierta por comercio: si existe, se opera sobre ella
                existing = CashSession.get_active(for_update=True)
                if existing:
                    messages.info(request, f"Ya hay una caja abierta (Caja #{existing.id}). Se continúa operando en ella.")
                else:
                    session = CashSession.objects.create(user=request.user, initial_amount=amount)
                    ActivityLog.objects.create(
                        user=request.user, action=f'Apertura de Caja #{session.pk}', module='Caja',
                    )
                    messages.success(request, f"¡Caja abierta! Buen turno, {request.user.username}.")
        except IntegrityError:
            # Otra apertura simultánea ganó la carrera (UniqueConstraint unique_open_cash_session)
            messages.info(request, "Ya hay una caja abierta. Se continúa operando en ella.")
        except (ValueError, InvalidOperation) as e:
            messages.error(request, f"Error al abrir caja: {str(e)}")
            return redirect(f"{reverse('finance:open_cash')}?{urllib.parse.urlencode({'next': _safe_next(request, '')})}")

        return redirect(_safe_next(request, 'finance:cash_dashboard'))

    # SPEC-POS-UX-27 §27.1: pantalla de apertura (destino del POS y del Dashboard sin caja abierta)
    active = CashSession.get_active()
    if active:
        return redirect(_safe_next(request, 'finance:cash_dashboard'))
    last_closed = CashSession.objects.filter(is_open=False).order_by('-end_date', '-id').first()
    return render(request, 'finance/open_cash.html', {
        'next': _safe_next(request, ''),
        'suggested_float': last_closed.next_shift_float if last_closed else None,
    })

@capability_required('caja.gasto')
def add_expense(request):
    if request.method == 'POST':
        try:
            amount = Decimal(request.POST.get('amount') or '0.00')
            if amount <= 0:
                raise ValueError("El egreso debe ser mayor a cero.")
            description = request.POST.get('description')
            with transaction.atomic():
                session = CashSession.get_active(for_update=True)
                if not session:
                    messages.error(request, "Error: Debes tener una caja abierta para registrar egresos.")
                    return redirect('finance:cash_dashboard')
                CashExpense.objects.create(session=session, amount=amount, description=description)
                refresh_session_totals(session)
            messages.success(request, "Egreso registrado correctamente.")
        except (ValueError, InvalidOperation) as e:
            messages.error(request, f"Error al registrar egreso: {str(e)}")

    return redirect('finance:cash_dashboard')

@capability_required('caja.retiro_fuerte')
def treasury_relief(request):
    """SPEC-FIN-22 §22.2.1: retiro parcial del cajón hacia la Caja Grande (no es gasto)."""
    if request.method == 'POST':
        try:
            amount = Decimal(request.POST.get('amount') or '0.00')
            shift_relief(amount=amount, user=request.user, description=(request.POST.get('description') or '').strip())
            messages.success(request, f"Retiro de ${amount} a Caja Grande registrado.")
        except InvalidOperation:
            messages.error(request, "Monto inválido.")
        except TreasuryError as e:
            messages.error(request, f"Error al registrar el retiro: {e}")
    return redirect('finance:cash_dashboard')


def _parse_amount(value, label):
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, AttributeError):
        raise CashError(f"Monto inválido en '{label}'.")


@capability_required('caja.cerrar')
def close_cash(request):
    """
    SPEC-FIN-06 §6.1 / SPEC-UI-12 §12.1 — Cierre ciego: quien no es Administrador no ve el
    efectivo esperado (ni siquiera en el HTML); declara lo contado y el servidor calcula
    esperado y diferencia en el POST.
    """
    session = CashSession.get_active()
    blind = es_arqueo_ciego(request.user)

    if request.method == 'POST':
        try:
            declared_cash = request.POST.get('declared_cash', request.POST.get('real_amount'))
            declared_digital = request.POST.get('declared_digital')
            if declared_cash in (None, '') or declared_digital in (None, ''):
                raise CashError("Debe informar el efectivo contado y el total de comprobantes digitales (0 si no hubo).")
            next_float = request.POST.get('next_shift_float')
            session = close_session(
                user=request.user,
                declared_cash=_parse_amount(declared_cash, 'Efectivo contado'),
                declared_digital=_parse_amount(declared_digital, 'Comprobantes digitales'),
                notes=request.POST.get('notes', ''),
                next_shift_float=None if next_float in (None, '') else _parse_amount(next_float, 'Fondo para el próximo turno'),
                # SPEC-PROD-30 §30.3.1: solo el Administrador fuerza el cierre con ventas offline pendientes
                force_pending=is_owner_or_superadmin(request.user) and request.POST.get('force_pending') == '1',
            )
        except CashError as e:
            messages.error(request, f"Error al cerrar caja: {e}")
            return redirect(_safe_next(request, 'finance:close_cash'))

        # SPEC-PROD-30 §30.3.2: en arqueo ciego la diferencia la ve solo el Administrador, también
        # después de cerrar (antes se le mostraba al cajero "cerrada con Faltante $X").
        if blind:
            messages.success(request, f"Caja #{session.id} cerrada. El Administrador revisa el resultado del arqueo.")
            if has_cap(request.user, 'caja.reportes_cierre'):
                return redirect('finance:cash_session_report', pk=session.pk)
            return redirect(_safe_next(request, 'dashboard'))

        label = difference_label(session.difference)
        if session.difference == 0:
            messages.success(request, f"Caja #{session.id} cerrada. {label}.")
        elif session.difference > 0:
            messages.info(request, f"Caja #{session.id} cerrada con {label}.")
        else:
            messages.warning(request, f"Caja #{session.id} cerrada con {label}.")

        if has_cap(request.user, 'caja.reportes_cierre'):
            return redirect('finance:cash_session_report', pk=session.pk)
        return redirect(_safe_next(request, 'dashboard'))

    if not session:
        messages.info(request, "No hay una caja abierta.")
        return redirect('dashboard')

    adjustments, adjustments_total = session_forced_adjustments(session)
    context = {
        'session': session,
        'blind': blind,
        # SPEC-PROD-30 §30.3.1: equipos con ventas offline sin sincronizar (bloquean el cierre)
        'pending_devices': list(devices_with_pending_sales(session)),
        'can_force_pending': is_owner_or_superadmin(request.user),
        'next': _safe_next(request, ''),
        'adjustments': adjustments,
        'adjustments_total': adjustments_total,
        # SPEC-UX-18: ayuda para contar el cajón por billetes (pesos argentinos en circulación)
        'denominations': CASH_DENOMINATIONS,
    }
    if not blind:
        with transaction.atomic():
            context['expected'] = refresh_session_totals(session)
    return render(request, 'finance/close_cash.html', context)


@capability_required('informes.ganancia')
def profit_report(request):
    """SPEC-FIN-06 §6.2: Ganancia Neta = Ventas Netas - CMV - Gastos de Caja - Mermas."""
    today = timezone.localdate()
    try:
        date_from = datetime.strptime(request.GET.get('from', ''), '%Y-%m-%d').date()
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = datetime.strptime(request.GET.get('to', ''), '%Y-%m-%d').date()
    except ValueError:
        date_to = today
    if date_to < date_from:
        date_from, date_to = date_to, date_from

    tz = timezone.get_current_timezone()
    start = datetime.combine(date_from, time.min, tzinfo=tz)
    end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=tz)
    return render(request, 'finance/profit_report.html', {
        'report': net_profit(start, end),
        'date_from': date_from,
        'date_to': date_to,
    })


@capability_required('informes.fiscales')
def fiscal_reports(request):
    # Auditoría 12-11 §9: el libro IVA Ventas lista cada venta con su importe; con arqueo ciego
    # solo lo ve el Administrador
    if es_arqueo_ciego(request.user):
        messages.error(request, "Arqueo ciego: los reportes fiscales solo los ve el Administrador.")
        return redirect('dashboard')
    today = timezone.localdate()
    try:
        month = int(request.GET.get('month', today.month))
        year = int(request.GET.get('year', today.year))
    except (TypeError, ValueError):
        month, year = today.month, today.year
    try:
        month_start, month_end = month_range(year, month)
    except ValueError:  # mes o año fuera de rango (?month=13)
        month, year = today.month, today.year
        month_start, month_end = month_range(year, month)
    
    # IVA Ventas
    # IVA Ventas: solo ventas concretadas; las anuladas y los pedidos con seña pendientes no se declaran
    sales = Sale.objects.filter(
        fecha_hora__gte=month_start, fecha_hora__lt=month_end, status=Sale.STATUS_COMPLETED
    ).select_related('customer').order_by('fecha_hora')
    
    # IVA Compras
    purchases = Purchase.objects.filter(date__gte=month_start, date__lt=month_end).select_related('supplier').order_by('date')

    if 'export' in request.GET:
        import pandas as pd
        response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename=Reporte_Fiscal_{month}_{year}.xlsx'
        
        with pd.ExcelWriter(response, engine='openpyxl') as writer:
            # Hoja Ventas
            sales_data = []
            for s in sales:
                neto = s.total_amount - s.tax_amount
                sales_data.append({
                    'Fecha': s.fecha_hora.strftime('%d/%m/%Y'),
                    'Comprobante': f'Ticket #{s.id}',
                    'Cliente': s.customer.full_name if s.customer else 'Consumidor Final',
                    'DNI/CUIT': s.customer.dni_cuit if s.customer else '---',
                    'Neto Gravado': neto,
                    'IVA Liquidado': s.tax_amount,
                    'Total': s.total_amount
                })
            safe_dataframe(pd.DataFrame(sales_data)).to_excel(writer, sheet_name='IVA Ventas', index=False)
            
            purchases_data = []
            for p in purchases:
                total = p.total_amount
                iva = total - (total / Decimal('1.21'))
                neto = total - iva
                purchases_data.append({
                    'Fecha': p.date.strftime('%d/%m/%Y'),
                    'Proveedor': p.supplier.name,
                    'Factura': p.invoice_number,
                    'Neto Gravado': neto,
                    'IVA Crédito': iva,
                    'Total': total
                })
            safe_dataframe(pd.DataFrame(purchases_data)).to_excel(writer, sheet_name='IVA Compras', index=False)
        return response

    return render(request, 'finance/fiscal_reports.html', {
        'sales': sales,
        'purchases': purchases,
        'selected_month': int(month),
        'selected_year': int(year)
    })

@capability_required('caja.reportes_cierre')
def whatsapp_report(request, pk):
    session = get_object_or_404(CashSession, pk=pk)
    if _blind_session(request.user, session):
        return _deny_blind_report(request, session)
    fecha = timezone.localtime(session.end_date).strftime('%d/%m/%Y') if session.end_date else timezone.localdate().strftime('%d/%m/%Y')
    efectivo = session.declared_cash if session.declared_cash is not None else (session.real_final_amount or Decimal('0.00'))
    digital = session.declared_digital if session.declared_digital is not None else session.total_sales_digital
    total = efectivo + digital
    estado_dif = difference_label(session.difference)
    adjustments, adjustments_total = session_forced_adjustments(session)

    mensaje = f"📊 CIERRE IMPULSO SMART - Caja #{session.id} - {fecha} | Total: ${total} | Efec: ${efectivo} | Dig: ${digital} | {estado_dif}"
    if adjustments:
        mensaje += f" | Ajustes forzosos: {len(adjustments)} (${adjustments_total})"
    link = f"https://wa.me/?text={urllib.parse.quote(mensaje)}"
    return redirect(link)


def _treasury_filters(request):
    """Filtros del libro mayor: fechas (inclusive), canal y categoría."""
    filters = {'from': None, 'to': None, 'channel': '', 'category': ''}
    movements = TreasuryMovement.objects.select_related('related_session', 'user', 'supplier_movement__supplier')
    tz = timezone.get_current_timezone()
    try:
        filters['from'] = datetime.strptime(request.GET.get('from', ''), '%Y-%m-%d').date()
        movements = movements.filter(date__gte=datetime.combine(filters['from'], time.min, tzinfo=tz))
    except ValueError:
        pass
    try:
        filters['to'] = datetime.strptime(request.GET.get('to', ''), '%Y-%m-%d').date()
        movements = movements.filter(date__lt=datetime.combine(filters['to'] + timedelta(days=1), time.min, tzinfo=tz))
    except ValueError:
        pass
    channel = request.GET.get('channel', '')
    if channel in dict(TreasuryMovement.CHANNELS):
        filters['channel'] = channel
        movements = movements.filter(channel=channel)
    category = request.GET.get('category', '')
    if category in dict(TreasuryMovement.CATEGORIES):
        filters['category'] = category
        movements = movements.filter(category=category)
    return movements, filters


TREASURY_LEDGER_LIMIT = 300


@capability_required('tesoreria.ver')
def treasury_dashboard(request):
    """SPEC-FIN-22 §22.5: panel de Caja Grande / Tesorería (solo Administrador)."""
    from suppliers.models import Supplier

    account = TreasuryAccount.get()
    active_session = CashSession.get_active()
    if active_session:
        with transaction.atomic():
            refresh_session_totals(active_session)
    movements, filters = _treasury_filters(request)
    total = movements.count()
    manual = [
        (value, label) for value, label in TreasuryMovement.CATEGORIES
        if value not in TreasuryMovement.AUTOMATIC_CATEGORIES
    ]
    return render(request, 'finance/treasury.html', {
        'account': account,
        'active_session': active_session,
        'movements': movements[:TREASURY_LEDGER_LIMIT],
        'movements_total': total,
        'ledger_limit': TREASURY_LEDGER_LIMIT,
        'filters': filters,
        'channels': TreasuryMovement.CHANNELS,
        'categories': TreasuryMovement.CATEGORIES,
        'payroll_categories': [c for c in manual if c[0] == TreasuryMovement.PAYROLL],
        'expense_categories': [c for c in manual if c[0] in (
            TreasuryMovement.PURCHASE_EXPENSE, TreasuryMovement.FIXED_EXPENSE, TreasuryMovement.ADMIN_EXPENSE)],
        'partner_categories': [c for c in manual if c[0] in (
            TreasuryMovement.CAPITAL_IN, TreasuryMovement.OTHER_IN, TreasuryMovement.OWNER_DRAW, TreasuryMovement.FLOAT_TO_POS)],
        'suppliers': Supplier.objects.order_by('name'),
    })


@capability_required('tesoreria.operar')
def treasury_movement_create(request):
    if request.method == 'POST':
        try:
            try:
                amount = Decimal(request.POST.get('amount') or '')
            except InvalidOperation:
                raise TreasuryError("Monto inválido.")
            movement = register_manual_movement(
                category=request.POST.get('category'),
                channel=request.POST.get('channel'),
                amount=amount,
                user=request.user,
                description=(request.POST.get('description') or '').strip(),
            )
            messages.success(request, f"{movement.get_category_display()} de ${movement.amount} registrado en Caja Grande.")
        except TreasuryError as e:
            messages.error(request, str(e))
    return redirect('finance:treasury_dashboard')


@capability_required('tesoreria.operar')
def treasury_supplier_payment(request):
    """Pago a proveedor desde la Caja Grande (§22.3): baja la deuda una única vez."""
    from suppliers.models import Supplier, SupplierAccountMovement
    from suppliers.services import SupplierError, register_supplier_payment

    if request.method == 'POST':
        supplier = Supplier.objects.filter(pk=request.POST.get('supplier') or None).first()
        try:
            if not supplier:
                raise SupplierError("Seleccioná un proveedor.")
            try:
                amount = Decimal(request.POST.get('amount') or '')
            except InvalidOperation:
                raise SupplierError("Monto inválido.")
            source = request.POST.get('source')
            if source not in SupplierAccountMovement.TREASURY_SOURCES:
                raise SupplierError("Elegí si el pago sale del efectivo o del saldo digital de Caja Grande.")
            register_supplier_payment(
                supplier=supplier, amount=amount, source=source, user=request.user,
                notes=(request.POST.get('notes') or '')[:255],
            )
            messages.success(request, f"Pago de ${amount} a {supplier.name} registrado desde Caja Grande.")
        except SupplierError as e:
            messages.error(request, str(e))
    return redirect('finance:treasury_dashboard')
