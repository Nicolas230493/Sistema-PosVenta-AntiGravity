"""
SPEC-BLIND-28 §28.3: los tres casos reales de mostrador para probar el arqueo ciego (SPEC-FIN-06).

Turno común a los tres:
    Apertura $20.000 + ventas en efectivo $85.000 − alivio a Caja Grande $30.000 − gasto $5.000
    = efectivo esperado $70.000. Ventas digitales $40.000. Quedan $20.000 de cambio en el cajón.

    A  Arqueo exacto     declara $70.000 → diferencia $0      → a Caja Grande $50.000 efectivo + $40.000 digital
    B  Faltante          declara $67.500 → Faltante  −$2.500
    C  Sobrante          declara $71.200 → Sobrante  +$1.200, con una venta sin stock (AUTO_ADJUST_IN)

Lo usan core/tests_blind28.py (por las URLs de la interfaz) y el comando preparar_arqueo_ciego
(deja el turno abierto para cerrarlo a mano en el navegador).
"""
from decimal import Decimal

FONDO_INICIAL = Decimal('20000.00')
VENTAS_EFECTIVO = Decimal('85000.00')
VENTAS_DIGITAL = Decimal('40000.00')
ALIVIO_CAJA_GRANDE = Decimal('30000.00')
GASTO = Decimal('5000.00')
CAMBIO_PROXIMO_TURNO = Decimal('20000.00')
EFECTIVO_ESPERADO = FONDO_INICIAL + VENTAS_EFECTIVO - ALIVIO_CAJA_GRANDE - GASTO  # 70.000

ESCENARIOS = {
    'A': {'nombre': 'Arqueo exacto', 'declarado': Decimal('70000.00'), 'diferencia': Decimal('0.00'), 'desposte': False},
    'B': {'nombre': 'Faltante de caja', 'declarado': Decimal('67500.00'), 'diferencia': Decimal('-2500.00'), 'desposte': False},
    'C': {'nombre': 'Sobrante con desposte (AUTO_ADJUST_IN)', 'declarado': Decimal('71200.00'),
          'diferencia': Decimal('1200.00'), 'desposte': True},
}

# Productos del escenario (se identifican por SKU)
SKU_POLLO = 'ARQ28-POLLO'
SKU_ALITAS = 'ARQ28-ALITAS'
PRECIO_POLLO = Decimal('5000.00')    # por unidad
PRECIO_ALITAS = Decimal('5000.00')   # por kg; se vende sin stock cargado
KILOS_ALITAS = '2.000'               # $10.000 de los $85.000 en efectivo del escenario C


def preparar_productos(Product):
    """Crea (o deja como al inicio) los dos productos del escenario. Devuelve (pollo, alitas)."""
    pollo, _ = Product.objects.update_or_create(sku=SKU_POLLO, defaults={
        'name': 'Pollo entero (prueba arqueo)', 'unit': 'unidad', 'price': PRECIO_POLLO,
        'cost_price': Decimal('3000.00'), 'stock': Decimal('100'), 'min_stock': Decimal('5'), 'active': True})
    alitas, _ = Product.objects.update_or_create(sku=SKU_ALITAS, defaults={
        'name': 'Alitas sin desposte (prueba arqueo)', 'unit': 'kg', 'price': PRECIO_ALITAS,
        'cost_price': Decimal('2500.00'), 'stock': Decimal('0'), 'min_stock': Decimal('0'), 'active': True})
    return pollo, alitas


def ventas(escenario, pollo, alitas):
    """
    Ventas del turno como (carrito, 'efectivo' | 'digital'). Efectivo suma $85.000 y digital $40.000
    en todos los escenarios; en C una de las ventas en efectivo es de alitas sin stock.
    """
    def unidades(n):
        return [{'id': pollo.id, 'qty': n}]

    if ESCENARIOS[escenario]['desposte']:
        efectivo = [unidades(6), unidades(5), unidades(4),
                    [{'id': alitas.id, 'qty': 1, 'weight': KILOS_ALITAS}]]   # 30+25+20+10 = 85 mil
    else:
        efectivo = [unidades(6), unidades(6), unidades(5)]                   # 30+30+25 = 85 mil
    digital = [unidades(4), unidades(4)]                                     # 20+20 = 40 mil
    return [(cart, 'efectivo') for cart in efectivo] + [(cart, 'digital') for cart in digital]
