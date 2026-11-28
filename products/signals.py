from contextlib import contextmanager
import threading

from django.core.exceptions import PermissionDenied
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from core.capabilities import has_cap
from core.models import ActivityLog
from .models import Product, PriceLog, StockLoss

# Usuario y motivo del pedido en curso (los completa core.middleware.CurrentUserMiddleware)
_thread_locals = threading.local()

PRICE_CHANGE_DENIED = "Solo el superadministrador o el dueño del negocio pueden cambiar precios."


def set_current_user(user):
    _thread_locals.user = user


def get_current_user():
    return getattr(_thread_locals, 'user', None)


def can_change_prices(user):
    """
    Cambian precios el superadministrador, el dueño (grupo Administrador/Administradores) y,
    desde SPEC-33, el Encargado al que le habilitaron «precios.cambiar».
    """
    return user is None or has_cap(user, 'precios.cambiar')


@contextmanager
def price_change_reason(reason):
    """Motivo que queda en el historial de precios para los cambios hechos dentro del bloque."""
    previous = getattr(_thread_locals, 'reason', '')
    _thread_locals.reason = reason
    try:
        yield
    finally:
        _thread_locals.reason = previous


@contextmanager
def price_change_batch(batch, user):
    """
    SPEC-34: los cambios hechos dentro del bloque quedan en el historial con este lote y este usuario
    (también fuera de un pedido, p. ej. en pruebas o comandos). La barrera de precios se sigue aplicando.
    """
    previous = (getattr(_thread_locals, 'batch', None), get_current_user())
    _thread_locals.batch = batch
    set_current_user(user)
    try:
        yield
    finally:
        _thread_locals.batch = previous[0]
        set_current_user(previous[1])


def current_batch():
    return getattr(_thread_locals, 'batch', None)


def mark_cost_logged(product):
    """SPEC-35: el que guarda registra el cambio de costo por su cuenta (la señal no lo duplica)."""
    product._cost_logged = True
    return product


def mark_system_price_update(product):
    """
    SPEC-SEC-QA-19 §19.2: autoriza el próximo save() de `product` a cambiar precio o costo
    sin un administrador en el pedido (CPP de compras, importador, comandos, tests).
    """
    product._system_price_update = True
    return product


@receiver(pre_save, sender=Product)
def log_price_change(sender, instance, raw=False, **kwargs):
    """
    Historial de precios de venta con usuario y motivo. Un cambio de precio o costo de un
    producto existente lo hace un administrador, o un flujo del sistema que lo marcó con
    mark_system_price_update(); sin ninguna de las dos cosas se rechaza.
    """
    if raw or not instance.pk:
        return
    update_fields = kwargs.get('update_fields')
    if update_fields is not None and not {'price', 'cost_price'} & set(update_fields):
        return
    old = Product.objects.filter(pk=instance.pk).values('price', 'cost_price').first()
    if old is None:
        return
    price_changed = old['price'] != instance.price
    if not price_changed and old['cost_price'] == instance.cost_price:
        return
    user = get_current_user()
    system_update = getattr(instance, '_system_price_update', False) is True
    # La marca vale para un solo guardado
    instance._system_price_update = False
    if not system_update and (user is None or not has_cap(user, 'precios.cambiar')):
        raise PermissionDenied(PRICE_CHANGE_DENIED)
    # SPEC-35 §3.2: todo cambio de costo queda en el historial con la hora (price_at / cost_at).
    # Los flujos que ya registran su costo (ficha, importación, CPP, lotes) lo avisan con
    # mark_cost_logged(); el resto (p. ej. el Admin de Django) lo registra acá.
    cost_logged = getattr(instance, '_cost_logged', False) is True
    instance._cost_logged = False
    if old['cost_price'] != instance.cost_price and not cost_logged:
        PriceLog.objects.create(
            product=instance, old_price=old['cost_price'], new_price=instance.cost_price, price_type='COST',
            reason=getattr(_thread_locals, 'reason', '') or 'Cambio manual de costo', user=user,
            batch=current_batch(),
        )
    if not price_changed:
        return
    PriceLog.objects.create(
        product=instance,
        old_price=old['price'],
        new_price=instance.price,
        price_type='SALE',
        reason=getattr(_thread_locals, 'reason', '') or 'Cambio manual de precio',
        user=user,
        batch=current_batch(),
    )
    ActivityLog.objects.create(
        user=user,
        action=f"Cambio de precio: {instance.name} (${old['price']} -> ${instance.price})",
        module="Productos"
    )

@receiver(post_save, sender=StockLoss)
def log_stock_loss(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        # El stock ya se descuenta en la vista stock_loss_create, 
        # junto con la creación del movimiento de inventario.
        
        ActivityLog.objects.create(
            user=instance.user,
            action=f"Baja de stock: {instance.product.name} ({instance.quantity} uni.) - Motivo: {instance.get_reason_display()}",
            module="Inventario"
        )
