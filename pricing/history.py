"""
SPEC-35 §3.2: precio y costo vigentes en un instante, a partir del historial de precios
(products.PriceLog). Todo camino que cambia precio o costo deja su entrada (ver products/signals.py).
"""
from decimal import Decimal

SALE, COST = 'SALE', 'COST'


def _value_at(product, when, kind, current):
    from products.models import PriceLog

    logs = PriceLog.objects.filter(product=product, price_type=kind)
    before = logs.filter(date__lte=when).order_by('-date', '-id').values_list('new_price', flat=True).first()
    if before is not None:
        return before
    after = logs.filter(date__gt=when).order_by('date', 'id').values_list('old_price', flat=True).first()
    if after is not None:
        return after
    return current


def price_at(product, when):
    """1) último cambio con fecha <= T; 2) si no hay, el precio anterior del primer cambio posterior; 3) el actual."""
    return _value_at(product, when, SALE, product.price)


def cost_at(product, when):
    return _value_at(product, when, COST, product.cost_price or Decimal('0'))


def valid_prices_between(product, start, end):
    """Precios que estuvieron vigentes en algún momento del intervalo [start, end]."""
    from products.models import PriceLog

    if end < start:
        start, end = end, start
    prices = {price_at(product, start)}
    prices.update(PriceLog.objects.filter(product=product, price_type=SALE, date__gt=start, date__lte=end)
                  .values_list('new_price', flat=True))
    return prices
