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
from .decorators import admin_required, arqueo_ciego_activo, es_arqueo_ciego, es_encargado_o_admin, manager_required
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
        products = Product.objects.filter(Q(name__icontains=q) | Q(sku__icontains=q), active=True)[:5]
        for p in products:
            results.append({
                'title': p.name,
                'category': 'Producto',
                'url': reverse('products:product_update', args=[p.id]),
                'icon': 'bi-box-seam'
            })
        
        # Ventas
        if q.isdigit():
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
    ve_ajustes_forzosos = es_encargado_o_admin(request.user)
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
        'puede_liquidar': es_encargado_o_admin(request.user),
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

    return render(request, 'core/dashboard.html', context)


@manager_required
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
