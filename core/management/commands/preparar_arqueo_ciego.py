"""
SPEC-BLIND-28 §28.3: deja listo un turno abierto de uno de los tres escenarios de arqueo para
cerrarlo a mano en el navegador (como Cajero, a ciegas) y auditarlo después como Administrador.

    python manage.py preparar_arqueo_ciego --escenario B --cajero cajera1 --confirmar

Escribe ventas, un alivio a Caja Grande y un gasto reales en la base: usalo en una copia de prueba
(por ejemplo la base demo), no en la del comercio.
"""
import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from finance import escenarios_arqueo as esc
from finance.models import CashExpense, CashSession, PaymentMethod
from finance.services import CASH_METHOD_NAME, refresh_session_totals
from finance.treasury import shift_relief
from products.models import Product
from sales.services import create_sale


class Command(BaseCommand):
    help = "Abre un turno con los datos de un escenario de arqueo ciego (A exacto, B faltante, C sobrante)."

    def add_arguments(self, parser):
        parser.add_argument('--escenario', required=True, choices=sorted(esc.ESCENARIOS))
        parser.add_argument('--cajero', required=True, help="Usuario existente que abre la caja y vende.")
        parser.add_argument('--encargado', help="Usuario existente que registra el alivio y el gasto (por defecto, el cajero).")
        parser.add_argument('--confirmar', action='store_true',
                            help="Obligatorio: confirma que esta base es de prueba (se crean ventas reales).")

    def handle(self, *args, escenario, cajero, encargado, confirmar, **options):
        if not confirmar:
            raise CommandError("Este comando crea ventas y movimientos de caja reales. "
                               "Usalo en una base de prueba y agregá --confirmar.")
        if CashSession.get_active():
            raise CommandError("Ya hay una caja abierta. Cerrala antes de preparar un escenario.")
        User = get_user_model()
        try:
            cajero_user = User.objects.get(username=cajero)
            encargado_user = User.objects.get(username=encargado) if encargado else cajero_user
        except User.DoesNotExist as e:
            raise CommandError(f"Usuario inexistente: {e}")

        datos = esc.ESCENARIOS[escenario]
        with transaction.atomic():
            efectivo, _ = PaymentMethod.objects.get_or_create(name=CASH_METHOD_NAME, defaults={'is_digital': False})
            digital = (PaymentMethod.objects.filter(is_digital=True, active=True).order_by('id').first()
                       or PaymentMethod.objects.create(name='Transferencia', is_digital=True))
            pollo, alitas = esc.preparar_productos(Product)

            session = CashSession.objects.create(user=cajero_user, initial_amount=esc.FONDO_INICIAL)
            for cart, medio in esc.ventas(escenario, pollo, alitas):
                create_sale(user=cajero_user, cart=json.dumps(cart),
                            payment_method_id=(efectivo if medio == 'efectivo' else digital).id)
            shift_relief(amount=esc.ALIVIO_CAJA_GRANDE, user=encargado_user, description="Alivio (escenario de arqueo)")
            CashExpense.objects.create(session=session, amount=esc.GASTO, description="Gasto (escenario de arqueo)")
            esperado = refresh_session_totals(session)

        if esperado['expected_cash'] != esc.EFECTIVO_ESPERADO or esperado['expected_digital'] != esc.VENTAS_DIGITAL:
            self.stderr.write(self.style.WARNING(
                f"El esperado quedó en ${esperado['expected_cash']} / digital ${esperado['expected_digital']} "
                f"(se esperaba ${esc.EFECTIVO_ESPERADO} / ${esc.VENTAS_DIGITAL}): revisá promociones activas."))

        self.stdout.write(self.style.SUCCESS(f"Caja #{session.id} abierta — Escenario {escenario}: {datos['nombre']}"))
        self.stdout.write(
            f"  Fondo ${esc.FONDO_INICIAL} + efectivo ${esc.VENTAS_EFECTIVO} − alivio ${esc.ALIVIO_CAJA_GRANDE} "
            f"− gasto ${esc.GASTO} = esperado ${esc.EFECTIVO_ESPERADO} | digital ${esc.VENTAS_DIGITAL}\n"
            f"  1. Entrá como '{cajero_user.username}' a /finance/close/: no tiene que verse el esperado.\n"
            f"  2. Declará efectivo ${datos['declarado']}, digital ${esc.VENTAS_DIGITAL} y cambio ${esc.CAMBIO_PROXIMO_TURNO}.\n"
            f"  3. Entrá como Administrador a /finance/session/{session.id}/: diferencia ${datos['diferencia']}"
            + (" y panel de Ajustes Forzosos con las alitas." if datos['desposte'] else ".")
        )
