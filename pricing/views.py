"""SPEC-34: Productos → Actualizar precios (Dueño y Superadmin; no se delega, §4.3 de SPEC-33)."""
import logging
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.capabilities import is_owner_or_superadmin
from core.decorators import admin_required

from . import bulk

DENIED = "Solo el Dueño y el Superadmin actualizan precios en lote."
logger = logging.getLogger(__name__)


def owner_api_required(view):
    """Acciones (POST y JSON): sin ser Dueño o Superadmin, 403."""
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_owner_or_superadmin(request.user):
            if request.headers.get('Accept', '').startswith('application/json') or request.path.endswith('/buscar/'):
                return JsonResponse({'ok': False, 'error': DENIED}, status=403)
            return HttpResponseForbidden(DENIED)
        return view(request, *args, **kwargs)
    return wrapped


def _form_context(request, data=None):
    from products.models import Category, Product
    from suppliers.models import Supplier

    data = data or {}
    picked_ids = [int(i) for i in data.get('products', []) if str(i).isdigit()]
    return {
        'categories': Category.objects.annotate(
            active_count=Count('products', filter=Q(products__active=True))).order_by('name'),
        'suppliers': Supplier.objects.order_by('name'),
        'picked': Product.objects.filter(pk__in=picked_ids, active=True).select_related('category'),
        'targets': bulk.TARGETS.items(), 'roundings': bulk.ROUNDINGS.items(), 'directions': bulk.DIRECTIONS.items(),
        'data': {
            'categories': [str(c) for c in data.get('categories', [])],
            'supplier': data.get('supplier', ''),
            'percent': data.get('percent', ''),
            'target': data.get('target', 'venta'),
            'rounding': data.get('rounding', 'centavos'),
            'direction': data.get('direction', 'arriba'),
            'reason': data.get('reason', ''),
        },
    }


def _post_data(post):
    return {
        'categories': post.getlist('categories'), 'products': post.getlist('products'),
        'supplier': post.get('supplier', ''), 'percent': post.get('percent', ''),
        'target': post.get('target', 'venta'), 'rounding': post.get('rounding', 'centavos'),
        'direction': post.get('direction', 'arriba'), 'reason': (post.get('reason') or '').strip(),
    }


@admin_required
def price_update(request):
    return render(request, 'pricing/price_update.html', _form_context(request))


@require_GET
@owner_api_required
def product_search(request):
    """Buscador del paso 1: nombre, SKU (BSA-0015) o código de barras (lector incluido)."""
    from products.models import Product

    q = (request.GET.get('q') or '').strip()
    if len(q) < 2:
        return JsonResponse({'results': []})
    found = Product.objects.filter(Q(name__icontains=q) | Q(sku__iexact=q) | Q(sku__icontains=q) | Q(barcode=q),
                                   active=True).select_related('category').order_by('name')[:15]
    return JsonResponse({'results': [
        {'id': p.pk, 'sku': p.sku or '', 'name': p.name, 'category': p.category.name if p.category else '',
         'price': str(p.price), 'exact': (p.barcode == q or (p.sku or '').upper() == q.upper())}
        for p in found
    ]})


def _render_preview(request, payload, token, *, percents=None, removed=(), reason=None, status=200):
    products = bulk.token_products(payload)
    general = bulk.parse_percent(payload['g'])
    rows = bulk.build_rows(products, general=general, target=payload['t'], rounding=payload['r'],
                           direction=payload['d'], percents=percents or {})
    removed = set(removed)
    for row in rows:
        row['removed'] = row['product'].pk in removed
    active_rows = [r for r in rows if not r['removed']]
    return render(request, 'pricing/price_preview.html', {
        'token': token, 'rows': rows, 'summary': bulk.summarize(active_rows, payload['t']),
        'general': general, 'target': payload['t'], 'target_label': bulk.TARGETS[payload['t']],
        'rounding': payload['r'], 'rounding_label': bulk.ROUNDINGS[payload['r']],
        'direction': payload['d'], 'direction_label': bulk.DIRECTIONS[payload['d']],
        'reason': payload['reason'] if reason is None else reason,
        'touches_price': payload['t'] in ('venta', 'ambos'),
    }, status=status)


@require_POST
@owner_api_required
def price_preview(request):
    data = _post_data(request.POST)
    try:
        products = bulk.select_products(categories=data['categories'], supplier=data['supplier'],
                                        products=data['products'])
        if not products:
            raise bulk.PriceUpdateError("La selección no tiene productos activos.")
        general = bulk.parse_percent(data['percent'])
        if not data['reason']:
            raise bulk.PriceUpdateError("El motivo es obligatorio: queda en el historial de precios de cada producto.")
        filters = {'categories': [int(c) for c in data['categories']], 'supplier': data['supplier'] or None,
                   'products': [int(p) for p in data['products']]}
        token = bulk.make_token(products=products, general_percent=general, target=data['target'],
                                rounding=data['rounding'], direction=data['direction'], filters=filters,
                                reason=data['reason'])
    except bulk.PriceUpdateError as error:
        messages.error(request, str(error))
        return render(request, 'pricing/price_update.html', _form_context(request, data), status=400)
    return _render_preview(request, bulk.read_token(token), token)


@require_POST
@owner_api_required
def preview_export(request):
    try:
        payload = bulk.read_token(request.POST.get('token'))
        percents, removed = bulk.parse_row_inputs(request.POST, payload)
        rows = bulk.build_rows(bulk.token_products(payload), general=bulk.parse_percent(payload['g']),
                               target=payload['t'], rounding=payload['r'], direction=payload['d'],
                               percents=percents, removed=removed)
        return bulk.export_response(rows, title=f"Vista previa: {bulk.TARGETS[payload['t']]} {payload['g']} % — {payload['reason']}",
                                    filename='Vista_previa_precios', fmt=request.POST.get('format'))
    except bulk.PriceUpdateError as error:
        messages.error(request, str(error))
        return redirect('products:price_update')


def _valid_percent(value):
    try:
        bulk.parse_percent(value)
    except bulk.PriceUpdateError:
        return False
    return True


@require_POST
@owner_api_required
def price_apply(request):
    token = request.POST.get('token')
    reason = (request.POST.get('reason') or '').strip()
    try:
        payload = bulk.read_token(token)
    except bulk.PriceUpdateError as error:
        messages.error(request, str(error))
        return redirect('products:price_update')
    percents, removed = bulk.parse_row_inputs(request.POST, payload)
    try:
        batch, created = bulk.apply_batch(user=request.user, token=token, percents=percents, removed=removed,
                                          reason=reason)
    except bulk.StalePrices as error:
        messages.error(request, str(error))
        return redirect('products:price_update')
    except bulk.PriceUpdateError as error:
        messages.error(request, f"No se aplicó ningún cambio: {error}")
        # Los % inválidos se descartan para volver a mostrar la vista previa (si no, falla de nuevo)
        percents = {pk: value for pk, value in percents.items() if _valid_percent(value)}
        return _render_preview(request, payload, token, percents=percents, removed=removed, reason=reason, status=400)
    except PermissionDenied:
        return HttpResponseForbidden(DENIED)
    except Exception:
        # Todo o nada: la transacción ya se revirtió entera
        logger.exception("Error inesperado al aplicar un lote de precios")
        messages.error(request, "Error inesperado: no se aplicó ningún cambio de precio. Quedó registrado para revisión.")
        return redirect('products:price_update')
    if created:
        count = batch.items.count()
        messages.success(request, f"{count} precio{'s' if count != 1 else ''} actualizado{'s' if count != 1 else ''} · Lote #{batch.pk}")
    else:
        messages.info(request, f"Este lote ya fue aplicado (Lote #{batch.pk}). No se cambió nada de nuevo.")
    return redirect('products:price_batch_detail', pk=batch.pk)


@admin_required
def batch_list(request):
    from products.models import PriceUpdateBatch
    from core.dates import paginate

    batches = PriceUpdateBatch.objects.select_related('created_by', 'reverted_by').annotate(item_count=Count('items'))
    page_obj, query_string = paginate(request, batches)
    return render(request, 'pricing/batch_list.html', {
        'batches': page_obj.object_list, 'page_obj': page_obj, 'query_string': query_string,
    })


@admin_required
def batch_detail(request, pk):
    from products.models import PriceUpdateBatch

    batch = get_object_or_404(PriceUpdateBatch.objects.select_related('created_by', 'reverted_by'), pk=pk)
    rows = bulk.item_rows(batch)
    conflicts = [] if batch.reverted_at else bulk.revert_conflicts(batch)
    labels_url = reverse('products:export_labels') + '?' + '&'.join(f"products={r['product'].pk}" for r in rows)
    return render(request, 'pricing/batch_detail.html', {
        'batch': batch, 'rows': rows, 'conflicts': conflicts, 'labels_url': labels_url,
        'target_label': bulk.TARGETS.get(batch.target, batch.target),
        'rounding_label': bulk.ROUNDINGS.get(batch.rounding, batch.rounding),
        'direction_label': bulk.DIRECTIONS.get(batch.rounding_direction, batch.rounding_direction),
    })


@admin_required
def batch_export(request, pk):
    from products.models import PriceUpdateBatch

    batch = get_object_or_404(PriceUpdateBatch, pk=pk)
    try:
        return bulk.export_response(bulk.item_rows(batch), title=f"Lote #{batch.pk} — {batch.reason}",
                                    filename=f"Lote_precios_{batch.pk}", fmt=request.GET.get('format'))
    except bulk.PriceUpdateError as error:
        messages.error(request, str(error))
        return redirect('products:price_batch_detail', pk=pk)


@require_POST
@owner_api_required
def batch_revert(request, pk):
    from products.models import PriceUpdateBatch

    batch = get_object_or_404(PriceUpdateBatch, pk=pk)
    try:
        bulk.revert_batch(batch=batch, user=request.user)
        messages.success(request, f"Lote #{batch.pk} deshecho: los precios volvieron a los valores anteriores.")
    except bulk.PriceUpdateError as error:
        messages.error(request, str(error))
    return redirect('products:price_batch_detail', pk=pk)
