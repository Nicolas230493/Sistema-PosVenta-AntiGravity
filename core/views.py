from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.utils import timezone
from datetime import timedelta
from core.dates import day_range, day_start
from django.db.models import F, Sum, Count, Q
from django.http import JsonResponse
from django.urls import reverse
from products.models import InventoryMovement, Product, StockLoss
from sales.models import Sale, SaleDetail, SalePayment
from sales.services import CURRENT_ACCOUNT_METHOD
from finance.models import CashSession
from finance.services import CASH_METHOD_NAME, compute_expected, session_sales
from customers.models import Customer
from django.db.models.functions import ExtractHour
import urllib.parse
import json
from django.conf import settings

from .access import action_required, allows
from .decorators import admin_required, arqueo_ciego_activo, es_arqueo_ciego
from .capabilities import CATALOG_BY_CODE, capability_required, has_cap, is_owner_or_superadmin
from .forms import ConfiguracionForm
from .models import ActivityLog, ConfiguracionSistema
from products.services import expiring_products
from sales.models import Promotion
from decimal import Decimal, InvalidOperation
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

EXPIRY_PROMO_PREFIX = "Liquidación por vencimiento"

@admin_required
def configuracion_view(request):
    # SPEC-BLIND-28: incluye el interruptor de arqueo ciego; un Cajero no puede apagárselo
    # (antes bastaba con estar logueado: solo se ocultaba el enlace del menú).
    config = ConfiguracionSistema.get_config()
    if request.method == 'POST':
        form = ConfiguracionForm(request.POST, request.FILES, instance=config)
        if form.is_valid():
            form.save()
            messages.success(request, "Configuración actualizada correctamente.")
            return redirect('configuracion')
    else:
        form = ConfiguracionForm(instance=config)
    return render(request, 'core/configuracion.html', {
        'form': form,
        'arqueo_ciego_activo': arqueo_ciego_activo(),
        'cashier_blind_mode_default': getattr(settings, 'CASHIER_BLIND_MODE', True),
    })


# SPEC-POS-UX-27 §27.1: el modelo legacy TurnoCaja se eliminó. La única fuente de verdad de la caja
# es finance.CashSession (apertura, compute_expected, close_session y rendición a TreasuryMovement).
# Estas rutas quedan solo para enlaces viejos y delegan en el flujo oficial de finance.
@login_required
def abrir_turno(request):
    return redirect('finance:open_cash')


@login_required
def cerrar_turno(request):
    return redirect('finance:close_cash')


def cuenta_expirada(request):
    return render(request, 'core/cuenta_expirada.html')

@action_required('view_inventory')
def global_search(request):
    q = request.GET.get('q', '')
    results = []
    if len(q) >= 2:
        # Productos
        # SPEC-33 §5.4: el buscador solo ofrece lo que el rol puede abrir
        can_edit = has_cap(request.user, 'productos.editar')
        products = Product.objects.filter(Q(name__icontains=q) | Q(sku__icontains=q), active=True)[:5] \
            if has_cap(request.user, 'productos.ver') else []
        for p in products:
            results.append({
                'title': p.name,
                'category': 'Producto',
                'url': reverse('products:product_update' if can_edit else 'products:product_kardex', args=[p.id]),
                'icon': 'bi-box-seam'
            })
        
        # Ventas
        if q.isdigit() and has_cap(request.user, 'ventas.historial'):
            sales = Sale.objects.filter(id__icontains=q)
            if not allows(request.user, 'view_other_sales'):
                sales = sales.filter(user=request.user)
            sales = sales[:5]
            for s in sales:
                results.append({
                    'title': f"Venta #{s.id}",
                    'category': 'Venta',
                    'url': reverse('sales:sale_list') + f"?q={s.id}",
                    'icon': 'bi-receipt'
                })
            
        # Clientes
        customers = Customer.objects.filter(Q(full_name__icontains=q) | Q(dni_cuit__icontains=q))[:5]
        for c in customers:
            results.append({
                'title': c.full_name,
                'category': 'Cliente',
                'url': reverse('customers:customer_detail', args=[c.id]),
                'icon': 'bi-person'
            })
            
    return JsonResponse({'results': results})

def _cash_status_widget(user, today):
    """
    SPEC-POS-UX-27 §27.4: estado de la caja (finance.CashSession) para el banner del Dashboard.
    Arqueo ciego (SPEC-FIN-06): quien no es Administrador no recibe el efectivo ni el digital
    esperados, ni importes del turno de los que pueda deducirlos; solo la cantidad de ventas.
    """
    session = CashSession.get_active()
    if session is None:
        return {'is_open': False}
    blind = es_arqueo_ciego(user)
    widget = {
        'is_open': True,
        'blind': blind,
        'session': session,
        'stale': timezone.localtime(session.start_date).date() < today,
        'sales_count': session_sales(session).filter(status=Sale.STATUS_COMPLETED).count(),
    }
    if not blind:
        # Solo lectura: compute_expected no guarda (refresh_session_totals sí)
        expected = compute_expected(session)
        widget['expected_cash'] = expected['expected_cash']
        widget['expected_digital'] = expected['expected_digital']
    return widget


def _offline_sales_to_review(user, start, end):
    from pricing.offline import REVIEW_FLAGS
    if not is_owner_or_superadmin(user):
        return None
    sales = [s for s in Sale.objects.filter(fecha_hora__gte=start, fecha_hora__lt=end).exclude(offline_flags=[])
             .only('id', 'offline_flags', 'offline_total_diff') if REVIEW_FLAGS & set(s.offline_flags or [])]
    return {
        'count': len(sales),
        'diff_total': sum((s.offline_total_diff or Decimal('0')) for s in sales),
        'red': sum(1 for s in sales if {'PRECIO_NO_RECONOCIDO', 'VENTA_ANTIGUA'} & set(s.offline_flags)),
    }


def _revoked_offline_sales(user, start, end):
    import re
    if not is_owner_or_superadmin(user):
        return None
    rows = []
    for log in ActivityLog.objects.filter(action='VENTA_OFFLINE_PERMISO_REVOCADO', timestamp__gte=start,
                                          timestamp__lt=end).select_related('user').order_by('-timestamp')[:50]:
        match = re.search(r'Venta #(\d+)', log.details or '')
        perm = re.search(r'Permiso: ([\w.]+)', log.details or '')
        capability = CATALOG_BY_CODE.get(perm.group(1)) if perm else None
        rows.append({
            'sale_id': int(match.group(1)) if match else None,
            'user': log.user.username if log.user else '',
            'permission': capability.label if capability else (perm.group(1) if perm else ''),
            'time': log.timestamp,
        })
    return rows


def _promo_summary(user, today):
    if not has_cap(user, 'promos.ver'):
        return None
    current = Promotion.objects.filter(active=True, start_date__lte=today, end_date__gte=today)
    return {
        'activas': current.count(),
        'vencen': list(current.filter(end_date__lte=today + timedelta(days=7)).order_by('end_date', 'name')[:8]),
    }


@action_required('view_inventory')
def dashboard_view(request):
    today = timezone.localdate()
    today_start, today_end = day_range(today)
    next_week = today + timedelta(days=7)
    
    # 1. Alertas Críticas
    agotados = Product.objects.filter(active=True, stock__lte=0)
    por_reponer = Product.objects.filter(active=True, stock__gt=0, stock__lte=F('min_stock'))
    # SPEC-INV-09 §9.1: vencen dentro de N días configurables o ya vencidos
    dias_alerta = ConfiguracionSistema.get_config().dias_alerta_vencimiento
    vencimientos = list(expiring_products(dias_alerta, today))
    liquidaciones = dict(
        Promotion.objects.filter(
            active=True, promo_type='PERCENT', name__startswith=EXPIRY_PROMO_PREFIX,
            start_date__lte=today, end_date__gte=today,
        ).values_list('products__id', 'discount_percentage')
    )
    for p in vencimientos:
        p.descuento_activo = liquidaciones.get(p.id)

    # 2. Resumen del Día para WhatsApp
    # Solo ventas concretadas: sin anuladas ni pedidos con seña pendientes
    sales_today = Sale.objects.filter(fecha_hora__gte=today_start, fecha_hora__lt=today_end, status=Sale.STATUS_COMPLETED)
    total_revenue = sales_today.aggregate(total=Sum('total_amount'))['total'] or 0
    sales_count = sales_today.count()

    # Desglose por medio de pago desde los cobros reales (pagos mixtos incluidos); las ventas
    # sin cobros detallados (anteriores a SPEC-POS-08) se toman por su medio de pago principal.
    pay_rows = list(SalePayment.objects.filter(sale__in=sales_today).values(
        'payment_method__name', 'payment_method__is_digital').annotate(total=Sum('amount')))
    pay_rows += list(sales_today.filter(payments__isnull=True).values(
        'payment_method__name', 'payment_method__is_digital').annotate(total=Sum('total_amount')))
    total_efectivo = 0
    total_digital = 0
    total_fiado = 0
    for row in pay_rows:
        if row['payment_method__name'] == CASH_METHOD_NAME:
            total_efectivo += row['total']
        elif row['payment_method__is_digital']:
            total_digital += row['total']
        elif row['payment_method__name'] == CURRENT_ACCOUNT_METHOD:
            total_fiado += row['total']
    
    # Desglose por Categoría
    cat_sales = SaleDetail.objects.filter(sale__in=sales_today).values('product__category__name').annotate(total=Sum('subtotal'))
    cat_msg = ""
    for c in cat_sales:
        cat_name = c['product__category__name'] or "Sin Categoría"
        cat_msg += f"- {cat_name}: ${c['total']}\n"
    
    # Mermas del día
    # Kilos y unidades no se suman entre sí: se informa la cantidad de bajas y su valor al costo
    mermas_hoy = StockLoss.objects.filter(date__gte=today_start, date__lt=today_end)
    mermas_count = mermas_hoy.count()
    mermas_valor = sum((m.quantity * (m.unit_cost or m.product.cost_price) for m in mermas_hoy.select_related('product')), 0)
    
    # Construcción de mensaje WhatsApp estructurado
    wa_text = f"📊 *CIERRE DE CAJA - IMPULSO SMART*\n"
    wa_text += f"------------------------------------------\n"
    wa_text += f"📅 *Fecha:* {today.strftime('%d/%m/%Y')}\n"
    wa_text += f"💰 *Total Ventas:* ${total_revenue}\n"
    wa_text += f"🛍️ *Cant. Ventas:* {sales_count}\n"
    wa_text += f"------------------------------------------\n"
    wa_text += f"💵 *Efectivo:* ${total_efectivo}\n"
    wa_text += f"💳 *Digital:* ${total_digital}\n"
    if total_fiado:
        wa_text += f"📒 *Cuenta corriente:* ${total_fiado}\n"
    wa_text += f"------------------------------------------\n"
    wa_text += f"📂 *Por Categoría:*\n{cat_msg}"
    wa_text += f"------------------------------------------\n"
    wa_text += f"⚠️ *Mermas:* {mermas_count} baja{'s' if mermas_count != 1 else ''} (${mermas_valor:.2f} al costo)\n"
    
    if agotados.exists():
        wa_text += f"🚨 *Faltantes Críticos:* {', '.join([p.name for p in agotados[:5]])}\n"
        
    wa_text += f"------------------------------------------\n"
    wa_text += f"🚀 ¡Día finalizado con éxito!"
    wa_url = f"https://wa.me/?text={urllib.parse.quote(wa_text)}"


    # 3. Gráfico de Horas Pico (Histórico de 30 días para mejor promedio)
    thirty_days_ago = timezone.now() - timedelta(days=30)
    sales_by_hour = Sale.objects.filter(fecha_hora__gte=thirty_days_ago, status=Sale.STATUS_COMPLETED).annotate(
        hour=ExtractHour('fecha_hora')
    ).values('hour').annotate(
        count=Count('id'), 
        total=Sum('total_amount')
    ).order_by('hour')
    
    # Preparar datos para Chart.js (asegurar que todas las horas estén presentes)
    hour_labels = [f"{h:02d}:00" for h in range(24)]
    hour_data = [0] * 24
    # SPEC-BLIND-28 §28.2: en arqueo ciego el gráfico muestra cantidad de ventas, no pesos
    blind = es_arqueo_ciego(request.user)
    for s in sales_by_hour:
        hour_data[s['hour']] = s['count'] if blind else float(s['total'])

    # 4. Contexto para el template
    last_month = today - timedelta(days=30)
    bajas_recientes = StockLoss.objects.filter(date__gte=day_start(last_month)).select_related('product').order_by('-date')

    # SPEC-UI-12 §12.2: kilos/unidades vendidos hoy sobre stock cero (desposte no cargado).
    # Es una auditoría para el dueño / encargado: los Cajeros no la ven.
    ve_ajustes_forzosos = allows(request.user, 'view_forced_adjustments')
    ajustes_forzosos_hoy = list(
        InventoryMovement.objects.filter(movement_type='AUTO_ADJUST_IN', date__gte=today_start, date__lt=today_end)
        .values('product__name', 'product__unit')
        .annotate(total=Sum('quantity'))
        .order_by('-total')
    ) if ve_ajustes_forzosos else []

    context = {
        'cash_widget': _cash_status_widget(request.user, today),
        'agotados': agotados,
        'por_reponer': por_reponer,
        'vencimientos': vencimientos,
        'dias_alerta': dias_alerta,
        'descuentos_rapidos': (10, 20, 30, 50),
        'today': today,
        'puede_liquidar': has_cap(request.user, 'inventario.liquidacion'),
        # SPEC-37 §7: promociones activas y las que vencen esta semana
        'promos': _promo_summary(request.user, today),
        # SPEC-33 §6: ventas offline aceptadas aunque al usuario ya le habían quitado el permiso
        'ventas_permiso_revocado': _revoked_offline_sales(request.user, today_start, today_end),
        # SPEC-35 §3.5: ventas offline revalorizadas (solo Dueño y Superadmin; el arqueo ciego no las ve)
        'ventas_offline_revisar': _offline_sales_to_review(request.user, today_start, today_end),
        # El resumen de WhatsApp trae efectivo y digital del día: no va en arqueo ciego
        'wa_url': None if blind else wa_url,
        'blind': blind,
        'ventas_hoy_count': sales_count,
        'bajas_recientes': bajas_recientes[:10],
        've_ajustes_forzosos': ve_ajustes_forzosos,
        'ajustes_forzosos_hoy': ajustes_forzosos_hoy,
        'ajustes_forzosos_url': f"{reverse('products:inventory_history')}?movement_type=AUTO_ADJUST_IN&date={today.isoformat()}",
        'hour_labels': json.dumps(hour_labels),
        'hour_data': json.dumps(hour_data),
        'totales': {
            'agotados': agotados.count(),
            'reponer': por_reponer.count(),
            'vencen': len(vencimientos),
            'bajas_mes': bajas_recientes.count(),
            'ventas_hoy': None if blind else float(total_revenue)
        }
    }

    # SPEC-38 §5.1: banda con los problemas críticos del Centro de diagnóstico (Dueño y Superadmin)
    if is_owner_or_superadmin(request.user):
        from diagnostics import access as diag_access
        from diagnostics.models import Finding
        context['diag_critical'] = Finding.objects.filter(
            status__in=Finding.VISIBLE_STATUSES, severity='critico',
            area__in=diag_access.visible_areas(request.user)).count()

    return render(request, 'core/dashboard.html', context)


@capability_required('inventario.liquidacion')
@require_POST
def apply_expiry_discount(request, pk):
    """
    SPEC-INV-09 §9.1: descuento promocional rápido para un producto por vencer.
    Crea (o actualiza) una Promoción porcentual vigente hasta la fecha de vencimiento,
    así el precio de lista no se modifica y el descuento caduca solo.
    """
    product = get_object_or_404(Product, pk=pk)
    try:
        percent = Decimal(request.POST.get('percent', ''))
    except InvalidOperation:
        percent = Decimal('0')
    if not (Decimal('0') < percent <= Decimal('90')):
        messages.error(request, "El descuento debe estar entre 1% y 90%.")
        return redirect('dashboard')

    today = timezone.localdate()
    end_date = max(product.expiry_date or today, today)
    with transaction.atomic():
        promo = Promotion.objects.filter(
            active=True, promo_type='PERCENT', name__startswith=EXPIRY_PROMO_PREFIX,
            products=product, end_date__gte=today,
        ).first()
        if promo:
            promo.discount_percentage = percent
            promo.start_date = today
            promo.end_date = end_date
            promo.save()
        else:
            promo = Promotion.objects.create(
                name=f"{EXPIRY_PROMO_PREFIX}: {product.name}"[:100],
                promo_type='PERCENT',
                discount_percentage=percent,
                start_date=today,
                end_date=end_date,
            )
            promo.products.add(product)
        ActivityLog.objects.create(
            user=request.user,
            action=f"Descuento por vencimiento {percent}%: {product.name}",
            module="Inventario",
            details=f"Vence: {product.expiry_date} | Promo #{promo.id} hasta {end_date}",
        )
    messages.success(request, f"Descuento del {percent}% aplicado a {product.name} hasta el {end_date:%d/%m/%Y}.")
    return redirect('dashboard')


# ---------- SPEC-33: Configuración → Permisos por rol ----------

def _client_ip(request):
    from .throttle import client_ip
    return client_ip(request)


def _parse_capability_post(post):
    """
    Lee los interruptores `cap:<rol>:<código>`. Las celdas delegables que no llegan se toman como
    apagadas; cualquier otra clave (función inexistente, no delegable o de §4.3) invalida el pedido.
    """
    from .capabilities import CATALOG, CATALOG_BY_CODE, ROLES, CapabilityChangeError, ROLE_LABELS

    requested = {role: {} for role in ROLES}
    for cap in CATALOG:
        for role in cap.delegable_a:
            requested[role][cap.code] = False
    for key in post:
        if not key.startswith('cap:'):
            continue
        parts = key.split(':', 2)
        if len(parts) != 3 or parts[1] not in ROLES:
            raise CapabilityChangeError("Pedido inválido.")
        role, code = parts[1], parts[2]
        cap = CATALOG_BY_CODE.get(code)
        if cap is None:
            raise CapabilityChangeError(f"«{code}» no es una función delegable: solo la usan el Dueño y el Superadmin.")
        if role not in cap.delegable_a:
            raise CapabilityChangeError(f"«{cap.label}» no se puede dar al {ROLE_LABELS[role]}.")
        requested[role][code] = post.get(key) in ('on', '1', 'true')
    return requested


@admin_required
def role_permissions_view(request):
    """§5.6: el Dueño y el Superadmin deciden qué funciones usan el Encargado y el Cajero."""
    from .capabilities import (
        AREAS, CATALOG, OWNER_ONLY_FUNCTIONS, ROLE_LABELS, ROLES, SUPERADMIN_ONLY_FUNCTIONS,
        CapabilityChangeError, factory_matrix, last_change, load_matrix, resolve_changes, save_matrix,
    )

    if request.method == 'POST':
        try:
            restore = request.POST.get('restore')
            if restore:
                if restore not in ROLES:
                    raise CapabilityChangeError("Rol inválido.")
                new = {role: dict(values) for role, values in load_matrix().items()}
                new[restore] = factory_matrix()[restore]
                changes = save_matrix(new, actor=request.user, ip=_client_ip(request),
                                      reason='Restaurar valores de fábrica')
                messages.success(request, f"{ROLE_LABELS[restore]}: valores de fábrica restaurados "
                                          f"({len(changes)} cambio{'s' if len(changes) != 1 else ''}).")
            else:
                new, notices = resolve_changes(_parse_capability_post(request.POST))
                changes = save_matrix(new, actor=request.user, ip=_client_ip(request))
                for notice in notices:
                    messages.info(request, notice)
                if changes:
                    messages.success(request, f"Permisos guardados: {len(changes)} cambio{'s' if len(changes) != 1 else ''}. "
                                              "Se aplican en la próxima acción de cada usuario.")
                else:
                    messages.info(request, "No hubo cambios.")
        except CapabilityChangeError as error:
            messages.error(request, f"No se guardó nada: {error}")
        return redirect('role_permissions')

    matrix = load_matrix()
    factory = factory_matrix()
    areas = []
    for area in AREAS:
        rows = []
        for cap in CATALOG:
            if cap.area != area:
                continue
            cells = []
            for role in ROLES:
                cells.append({
                    'role': role,
                    'name': f'cap:{role}:{cap.code}',
                    'delegable': role in cap.delegable_a,
                    'enabled': matrix[role][cap.code],
                    'factory': factory[role][cap.code],
                    'locked_text': 'Solo Encargado' if cap.delegable_a == ('encargado',) else 'Solo Dueño y Superadmin',
                })
            rows.append({'cap': cap, 'cells': cells,
                         'risk': {role: f"El {ROLE_LABELS[role]} {cap.risk}" for role in ROLES} if cap.risk else {}})
        areas.append({'name': area, 'rows': rows})
    last = last_change()
    return render(request, 'core/role_permissions.html', {
        'areas': areas,
        'roles': [(role, ROLE_LABELS[role]) for role in ROLES],
        'owner_only': OWNER_ONLY_FUNCTIONS,
        'superadmin_only': SUPERADMIN_ONLY_FUNCTIONS,
        'last_change': last,
        'requires_json': json.dumps({cap.code: list(cap.requires) for cap in CATALOG if cap.requires}),
        'labels_json': json.dumps({cap.code: cap.label for cap in CATALOG}),
    })
