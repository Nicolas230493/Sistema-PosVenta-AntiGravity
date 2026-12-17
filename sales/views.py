from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.db import models, transaction
from django.http import Http404, HttpResponse, FileResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from products.models import Product, PriceList, ProductPrice, InventoryMovement
from customers.models import Customer, CurrentAccount
from customers.phones import whatsapp_number
from finance.models import CashSession, PaymentMethod
from core.access import action_required, allows
from core.capabilities import capability_required, has_cap, is_owner_or_superadmin, user_capabilities, POS_CAPABILITIES
from pricing.offline import FLAG_LEGACY, make_catalog_stamp, offline_review
from core.decorators import cash_session_required, es_arqueo_ciego, manager_required
from .models import Sale, SaleDetail, SaleReturn, SaleReturnDetail, Promotion
from .services import (
    SaleError, create_sale, DEFAULT_CUSTOMER_DNI, cancel_sale, complete_reservation,
    sale_current_account_amount, load_active_promotions, process_return,
    can_override_prices, cashier_max_discount_percent,
)
from django.conf import settings
from django.middleware.csrf import get_token
from django.templatetags.static import static
from django.urls import reverse
from core.models import ActivityLog, ConfiguracionSistema
from diagnostics.capture import record_exception, record_process_error
from diagnostics.models import ErrorEvent
from django.utils import timezone
from django.utils.dateparse import parse_date
from datetime import timedelta
from core.dates import day_start, paginate

from .utils import generate_sale_pdf, generate_thermal_ticket, generate_total_sales_report
import json
import logging
from decimal import Decimal, InvalidOperation

logger = logging.getLogger(__name__)

SYNC_BATCH_LIMIT = 200
# SPEC-POS-UX-27 §27.3.4: filtro rápido "Más vendidos" del POS
TOP_SELLERS_LIMIT = 24
TOP_SELLERS_DAYS = 30
RECEIPT_GRANT_SECONDS = 120


def _visible_sales(user):
    sales = Sale.objects.all()
    if not allows(user, 'view_other_sales'):
        sales = sales.filter(user=user)
    return sales


def _grant_receipt(request, sale):
    now = int(timezone.now().timestamp())
    grants = {
        key: value for key, value in request.session.get('fresh_receipts', {}).items()
        if value['expires'] >= now
    }
    grants[str(sale.pk)] = {
        'cash_session': sale.cash_session_id, 'expires': now + RECEIPT_GRANT_SECONDS,
    }
    request.session['fresh_receipts'] = dict(list(grants.items())[-20:])


def _protected_receipt(sale, active_cash_id):
    return active_cash_id is not None and (
        sale.cash_session_id == active_cash_id
        or any(payment.cash_session_id == active_cash_id for payment in sale.payments.all())
    )


def _can_show_receipt(request, sale, active_cash_id, blind, can_view_other_sales):
    if not blind:
        return True
    if not _protected_receipt(sale, active_cash_id) and can_view_other_sales:
        return True
    grant = request.session.get('fresh_receipts', {}).get(str(sale.pk), {})
    return (
        sale.cash_session_id is not None and sale.cash_session_id == active_cash_id
        and grant.get('cash_session') == active_cash_id
        and grant.get('expires', 0) >= int(timezone.now().timestamp())
    )


def _receipt_sale(request, pk):
    sale = get_object_or_404(_visible_sales(request.user).select_related('customer', 'user'), pk=pk)
    blind = es_arqueo_ciego(request.user)
    active = CashSession.get_active() if blind else None
    if not _can_show_receipt(
        request, sale, active.pk if active else None, blind,
        allows(request.user, 'view_other_sales'),
    ):
        raise Http404
    ActivityLog.objects.create(
        user=request.user, action=f'Consulta de comprobante #{sale.pk}',
        module='Ventas', details=request.resolver_match.url_name,
    )
    return sale


def top_seller_ranks(limit=TOP_SELLERS_LIMIT, days=TOP_SELLERS_DAYS):
    """
    {product_id: puesto} de los productos vendidos en más tickets en los últimos `days` días.
    Se cuenta en cuántas ventas aparece cada producto (no la cantidad): kilos y unidades no se suman.
    """
    since = timezone.now() - timedelta(days=days)
    rows = (SaleDetail.objects
            .filter(sale__status=Sale.STATUS_COMPLETED, sale__fecha_hora__gte=since, product__active=True)
            .values('product_id')
            .annotate(tickets=models.Count('sale', distinct=True))
            .order_by('-tickets', 'product_id')[:limit])
    return {row['product_id']: rank for rank, row in enumerate(rows, start=1)}


@never_cache
@action_required('reprint_receipt')
def export_sale_pdf(request, pk):
    sale = _receipt_sale(request, pk)
    response = HttpResponse(content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename=Venta_{sale.id}.pdf'
    generate_sale_pdf(response, sale)
    return response

@never_cache
@action_required('reprint_receipt')
def export_thermal_ticket(request, pk):
    sale = _receipt_sale(request, pk)
    buffer = generate_thermal_ticket(sale)
    return FileResponse(buffer, as_attachment=False, filename=f"Ticket_{sale.id}.pdf")

@manager_required
def export_consolidated_report(request):
    # Auditoría 12-11 §9: con arqueo ciego, el listado de todas las ventas con su medio de pago
    # permitiría reconstruir el efectivo esperado del turno
    if es_arqueo_ciego(request.user):
        messages.error(request, "Arqueo ciego: el reporte consolidado de ventas solo lo descarga el Administrador.")
        return redirect('sales:sale_list')
    sales = Sale.objects.select_related('user').order_by('-fecha_hora')
    buffer = generate_total_sales_report(sales)
    return FileResponse(buffer, as_attachment=True, filename="Reporte_Ventas_ImpulsoSmart.pdf")

@capability_required('pos.vender')
@cash_session_required
def pos_view(request):
    # SPEC-POS-03: el turno activo se determina solo por estado, nunca por fecha.
    # SPEC-POS-UX-27 §27.1: @cash_session_required ya garantizó que hay una caja abierta.
    active_session = request.cash_session

    if request.method == 'POST':
        is_ajax = request.headers.get('X-POS-Ajax') == '1'
        try:
            sale, created = create_sale(
                user=request.user,
                cart=request.POST.get('cart_data'),
                customer_id=request.POST.get('customer_id'),
                payment_method_id=request.POST.get('payment_method'),
                payments=request.POST.get('payments_data'),
                status=request.POST.get('sale_status') or Sale.STATUS_COMPLETED,
                price_list_id=request.POST.get('price_list'),
                discount_amount=request.POST.get('discount_amount'),
                surcharge_amount=request.POST.get('surcharge_amount'),
                points_redeemed=request.POST.get('points_redeemed'),
                client_uuid=request.POST.get('client_uuid'),
                chosen_promos=request.POST.get('chosen_promos'),
                coupon_code=request.POST.get('coupon_code'),
                removed_promos=request.POST.get('removed_promos'),
            )
            if sale.user_id == request.user.pk and sale.status == Sale.STATUS_COMPLETED:
                if created:
                    _grant_receipt(request, sale)
                if not is_ajax:
                    request.session['last_sale_id'] = sale.id
            # SPEC-FIX-25 BUG-06: el POS por AJAX no recarga la página; un mensaje flash
            # quedaría en la sesión y aparecería después en otra pantalla.
            if is_ajax:
                return JsonResponse({'ok': True, 'sale_id': sale.id, 'created': created})
            if created and sale.status == Sale.STATUS_RESERVED:
                messages.success(request, f"Pedido #{sale.id} registrado. Seña: ${sale.amount_paid} — Saldo pendiente: ${sale.balance_due}.")
            elif created:
                methods = ' + '.join(p.payment_method.name for p in sale.payments.select_related('payment_method'))
                messages.success(request, f"Venta #{sale.id} registrada ({methods or 'sin cobro'}).")
            else:
                messages.info(request, f"Venta #{sale.id} ya estaba registrada.")
        except SaleError as e:
            if is_ajax:
                return JsonResponse({'ok': False, 'error': str(e)}, status=400)
            messages.error(request, f"Error al procesar venta: {e}")
        return redirect('sales:pos')

    return _pos_page(request, active_session)


@never_cache
@action_required('sell')
def offline_shell(request):
    if not settings.SECURE_OFFLINE_ENABLED:
        raise Http404
    from .offline import terminal_for
    terminal = terminal_for(request)
    if not terminal or terminal.revoked_at:
        raise Http404
    # Sin request: la pantalla offline no lleva usuario, clientes ni turno. El nonce de la CSP se pasa
    # aparte; sin él el navegador bloquea los scripts de la copia guardada.
    from django.middleware.csp import get_nonce
    response = _pos_page(None, None, csp_nonce=str(get_nonce(request)))
    response['X-POS-Redacted-Shell'] = '1'
    return response


def _pos_page(request, active_session, csp_nonce=None):
    products = list(Product.objects.filter(active=True).select_related('category').order_by('name'))
    ranks = top_seller_ranks()
    for product in products:
        product.top_rank = ranks.get(product.id)
    customers = Customer.objects.select_related('price_list') if request else []
    payment_methods = PaymentMethod.objects.filter(active=True)
    price_lists = PriceList.objects.filter(active=True)
    default_customer = Customer.objects.filter(dni_cuit=DEFAULT_CUSTOMER_DNI).first() if request else None
    last_sale_id = request.session.pop('last_sale_id', None) if request else None
    has_messages = bool(request and messages.get_messages(request))

    today = timezone.localdate()
    # SPEC-37: todas las promos vigentes hoy (automáticas y para elegir); la hora y el resto se evalúan en el POS
    from .promotions.engine import spec_from_model, spec_to_json
    promos_data = [spec_to_json(spec_from_model(p)) for p in load_active_promotions(today)]

    product_prices = {}
    for pp in ProductPrice.objects.filter(price_list__active=True):
        product_prices.setdefault(pp.product_id, {})[pp.price_list_id] = str(pp.price)

    response = render(request, 'sales/pos.html', {
        'products': products,
        'customers': customers,
        'payment_methods': payment_methods,
        'price_lists': price_lists,
        'default_customer': default_customer,
        'last_sale_id': last_sale_id,
        'active_session': active_session,
        'session_from_previous_day': bool(active_session and timezone.localtime(active_session.start_date).date() < today),
        'secure_offline': settings.SECURE_OFFLINE_ENABLED,
        'offline_shell': request is None,
        'offline_operator_id': request.user.pk if request else None,
        'offline_cash_id': active_session.pk if active_session else None,
        'config': ConfiguracionSistema.get_config(),
        # Auditoría 12-11 §1: el Cajero no elige lista de precios y tiene tope de descuento manual
        'can_override_prices': bool(request and can_override_prices(request.user)),
        'max_discount_percent': cashier_max_discount_percent(),
        # SPEC-33 §5.9: funciones del POS del usuario (sin request, la copia offline aplica las guardadas)
        'pos_can': {code.split('.', 1)[1]: (request is None or has_cap(request.user, code)) for code in POS_CAPABILITIES},
        'capabilities_json': json.dumps(user_capabilities(request.user) if request else None),
        # '<' escapado: los nombres de promociones no pueden cerrar el <script> donde se vuelcan
        'product_prices_json': json.dumps(product_prices).replace('<', '\\u003c'),
        'promotions_json': json.dumps(promos_data).replace('<', '\\u003c'),
        **({'csp_nonce': csp_nonce} if csp_nonce else {}),
    })
    # Las respuestas con mensajes o ticket pendiente no deben quedar en la caché offline
    if last_sale_id or has_messages or settings.SECURE_OFFLINE_ENABLED:
        response['X-POS-No-Cache'] = '1'
    if settings.SECURE_OFFLINE_ENABLED:
        from django.utils.cache import add_never_cache_headers
        add_never_cache_headers(response)
    return response


DEVICE_ID_RE = __import__('re').compile(r'^[A-Za-z0-9-]{8,64}$')


@action_required('sync_offline')
@require_POST
def device_status(request):
    """SPEC-PROD-30 §30.3.1: el equipo informa cuántas ventas offline tiene en cola (device-report.js)."""
    if settings.SECURE_OFFLINE_ENABLED:
        return JsonResponse({'ok': False, 'code': 'LEGACY_DEVICE_DISABLED'}, status=410)
    from finance.models import PosDevice

    try:
        payload = json.loads(request.body or b'{}')
        device_id = str(payload.get('device_id', ''))
        pending = int(payload.get('pending', 0))
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({'ok': False, 'error': 'Datos inválidos.'}, status=400)
    if not DEVICE_ID_RE.match(device_id) or not (0 <= pending <= 100000):
        return JsonResponse({'ok': False, 'error': 'Datos inválidos.'}, status=400)
    now = timezone.now()
    previous = PosDevice.objects.filter(device_id=device_id).values('pending_sales', 'pending_since',
                                                                     'reminder_requested_at').first() or {}
    # SPEC-38: desde cuándo tiene pendientes; el aviso del Centro se muestra hasta que sincroniza
    if pending:
        pending_since = previous.get('pending_since') if previous.get('pending_sales') else now
        reminder = previous.get('reminder_requested_at')
    else:
        pending_since = reminder = None
    PosDevice.objects.update_or_create(device_id=device_id, defaults={
        'pending_sales': pending,
        'user': request.user,
        'label': str(payload.get('label', ''))[:80],
        'last_seen': now,
        'pending_since': pending_since or (now if pending else None),
        'reminder_requested_at': reminder,
    })
    return JsonResponse({'ok': True, 'sync_reminder': bool(pending and reminder)})


@action_required('sell')
def pos_catalog(request):
    """
    Catálogo JSON para la copia local (IndexedDB) del POS offline.
    Incluye un token CSRF vigente: si el POS se abrió desde la copia en caché (con el token de
    una sesión anterior), pos-offline.js lo reemplaza antes de enviar ventas o sincronizar.
    """
    products = [
        {
            'id': p.id,
            'name': p.name,
            'sku': p.sku,
            'barcode': p.barcode or '',
            'unit': p.unit,
            'price': str(p.price),
            'stock': str(p.stock),
            'category_id': p.category_id,
        }
        for p in Product.objects.filter(active=True).order_by('name')
    ]
    synced_at = timezone.now()
    response = JsonResponse({
        'generated_at': synced_at.isoformat(),
        'csrf_token': get_token(request),
        # SPEC-33 §5.9: el POS offline oculta botones con estos permisos; la autoridad es el servidor
        'capabilities': user_capabilities(request.user),
        # SPEC-35 §3.1: hora del servidor en que se bajó el catálogo, firmada (la cola la manda con cada venta)
        'catalog_synced_at': synced_at.isoformat(),
        'catalog_stamp': make_catalog_stamp(request.user, synced_at),
        'products': products,
    })
    response['Cache-Control'] = 'no-store'
    return response


def _offline_valuation(entry):
    """
    SPEC-35 §3.1: la cola nueva manda la hora del equipo, el sello del catálogo (firmado por el
    servidor) y el total mostrado. Un payload viejo sin esos campos se procesa como antes (LEGACY).
    """
    if not any(entry.get(key) for key in ('catalog_stamp', 'catalog_synced_at', 'total_shown')):
        return {'legacy': True}
    return {
        'client_time': entry.get('client_created_at') or entry.get('created_at'),
        'catalog_stamp': entry.get('catalog_stamp'),
        'total_shown': entry.get('total_shown'),
    }


@action_required('sync_offline')
@require_POST
def sync_sales(request):
    """
    SPEC-SYNC-05 §6.2: recibe el lote de ventas guardadas offline.
    Idempotente por client_uuid. SPEC-SEC-QA-19 §19.3: cada venta va en su propio savepoint;
    si una falla se revierte entera y el resto del lote se confirma igual.
    """
    if settings.SECURE_OFFLINE_ENABLED:
        return JsonResponse({'code': 'LEGACY_CONTEXT_MISSING'}, status=409)
    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'JSON inválido.'}, status=400)

    batch = payload.get('sales') if isinstance(payload, dict) else None
    if not isinstance(batch, list):
        return JsonResponse({'error': "Se esperaba la clave 'sales' con una lista."}, status=400)
    if len(batch) > SYNC_BATCH_LIMIT:
        return JsonResponse({'error': f'Máximo {SYNC_BATCH_LIMIT} ventas por lote.'}, status=400)

    results = []
    for entry in batch:
        if not isinstance(entry, dict):
            results.append({'client_uuid': None, 'status': 'error', 'error': 'Formato de venta inválido.'})
            continue
        client_uuid = entry.get('client_uuid')
        if not client_uuid:
            results.append({'client_uuid': None, 'status': 'error', 'error': 'Falta client_uuid.'})
            continue
        try:
            with transaction.atomic():
                sale, created = create_sale(
                    user=request.user,
                    cart=entry.get('items') or entry.get('cart'),  # SPEC-PWA-11: 'items' (cola nueva) o 'cart'
                    customer_id=entry.get('customer_id'),
                    payment_method_id=entry.get('payment_method_id') or entry.get('payment_method'),
                    payments=entry.get('payments'),
                    status=entry.get('status') or Sale.STATUS_COMPLETED,
                    price_list_id=entry.get('price_list'),
                    discount_amount=entry.get('discount_amount'),
                    surcharge_amount=entry.get('surcharge_amount'),
                    points_redeemed=entry.get('points_redeemed'),
                    client_uuid=client_uuid,
                    client_created_at=entry.get('client_created_at') or entry.get('created_at'),
                    chosen_promos=entry.get('chosen_promos'),
                    coupon_code=entry.get('coupon_code'),
                    removed_promos=entry.get('removed_promos'),
                    offline=True,
                    valuation=_offline_valuation(entry),
                )
            results.append({
                'client_uuid': client_uuid,
                'status': 'created' if created else 'duplicate',
                'sale_id': sale.id,
            })
            if created:
                # SPEC-38 §3.3: ventas marcadas para revisión (SPEC-34/35/37), agrupadas por marca
                for flag in sale.offline_flags or []:
                    flag_code = flag.get('code') if isinstance(flag, dict) else str(flag)
                    record_process_error(ErrorEvent.CAT_SYNC, f"Venta offline marcada para revisión: {flag_code}",
                                         key=f"marca:{flag_code}", severity=ErrorEvent.SEV_INFO, request=request)
        except SaleError as e:
            results.append({'client_uuid': client_uuid, 'status': 'error', 'error': str(e)})
            record_process_error(ErrorEvent.CAT_SYNC, f"Venta offline rechazada: {e}", key=f"rechazo:{str(e)[:60]}",
                                 request=request)
        except Exception as exc:
            # Un fallo inesperado no corta el lote: la venta queda en la cola del equipo para reintentar
            logger.exception("Sincronización offline: error inesperado en la venta %s", client_uuid)
            record_exception(exc, request=request, category=ErrorEvent.CAT_SYNC)
            results.append({'client_uuid': client_uuid, 'status': 'error',
                            'error': 'Error inesperado del servidor al registrar la venta.'})

    return JsonResponse({'results': results})


def service_worker(request):
    """
    SPEC-PWA-11 §11.1: Service Worker servido desde la raíz (/sw.js) con alcance '/'.
    Es público (no contiene datos) para que el navegador pueda buscar actualizaciones
    aunque la sesión haya expirado. /pos/sw.js sigue respondiendo para instalaciones previas.
    """
    sw_path = settings.BASE_DIR / 'static' / 'js' / 'pos-sw.js'
    script = sw_path.read_text(encoding='utf-8')
    if settings.SECURE_OFFLINE_ENABLED:
        script = script.replace('const SECURE_OFFLINE = false;', 'const SECURE_OFFLINE = true;', 1)
    if settings.DEBUG:
        # Sin hash en los estáticos: los archivos propios van network-first para ver cambios al instante
        script = script.replace('const DEV_MODE = false;', 'const DEV_MODE = true;', 1)
    response = HttpResponse(script, content_type='application/javascript')
    response['Cache-Control'] = 'no-cache'
    response['Service-Worker-Allowed'] = '/'
    return response


def web_manifest(request):
    """SPEC-PWA-11 §11.1: manifiesto de la PWA en /manifest.json (instalable, abre directo en el POS)."""
    config = ConfiguracionSistema.get_config()
    # Marca primero y después el negocio (pedido 04-11)
    negocio = (config.nombre_empresa or '').strip()
    name = f'Impulso Smart - {negocio}' if negocio and negocio != 'Impulso Smart' else 'Impulso Smart POS'
    manifest = {
        'name': name,
        'short_name': 'Impulso Smart',
        'description': 'Punto de venta con operación sin conexión',
        'start_url': reverse('sales:pos'),
        'scope': '/',
        'display': 'standalone',
        'orientation': 'any',
        # SPEC-UX-18: base oscura de la Propuesta C
        'background_color': '#0f172a',
        'theme_color': '#0f172a',
        'lang': 'es',
        'icons': [{
            'src': static('img/pos-icon.svg'),
            'sizes': 'any',
            'type': 'image/svg+xml',
            'purpose': 'any',
        }],
    }
    response = JsonResponse(manifest, json_dumps_params={'ensure_ascii': False})
    response['Content-Type'] = 'application/manifest+json'
    response['Cache-Control'] = 'no-cache'
    response['Service-Worker-Allowed'] = '/'
    return response

def receipt_promotions(sale):
    """
    SPEC-37 §4.3: renglones a precio de lista (subtotal + sus promos) y las promos por nombre. Las ventas
    anteriores a la SPEC-37 no tienen el detalle por promo: se muestran como antes ("Promociones").
    """
    from decimal import ROUND_HALF_UP, Decimal
    from django.db.models import Sum
    details = list(sale.details.select_related('product').annotate(promo_amount=Sum('promotion_lines__amount')))
    uses = list(sale.promotion_uses.all())
    if not uses:
        return details, [], None, None
    for d in details:
        d.gross = d.subtotal + (d.promo_amount or 0)
        d.gross_unit = (d.gross / d.quantity).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if d.quantity else d.price
    gross = sum((d.gross for d in details), 0)
    saved = sum((u.amount for u in uses), 0) + sale.discount_amount
    return details, uses, gross, saved


@never_cache
@action_required('reprint_receipt')
def ticket_escpos(request, pk):
    """SPEC-POS-08 §8.3: ticket HTML para impresora térmica 58/80mm con impresión automática."""
    sale = _receipt_sale(request, pk)
    # SPEC-OPS-14 §14.2: ?width=58 (también se acepta el parámetro corto ?w=58)
    width = '58' if (request.GET.get('width') or request.GET.get('w')) == '58' else '80'
    details, promo_uses, gross, saved = receipt_promotions(sale)
    return render(request, 'sales/ticket_escpos.html', {
        'sale': sale,
        'details': details,
        # SPEC-37 §4.3: cada promo por nombre con su importe y "Ahorraste $X"
        'promo_uses': promo_uses, 'gross': gross, 'saved': saved,
        'payments': sale.payments.select_related('payment_method'),
        'width': width,
        'autoprint': request.GET.get('print', '1') != '0',
    })


@capability_required('pos.pedido_sena')
def reservation_list(request):
    """SPEC-POS-08 §8.2: pedidos / apartados con seña pendientes de entrega."""
    reservations = _visible_sales(request.user).filter(status=Sale.STATUS_RESERVED).select_related(
        'customer', 'user'
    ).prefetch_related('payments__payment_method', 'details__product').order_by('fecha_hora')
    return render(request, 'sales/reservation_list.html', {
        'reservations': reservations,
        'payment_methods': PaymentMethod.objects.filter(active=True),
    })


@capability_required('pos.pedido_sena')
@require_POST
def reservation_complete(request, pk):
    sale = get_object_or_404(_visible_sales(request.user), pk=pk)
    try:
        payments = request.POST.get('payments_data')
        if not payments:
            payments = [{
                'method_id': request.POST.get('payment_method'),
                'amount': request.POST.get('amount'),
                'reference': request.POST.get('reference', ''),
            }]
        complete_reservation(sale=sale, user=request.user, payments=payments)
        messages.success(request, f"Pedido #{sale.id} cobrado y entregado.")
    except SaleError as e:
        messages.error(request, f"No se pudo completar el pedido: {e}")
    return redirect('sales:reservation_list')


@capability_required('ventas.historial')
def sale_list(request):
    # SPEC-FIX-25 R1: paginado de a 50 y filtro opcional por fechas (?desde=AAAA-MM-DD&hasta=AAAA-MM-DD)
    sales = _visible_sales(request.user).select_related('user', 'customer', 'payment_method', 'cash_session').prefetch_related('payments__payment_method').order_by('-fecha_hora')
    try:
        desde = parse_date(request.GET.get('desde') or '')
        hasta = parse_date(request.GET.get('hasta') or '')
    except ValueError:  # formato válido pero fecha inexistente (2026-02-31)
        desde = hasta = None
    if desde:
        sales = sales.filter(fecha_hora__gte=day_start(desde))
    if hasta:
        sales = sales.filter(fecha_hora__lt=day_start(hasta + timedelta(days=1)))
    # SPEC-35 §3.5: marcas de ventas offline revalorizadas, solo para el Dueño y el Superadmin
    show_offline = is_owner_or_superadmin(request.user)
    offline_filter = show_offline and request.GET.get('offline') == 'revisar'
    if offline_filter:
        sales = sales.exclude(offline_flags=[]).exclude(offline_flags=[FLAG_LEGACY])
    sale_id = (request.GET.get('venta') or '').strip()
    if sale_id.isdigit():  # enlace "Venta #N" del Dashboard
        sales = sales.filter(pk=int(sale_id))
    page_obj, query_string = paginate(request, sales)
    blind = es_arqueo_ciego(request.user)
    active = CashSession.get_active() if blind else None
    active_id = active.pk if active else None
    can_view_other_sales = allows(request.user, 'view_other_sales')
    for sale in page_obj.object_list:
        sale.can_show_receipt = _can_show_receipt(request, sale, active_id, blind, can_view_other_sales)
        sale.mask_amounts = blind and (not can_view_other_sales or _protected_receipt(sale, active_id))
        sale.offline_review = offline_review(sale) if show_offline else None
    return render(request, 'sales/sale_list.html', {
        # Auditoría 12-11 §9: el reporte consolidado respeta el arqueo ciego también para el Encargado
        'can_export_sales': allows(request.user, 'export_sales') and not es_arqueo_ciego(request.user),
        'can_cancel': has_cap(request.user, 'ventas.anular'),
        'offline_filter': offline_filter,
        'can_return': has_cap(request.user, 'ventas.devolver'),
        'sales': page_obj.object_list,
        'page_obj': page_obj,
        'query_string': query_string,
        'desde': desde,
        'hasta': hasta,
    })

@never_cache
@action_required('reprint_receipt')
def whatsapp_ticket(request, pk):
    sale = _receipt_sale(request, pk)
    phone = whatsapp_number(sale.customer.phone) if sale.customer else ''
    if not phone:
        messages.error(request, "El cliente no tiene un teléfono válido (código de área + número).")
        return redirect('sales:sale_list')
    
    resumen = f"*Ticket Digital - Impulso Smart*\n"
    resumen += f"Venta #{sale.id} - {sale.fecha_hora.strftime('%d/%m/%Y')}\n"
    resumen += f"--------------------------\n"
    for item in sale.details.all():
        resumen += f"{item.product.name} x{item.quantity}: ${item.subtotal}\n"
    
    if sale.discount_amount > 0: resumen += f"Descuento: -${sale.discount_amount}\n"
    if sale.points_discount > 0: resumen += f"Canje Puntos: -${sale.points_discount}\n"
    
    resumen += f"--------------------------\n"
    resumen += f"*TOTAL: ${sale.total_amount}*\n"
    resumen += f"Gracias por su compra!"
    
    import urllib.parse
    link = f"https://wa.me/{phone}?text={urllib.parse.quote(resumen)}"
    return redirect(link)

@capability_required('ventas.devolver')
def sale_return(request, pk):
    # SPEC-33: si se le delega al Cajero, solo devuelve sus propias ventas (las que ve en el historial)
    sale = get_object_or_404(_visible_sales(request.user), pk=pk)
    if sale.is_cancelled:
        messages.error(request, "No se pueden realizar devoluciones de una venta anulada.")
        return redirect('sales:sale_list')
    if sale.status == Sale.STATUS_RESERVED:
        messages.error(request, "Un pedido con seña pendiente no admite devoluciones: anúlelo o complételo primero.")
        return redirect('sales:sale_list')

    if request.method == 'POST':
        quantities = {d.id: request.POST.get(f'qty_{d.id}') for d in sale.details.all()}
        try:
            sale_return = process_return(sale=sale, user=request.user, quantities=quantities,
                                         reason=(request.POST.get('reason') or '').strip())
        except SaleError as e:
            messages.error(request, f"Error al procesar devolución: {e}")
        except Exception:
            logger.exception("Error inesperado en la devolución de la venta #%s", sale.pk)
            messages.error(request, "Error inesperado al procesar la devolución. Quedó registrado para revisión.")
        else:
            parts = [f"{label} ${amount}" for label, amount in (
                ('en efectivo', sale_return.refund_cash), ('por medio digital', sale_return.refund_digital),
                ('por otro medio', sale_return.refund_other),
                ('descontados de la cuenta corriente', sale_return.refund_current_account)) if amount > 0]
            messages.success(request, f"Devolución #{sale_return.id} procesada: reintegro de ${sale_return.total_amount}"
                                      f"{' (' + ', '.join(parts) + ')' if parts else ''}. Stock reincorporado.")
            return redirect('sales:sale_list')

    return render(request, 'sales/sale_return.html', {'sale': sale})


@capability_required('ventas.anular')
def sale_cancel(request, pk):
    """SPEC-AUD-STOCK-06 §6.2.7: Anulación de venta con reversión de stock y SALE_CANCEL_IN."""
    # SPEC-33: si se le delega al Cajero, solo anula sus propias ventas (las que ve en el historial)
    sale = get_object_or_404(_visible_sales(request.user), pk=pk)
    if request.method == 'POST':
        reason = request.POST.get('reason')
        if not reason or not reason.strip():
            messages.error(request, "Debe ingresar el motivo de la anulación.")
            return redirect('sales:sale_list')
        # SPEC-FIX-25 BUG-04: por defecto se devuelve lo cobrado; '0' = el comercio retiene la seña
        refund_deposit = request.POST.get('refund_deposit', '1') != '0'
        try:
            cancel_sale(sale=sale, user=request.user, reason=reason.strip(), refund_deposit=refund_deposit)
            messages.success(request, f"Venta #{sale.id} anulada con éxito. Stock reincorporado íntegramente.")
        except SaleError as e:
            messages.error(request, f"Error al anular la venta: {e}")
        return redirect('sales:sale_list')
    return render(request, 'sales/sale_confirm_cancel.html', {'sale': sale})
