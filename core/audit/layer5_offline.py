"""
SPEC-AUDIT-26 Capa 5: sincronización offline (/api/sales/sync/).
Idempotencia por client_uuid y payloads corruptos o incompletos.
"""
import json
import uuid
from decimal import Decimal as D

from django.utils import timezone

from .findings import ALTO, BAJO, CRITICO, MEDIO
from .sandbox import client_for, isolated, refresh
from .utils import line_of

LAYER = 5
URL = '/api/sales/sync/'


def _post(client, payload, raw=None):
    try:
        response = client.post(URL, data=raw if raw is not None else json.dumps(payload), content_type='application/json')
    except Exception as e:
        return 500, {'exception': f"{type(e).__name__}: {e}"}
    try:
        return response.status_code, response.json()
    except ValueError:
        return response.status_code, {'body': response.content[:200].decode('utf-8', 'replace')}


def _entry(fx, items, **extra):
    data = {'client_uuid': str(uuid.uuid4()), 'items': items, 'payment_method_id': fx.cash.id,
            'created_at': timezone.now().isoformat()}
    data.update(extra)
    return data


def run(report, fx):
    client = client_for(fx.cashier)
    check_idempotency(report, fx, client)
    check_corrupt_payloads(report, fx, client)
    check_session_closed(report, fx, client)
    check_promo_rejection(report, fx, client)
    report.skip(LAYER, 'Concurrencia real (varios equipos sincronizando a la vez) no se prueba en la base temporal SQLite: '
                       'usar stress/ sobre PostgreSQL (INFORME_SPEC_24_ESTRES.md).')


def check_idempotency(report, fx, client):
    from finance.models import CashSession
    from products.models import InventoryMovement
    from sales.models import Sale, SalePayment

    with isolated():
        kg, unit = fx.kg_product, fx.unit_product
        batch = [
            _entry(fx, [{'id': kg.id, 'qty': 1, 'weight': '0.500'}]),
            _entry(fx, [{'id': unit.id, 'qty': 2}]),
            _entry(fx, [{'id': kg.id, 'qty': 1, 'weight': '0.250'}, {'id': unit.id, 'qty': 1}]),
        ]
        stock0 = (refresh(kg).stock, refresh(unit).stock)
        counts0 = (Sale.objects.count(), SalePayment.objects.count(), InventoryMovement.objects.filter(movement_type='OUT').count())
        statuses = []
        for _ in range(3):
            code, data = _post(client, {'sales': batch})
            statuses.append((code, [r.get('status') for r in data.get('results', [])] or data))
        counts = (Sale.objects.count(), SalePayment.objects.count(), InventoryMovement.objects.filter(movement_type='OUT').count())
        stock = (refresh(kg).stock, refresh(unit).stock)
        session_ok = all(s.cash_session_id == CashSession.get_active().id for s in Sale.objects.filter(
            client_uuid__in=[b['client_uuid'] for b in batch]))
    report.check(LAYER, 'Mismo lote offline enviado 3 veces', 3)
    expected_counts = (counts0[0] + 3, counts0[1] + 3, counts0[2] + 4)
    expected_stock = (stock0[0] - D('0.750'), stock0[1] - 3)
    if counts != expected_counts or stock != expected_stock:
        report.add(LAYER, CRITICO, 'L5-IDEMPOTENCIA', 'Reenviar un lote offline duplica ventas, pagos o stock',
                   detail=(f"Ventas/pagos/salidas: {counts0} → {counts} (esperado {expected_counts}); "
                           f"stock {stock0} → {stock} (esperado {expected_stock}). Respuestas: {statuses}."),
                   file='sales/services.py', line=line_of('sales/services.py', 'def create_sale'),
                   fix='create_sale debe devolver la venta existente para un client_uuid ya registrado.')
    elif statuses[1][1] != ['duplicate'] * 3 or statuses[2][1] != ['duplicate'] * 3:
        report.add(LAYER, MEDIO, 'L5-DUPLICADO-ESTADO', "El reenvío no responde 'duplicate'",
                   detail=f"Respuestas: {statuses}. El equipo podría no sacar la venta de su cola.",
                   file='sales/views.py', line=line_of('sales/views.py', 'def sync_sales'))
    if not session_ok:
        report.add(LAYER, ALTO, 'L5-SESION', 'Ventas sincronizadas fuera del turno abierto', file='sales/services.py',
                   fix='Asignar CashSession.get_active() a la venta.')

    # El mismo client_uuid dos veces dentro del mismo lote
    with isolated():
        entry = _entry(fx, [{'id': unit.id, 'qty': 1}])
        before = Sale.objects.count()
        code, data = _post(client, {'sales': [entry, dict(entry)]})
        created = Sale.objects.count() - before
    if created != 1:
        report.add(LAYER, CRITICO, 'L5-UUID-LOTE', 'Un client_uuid repetido dentro del mismo lote crea dos ventas',
                   detail=f"Ventas creadas: {created}. Respuesta: {data}.", file='sales/views.py',
                   line=line_of('sales/views.py', 'def sync_sales'))


CORRUPT_CASES = [
    # (nombre, payload o None, cuerpo crudo o None, se espera HTTP 400 global)
    ('JSON truncado', None, '{"sales": [{"client_uuid": "abc", "items": [', True),
    ('cuerpo vacío', None, '', True),
    ("sin la clave 'sales'", {'ventas': []}, None, True),
    ("'sales' no es una lista", {'sales': {'a': 1}}, None, True),
    ('lote de 201 ventas', 'BIG', None, True),
]


def check_corrupt_payloads(report, fx, client):
    from sales.models import Sale

    count = 0
    for name, payload, raw, want_400 in CORRUPT_CASES:
        if payload == 'BIG':
            payload = {'sales': [{'client_uuid': str(uuid.uuid4())}] * 201}
        with isolated():
            code, data = _post(client, payload, raw)
        count += 1
        if code == 500:
            report.add(LAYER, CRITICO, 'L5-500', f'La sincronización responde 500 con {name}', detail=str(data)[:300],
                       file='sales/views.py', line=line_of('sales/views.py', 'def sync_sales'),
                       fix='Validar el cuerpo y responder 400.')
        elif want_400 and code != 400:
            report.add(LAYER, MEDIO, 'L5-VALIDACION', f'La sincronización no rechaza {name}',
                       detail=f"HTTP {code}: {str(data)[:200]}", file='sales/views.py',
                       line=line_of('sales/views.py', 'def sync_sales'))

    unit, kg = fx.unit_product, fx.kg_product
    per_sale = [
        ('producto inexistente', _entry(fx, [{'id': 999999, 'qty': 1}]), 'error'),
        ('id de producto no numérico', _entry(fx, [{'id': 'abc', 'qty': 1}]), 'error'),
        ('cantidad negativa', _entry(fx, [{'id': unit.id, 'qty': -2}]), 'error'),
        ('cantidad no numérica', _entry(fx, [{'id': unit.id, 'qty': 'dos'}]), 'error'),
        ('peso 0', _entry(fx, [{'id': kg.id, 'qty': 1, 'weight': '0'}]), 'error'),
        ('carrito vacío', _entry(fx, []), 'error'),
        ('items no es lista', _entry(fx, {'id': unit.id}), 'error'),
        ('renglón no es objeto', _entry(fx, ['x']), 'error'),
        ('client_uuid inválido', dict(_entry(fx, [{'id': unit.id, 'qty': 1}]), client_uuid='no-es-uuid'), 'error'),
        ('sin client_uuid', {k: v for k, v in _entry(fx, [{'id': unit.id, 'qty': 1}]).items() if k != 'client_uuid'}, 'error'),
        ('medio de pago inexistente', _entry(fx, [{'id': unit.id, 'qty': 1}], payment_method_id=999999), 'error'),
        ('pagos que no suman el total', _entry(fx, [{'id': unit.id, 'qty': 1}], payments=[{'method_id': fx.cash.id, 'amount': '1'}]), 'error'),
        ('descuento mayor al total', _entry(fx, [{'id': unit.id, 'qty': 1}], discount_amount='999999'), 'error'),
        ('descuento negativo', _entry(fx, [{'id': unit.id, 'qty': 1}], discount_amount='-500'), 'error'),
        ('puntos sobre Consumidor Final', _entry(fx, [{'id': unit.id, 'qty': 1}], points_redeemed=10), 'error'),
        ('fiado a Consumidor Final', _entry(fx, [{'id': unit.id, 'qty': 1}], payment_method_id=fx.current_account.id), 'error'),
        ('estado inválido', _entry(fx, [{'id': unit.id, 'qty': 1}], status='CANCELLED'), 'error'),
        ('cliente inexistente', _entry(fx, [{'id': unit.id, 'qty': 1}], customer_id=999999), 'error'),
        ('fecha futura', _entry(fx, [{'id': unit.id, 'qty': 1}], created_at='2099-01-01T10:00:00'), 'created'),
        ('fecha basura', _entry(fx, [{'id': unit.id, 'qty': 1}], created_at='ayer'), 'created'),
    ]
    for name, entry, want in per_sale:
        with isolated():
            before = Sale.objects.count()
            code, data = _post(client, {'sales': [entry]})
            created = Sale.objects.count() - before
            sale = Sale.objects.order_by('-id').first() if created else None
            future = sale is not None and sale.fecha_hora > timezone.now()
        count += 1
        results = data.get('results') if isinstance(data, dict) else None
        status = results[0].get('status') if results else None
        if code == 500:
            report.add(LAYER, CRITICO, 'L5-500', f'La sincronización responde 500 con {name}', detail=str(data)[:300],
                       file='sales/views.py', line=line_of('sales/views.py', 'def sync_sales'),
                       fix='Un dato inválido debe volver como error de esa venta, sin cortar el lote.')
        elif want == 'error' and (created or status != 'error'):
            report.add(LAYER, ALTO, 'L5-ACEPTA-INVALIDO', f'La sincronización acepta una venta con {name}',
                       detail=f"HTTP {code}, estado '{status}', ventas creadas {created}.", file='sales/services.py',
                       line=line_of('sales/services.py', 'def create_sale'),
                       fix='Validar el dato en create_sale y devolver SaleError.')
        elif want == 'created' and future:
            report.add(LAYER, MEDIO, 'L5-FECHA', 'Una venta offline quedó con fecha futura', file='sales/services.py',
                       line=line_of('sales/services.py', 'def _parse_client_created_at'))

    # Precio manipulado en el payload: el servidor debe ignorarlo
    with isolated():
        entry = _entry(fx, [{'id': unit.id, 'qty': 1, 'price': '1.00'}])
        _post(client, {'sales': [entry]})
        sale = Sale.objects.filter(client_uuid=entry['client_uuid']).first()
    count += 1
    if sale and sale.total_amount != unit.price:
        report.add(LAYER, CRITICO, 'L5-PRECIO', 'La sincronización toma el precio que manda el equipo',
                   detail=f"Se envió price=1.00; total registrado ${sale.total_amount} (precio real ${unit.price}).",
                   file='sales/services.py', line=line_of('sales/services.py', '_price_for_product(product, price_list_id)'),
                   fix='El precio siempre sale del servidor.')

    # Producto desactivado: la sincronización offline lo acepta (la venta ya ocurrió con el catálogo
    # cacheado); el POS en línea tiene que rechazarlo.
    from sales.services import SaleError, create_sale
    with isolated():
        try:
            create_sale(user=fx.cashier, cart=[{'id': fx.inactive_product.id, 'qty': 1}], payment_method_id=fx.cash.id)
            accepted = True
        except SaleError:
            accepted = False
    count += 1
    if accepted:
        report.add(LAYER, BAJO, 'L5-INACTIVO', 'El POS en línea registra ventas de productos desactivados',
                   detail=('create_sale(offline=False) aceptó un producto desactivado: un POST armado a mano al POS '
                           'online puede vender algo que el comercio dio de baja.'),
                   file='sales/services.py', line=line_of('sales/services.py', 'Product.objects.select_for_update().get(pk=product_id)'),
                   fix='Aceptarlo solo en la sincronización (venta ya hecha) y rechazarlo en el POS online.')
    report.check(LAYER, 'Payloads corruptos o incompletos', count)


def check_session_closed(report, fx, client):
    from finance.services import close_session
    from sales.models import Sale

    with isolated():
        close_session(user=fx.cashier, declared_cash=D('1000'), declared_digital=D('0'))
        entry = _entry(fx, [{'id': fx.unit_product.id, 'qty': 1}])
        code, data = _post(client, {'sales': [entry]})
        created = Sale.objects.filter(client_uuid=entry['client_uuid']).exists()
    report.check(LAYER, 'Sincronizar con la caja recién cerrada', 1)
    results = data.get('results') if isinstance(data, dict) else None
    if code == 500:
        report.add(LAYER, CRITICO, 'L5-500', 'La sincronización responde 500 con la caja cerrada', detail=str(data)[:300],
                   file='sales/views.py', line=line_of('sales/views.py', 'def sync_sales'))
    elif created:
        report.add(LAYER, ALTO, 'L5-CAJA-CERRADA', 'Se registró una venta offline sin caja abierta',
                   file='sales/services.py', line=line_of('sales/services.py', 'No hay una caja abierta'))
    elif results and results[0].get('status') == 'error':
        report.add(LAYER, BAJO, 'L5-CAJA-CERRADA-COLA', 'Ventas offline quedan en cola si la caja se cerró antes de sincronizar',
                   detail=(f"El servidor responde \"{results[0].get('error')}\" y el equipo la conserva hasta que se abra otra caja. "
                           'Al abrirla, la venta entra al turno nuevo (con su fecha original), no al turno en que se cobró.'),
                   file='sales/services.py', line=line_of('sales/services.py', 'No hay una caja abierta'),
                   fix='Avisar en el cierre si hay ventas offline pendientes (o bloquear el cierre hasta sincronizar).')


def check_promo_rejection(report, fx, client):
    """Venta offline con pago mixto y promo por categoría: los montos los calcula el POS sin la promo."""
    from datetime import timedelta

    from sales.models import Promotion, Sale

    with isolated():
        promo = Promotion.objects.create(name='Auditoría 10%', promo_type='PERCENT', discount_percentage=D('10'),
                                         start_date=timezone.localdate() - timedelta(days=1),
                                         end_date=timezone.localdate() + timedelta(days=1))
        promo.categories.add(fx.category)
        from sales.services import load_active_promotions, price_line
        # Lo que calcula el POS (static/js/pos-pricing.js, misma cuenta que price_line), cobrado mitad
        # efectivo y mitad débito
        total = price_line(fx.unit_product, D('1'), fx.unit_product.price,
                           load_active_promotions(timezone.localdate()), timezone.localdate())[1]
        half = (total / 2).quantize(D('0.01'))
        entry = _entry(fx, [{'id': fx.unit_product.id, 'qty': 1}], payments=[
            {'method_id': fx.cash.id, 'amount': str(half)}, {'method_id': fx.digital.id, 'amount': str(total - half)}])
        code, data = _post(client, {'sales': [entry]})
        created = Sale.objects.filter(client_uuid=entry['client_uuid']).exists()
    report.check(LAYER, 'Venta offline con pago mixto y promoción por categoría', 1)
    if not created:
        error = (data.get('results') or [{}])[0].get('error') if isinstance(data, dict) else data
        report.add(LAYER, ALTO, 'L5-PROMO-RECHAZO', 'Una venta offline con promo por categoría y pago mixto nunca se sincroniza',
                   detail=f"El servidor responde: \"{error}\". El error es permanente: la venta queda en la cola del equipo para siempre.",
                   file='templates/sales/pos.html', line=line_of('templates/sales/pos.html', "promo.type === 'PERCENT'"),
                   reproduce='Promo PERCENT por categoría vigente; vender sin conexión con pago Efectivo + Débito; reconectar.',
                   fix='Ver L1-PROMO-PARIDAD: el POS debe calcular las mismas promociones que el servidor.')
