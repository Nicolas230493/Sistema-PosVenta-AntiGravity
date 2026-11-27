from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.decorators import ROLE_CASHIER, set_user_role
from finance.models import PaymentMethod
from .models import Customer, CurrentAccount, Payment


class CustomerPaymentTests(TestCase):
    def test_customer_payment_creates_only_one_current_account_entry(self):
        user = User.objects.create_user(username='seller', password='pass12345')
        set_user_role(user, ROLE_CASHIER)
        self.client.force_login(user)
        customer = Customer.objects.create(
            full_name='Cliente con deuda',
            dni_cuit='20111222',
            balance=Decimal('300.00'),
        )
        cash = PaymentMethod.objects.create(name='Efectivo')

        response = self.client.post(reverse('customers:customer_payment', args=[customer.id]), {
            'amount': '100.00',
            'payment_method': str(cash.id),
            'notes': 'Pago parcial',
        })

        self.assertEqual(response.status_code, 302)
        customer.refresh_from_db()
        self.assertEqual(customer.balance, Decimal('200.00'))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(CurrentAccount.objects.filter(customer=customer, entry_type='CREDIT').count(), 1)

    def test_customer_statement_pdf_exports(self):
        user = User.objects.create_user(username='seller2', password='pass12345')
        set_user_role(user, ROLE_CASHIER)
        self.client.force_login(user)
        customer = Customer.objects.create(
            full_name='Cliente PDF',
            dni_cuit='44556677',
            balance=Decimal('50.00'),
        )

        response = self.client.get(reverse('customers:export_statement_pdf', args=[customer.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(bytes(response.content).startswith(b'%PDF'))


class CustomerStatementTests(TestCase):
    """SPEC-CRM-10 §10.2: estado de cuenta (PDF + WhatsApp) desde CurrentAccount."""

    def setUp(self):
        from products.models import PriceList
        self.user = User.objects.create_user(username='cobrador', password='pass12345')
        set_user_role(self.user, ROLE_CASHIER)
        self.client.force_login(self.user)
        self.customer = Customer.objects.create(full_name='Doña Rosa', dni_cuit='27111222', phone='+54 9 11 5555-1234',
                                                balance=Decimal('700.00'))
        CurrentAccount.objects.create(customer=self.customer, amount=Decimal('1000.00'), entry_type='DEBT',
                                      reference='Venta #10', balance_after=Decimal('1000.00'))
        CurrentAccount.objects.create(customer=self.customer, amount=Decimal('300.00'), entry_type='CREDIT',
                                      reference='Pago #3', balance_after=Decimal('700.00'))
        self.mayorista = PriceList.objects.create(name='Mayorista')

    def test_whatsapp_statement_has_chronological_detail_and_balance(self):
        from urllib.parse import unquote
        response = self.client.get(reverse('customers:whatsapp_statement', args=[self.customer.id]))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith('https://wa.me/5491155551234?text='))
        text = unquote(response['Location'])
        self.assertLess(text.index('Venta #10'), text.index('Pago #3'))
        self.assertIn('Compra fiada Venta #10: +$1000.00', text)
        self.assertIn('Entrega/Pago Pago #3: -$300.00', text)
        self.assertIn('SALDO DEUDOR ACTUAL: $700.00', text)

    def test_statement_pdf_uses_ledger(self):
        response = self.client.get(reverse('customers:export_statement_pdf', args=[self.customer.id]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(bytes(response.content).startswith(b'%PDF'))

    def test_customer_form_saves_price_list_segment(self):
        # Auditoría 12-11 §1: la lista de precios del cliente la asigna Encargado o Administrador
        from core.decorators import ROLE_MANAGER, set_user_role
        set_user_role(self.user, ROLE_MANAGER)
        self.client.post(reverse('customers:customer_update', args=[self.customer.id]), {
            'full_name': 'Doña Rosa', 'dni_cuit': '27111222', 'price_list': self.mayorista.id,
        })

        self.customer.refresh_from_db()
        self.assertEqual(self.customer.price_list, self.mayorista)


class CustomerDailyConsumptionTests(TestCase):
    """Consumo por día de un cliente (pedido 03-11: cuánto lleva PedidosYa por día)."""

    def setUp(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from products.models import Product
        from sales.models import Sale, SaleDetail

        operator = User.objects.create_user(username='encargada', password='pass12345', is_staff=True)
        self.client.force_login(operator)
        self.cliente = Customer.objects.create(full_name='PedidosYa', dni_cuit='30715000001')
        otro = Customer.objects.create(full_name='Otro', dni_cuit='20111111')
        coca = Product.objects.create(name='Coca-Cola 2,25 L', price=Decimal('3000.00'))
        pan = Product.objects.create(name='Pan francés', price=Decimal('2000.00'), unit='kg')
        ar = ZoneInfo('America/Argentina/Buenos_Aires')

        def venta(cliente, cuando, items, status=Sale.STATUS_COMPLETED):
            sale = Sale.objects.create(customer=cliente, total_amount=Decimal('0'), status=status)
            Sale.objects.filter(pk=sale.pk).update(fecha_hora=cuando.replace(tzinfo=ar))
            total = Decimal('0')
            for prod, qty in items:
                d = SaleDetail.objects.create(sale=sale, product=prod, quantity=Decimal(qty), price=prod.price)
                total += d.subtotal
            Sale.objects.filter(pk=sale.pk).update(total_amount=total)

        # 01-11: dos retiros (uno a las 23:30 hora local: en UTC ya es 02-11, debe contar en el 01-11)
        venta(self.cliente, datetime(2026, 11, 1, 10, 0), [(coca, '2'), (pan, '1.500')])
        venta(self.cliente, datetime(2026, 11, 1, 23, 30), [(coca, '1')])
        # 02-11: un retiro + uno anulado que no cuenta
        venta(self.cliente, datetime(2026, 11, 2, 12, 0), [(coca, '4')])
        venta(self.cliente, datetime(2026, 11, 2, 13, 0), [(coca, '10')], status=Sale.STATUS_CANCELLED)
        # Otro cliente, mismo día: no cuenta
        venta(otro, datetime(2026, 11, 2, 12, 0), [(coca, '7')])
        self.url = reverse('customers:customer_daily', args=[self.cliente.pk])
        self.rango = {'desde': '2026-10-01', 'hasta': '2026-11-30'}

    def test_totales_por_dia_en_hora_local_sin_anuladas(self):
        response = self.client.get(self.url, self.rango)
        self.assertEqual(response.status_code, 200)
        dias = {d['dia'].isoformat(): d for d in response.context['dias']}
        self.assertEqual(set(dias), {'2026-11-01', '2026-11-02'})
        self.assertEqual(dias['2026-11-01']['pedidos'], 2)
        self.assertEqual(dias['2026-11-01']['importe'], Decimal('12000.00'))
        self.assertEqual(dias['2026-11-01']['unidades'], Decimal('4.500'))
        self.assertEqual(dias['2026-11-02']['pedidos'], 1)
        self.assertEqual(dias['2026-11-02']['importe'], Decimal('12000.00'))
        self.assertEqual(response.context['totales']['importe'], Decimal('24000.00'))
        self.assertEqual(response.context['totales']['pedidos'], 3)

    def test_detalle_de_productos_de_un_dia(self):
        response = self.client.get(self.url, {**self.rango, 'dia': '2026-11-01'})
        self.assertEqual(response.status_code, 200)
        productos = {p['nombre']: p for p in response.context['productos']}
        self.assertEqual(productos['Coca-Cola 2,25 L']['cantidad'], Decimal('3.000'))
        self.assertEqual(productos['Coca-Cola 2,25 L']['importe'], Decimal('9000.00'))
        self.assertEqual(productos['Pan francés']['cantidad'], Decimal('1.500'))
        self.assertContains(response, 'Pan francés')

    def test_fechas_invalidas_no_rompen(self):
        response = self.client.get(self.url, {'desde': 'basura', 'hasta': '2026-13-45', 'dia': 'x'})
        self.assertEqual(response.status_code, 200)

    def test_ficha_del_cliente_enlaza_al_consumo_por_dia(self):
        response = self.client.get(reverse('customers:customer_detail', args=[self.cliente.pk]))
        self.assertContains(response, self.url)
