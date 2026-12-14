"""SPEC-37 §3 y §7: pantalla de Promociones, galería, formulario, vista previa y resultados."""
import json
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core.capabilities import capability_required, has_cap
from core.models import ActivityLog
from customers.models import Customer
from products.models import Product

from ..models import Promotion, PromotionComboItem, SaleDetail, SaleLinePromotion, SalePromotion
from .engine import CartLine, PromoSpec, SaleContext, price_sale
from .forms import TYPES, PromotionForm, type_cards
from .loader import attach_relations

TABS = (('vigentes', 'Vigentes hoy'), ('programadas', 'Programadas'), ('vencidas', 'Vencidas'),
        ('desactivadas', 'Desactivadas'))
TYPE_ICONS = {code: meta[1] for code, meta in TYPES.items()}


def _tab_filter(tab, today):
    if tab == 'programadas':
        return Q(active=True, start_date__gt=today)
    if tab == 'vencidas':
        return Q(active=True, end_date__lt=today)
    if tab == 'desactivadas':
        return Q(active=False)
    return Q(active=True, start_date__lte=today, end_date__gte=today)


def _scope_text(promo):
    if promo.promo_type == 'COMBO':
        return ' + '.join(f"{i.quantity} × {i.product.name}" if i.quantity > 1 else i.product.name
                          for i in promo.combo_items.all()) or 'Sin productos'
    if promo.applies_to_all:
        text = 'Todo el negocio'
    else:
        parts = [c.name for c in promo.categories.all()] + [p.name for p in promo.products.all()]
        text = ', '.join(parts[:4]) + (f' y {len(parts) - 4} más' if len(parts) > 4 else '') if parts else 'Sin productos'
    excluded = [p.name for p in promo.excluded_products.all()]
    if excluded:
        text += ' (menos ' + ', '.join(excluded[:3]) + ')'
    return text


@capability_required('promos.ver')
def promotion_list(request):
    today = timezone.localdate()
    tab = request.GET.get('tab') if request.GET.get('tab') in dict(TABS) else 'vigentes'
    q = (request.GET.get('q') or '').strip()
    kind = request.GET.get('tipo') if request.GET.get('tipo') in TYPES else ''
    promos = Promotion.objects.filter(_tab_filter(tab, today))
    if q:
        promos = promos.filter(Q(name__icontains=q) | Q(products__name__icontains=q) | Q(products__sku__iexact=q)
                               | Q(products__barcode=q) | Q(coupon_code__iexact=q)).distinct()
    if kind:
        promos = promos.filter(promo_type=kind)
    promos = promos.select_related('payment_method').prefetch_related(
        'categories', 'products', 'excluded_products', 'combo_items__product').order_by('-start_date', '-id')
    page = Paginator(promos, 30).get_page(request.GET.get('page'))
    ids = [p.id for p in page]
    stats = {row['promotion_id']: row for row in SalePromotion.objects.filter(
        promotion_id__in=ids, sale__is_cancelled=False).values('promotion_id').annotate(
        uses=Count('sale', distinct=True), discount=Sum('amount'))}
    for promo in page:
        promo.scope_text = _scope_text(promo)
        promo.icon = TYPE_ICONS.get(promo.promo_type, 'bi-tag')
        promo.use_count = stats.get(promo.id, {}).get("uses", 0)
        promo.discount_total = stats.get(promo.id, {}).get('discount') or Decimal('0')
    counts = {key: Promotion.objects.filter(_tab_filter(key, today)).count() for key, _ in TABS}
    return render(request, 'promotions/list.html', {
        'page': page, 'tab': tab, 'tabs': [(k, label, counts[k]) for k, label in TABS], 'q': q, 'kind': kind,
        'types': [(code, meta[0]) for code, meta in TYPES.items()],
        'can_manage': has_cap(request.user, 'promos.gestionar'),
    })


@capability_required('promos.gestionar', redirect_to='promotions:list')
def gallery(request):
    return render(request, 'promotions/gallery.html', {'cards': type_cards()})


def _target_products(promo):
    if promo.applies_to_all:
        return None
    if promo.promo_type == 'COMBO':
        ids = set(promo.combo_items.values_list('product_id', flat=True))
    else:
        ids = set(promo.products.values_list('id', flat=True)) | set(
            Product.objects.filter(category__in=promo.categories.all()).values_list('id', flat=True))
    return ids - set(promo.excluded_products.values_list('id', flat=True))


def overlap_warnings(promo):
    """§3.3: "La 7Up ya tiene '2x1 Bebidas' vigente en esas fechas" (avisa, no bloquea)."""
    mine = _target_products(promo)
    others = Promotion.objects.filter(active=True, start_date__lte=promo.end_date, end_date__gte=promo.start_date,
                                      mode=Promotion.MODE_AUTO).exclude(pk=promo.pk)
    warnings = []
    for other in others.order_by('id'):
        theirs = _target_products(other)
        if mine is None and theirs is None:
            common = None
        elif mine is None or theirs is None:
            common = theirs if mine is None else mine
        else:
            common = mine & theirs
        if common is not None and not common:
            continue
        if common:
            name = Product.objects.filter(pk__in=common).order_by('name').values_list('name', flat=True).first()
            warnings.append(f"{name} ya tiene «{other.name}» vigente en esas fechas.")
        else:
            warnings.append(f"Toda la venta ya tiene «{other.name}» vigente en esas fechas.")
        if len(warnings) == 3:
            break
    return warnings


def _form_page(request, form, promo_type, promo=None):
    meta = TYPES[promo_type]
    picked = {name: Product.objects.filter(pk__in=(form[name].value() or [])).order_by('name')
              for name in ('products', 'excluded_products')}
    weighed = list(Product.objects.filter(unit__in=Product.FRACTIONAL_UNITS).values_list('id', flat=True))
    return render(request, 'promotions/form.html', {
        'form': form, 'promo': promo, 'promo_type': promo_type, 'type_title': meta[0], 'type_icon': meta[1],
        'type_example': meta[2], 'type_fields': meta[4], 'uses_scope': meta[5], 'uses_schedule': meta[6],
        'picked_products': picked['products'], 'picked_excluded': picked['excluded_products'],
        'weighed_json': json.dumps(weighed), 'quantity_type': promo_type in Promotion.QUANTITY_TYPES,
    })


def _save(request, form, promo_type, *, created):
    promo = form.save(commit=False)
    if created:
        promo.created_by = request.user
    promo.save()
    form.save_m2m()
    form.save(commit=True)
    ActivityLog.objects.create(user=request.user, module='Promociones',
                               action=f"Promoción {'creada' if created else 'editada'}: {promo.name}",
                               details=f"#{promo.pk} | {promo.get_promo_type_display()} | {promo.get_mode_display()} | "
                                       f"{promo.start_date:%d/%m/%Y} al {promo.end_date:%d/%m/%Y}")
    messages.success(request, f"Promoción «{promo.name}» {'creada' if created else 'guardada'}.")
    for warning in overlap_warnings(promo):
        messages.warning(request, warning)
    return redirect('promotions:list')


@capability_required('promos.gestionar', redirect_to='promotions:list')
def create(request, promo_type):
    if promo_type not in TYPES:
        raise Http404
    if request.method == 'POST':
        form = PromotionForm(request.POST, promo_type=promo_type)
        if form.is_valid():
            return _save(request, form, promo_type, created=True)
    else:
        today = timezone.localdate()
        form = PromotionForm(promo_type=promo_type, initial={'start_date': today, 'end_date': today + timedelta(days=7)})
    return _form_page(request, form, promo_type)


@capability_required('promos.gestionar', redirect_to='promotions:list')
def edit(request, pk):
    promo = get_object_or_404(Promotion, pk=pk)
    if request.method == 'POST':
        form = PromotionForm(request.POST, instance=promo, promo_type=promo.promo_type)
        if form.is_valid():
            return _save(request, form, promo.promo_type, created=False)
    else:
        form = PromotionForm(instance=promo, promo_type=promo.promo_type)
    return _form_page(request, form, promo.promo_type, promo)


@require_POST
@capability_required('promos.gestionar', redirect_to='promotions:list')
def duplicate(request, pk):
    """§3.1: "repetir la promo del mes pasado": copia desactivada, con " (copia)" en el nombre."""
    original = get_object_or_404(Promotion, pk=pk)
    copy = Promotion.objects.get(pk=pk)
    copy.pk = None
    copy.name = f"{original.name[:92]} (copia)"
    copy.active = False
    copy.coupon_code = None
    copy.created_by = request.user
    copy.created_at = None
    copy.save()
    copy.products.set(original.products.all())
    copy.categories.set(original.categories.all())
    copy.excluded_products.set(original.excluded_products.all())
    for item in original.combo_items.all():
        PromotionComboItem.objects.create(promotion=copy, product=item.product, quantity=item.quantity)
    ActivityLog.objects.create(user=request.user, module='Promociones', action=f"Promoción duplicada: {original.name}",
                               details=f"#{original.pk} → #{copy.pk} (desactivada)")
    messages.success(request, f"Se creó «{copy.name}» desactivada. Revisá las fechas y activala.")
    if original.coupon_code:
        messages.info(request, 'La copia no lleva el código de cupón: cada cupón tiene un código propio.')
    return redirect('promotions:edit', pk=copy.pk)


@require_POST
@capability_required('promos.gestionar', redirect_to='promotions:list')
def toggle(request, pk):
    promo = get_object_or_404(Promotion, pk=pk)
    promo.active = not promo.active
    promo.save(update_fields=['active'])
    ActivityLog.objects.create(user=request.user, module='Promociones',
                               action=f"Promoción {'activada' if promo.active else 'desactivada'}: {promo.name}",
                               details=f"#{promo.pk}")
    messages.success(request, f"«{promo.name}» {'activada' if promo.active else 'desactivada'}.")
    return redirect(request.POST.get('next') or 'promotions:list')


@capability_required('promos.ver')
def promotion_sales(request, pk):
    promo = get_object_or_404(Promotion, pk=pk)
    uses = (SalePromotion.objects.filter(promotion=promo).select_related('sale', 'sale__user', 'sale__customer')
            .order_by('-sale__fecha_hora'))
    page = Paginator(uses, 50).get_page(request.GET.get('page'))
    return render(request, 'promotions/sales.html', {'promo': promo, 'page': page})


def _parse_day(value, default):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date() if value else default
    except ValueError:
        return default


@capability_required('promos.ver')
def results(request):
    """§7: por promo, ventas, unidades, descuento, venta con la promo y margen (costo congelado)."""
    today = timezone.localdate()
    start = _parse_day(request.GET.get('desde'), today.replace(day=1))
    end = _parse_day(request.GET.get('hasta'), today)
    if end < start:
        start, end = end, start
    tz = timezone.get_current_timezone()
    since = timezone.make_aware(datetime.combine(start, datetime.min.time()), tz)
    until = timezone.make_aware(datetime.combine(end + timedelta(days=1), datetime.min.time()), tz)
    window = dict(sale__fecha_hora__gte=since, sale__fecha_hora__lt=until, sale__is_cancelled=False)
    lines = SaleLinePromotion.objects.filter(**window)
    rows = {}
    for row in lines.values('promotion_id').annotate(discount=Sum('amount'), sales=Count('sale', distinct=True)):
        rows[row['promotion_id']] = {'discount': row['discount'], 'sales': row['sales']}
    detail_ids = {}
    for promo_id, detail_id in lines.values_list('promotion_id', 'detail_id').distinct():
        detail_ids.setdefault(promo_id, set()).add(detail_id)
    names = dict(Promotion.objects.filter(pk__in=[k for k in rows if k]).values_list('id', 'name'))
    fallback = dict(SalePromotion.objects.filter(promotion_id__in=list(rows), **window).values_list('promotion_id', 'name'))
    cost = ExpressionWrapper(F('unit_cost') * F('quantity'), output_field=DecimalField(max_digits=14, decimal_places=2))
    result = []
    for promo_id, row in rows.items():
        details = SaleDetail.objects.filter(pk__in=detail_ids.get(promo_id, ()))
        agg = details.aggregate(units=Sum('quantity'), revenue=Sum('subtotal'), cost=Sum(cost))
        sale_total = SalePromotion.objects.filter(promotion_id=promo_id, **window).aggregate(t=Sum('sale__total_amount'))['t']
        revenue = agg['revenue'] or Decimal('0')
        margin = revenue - (agg['cost'] or Decimal('0'))
        result.append({
            'id': promo_id, 'name': names.get(promo_id) or fallback.get(promo_id) or 'Promo borrada',
            'sales': row['sales'], 'units': agg['units'] or Decimal('0'), 'discount': row['discount'],
            'sale_total': sale_total or Decimal('0'), 'revenue': revenue, 'margin': margin,
            'margin_pct': (margin / revenue * 100) if revenue else None,
        })
    result.sort(key=lambda r: -r['discount'])
    totals = {'discount': sum((r['discount'] for r in result), Decimal('0')),
              'sales': sum(r['sales'] for r in result)}
    return render(request, 'promotions/results.html', {'rows': result, 'start': start, 'end': end, 'totals': totals})


def _dec(value, default='0'):
    try:
        return Decimal(str(value if value not in (None, '') else default).replace(',', '.'))
    except InvalidOperation:
        return Decimal(default)


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@require_POST
@capability_required('promos.gestionar', redirect_to='promotions:list')
def preview(request):
    """
    §3.3: vista previa en vivo con el motor del servidor: "3 × 7Up 1.5 L ($2.700 c/u) = $8.100 → con la
    promo $5.400, ahorro $2.700".
    """
    data = request.POST
    kind = data.get('promo_type')
    if kind not in TYPES:
        return JsonResponse({'ok': False, 'error': 'Tipo inválido.'}, status=400)
    combo = []
    for i in range(10):
        pid, qty = _int(data.get(f'combo_product_{i}')), _int(data.get(f'combo_qty_{i}'), 1)
        if pid and qty > 0:
            combo.append((pid, qty))
    spec = PromoSpec(
        id=0, name=data.get('name') or 'Promo', type=kind, mode='CHOOSE', all=data.get('scope') == 'all',
        product_ids=frozenset(_int(v) for v in data.getlist('products')),
        category_ids=frozenset(_int(v) for v in data.getlist('categories')),
        excluded_ids=frozenset(_int(v) for v in data.getlist('excluded_products')),
        percent=_dec(data.get('discount_percentage')), qty=2 if kind == 'SECOND_UNIT' else _int(data.get('fixed_qty')),
        pay=_int(data.get('pay_qty')), price=_dec(data.get('fixed_price')), min_total=_dec(data.get('min_total')),
        method_id=_int(data.get('payment_method')) or None, coupon='PREVIEW', combo=tuple(combo),
        cap=_dec(data.get('max_discount')) if data.get('max_discount') else None,
    )
    if kind == 'COMBO':
        products = {p.pk: p for p in Product.objects.filter(pk__in=[pid for pid, _ in combo])}
        items = [(products[pid], qty) for pid, qty in combo if pid in products]
    else:
        product = Product.objects.filter(pk=_int(data.get('preview_product'))).first()
        if product is None:
            if spec.product_ids:
                product = Product.objects.filter(pk__in=spec.product_ids, active=True).order_by('name').first()
            elif spec.category_ids:
                product = Product.objects.filter(category_id__in=spec.category_ids, active=True).exclude(
                    pk__in=spec.excluded_ids).order_by('name').first()
            else:
                product = Product.objects.filter(active=True).exclude(pk__in=spec.excluded_ids).order_by('name').first()
        default_qty = {'FIXED_QTY': spec.qty, 'NXM': spec.qty, 'SECOND_UNIT': 2}.get(kind, 1)
        items = [(product, max(_dec(data.get('preview_qty'), str(default_qty or 1)), Decimal('0.001')))] if product else []
    if not items:
        return JsonResponse({'ok': False, 'error': 'Elegí productos para ver el ejemplo.'})
    if kind == 'CART_TOTAL' and spec.min_total > 0:
        product, _ = items[0]
        if product.price > 0:
            needed = -(-spec.min_total // product.price)
            items = [(product, max(Decimal(needed), items[0][1]))]
    lines = [CartLine(key=i, product_id=p.pk, category_id=p.category_id, fractional=p.is_fractional,
                      qty=Decimal(q), list_price=p.price) for i, (p, q) in enumerate(items)]
    ctx = SaleContext(when=datetime.combine(timezone.localdate(), datetime.min.time().replace(hour=12)),
                      chosen={0: 'x'}, coupons={'PREVIEW'}, customer_group=spec.group,
                      payments=[(spec.method_id, None)] if spec.method_id else [])
    spec = PromoSpec(**{**spec.__dict__, 'start_time': None, 'end_time': None})
    result = price_sale(lines, [spec], ctx, with_available=False)
    gross = sum((line.list_price * line.qty for line in lines), Decimal('0')).quantize(Decimal('0.01'))
    described = ' + '.join(f"{_fmt_qty(q)} × {p.name} (${_fmt(p.price)} c/u)" for p, q in items)
    text = f"Ejemplo: {described} = ${_fmt(gross)} → con la promo ${_fmt(result.total)}, ahorro ${_fmt(result.savings)}"
    if result.savings <= 0:
        text = f"Ejemplo: {described} = ${_fmt(gross)} → con estos datos la promo no ahorra nada todavía."
    return JsonResponse({'ok': True, 'text': text, 'total': str(result.total), 'saving': str(result.savings),
                         'gross': str(gross)})


def _fmt(value):
    text = f"{Decimal(value):,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
    return text[:-3] if text.endswith(',00') else text


def _fmt_qty(qty):
    qty = Decimal(qty)
    return str(int(qty)) if qty == qty.to_integral_value() else str(qty.normalize()).replace('.', ',')


@require_GET
@capability_required('promos.gestionar', redirect_to='promotions:list')
def product_search(request):
    """Buscador del formulario: nombre, SKU (BSA-0015) o código de barras (lector incluido)."""
    q = (request.GET.get('q') or '').strip()
    if len(q) < 2:
        return JsonResponse({'results': []})
    found = Product.objects.filter(Q(name__icontains=q) | Q(sku__iexact=q) | Q(barcode=q)).select_related(
        'category').order_by('-active', 'name')[:15]
    return JsonResponse({'results': [
        {'id': p.pk, 'sku': p.sku or '', 'name': p.name, 'category': p.category.name if p.category else '',
         'price': str(p.price), 'weighed': p.is_fractional, 'active': p.active,
         'exact': p.barcode == q or (p.sku or '').upper() == q.upper()}
        for p in found
    ]})


@require_GET
@capability_required('pos.promo_elegir', redirect_to='sales:pos')
def coupon_check(request):
    """§4.2: el POS valida un cupón antes de cobrar (offline usa la lista que bajó)."""
    from sales.services import coupon_problem
    code = (request.GET.get('code') or '').strip().upper()[:40]
    if not code:
        return JsonResponse({'ok': False, 'error': 'Escribí o escaneá el código del cupón.'})
    promo = Promotion.objects.filter(coupon_code__iexact=code).first()
    customer = Customer.objects.filter(pk=_int(request.GET.get('customer'))).first()
    problem = coupon_problem(promo, code, customer, timezone.localdate())
    if problem:
        return JsonResponse({'ok': False, 'error': problem})
    from .engine import spec_from_model, spec_to_json
    attach_relations([promo])
    return JsonResponse({'ok': True, 'promo': spec_to_json(spec_from_model(promo))})
