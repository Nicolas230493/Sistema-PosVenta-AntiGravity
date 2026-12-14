"""Pruebas de aceptación de la auditoría. Ejecutar explícitamente con el runner de Django."""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from finance.models import CashSession, PaymentMethod
from finance.services import compute_expected
from products.forms import ProductForm
from products.models import InventoryMovement, Product
from sales.services import SaleError, cancel_sale, create_sale, process_return


class RegresionesPOS(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="auditoria_ficticia")
        self.caja = CashSession.objects.create(user=self.user, initial_amount=Decimal("0"))
        self.medio = PaymentMethod.objects.create(name="Efectivo")
        self.producto = Product.objects.create(
            name="Ejemplo", sku="EJE-0001", stock=10, price=100, cost_price=50, tax_rate=21
        )

    def vender(self, cantidad=2, descuento=0):
        return create_sale(
            user=self.user, cart=[{"id": self.producto.pk, "qty": cantidad}],
            payment_method_id=self.medio.pk, discount_amount=descuento,
        )[0]

    def test_anulacion_despues_de_devolver(self):
        venta = self.vender()
        process_return(sale=venta, user=self.user, quantities={venta.details.get().pk: 1})
        try:
            cancel_sale(sale=venta, user=self.user, reason="Corrección")
        except SaleError:
            esperado = (9, 100)  # Se permite bloquear la anulación con devolución previa.
        else:
            esperado = (10, 0)  # O bien revertir solo el remanente.
        self.producto.refresh_from_db()
        self.assertEqual((self.producto.stock, compute_expected(self.caja)["expected_cash"]), esperado)

    def test_ajuste_desde_ficha(self):
        self.producto.refresh_from_db()
        form = ProductForm(
            dict(name="Ejemplo", unit="unidad", stock=8, price=100, cost_price=50,
                 min_stock=5, tax_rate=21, adjustment_reason="Conteo"),
            instance=self.producto, user=self.user,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.stock, 8)
        self.assertEqual(InventoryMovement.objects.filter(
            product=self.producto, movement_type="ADJ", quantity=2,
            reason="Conteo", user=self.user,
        ).count(), 1)

    def test_medio_retirado_en_venta_nueva(self):
        self.medio.active = False
        self.medio.save(update_fields=["active"])
        with self.assertRaises(SaleError):
            self.vender()

    def test_devolucion_en_tres_partes(self):
        venta = self.vender(cantidad=3, descuento=2)
        linea = venta.details.get()
        reintegros = [
            process_return(sale=venta, user=self.user, quantities={linea.pk: 1}).total_amount
            for _ in range(3)
        ]
        self.assertEqual(sum(reintegros), venta.total_amount)
        self.assertEqual(compute_expected(self.caja)["expected_cash"], 0)

    def test_neto_no_negativo_con_descuento_comercial(self):
        venta = self.vender(cantidad=1, descuento=90)
        self.assertGreaterEqual(venta.net_amount, 0)
