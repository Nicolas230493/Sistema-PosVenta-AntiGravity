"""
SPEC-35: valorización de una venta offline con el precio, las promociones y el costo vigentes en el
momento en que se hizo (no con lo que dice el navegador ni con lo vigente al sincronizar).

- La hora en que el equipo bajó el catálogo la firma el servidor (make_catalog_stamp): el equipo no
  puede inventarla para "elegir" un precio viejo.
- La hora de la venta se acota (clamp_sale_time, §3.3).
- Por línea (evaluate_line, §3.4): precio del servidor en T_venta; si el equipo cobró otro precio que
  fue válido entre el catálogo y la venta, se respeta lo cobrado (catálogo desactualizado); si no, se
  usa el del servidor y se marca en rojo.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core import signing
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .history import cost_at, price_at, valid_prices_between

STAMP_SALT = 'spec35.catalog-synced-at'

FLAG_STALE = 'PRECIO_CATALOGO_DESACTUALIZADO'
FLAG_UNKNOWN = 'PRECIO_NO_RECONOCIDO'
FLAG_TIME = 'HORA_CORREGIDA'
FLAG_OLD = 'VENTA_ANTIGUA'
FLAG_LIST = 'LISTA_SIN_HISTORIAL'
FLAG_LEGACY = 'LEGACY'
FLAG_HISTORIC = 'PRECIO_HISTORICO'
FLAG_PROMO = 'PROMO_NO_VALIDA'   # SPEC-37 §5.1: una promo elegida offline que no se pudo aplicar

RED_FLAGS = {FLAG_UNKNOWN, FLAG_OLD}
# Las que el Dueño tiene que revisar (LEGACY solo indica que llegó con el formato anterior)
REVIEW_FLAGS = {FLAG_STALE, FLAG_UNKNOWN, FLAG_TIME, FLAG_OLD, FLAG_LIST, FLAG_HISTORIC, FLAG_PROMO}
FLAG_LABELS = {
    FLAG_STALE: 'Catálogo desactualizado: se respetó el precio cobrado',
    FLAG_UNKNOWN: 'Precio no reconocido: se usó el del servidor',
    FLAG_TIME: 'Hora de la venta corregida',
    FLAG_OLD: 'Venta más antigua que el límite',
    FLAG_LIST: 'Lista de precios sin historial',
    FLAG_LEGACY: 'Formato anterior de la cola offline',
    FLAG_HISTORIC: 'Cobrada con un precio que ya no rige',
    FLAG_PROMO: 'Se grabó sin una promo elegida que no era válida',
}


def max_age():
    return timedelta(hours=int(getattr(settings, 'OFFLINE_MAX_AGE_HOURS', 72)))


def make_catalog_stamp(user, when=None):
    when = when or timezone.now()
    return signing.dumps({'t': when.isoformat(), 'u': user.pk}, salt=STAMP_SALT)


def read_catalog_stamp(stamp, user):
    """
    Hora (del servidor) en que el usuario bajó el catálogo, o None si el sello no es válido.
    Un sello más viejo que OFFLINE_MAX_AGE_HOURS no sirve: si no, se podría guardar uno de hace un mes
    para cobrar con un precio de entonces.
    """
    try:
        data = signing.loads(stamp or '', salt=STAMP_SALT, max_age=max_age())
    except signing.BadSignature:  # incluye SignatureExpired
        return None
    if data.get('u') != user.pk:
        return None
    when = parse_datetime(str(data.get('t') or ''))
    if when is None:
        return None
    when = when if timezone.is_aware(when) else timezone.make_aware(when)
    if timezone.now() - when > max_age():
        return None
    return when


def parse_client_time(value):
    if not value:
        return None
    when = parse_datetime(str(value))
    if when is None:
        return None
    return when if timezone.is_aware(when) else timezone.make_aware(when)


def clamp_sale_time(client_time, *, received, session_start, catalog_at):
    """
    §3.3. Devuelve (T_venta, banderas). Sin sello de catálogo válido, la ventana de precios válidos
    queda reducida a T_venta (catalog_at = T_venta) y no se puede "elegir" un precio viejo.
    """
    flags = []
    if client_time is None:
        return received, [FLAG_TIME]
    if received - client_time > max_age():
        return received, [FLAG_OLD]
    effective = client_time
    if effective > received:
        effective = received
        flags.append(FLAG_TIME)
    lower = max(d for d in (session_start, catalog_at) if d is not None) if (session_start or catalog_at) else None
    if lower is not None and lower > received:
        lower = received
    if lower is not None and effective < lower:
        effective = lower
        if FLAG_TIME not in flags:
            flags.append(FLAG_TIME)
    return effective, flags


def _decimal(value):
    try:
        return Decimal(str(value)).quantize(Decimal('0.01'))
    except (InvalidOperation, TypeError, ValueError):
        return None


def evaluate_line(product, item, *, effective_at, catalog_at, list_price=None, session_start=None):
    """
    Devuelve (precio_unitario_base, costo, banderas). El precio base es antes de promociones (las
    promociones se aplican después, con las vigentes en T_venta).
    """
    flags = []
    cost = cost_at(product, effective_at)
    if list_price is not None:
        # Las listas de precios no tienen historial: se usa la lista actual (limitación documentada).
        # Si el equipo cobró otro precio, se marca para que el Dueño lo revise.
        shown = _decimal(item.get('unit_price_shown'))
        if shown is not None and shown != list_price:
            flags.append(FLAG_LIST)
        return list_price, cost, flags
    shown = _decimal(item.get('unit_price_shown'))
    if catalog_at is None:
        # Auditoría 28-11: sin sello válido no se acepta la hora del equipo para elegir el precio
        # (si no, cualquiera con conexión podría fechar una venta antes de un aumento): precio actual
        if shown is not None and shown != product.price:
            flags.append(FLAG_UNKNOWN)
        return product.price, product.cost_price, flags
    server = price_at(product, effective_at)
    # Toda venta grabada con un precio distinto al de hoy queda a la vista del Dueño
    historic = [FLAG_HISTORIC] if server != product.price else []
    if shown is None or shown == server:
        return server, cost, historic
    # La ventana de precios válidos empieza cuando el equipo bajó el catálogo, pero nunca antes de que
    # se abriera la caja de la venta
    window_start = catalog_at if catalog_at is not None and catalog_at <= effective_at else effective_at
    if session_start is not None and window_start < session_start <= effective_at:
        window_start = session_start
    if shown in valid_prices_between(product, window_start, effective_at):
        return shown, cost, [FLAG_STALE] + ([FLAG_HISTORIC] if shown != product.price else [])
    return server, cost, [FLAG_UNKNOWN] + historic


def offline_review(sale):
    """Marcas a revisar de una venta (para el Dueño y el Superadmin), o None si no tiene."""
    flags = [f for f in (sale.offline_flags or []) if f in REVIEW_FLAGS]
    if not flags:
        return None
    return {
        'red': bool(RED_FLAGS & set(flags)),
        'labels': [FLAG_LABELS[f] for f in flags],
        'diff': sale.offline_total_diff,
    }
