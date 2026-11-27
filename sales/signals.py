from django.db.models.signals import post_save
from django.dispatch import receiver
from django.db import transaction
from .models import Sale, SaleReturn
from core.models import ActivityLog
from decimal import Decimal

@receiver(post_save, sender=Sale)
def handle_sale_effects(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        # 1. Registrar Actividad
        ActivityLog.objects.create(
            user=instance.user,
            action=f"Venta confirmada #{instance.id} - Total: ${instance.total_amount}",
            module="Ventas"
        )

        # 2. Fidelización: los puntos se acreditan en sales.services al completar la venta
        #    (SPEC-FIX-25: ni Consumidor Final ni los apartados sin cobrar suman puntos).

        # 3. Cuenta Corriente: se debita en sales.services._register_payments según
        #    los SalePayment (SPEC-POS-08), que aún no existen en este punto.

@receiver(post_save, sender=SaleReturn)
def handle_return_effects(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        with transaction.atomic():
            # 1. Registrar Actividad
            ActivityLog.objects.create(
                user=instance.user,
                action=f"Devolución procesada #{instance.id} de Venta #{instance.sale.id}",
                module="Ventas"
            )

