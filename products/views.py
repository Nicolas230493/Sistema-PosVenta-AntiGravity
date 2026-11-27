from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.db.models import Q, F, Sum, Count, ProtectedError
from django.db import transaction
from django.utils import timezone
from django.http import HttpResponse, FileResponse, JsonResponse
from django.contrib import messages
from django.db.models.functions import ExtractHour
from datetime import datetime, time, timedelta

from core.access import action_required, allows, require_action
from core.dates import day_start, paginate
import os
import json
import logging
import pandas as pd
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import csv
from .models import Product, InventoryMovement, Category, StockLoss, Purchase, PurchaseDetail, PurchaseOrder, PurchaseOrderDetail, LOSS_REASONS, MOVEMENT_TYPES
from .forms import ProductForm, InventoryMovementForm, CategoryForm, StockAdjustmentForm
from .sku import save_with_auto_sku
from django.core.exceptions import ValidationError
from .barcodes import resolve_code
from .importers import import_products, parse_decimal
from .signals import price_change_reason
from .services import DEFAULT_COVERAGE_DAYS, purchase_suggestions
from .utils import generate_product_labels, generate_inventory_valuation_pdf
from sales.models import Sale, SaleDetail, SaleReturn, SaleReturnDetail
from suppliers.models import Supplier, SupplierAccountMovement
from suppliers.services import SupplierError, receive_purchase_order, receive_stock, purchase_order_pending, register_supplier_payment
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST
from pos_system.settings import BASE_DIR
from core.decorators import admin_required, es_arqueo_ciego, es_encargado_o_admin, manager_required
from core.exports import safe_dataframe, safe_row

@manager_required
def category_list(request):
    categories = Category.objects.all().annotate(product_count=Count('products'))
    return render(request, 'products/category_list.html', {'categories': categories})

@manager_required
def category_create(request):
    if request.method == 'POST':
        form = CategoryForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Categoría creada exitosamente.")
            return redirect('products:category_list')
    else:
        form = CategoryForm()
    return render(request, 'products/category_form.html', {'form': form, 'title': 'Nueva Categoría'})

@manager_required
def category_update(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if request.method == 'POST':
        form = CategoryForm(request.POST, instance=category)
        if form.is_valid():
            form.save()
            messages.success(request, "Categoría actualizada.")
            return redirect('products:category_list')
    else:
        form = CategoryForm(instance=category)
    return render(request, 'products/category_form.html', {'form': form, 'title': 'Editar Categoría'})

from core.models import ActivityLog
from core.decorators import es_administrador
from finance.services import net_profit

logger = logging.getLogger(__name__)

@manager_required
def category_delete(request, pk):
    category = get_object_or_404(Category, pk=pk)
    if request.method == 'POST':
        ActivityLog.objects.create(
            user=request.user,
            action=f"Categoría eliminada: {category.name}",
            module="Productos"
        )
        category.delete()
        messages.success(request, "Categoría eliminada.")
        return redirect('products:category_list')
    return render(request, 'products/category_confirm_delete.html', {'category': category})

@action_required('view_inventory')
def product_list(request):
    query = request.GET.get('q')
    status_filter = request.GET.get('status')
    category_id = request.GET.get('category')
    
    # Por defecto, solo productos activos; ?inactivos=1 lista los desactivados (para reactivarlos)
    show_inactive = request.GET.get('inactivos') == '1'
    products = Product.objects.select_related('supplier', 'category').filter(active=not show_inactive)
    categories = Category.objects.all()

    if query:
        products = products.filter(
            Q(name__icontains=query) | 
            Q(description__icontains=query) |
            Q(sku__icontains=query)
        )
    
    if category_id:
        products = products.filter(category_id=category_id)

    if status_filter == 'danger':
        products = products.filter(stock__lte=0)
    elif status_filter == 'warning':
        products = products.filter(stock__gt=0, stock__lte=F('min_stock'))
    elif status_filter == 'success':
        products = products.filter(stock__gt=F('min_stock'))
        
    # SPEC-FIX-25 R5: paginado de a 50
    page_obj, query_string = paginate(request, products.order_by('name', 'id'))
    return render(request, 'products/product_list.html', {
        'products': page_obj.object_list,
        'page_obj': page_obj,
        'query_string': query_string,
        'categories': categories,
        'today': timezone.localdate(),
        'show_inactive': show_inactive,
        'inactive_count': Product.objects.filter(active=False).count(),
        'can_view_cost': allows(request.user, 'view_product_cost'),
    })

# Auditoría 12-11 §2: alta y edición completas solo para Encargado o Administrador. Un Cajero podía
# crear un duplicado barato de un producto (el precio del alta no estaba protegido), cambiarle el
# código de barras o el PLU, o tocar el stock. El Cajero sigue teniendo el alta rápida por escáner,
# que deja el producto desactivado y sin precio hasta que el dueño lo revise.
@manager_required
def product_create(request):
    if request.method == 'POST':
        form = ProductForm(request.POST, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Producto creado exitosamente.")
            return redirect('products:product_list')
    else:
        form = ProductForm(user=request.user)
    return render(request, 'products/product_form.html', {'form': form, 'title': 'Nuevo Producto'})

@manager_required
def product_update(request, pk):
    product = get_object_or_404(Product, pk=pk)
    if request.method == 'POST':
        form = ProductForm(request.POST, instance=product, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Producto actualizado.")
            return redirect('products:product_list')
    else:
        form = ProductForm(instance=product, user=request.user)
    return render(request, 'products/product_form.html', {'form': form, 'title': 'Editar Producto'})

def product_has_history(product):
    """Ventas, compras, devoluciones, movimientos, mermas o cambios de precio: borrarlo los perdería."""
    return (
        product.movements.exists()
        or product.losses.exists()
        or product.price_logs.exists()
        or SaleDetail.objects.filter(product=product).exists()
        or SaleReturnDetail.objects.filter(product=product).exists()
        or PurchaseDetail.objects.filter(product=product).exists()
        or PurchaseOrderDetail.objects.filter(product=product).exists()
    )


@manager_required
def product_delete(request, pk):
    """
    Sin historial, el producto se borra. Con historial se DESACTIVA: deja de ofrecerse en el POS,
    búsquedas, alertas y compras, pero sus ventas, compras, mermas y precios quedan para los reportes.
    """
    product = get_object_or_404(Product, pk=pk)
    has_history = product_has_history(product)
    if request.method == 'POST':
        if has_history:
            product.active = False
            product.save(update_fields=['active'])
            ActivityLog.objects.create(
                user=request.user,
                action=f"Producto desactivado: {product.name} (SKU: {product.sku})",
                module="Productos"
            )
            messages.success(request, f"'{product.name}' quedó desactivado: tiene historial, así que se conserva para los reportes. Podés reactivarlo desde «Ver desactivados».")
            return redirect('products:product_list')
        try:
            with transaction.atomic():
                product.delete()
                ActivityLog.objects.create(
                    user=request.user,
                    action=f"Producto eliminado: {product.name} (SKU: {product.sku})",
                    module="Productos"
                )
        except ProtectedError:
            messages.error(request, f"'{product.name}' no se puede eliminar porque tiene registros asociados.")
            return redirect('products:product_list')
        messages.success(request, f"Producto '{product.name}' eliminado exitosamente.")
        return redirect('products:product_list')
    return render(request, 'products/product_confirm_delete.html', {'product': product, 'has_history': has_history})


@manager_required
@require_POST
def product_reactivate(request, pk):
    product = get_object_or_404(Product, pk=pk, active=False)
    product.active = True
    product.save(update_fields=['active'])
    ActivityLog.objects.create(
        user=request.user,
        action=f"Producto reactivado: {product.name} (SKU: {product.sku})",
        module="Productos"
    )
    messages.success(request, f"'{product.name}' está activo otra vez.")
    return redirect(f"{reverse('products:product_list')}?inactivos=1")

@admin_required
def download_backup(request):
    if not request.user.is_superuser:
        messages.error(request, "Solo el administrador del sistema puede descargar backups.")
        return redirect('dashboard')
    # SPEC-PROD-30 §30.1.1: antes copiaba db.sqlite3 y en PostgreSQL (Render) no encontraba nada.
    # Ahora usa el motor que esté configurado (ver core/backup.py).
    import shutil
    import tempfile
    from core.backup import create_backup

    tmp = tempfile.mkdtemp(prefix='impulso-backup-')
    try:
        path = create_backup(tmp)
        handle = open(path, 'rb')
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        logger.exception("No se pudo generar el backup")
        messages.error(request, "No se pudo generar el backup. Revisá el registro del servidor.")
        return redirect('products:admin_tools')
    # El archivo ya está abierto: se puede borrar del disco y se sirve igual (Linux)
    shutil.rmtree(tmp, ignore_errors=True)
    ActivityLog.objects.create(user=request.user, action="Descarga de backup", module="Herramientas",
                               details=os.path.basename(path))
    return FileResponse(handle, as_attachment=True, filename=os.path.basename(path), content_type='application/gzip')

@admin_required
def bulk_price_update(request):
    if not es_administrador(request.user):
        messages.error(request, "Solo administradores pueden actualizar precios masivamente.")
        return redirect('products:admin_tools')
    if request.method == 'POST':
        category_id = request.POST.get('category')
        percentage = parse_decimal(request.POST.get('percentage'), default=None)  # acepta "10,5"
        if percentage is None or percentage == 0:
            messages.error(request, "Ingresá un porcentaje válido (por ejemplo 10 o -5,5).")
            return redirect('products:admin_tools')
        if percentage <= -100:
            messages.error(request, "El porcentaje no puede dejar precios en cero o negativos.")
            return redirect('products:admin_tools')

        target = "Todos los productos"
        products = Product.objects.filter(active=True)
        if category_id:
            category = Category.objects.filter(id=category_id).first() if str(category_id).isdigit() else None
            if category is None:
                messages.error(request, "La categoría elegida no existe.")
                return redirect('products:admin_tools')
            target = f"Categoría: {category.name}"
            products = products.filter(category=category)

        # Producto por producto: precio redondeado a centavos; save() dispara la señal que deja
        # el cambio en el historial de precios (el .update() anterior la salteaba)
        factor = 1 + percentage / 100
        with transaction.atomic(), price_change_reason(f"Actualización masiva {percentage}% ({target})"):
            for product in products.select_for_update():
                new_price = (product.price * factor).quantize(Decimal('0.01'))
                if new_price != product.price:
                    product.price = new_price
                    product.save(update_fields=['price'])

        ActivityLog.objects.create(
            user=request.user,
            action=f"Actualización masiva de precios ({percentage}%)",
            module="Productos",
            details=f"Target: {target}"
        )
        messages.success(request, "Precios actualizados.")
        return redirect('products:admin_tools')
    categories = Category.objects.all()
    return render(request, 'products/admin_tools.html', {'categories': categories})

# Auditoría 12-11 §7: una baja descuenta stock sin venta; solo Encargado o Administrador
@manager_required
def stock_loss_create(request):
    if request.method == 'POST':
        try:
            product_id = request.POST.get('product')
            qty = Decimal(str(request.POST.get('quantity', 0)))
            reason = request.POST.get('reason')
            if qty <= 0:
                raise ValueError("La cantidad debe ser mayor a cero.")
            with transaction.atomic():
                product = get_object_or_404(Product.objects.select_for_update(), id=product_id)
                if product.is_discrete and (qty % Decimal('1')) != Decimal('0'):
                    raise ValueError("Este producto es de unidad entera y no admite cantidades fraccionales.")
                if product.stock >= qty:
                    reason_display = dict(LOSS_REASONS).get(reason, reason)
                    StockLoss.objects.create(product=product, quantity=qty, unit_cost=product.cost_price, reason=reason, user=request.user)
                    product.stock -= qty
                    product.save()
                    InventoryMovement.objects.create(
                        product=product,
                        quantity=qty,
                        movement_type='OUT',
                        reference=f"BAJA: {reason_display}",
                        reason=f"Baja por {reason_display}",
                        user=request.user
                    )
                    messages.success(request, f"Baja registrada para {product.name}.")
                else:
                    messages.error(request, "Stock insuficiente.")
        except (ValueError, InvalidOperation) as e:
            messages.error(request, str(e))
    return redirect('products:product_list')

@admin_required
def business_intelligence(request):
    if not es_administrador(request.user):
        messages.error(request, "No tenés permiso para acceder a Inteligencia de Ventas.")
        return redirect('dashboard')

    # Inicio del período en hora local (no en UTC: "hoy" empieza a las 00:00 de Argentina)
    period = request.GET.get('period', 'month')
    today = timezone.localdate()
    tz = timezone.get_current_timezone()
    if period == 'today':
        start_date = datetime.combine(today, time.min, tzinfo=tz)
    elif period == 'week':
        start_date = timezone.now() - timedelta(days=7)
    elif period == 'all':
        start_date = None
    else:
        period = 'month'
        start_date = datetime.combine(today.replace(day=1), time.min, tzinfo=tz)
    end_date = timezone.now()

    # Solo ventas concretadas: sin anuladas ni pedidos con seña pendientes
    sales = Sale.objects.filter(status=Sale.STATUS_COMPLETED)
    if start_date:
        sales = sales.filter(fecha_hora__gte=start_date)

    # 1. Gráfico de Horas Pico (números como float: el template los vuelca a JavaScript)
    sales_by_hour = [
        {'hour': row['hour'], 'count': row['count'], 'total': float(row['total'] or 0)}
        for row in sales.annotate(hour=ExtractHour('fecha_hora')).values('hour')
        .annotate(count=Count('id'), total=Sum('total_amount')).order_by('hour')
    ]

    # 2. Top Productos (Más vendidos). Los desactivados con ventas históricas llevan su etiqueta
    top_products = [
        {
            'product__name': row['product__name'] or 'Producto eliminado',
            'inactive': row['product__active'] is False,
            'total_qty': float(row['total_qty'] or 0),
        }
        for row in SaleDetail.objects.filter(sale__in=sales).values('product_id', 'product__name', 'product__active')
        .annotate(total_qty=Sum('quantity')).order_by('-total_qty')[:10]
    ]

    # 3. Reporte de Productos Muertos (>60 días sin ventas)
    # Excluimos productos creados en los últimos 30 días para no penalizar stock nuevo
    thirty_days_ago = timezone.now() - timedelta(days=30)
    sixty_days_ago = timezone.now() - timedelta(days=60)

    sold_ids = SaleDetail.objects.filter(
        sale__status=Sale.STATUS_COMPLETED, sale__fecha_hora__gte=sixty_days_ago
    ).values_list('product_id', flat=True)
    dead_products = Product.objects.select_related('category', 'supplier').exclude(id__in=sold_ids).filter(active=True, created_at__lt=thirty_days_ago, stock__gt=0).annotate(capital=F('stock') * F('cost_price')).order_by('-capital')

    total_dead_capital = dead_products.aggregate(total=Sum(F('stock') * F('cost_price')))['total'] or 0

    # 4. Ranking de Proveedores (Por inversión en compras): las compras quedan como PURCHASE_IN
    # (antes de SPEC-SUP-07 eran IN, se cuentan ambas)
    movement_filters = Q(movement_type__in=('IN', 'PURCHASE_IN'))
    if start_date:
        movement_filters &= Q(date__gte=start_date)
    supplier_ranking = InventoryMovement.objects.filter(movement_filters).values('product__supplier__name').annotate(total_spent=Sum(F('quantity') * F('cost_price'))).order_by('-total_spent')

    # 5. Ganancia Neta: la misma cuenta que el reporte de Ganancia Neta Real (SPEC-FIN-06)
    report = net_profit(start_date or datetime(2000, 1, 1, tzinfo=tz), end_date)

    # 6. Impacto de Marketing
    marketing = sales.aggregate(promo=Sum('promo_discount'), points=Sum('points_discount'))
    total_promo_discounts = marketing['promo'] or 0
    total_points_discounts = marketing['points'] or 0
    total_marketing_investment = total_promo_discounts + total_points_discounts

    context = {
        'period': period,
        'sales_hour_data': json.dumps(sales_by_hour),
        'top_products': json.dumps(top_products).replace('<', '\\u003c'),
        'dead_products': dead_products[:15],
        'total_dead_capital': total_dead_capital,
        'supplier_ranking': supplier_ranking,
        'net_profit_data': {
            'revenue': report['gross_sales'],
            'cost': report['cmv'],
            'expenses': report['expenses'] + report['losses'],  # gastos de caja + mermas al costo
            'returns': report['returns'],
            'profit': report['net_profit'],
        },
        'marketing_impact': {
            'promo_discounts': total_promo_discounts,
            'points_discounts': total_points_discounts,
            'total_investment': total_marketing_investment
        }
    }
    return render(request, 'products/bi_dashboard.html', context)

@manager_required
def export_advanced_excel(request):
    """Genera un Excel complejo con múltiples hojas: Ventas Mensuales y Stock Crítico"""
    # Auditoría 12-11 §9: cada venta con su medio de pago deja reconstruir el efectivo del turno
    if es_arqueo_ciego(request.user):
        messages.error(request, "Arqueo ciego: el detalle de ventas en Excel solo lo descarga el Administrador.")
        return redirect('dashboard')
    today = timezone.localdate()
    first_day_month = today.replace(day=1)

    # Hoja 1: Ventas del Mes
    sales = Sale.objects.filter(fecha_hora__gte=day_start(first_day_month), status=Sale.STATUS_COMPLETED).values('id', 'fecha_hora', 'customer__full_name', 'total_amount', 'payment_method__name')
    df_sales = pd.DataFrame(list(sales))
    if not df_sales.empty:
        df_sales['fecha_hora'] = df_sales['fecha_hora'].dt.strftime('%d/%m/%Y %H:%M')

    # Hoja 2: Stock Crítico
    critical_stock = Product.objects.filter(active=True, stock__lte=F('min_stock')).values('name', 'stock', 'min_stock', 'supplier__name')
    df_critical = pd.DataFrame(list(critical_stock))

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename=Reporte_Avanzado_{today.strftime("%m_%Y")}.xlsx'

    with pd.ExcelWriter(response, engine='openpyxl') as writer:
        wrote_sheet = False
        if not df_sales.empty:
            safe_dataframe(df_sales).to_excel(writer, sheet_name='Ventas del Mes', index=False)
            wrote_sheet = True
        if not df_critical.empty:
            safe_dataframe(df_critical).to_excel(writer, sheet_name='Stock Crítico', index=False)
            wrote_sheet = True
        if not wrote_sheet:
            pd.DataFrame([{'Estado': 'Sin datos para el período'}]).to_excel(writer, sheet_name='Resumen', index=False)

    return response

def _coverage_days(value):
    try:
        days = int(value)
    except (TypeError, ValueError):
        return DEFAULT_COVERAGE_DAYS
    return min(max(days, 1), 90)


@manager_required
def order_assistant(request):
    """SPEC-INV-09 §9.1: sugerencia de compra por proveedor según la velocidad de venta de 14 días."""
    coverage_days = _coverage_days(request.POST.get('dias') or request.GET.get('dias'))
    groups = purchase_suggestions(coverage_days)

    if request.method == 'POST':
        created_orders = 0
        for group in groups:
            if not group['supplier']:
                continue
            with transaction.atomic():
                order = PurchaseOrder.objects.create(
                    supplier=group['supplier'],
                    notes=f"Sugerencia automática: cobertura {coverage_days} días (V14)",
                )
                total = Decimal('0.00')
                for item in group['items']:
                    product = item['product']
                    PurchaseOrderDetail.objects.create(
                        order=order,
                        product=product,
                        quantity=item['suggested'],
                        estimated_cost=product.cost_price,
                    )
                    total += item['suggested'] * product.cost_price
                order.total_amount = total
                order.save(update_fields=['total_amount'])
                created_orders += 1

        if created_orders > 0:
            messages.success(request, f"Se han generado {created_orders} órdenes de compra automáticas.")
        else:
            messages.info(request, "No se generaron órdenes. Verifique que los productos sugeridos tengan proveedores asignados.")
        return redirect('products:purchase_order_list')

    lines = [f"- {item['product'].name}: {item['suggested']} {item['product'].unit}" for g in groups for item in g['items']]
    whatsapp_text = "Pedido de mercadería:\n" + "\n".join(lines) if lines else ""
    return render(request, 'products/order_assistant.html', {
        'groups': groups,
        'coverage_days': coverage_days,
        'whatsapp_text': whatsapp_text,
    })

from .utils import generate_product_labels
from io import BytesIO

@manager_required
def export_labels(request):
    product_ids = request.GET.getlist('products')
    if not product_ids:
        messages.error(request, "Debe seleccionar al menos un producto.")
        return redirect('products:product_list')
    
    products = Product.objects.filter(id__in=product_ids)
    buffer = BytesIO()
    generate_product_labels(buffer, products)
    buffer.seek(0)
    
    return FileResponse(buffer, as_attachment=False, filename="Etiquetas_Productos.pdf")

@manager_required
@require_POST
def update_purchase_order_status(request, pk):
    order = get_object_or_404(PurchaseOrder, pk=pk)
    new_status = request.POST.get('status')

    try:
        if new_status == 'RECEIVED':
            # SPEC-SUP-07: CPP + stock + PriceLog + PURCHASE_IN + deuda con el proveedor
            due_date = parse_date(request.POST.get('due_date') or '')
            receive_purchase_order(order=order, user=request.user, due_date=due_date)
            messages.success(request, f"Orden #{order.id} recibida. Stock y costo promedio actualizados; deuda registrada en la cuenta del proveedor.")
        elif new_status == 'PAID':
            if order.status != 'RECEIVED':
                raise SupplierError("Solo se pueden pagar órdenes recibidas.")
            source = request.POST.get('source') or SupplierAccountMovement.SOURCE_CASH
            with transaction.atomic():
                # SPEC-FIX-25 BUG-02: se paga solo el saldo pendiente real, no el total nominal
                pending = purchase_order_pending(order)
                if pending > 0:
                    register_supplier_payment(
                        supplier=order.supplier, amount=pending, source=source,
                        user=request.user, purchase_order=order,
                    )
                order.status = 'PAID'
                order.save(update_fields=['status'])
            if pending <= 0:
                messages.info(request, f"Orden #{order.id} marcada como pagada: la deuda ya estaba cubierta por pagos a cuenta, no se registró otro pago.")
            elif pending < order.total_amount:
                origin = "Caja Chica" if source == SupplierAccountMovement.SOURCE_CASH else "Caja Grande"
                messages.success(request, f"Orden #{order.id} pagada desde {origin}: se pagó el saldo pendiente de ${pending} (el resto ya estaba pagado a cuenta).")
            else:
                origin = "pagada desde Caja Chica" if source == SupplierAccountMovement.SOURCE_CASH else "pagada desde Caja Grande"
                messages.success(request, f"Orden #{order.id} {origin}.")
        elif new_status in ('PENDING', 'ORDERED', 'CANCELLED'):
            if order.status in ('RECEIVED', 'PAID'):
                raise SupplierError("Una orden recibida no puede volver atrás ni cancelarse: registre un ajuste de stock.")
            order.status = new_status
            order.save(update_fields=['status'])
            messages.success(request, f"Estado de Orden #{order.id} actualizado a {order.get_status_display()}.")
        else:
            raise SupplierError("Estado inválido.")
    except SupplierError as e:
        messages.error(request, str(e))

    return redirect('products:purchase_order_list')

@manager_required
def purchase_order_list(request):
    orders = PurchaseOrder.objects.select_related('supplier').prefetch_related('details__product')
    return render(request, 'products/purchase_order_list.html', {'orders': orders})

@manager_required
def supplier_ranking(request):
    # 1. Ranking por Volumen de Compra
    volume_ranking = Purchase.objects.values('supplier__name').annotate(
        total_spent=Sum('total_amount'),
        purchase_count=Count('id')
    ).order_by('-total_spent')

    # 2. Ranking por Margen de Ganancia (Basado en productos vendidos de cada proveedor)
    # Margen = (Precio Venta - Precio Costo) / Precio Venta
    margin_ranking = SaleDetail.objects.filter(product__supplier__isnull=False).values('product__supplier__name').annotate(
        total_revenue=Sum('subtotal'),
        total_cost=Sum(F('quantity') * F('unit_cost')),
    ).annotate(
        absolute_margin=F('total_revenue') - F('total_cost')
    ).order_by('-absolute_margin')

    # Calculamos el porcentaje de margen en Python para evitar divisiones por cero complejas en SQL
    ranking_data = []
    for item in margin_ranking:
        revenue = item['total_revenue']
        cost = item['total_cost']
        margin_pct = ((revenue - cost) / revenue * 100) if revenue > 0 else 0
        ranking_data.append({
            'supplier': item['product__supplier__name'],
            'revenue': revenue,
            'margin_abs': item['absolute_margin'],
            'margin_pct': margin_pct
        })

    return render(request, 'products/supplier_ranking.html', {
        'volume_ranking': volume_ranking,
        'ranking_data': ranking_data
    })

@action_required('view_inventory')
def inventory_history(request):
    """Kardex general. SPEC-UI-12 §12.2: filtros por tipo (?movement_type=AUTO_ADJUST_IN) y día (?date=AAAA-MM-DD)."""
    movements = InventoryMovement.objects.select_related('product', 'user').order_by('-date')
    movement_type = request.GET.get('movement_type', '')
    if movement_type not in dict(MOVEMENT_TYPES):
        movement_type = ''
    try:
        day = parse_date(request.GET.get('date') or '')
    except ValueError:  # formato válido pero fecha inexistente (2026-02-31)
        day = None
    if movement_type:
        movements = movements.filter(movement_type=movement_type)
    if day:
        movements = movements.filter(date__gte=day_start(day), date__lt=day_start(day + timedelta(days=1)))

    # Total por producto cuando se audita un tipo puntual (p. ej. kilos vendidos sobre stock cero)
    product_totals = []
    if movement_type:
        product_totals = movements.values('product__name', 'product__unit').annotate(
            total=Sum('quantity'), count=Count('id')
        ).order_by('-total')
    page_obj, query_string = paginate(request, movements)
    return render(request, 'products/inventory_history.html', {
        'movements': page_obj.object_list,
        'page_obj': page_obj,
        'query_string': query_string,
        'movement_types': MOVEMENT_TYPES,
        'movement_type': movement_type,
        'day': day,
        'product_totals': product_totals,
    })

def _filter_inventory_queryset(request):
    status_filter = request.GET.get('status')
    low_stock = request.GET.get('low_stock')
    category_id = request.GET.get('category')
    q = request.GET.get('q')

    qs = Product.objects.select_related('supplier', 'category').filter(active=True).order_by('name')

    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q) | Q(barcode__icontains=q))

    if category_id:
        qs = qs.filter(category_id=category_id)

    if low_stock in ('1', 'true', 'True') or status_filter in ('low', 'warning', 'danger'):
        qs = qs.filter(stock__lte=F('min_stock'))
    elif status_filter == 'success':
        qs = qs.filter(stock__gt=F('min_stock'))

    return qs

@manager_required
def export_inventory_excel(request):
    """SPEC-AUD-STOCK-06 §6.3.10: Exportación de inventario Excel (completo o filtrado por stock bajo)."""
    qs = _filter_inventory_queryset(request)
    products = qs.values(
        'sku', 'barcode', 'name', 'category__name', 'description',
        'unit', 'price', 'cost_price', 'stock', 'min_stock', 'expiry_date', 'supplier__name'
    )
    df = pd.DataFrame(list(products))
    if not df.empty:
        df['Valuacion Costo'] = df['stock'] * df['cost_price']
        df['Valuacion Venta'] = df['stock'] * df['price']

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    is_low = request.GET.get('low_stock') in ('1', 'true', 'True') or request.GET.get('status') in ('low', 'warning', 'danger')
    filename = "Inventario_Stock_Bajo.xlsx" if is_low else "Inventario_Completo.xlsx"
    response['Content-Disposition'] = f'attachment; filename={filename}'
    with pd.ExcelWriter(response, engine='openpyxl') as writer:
        safe_dataframe(df).to_excel(writer, index=False)
    return response

@manager_required
def export_inventory_csv(request):
    """SPEC-AUD-STOCK-06 §6.3.10: Exportación de inventario CSV (completo o filtrado por stock bajo)."""
    products = _filter_inventory_queryset(request)
    is_low = request.GET.get('low_stock') in ('1', 'true', 'True') or request.GET.get('status') in ('low', 'warning', 'danger')
    filename = "Inventario_Stock_Bajo.csv" if is_low else "Inventario_Completo.csv"

    response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    writer = csv.writer(response)
    writer.writerow([
        'SKU', 'Código de Barras', 'Producto', 'Categoría', 'Proveedor',
        'Unidad', 'Stock Actual', 'Stock Mínimo', 'Precio Costo ($)', 'Precio Venta ($)',
        'Valuación Costo ($)', 'Valuación Venta ($)'
    ])

    for p in products:
        val_cost = (p.stock * p.cost_price).quantize(Decimal('0.01'))
        val_sale = (p.stock * p.price).quantize(Decimal('0.01'))
        writer.writerow(safe_row([
            p.sku or '',
            p.barcode or '',
            p.name,
            p.category.name if p.category else 'Sin Categoría',
            p.supplier.name if p.supplier else 'Sin Proveedor',
            p.get_unit_display(),
            p.stock,
            p.min_stock,
            p.cost_price,
            p.price,
            val_cost,
            val_sale
        ]))

    return response

@manager_required
def export_inventory_pdf(request):
    """SPEC-AUD-STOCK-06 §6.3.10: Exportación de inventario en PDF valorizado."""
    products = list(_filter_inventory_queryset(request))
    is_low = request.GET.get('low_stock') in ('1', 'true', 'True') or request.GET.get('status') in ('low', 'warning', 'danger')
    title = "Inventario Valorizado — Stock Crítico / Por Reponer" if is_low else "Inventario Valorizado — Catálogo Completo"

    buffer = BytesIO()
    generate_inventory_valuation_pdf(buffer, products, report_title=title)
    buffer.seek(0)

    filename = "Inventario_Valorizado_Stock_Bajo.pdf" if is_low else "Inventario_Valorizado_Completo.pdf"
    return FileResponse(buffer, as_attachment=True, filename=filename)

@action_required('view_inventory')
def product_kardex(request, pk):
    """SPEC-AUD-STOCK-06 §6.3.9: Kardex cronológico por producto con saldo histórico."""
    product = get_object_or_404(Product, pk=pk)
    chronological_movements = list(
        InventoryMovement.objects.filter(product=product).select_related('user').order_by('date', 'id')
    )

    kardex_rows = []
    running_balance = Decimal('0.000')
    for m in chronological_movements:
        if m.movement_type in ('IN', 'PURCHASE_IN', 'SALE_CANCEL_IN', 'AUTO_ADJUST_IN'):
            running_balance += m.quantity
        elif m.movement_type in ('OUT',):
            running_balance -= m.quantity
        elif m.movement_type == 'ADJ':
            if m.reference and m.reference.startswith('Ajuste Manual (-'):
                running_balance -= m.quantity
            else:
                running_balance += m.quantity

        kardex_rows.append({
            'movement': m,
            'running_balance': running_balance,
        })

    kardex_rows.reverse()

    price_history = product.price_logs.select_related('user').order_by('-date', '-id')
    if not allows(request.user, 'view_product_cost'):
        price_history = price_history.exclude(price_type='COST')
    return render(request, 'products/product_kardex.html', {
        'product': product,
        'kardex_rows': kardex_rows,
        'current_stock': product.stock,
        'price_history': price_history[:50],
    })

@manager_required
def stock_adjust(request):
    """SPEC-AUD-STOCK-06 §6.2.6: Ajustes manuales auditables con campo reason obligatorio."""
    if request.method == 'POST':
        form = StockAdjustmentForm(request.POST)
        if form.is_valid():
            product = form.cleaned_data['product']
            adj_type = form.cleaned_data['adjustment_type']
            qty = form.cleaned_data['quantity']
            reason = form.cleaned_data['reason'].strip()

            with transaction.atomic():
                prod = Product.objects.select_for_update().get(pk=product.pk)
                old_stock = prod.stock
                if adj_type == 'SET':
                    diff = qty - old_stock
                    prod.stock = qty
                    mov_qty = abs(diff)
                    ref = f"Conteo Físico ({old_stock} -> {qty})"
                elif adj_type == 'ADD':
                    prod.stock = old_stock + qty
                    mov_qty = qty
                    ref = f"Ajuste Positivo (+{qty})"
                elif adj_type == 'SUB':
                    prod.stock = max(Decimal('0.000'), old_stock - qty)
                    mov_qty = qty
                    ref = f"Ajuste Negativo (-{qty})"

                prod.save()
                InventoryMovement.objects.create(
                    product=prod,
                    quantity=mov_qty,
                    movement_type='ADJ',
                    reference=ref,
                    reason=reason,
                    user=request.user
                )

            messages.success(request, f"Ajuste de stock registrado para '{prod.name}'. Nuevo stock: {prod.stock}")
            return redirect('products:product_kardex', pk=prod.pk)
    else:
        initial = {}
        product_id = request.GET.get('product')
        if product_id:
            initial['product'] = product_id
        form = StockAdjustmentForm(initial=initial)

    return render(request, 'products/stock_adjust.html', {'form': form})

MAX_IMPORT_WARNINGS = 20

@manager_required
def import_inventory_excel(request):
    """Importa productos desde CSV o Excel sin abortar nunca la petición (SPEC-IMP-04)."""
    uploaded = request.FILES.get('excel_file') or request.FILES.get('file')
    if request.method == 'POST' and uploaded:
        try:
            created, updated, warnings = import_products(uploaded, user=request.user)
        except Exception as e:
            logger.exception("No se pudo leer el archivo importado %s", uploaded.name)
            messages.error(request, f"No se pudo leer el archivo: {e}")
            return redirect('products:product_list')

        for warning in warnings[:MAX_IMPORT_WARNINGS]:
            messages.warning(request, warning)
        if len(warnings) > MAX_IMPORT_WARNINGS:
            messages.warning(request, f"... y {len(warnings) - MAX_IMPORT_WARNINGS} filas omitidas más.")
        messages.success(request, f"Importación completada: {created} productos creados, {updated} actualizados, {len(warnings)} filas omitidas.")
    return redirect('products:product_list')

@manager_required
def purchase_list(request):
    purchases = Purchase.objects.select_related('supplier', 'user').all()
    return render(request, 'products/purchase_list.html', {'purchases': purchases})


@manager_required
def purchase_detail(request, pk):
    purchase = get_object_or_404(Purchase.objects.select_related('supplier', 'user'), pk=pk)
    items = purchase.details.select_related('product').order_by('pk')
    return render(request, 'products/purchase_detail.html', {'purchase': purchase, 'items': items})


class PurchaseInputError(Exception):
    """Datos de compra inválidos (mensaje apto para mostrar)."""


def register_purchase(*, user, supplier_id, invoice_number, items_data, allow_cost=True):
    """
    Registra una compra: suma stock, recalcula el costo promedio y deja los movimientos.
    La usan la carga manual (purchase_create) y la Recepción por escáner. Lanza PurchaseInputError.
    Auditoría 12-11 §7: con `allow_cost=False` (recepción hecha por un Cajero) se ignora el costo
    informado y se ingresa al costo vigente: el Cajero no puede mover el costo promedio.
    Excepción: si el producto todavía no tiene costo (0, p. ej. recién dado de alta por escáner),
    se toma el de la recepción; si no, quedaría con costo 0 y la ganancia saldría inflada.
    """
    require_action(user, 'receive_stock')
    allow_cost = allow_cost and allows(user, 'view_product_cost')
    try:
        items = json.loads(items_data or '[]')
        with transaction.atomic():
            purchase = Purchase.objects.create(supplier_id=supplier_id, invoice_number=invoice_number, user=user)
            if not items:
                raise PurchaseInputError("La compra no tiene productos.")
            total = Decimal('0.00')
            for item in items:
                product = Product.objects.select_for_update().get(id=item['product_id'])
                qty = Decimal(str(item['qty']))
                if allow_cost or product.cost_price == 0:
                    cost = Decimal(str(item['cost']))
                else:
                    cost = product.cost_price
                if qty <= 0 or cost < 0:
                    raise PurchaseInputError("Las cantidades deben ser mayores a cero y los costos no pueden ser negativos.")
                if product.is_discrete and (qty % Decimal('1')) != Decimal('0'):
                    raise PurchaseInputError(f"El producto '{product.name}' se maneja por unidades enteras y no admite decimales.")
                qty = qty.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)
                cost = cost.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                subtotal = (qty * cost).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                total += subtotal
                PurchaseDetail.objects.create(purchase=purchase, product=product, quantity=qty, cost_price=cost, subtotal=subtotal)
                receive_stock(
                    product=product,
                    quantity=qty,
                    unit_cost=cost,
                    reference=f"Compra #{purchase.id}",
                    reason=f"Compra Factura {purchase.invoice_number or purchase.id}",
                    user=user,
                )
            purchase.total_amount = total
            purchase.save()
            return purchase
    except SupplierError as e:
        raise PurchaseInputError(str(e))
    except (ValueError, ArithmeticError, KeyError, TypeError, Product.DoesNotExist):
        raise PurchaseInputError("Datos de la compra inválidos (proveedor, producto, cantidad o costo).")


@manager_required
def purchase_create(request):
    suppliers = Supplier.objects.all()
    products = Product.objects.filter(active=True)
    if request.method == 'POST':
        try:
            register_purchase(user=request.user, supplier_id=request.POST.get('supplier_id'),
                              invoice_number=request.POST.get('invoice_number'),
                              items_data=request.POST.get('items_data'))
            messages.success(request, "Compra registrada exitosamente.")
            return redirect('products:purchase_list')
        except PurchaseInputError as e:
            messages.error(request, f"Error: {e}")
        except Exception:
            logger.exception("Error inesperado al registrar una compra")
            messages.error(request, "Error inesperado al registrar la compra. Quedó registrado para revisión.")
    return render(request, 'products/purchase_form.html', {'suppliers': suppliers, 'products': products})

@manager_required
def stock_entry_scanner(request):
    if request.method == 'POST':
        barcode = request.POST.get('barcode')
        qty = parse_decimal(request.POST.get('quantity', '1'), default=Decimal('0'))
        if qty <= 0:
            messages.error(request, "La cantidad debe ser mayor a cero.")
            return redirect('products:stock_entry_scanner')
        
        barcode = (barcode or '').strip()
        product = Product.objects.filter(Q(barcode=barcode) | Q(sku__iexact=barcode), active=True).first() if barcode else None
        
        if product:
            with transaction.atomic():
                product = Product.objects.select_for_update().get(pk=product.pk)
                if product.is_discrete and (qty % Decimal('1')) != Decimal('0'):
                    messages.error(request, f"El producto '{product.name}' es de unidad entera y no admite decimales.")
                    return redirect('products:stock_entry_scanner')
                product.stock += qty
                product.save()
                
                InventoryMovement.objects.create(
                    product=product,
                    quantity=qty,
                    movement_type='PURCHASE_IN',
                    reference="Ingreso por Escáner",
                    reason="Ingreso rápido por Escáner",
                    user=request.user
                )
            messages.success(request, f"Se sumaron {qty} unidades a {product.name}. Nuevo stock: {product.stock}")
        else:
            messages.error(request, f"Producto no encontrado: {barcode}")
            
        return redirect('products:stock_entry_scanner')
        
    return render(request, 'products/stock_entry_scanner.html')


# ---------- Código de barras: búsqueda, alta rápida y recepción por escáner ----------

def _product_payload(product, user):
    payload = {
        'id': product.id,
        'name': product.name,
        'sku': product.sku or '',
        'barcode': product.barcode or '',
        'plu': product.plu,
        'unit': product.unit,
        'unit_label': product.get_unit_display(),
        'is_discrete': product.is_discrete,
        'price': str(product.price),
        'stock': str(product.stock),
    }
    if allows(user, 'view_product_cost'):
        payload['cost_price'] = str(product.cost_price)
    return payload


@action_required('view_inventory')
def barcode_lookup(request):
    """Resuelve un código escaneado (código de barras, SKU o etiqueta de balanza)."""
    code = (request.GET.get('code') or '').strip()
    # Incluye desactivados: un producto recién dado de alta por un cajero (sin precio) se sigue recibiendo
    result = resolve_code(code, include_inactive=True)
    if result is None:
        return JsonResponse({'found': False, 'code': code})
    quantity = result['quantity']
    return JsonResponse({
        'found': True,
        'code': code,
        'source': result['source'],
        'quantity': str(quantity) if quantity is not None else None,
        'product': _product_payload(result['product'], request.user),
    })


@action_required('receive_stock')
@require_POST
def product_quick_create(request):
    """Alta rápida desde el escáner: crea el producto con el código leído ya cargado."""
    try:
        data = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'Datos inválidos.'}, status=400)

    name = (data.get('name') or '').strip()
    barcode = (data.get('barcode') or '').strip() or None
    unit = data.get('unit') or 'unidad'
    price = parse_decimal(data.get('price'), default=None)
    cost_price = parse_decimal(data.get('cost_price'), default=Decimal('0'))
    if not name:
        return JsonResponse({'error': 'Ingresá el nombre del producto.'}, status=400)
    if unit not in dict(Product.UNIT_CHOICES):
        return JsonResponse({'error': 'Unidad inválida.'}, status=400)
    if price is None or price < 0 or cost_price is None or cost_price < 0:
        return JsonResponse({'error': 'Precio o costo inválido.'}, status=400)
    existing = Product.objects.filter(barcode=barcode).first() if barcode else None
    if existing:
        detail = ' (está desactivado: reactivalo desde Productos)' if not existing.active else ''
        return JsonResponse({'error': f'El código {barcode} ya pertenece a "{existing.name}"{detail}.'}, status=400)

    category = Category.objects.filter(pk=data.get('category_id')).first() if data.get('category_id') else None
    # SPEC-27: el Cajero da de alta sin precio; el producto queda desactivado (no se vende) hasta
    # que el dueño le ponga precio y lo reactive desde Inventario
    pending_price = not es_encargado_o_admin(request.user)
    if pending_price:
        price = Decimal('0')
    product = Product(name=name, barcode=barcode, unit=unit, category=category,
                      price=price.quantize(Decimal('0.01')), cost_price=cost_price.quantize(Decimal('0.01')),
                      stock=Decimal('0'), active=not pending_price)
    try:
        product.full_clean()
    except ValidationError as e:
        return JsonResponse({'error': '; '.join(m for msgs in e.message_dict.values() for m in msgs)}, status=400)
    # SPEC-32: SKU generado con las siglas de la categoría; el código escaneado queda en `barcode`
    save_with_auto_sku(product)
    ActivityLog.objects.create(
        user=request.user,
        action=f"Alta rápida por escáner: {product.name} (código {barcode or 'sin código'})"
               f"{' - pendiente de precio, desactivado' if pending_price else ''}",
        module="Productos",
    )
    return JsonResponse({'product': _product_payload(product, request.user), 'pending_price': pending_price}, status=201)


@action_required('receive_stock')
def stock_reception(request):
    """
    Recepción de mercadería por escáner: se arma la lista leyendo códigos y se confirma
    una sola vez (misma lógica de CPP y movimientos que la compra manual, register_purchase).
    La usan todos los roles; la carga manual de compras es de Encargado o Administrador.
    """
    if request.method == 'POST':
        if not Supplier.objects.filter(pk=request.POST.get('supplier_id') or None).exists():
            return JsonResponse({'error': 'Elegí el proveedor antes de confirmar.'}, status=400)
        try:
            purchase = register_purchase(user=request.user, supplier_id=request.POST.get('supplier_id'),
                                         invoice_number=request.POST.get('invoice_number'),
                                         items_data=request.POST.get('items_data'),
                                         allow_cost=es_encargado_o_admin(request.user))
        except PurchaseInputError as e:
            return JsonResponse({'error': str(e)}, status=400)
        except Exception:
            logger.exception("Error inesperado al confirmar una recepción")
            return JsonResponse({'error': 'Error inesperado al registrar la recepción. Quedó registrado para revisión.'}, status=500)
        detail = f" por ${purchase.total_amount}" if allows(request.user, 'view_product_cost') else ''
        messages.success(request, f"Recepción registrada: compra #{purchase.id}{detail}.")
        target = 'products:purchase_list' if es_encargado_o_admin(request.user) else 'products:stock_reception'
        return JsonResponse({'ok': True, 'redirect': reverse(target)})
    return render(request, 'products/stock_reception.html', {
        'suppliers': Supplier.objects.order_by('name'),
        'categories': Category.objects.order_by('name'),
        'unit_choices': Product.UNIT_CHOICES,
    })
