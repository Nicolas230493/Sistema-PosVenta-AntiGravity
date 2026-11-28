from django.shortcuts import render, redirect, get_object_or_404
from core.access import action_required, allows
from core.capabilities import capability_required
from core.decorators import arqueo_ciego_activo, manager_required
from django.contrib import messages
from datetime import date, timedelta
from django.db.models import Q, Count, Sum, F
from django.db.models.functions import TruncDate
from django.db import transaction
from decimal import Decimal, InvalidOperation
from django.http import HttpResponse
from django.utils import timezone
from sales.customer_utils import generate_customer_statement_pdf
from finance.models import PaymentMethod
from .models import Customer, Payment
from .phones import whatsapp_number
from .forms import CustomerForm
import urllib.parse

STATEMENT_WHATSAPP_ENTRIES = 15


def statement_entries(customer):
    """
    SPEC-CRM-10 §10.2: detalle cronológico de la cuenta corriente (CurrentAccount):
    compras fiadas (DEBT), entregas parciales/pagos (CREDIT) y saldo resultante.
    """
    return list(customer.account_ledger.order_by('date', 'id'))


@action_required('view_customer_balance')
def export_statement_pdf(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename=Estado_Cuenta_{customer.id}.pdf'
    generate_customer_statement_pdf(response, customer, statement_entries(customer))
    return response


@action_required('view_customer_balance')
def whatsapp_statement(request, pk):
    """Estado de cuenta resumido por WhatsApp con los últimos movimientos y el saldo actual."""
    customer = get_object_or_404(Customer, pk=pk)
    phone = whatsapp_number(customer.phone)
    if not phone:
        messages.error(request, "El cliente no tiene un teléfono válido (código de área + número).")
        return redirect('customers:customer_detail', pk=pk)

    entries = statement_entries(customer)
    recent = entries[-STATEMENT_WHATSAPP_ENTRIES:]
    lines = [f"*Estado de cuenta - {customer.full_name}*"]
    if len(entries) > len(recent):
        lines.append(f"(últimos {len(recent)} de {len(entries)} movimientos)")
    for entry in recent:
        fecha = timezone.localtime(entry.date).strftime('%d/%m/%Y')
        if entry.entry_type == 'DEBT':
            concepto = f"Compra fiada {entry.reference or ''}".strip()
            monto = f"+${entry.amount}"
        else:
            concepto = f"Entrega/Pago {entry.reference or ''}".strip()
            monto = f"-${entry.amount}"
        lines.append(f"{fecha} | {concepto}: {monto} | Saldo ${entry.balance_after}")
    lines.append(f"*SALDO DEUDOR ACTUAL: ${customer.balance}*")
    lines.append("¡Muchas gracias!")
    return redirect(f"https://wa.me/{phone}?text={urllib.parse.quote(chr(10).join(lines))}")


@capability_required('clientes.cobrar')
def customer_payment(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    payment_methods = PaymentMethod.objects.filter(active=True).exclude(name='Cuenta Corriente')
    
    if request.method == 'POST':
        amount = request.POST.get('amount')
        method_id = request.POST.get('payment_method')
        notes = request.POST.get('notes')
        
        try:
            try:
                amount = Decimal(str(amount or '').replace(',', '.'))
            except InvalidOperation:
                raise ValueError("Monto inválido.")
            if amount <= 0:
                raise ValueError("El monto debe ser mayor a cero.")
            method = payment_methods.filter(id=method_id).first()
            if method is None:
                raise ValueError("Elegí un medio de pago.")

            with transaction.atomic():
                # Primero el saldo (con bloqueo) y después el pago: la señal que asienta la
                # cuenta corriente toma el saldo ya actualizado como "saldo posterior".
                customer = Customer.objects.select_for_update().get(pk=customer.pk)
                # SPEC-FIX-25 BUG-03: no hay saldo a favor; el cobro no puede superar la deuda
                if amount > customer.balance:
                    raise ValueError(f"El monto (${amount}) supera la deuda del cliente (${customer.balance}).")
                customer.balance -= amount
                customer.save(update_fields=['balance'])
                Payment.objects.create(
                    customer=customer,
                    amount=amount,
                    payment_method=method,
                    notes=notes,
                    user=request.user
                )

            messages.success(request, f"Pago de ${amount} registrado correctamente para {customer.full_name}.")
            return redirect('customers:customer_list')
        except ValueError as e:
            messages.error(request, f"Error al registrar pago: {e}")

    return render(request, 'customers/customer_payment.html', {'customer': customer, 'payment_methods': payment_methods})

@action_required('view_customer_balance')
def customer_list(request):
    query = request.GET.get('q')
    customers = Customer.objects.all()
    if query:
        customers = customers.filter(
            Q(full_name__icontains=query) | 
            Q(dni_cuit__icontains=query)
        )
    return render(request, 'customers/customer_list.html', {'customers': customers})

@capability_required('clientes.gestionar')
def customer_create(request):
    if request.method == 'POST':
        form = CustomerForm(request.POST, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Cliente creado correctamente.")
            return redirect('customers:customer_list')
    else:
        form = CustomerForm(user=request.user)
    return render(request, 'customers/customer_form.html', {'form': form, 'title': 'Nuevo Cliente'})

@capability_required('clientes.gestionar')
def customer_update(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    # Evitar edición del Consumidor Final si es necesario (opcional)
    if request.method == 'POST':
        form = CustomerForm(request.POST, instance=customer, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Cliente actualizado.")
            return redirect('customers:customer_list')
    else:
        form = CustomerForm(instance=customer, user=request.user)
    return render(request, 'customers/customer_form.html', {'form': form, 'title': 'Editar Cliente'})

@action_required('view_customer_balance')
def customer_detail(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    ledger = customer.account_ledger.all()
    return render(request, 'customers/customer_detail.html', {
        'customer': customer,
        'ledger': ledger
    })

def _parse_day(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@action_required('view_customer_balance')
def customer_daily(request, pk):
    """
    Consumo por día de un cliente: pedidos, unidades e importe de cada día (hora local),
    y el detalle de productos del día elegido. No cuenta ventas anuladas.
    """
    from sales.models import Sale, SaleDetail

    customer = get_object_or_404(Customer, pk=pk)
    hoy = timezone.localdate()
    hasta = _parse_day(request.GET.get('hasta')) or hoy
    desde = _parse_day(request.GET.get('desde')) or (hasta - timedelta(days=29))
    if desde > hasta:
        desde, hasta = hasta, desde

    visible_sales = Sale.objects.filter(customer=customer).exclude(status=Sale.STATUS_CANCELLED)
    if not allows(request.user, 'view_other_sales'):
        visible_sales = visible_sales.filter(user=request.user)
    if arqueo_ciego_activo() and not allows(request.user, 'view_blind_results'):
        if allows(request.user, 'view_other_sales'):
            visible_sales = visible_sales.exclude(cash_session__is_open=True)
    ventas = visible_sales.filter(fecha_hora__date__gte=desde, fecha_hora__date__lte=hasta)
    por_dia = {
        r['dia']: {'dia': r['dia'], 'pedidos': r['pedidos'], 'importe': r['importe'], 'unidades': Decimal('0')}
        for r in ventas.annotate(dia=TruncDate('fecha_hora')).values('dia')
                       .annotate(pedidos=Count('id'), importe=Sum('total_amount'))
    }
    detalles = SaleDetail.objects.filter(sale__in=ventas)
    for r in detalles.annotate(dia=TruncDate('sale__fecha_hora')).values('dia').annotate(unidades=Sum('quantity')):
        if r['dia'] in por_dia:
            por_dia[r['dia']]['unidades'] = r['unidades']
    dias = sorted(por_dia.values(), key=lambda d: d['dia'], reverse=True)

    totales = {
        'pedidos': sum(d['pedidos'] for d in dias),
        'unidades': sum((d['unidades'] for d in dias), Decimal('0')),
        'importe': sum((d['importe'] for d in dias), Decimal('0')),
    }
    totales['promedio'] = (totales['importe'] / len(dias)).quantize(Decimal('0.01')) if dias else Decimal('0')
    maximo = max((d['importe'] for d in dias), default=Decimal('0'))
    for d in dias:
        d['barra'] = int(d['importe'] * 100 / maximo) if maximo else 0

    dia = _parse_day(request.GET.get('dia'))
    productos = []
    if dia:
        productos = list(
            SaleDetail.objects.filter(sale__in=visible_sales.filter(fecha_hora__date=dia))
            .values('product_id', nombre=F('product__name'), unidad=F('product__unit'))
            .annotate(cantidad=Sum('quantity'), importe=Sum('subtotal'))
            .order_by('-importe')
        )
        for p in productos:
            p['nombre'] = p['nombre'] or 'Producto eliminado'

    return render(request, 'customers/customer_daily.html', {
        # Auditoría 12-11 §9: con arqueo ciego el Cajero ve cantidades, no importes (misma regla que el historial)
        'mask_amounts': arqueo_ciego_activo() and not allows(request.user, 'view_other_sales'),
        'customer': customer,
        'desde': desde,
        'hasta': hasta,
        'dias': dias,
        'totales': totales,
        'dia': dia,
        'productos': productos,
        'total_dia': sum((p['importe'] for p in productos), Decimal('0')),
    })


@action_required('view_customer_balance')
def whatsapp_reminder(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    if customer.balance <= 0:
        messages.info(request, "El cliente no tiene saldo deudor.")
        return redirect('customers:customer_detail', pk=pk)
    
    phone = whatsapp_number(customer.phone)
    if not phone:
        messages.error(request, "El cliente no tiene un teléfono válido (código de área + número).")
        return redirect('customers:customer_detail', pk=pk)
    mensaje = f"Hola {customer.full_name}, te saludamos de IMPULSO SMART. Te recordamos que posees un saldo pendiente de ${customer.balance}. ¡Muchas gracias!"
    link = f"https://wa.me/{phone}?text={urllib.parse.quote(mensaje)}"
    return redirect(link)

@manager_required
def customer_delete(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    if customer.dni_cuit == '00000000':
        messages.error(request, "No se puede eliminar al Consumidor Final.")
        return redirect('customers:customer_list')
        
    if request.method == 'POST':
        customer.delete()
        messages.success(request, f"Cliente '{customer.full_name}' eliminado.")
        return redirect('customers:customer_list')
    return render(request, 'customers/customer_confirm_delete.html', {'customer': customer})
