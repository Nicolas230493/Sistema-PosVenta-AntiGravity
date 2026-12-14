from uuid import uuid4
from decimal import Decimal, ROUND_HALF_UP

from django.db import models
from django.contrib.auth.models import User
from products.models import Product
from customers.models import Customer
from finance.models import PaymentMethod
from finance.models import CashSession

class Sale(models.Model):
    STATUS_COMPLETED = 'COMPLETED'
    STATUS_RESERVED = 'RESERVED'
    STATUS_CANCELLED = 'CANCELLED'
    STATUS_CHOICES = [
        (STATUS_COMPLETED, 'Completada'),
        (STATUS_RESERVED, 'Apartado / Pedido con Seña'),
        (STATUS_CANCELLED, 'Anulada'),
    ]

    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, verbose_name="Vendedor")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name='sales', verbose_name="Cliente", null=True, blank=True)
    cash_session = models.ForeignKey(CashSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='sales', verbose_name="Sesión de Caja")
    client_uuid = models.UUIDField(null=True, blank=True, unique=True, verbose_name="UUID Cliente (Offline)")
    fecha_hora = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="Fecha y Hora")
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Total")
    tax_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Monto IVA")
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Descuento Manual")
    points_redeemed = models.IntegerField(default=0, verbose_name="Puntos Canjeados")
    points_discount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Descuento por Puntos")
    promo_discount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Descuento por Promos")
    surcharge_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Recargo")
    # Método principal (el de mayor monto). El detalle de cobro está en SalePayment.
    payment_method = models.ForeignKey(PaymentMethod, on_delete=models.PROTECT, null=True, verbose_name="Método de Pago")
    payment_method_old = models.CharField(max_length=10, null=True, blank=True) # Temporal para migración
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_COMPLETED, db_index=True, verbose_name="Estado")
    is_cancelled = models.BooleanField(default=False, verbose_name="Anulada")
    cancel_reason = models.TextField(blank=True, null=True, verbose_name="Motivo de Anulación")
    cancelled_at = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de Anulación")
    cancelled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='cancelled_sales', verbose_name="Anulada por")
    # SPEC-FIX-25 BUG-04: al anular, ¿se devolvió lo cobrado (True) o lo retuvo el comercio (False)?
    refund_on_cancel = models.BooleanField(default=True, verbose_name="Cobro devuelto al anular")
    # SPEC-35: valorización de ventas offline con el precio vigente al momento de vender
    offline_flags = models.JSONField(default=list, blank=True, verbose_name="Marcas offline")
    client_created_at = models.DateTimeField(null=True, blank=True, verbose_name="Hora informada por el equipo")
    effective_at = models.DateTimeField(null=True, blank=True, verbose_name="Hora usada para valorizar")
    offline_total_diff = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                             verbose_name="Diferencia con el total mostrado")

    @property
    def net_amount(self):
        return self.total_amount - self.tax_amount

    @property
    def amount_paid(self):
        # Con prefetch_related('payments') suma en memoria (evita una consulta por venta en listados)
        if 'payments' in getattr(self, '_prefetched_objects_cache', {}):
            return sum((p.amount for p in self.payments.all()), Decimal('0.00'))
        return self.payments.aggregate(total=models.Sum('amount'))['total'] or Decimal('0.00')

    @property
    def balance_due(self):
        return self.total_amount - self.amount_paid

    @property
    def is_mixed_payment(self):
        return self.payments.count() > 1

    def save(self, *args, **kwargs):
        if self.status == self.STATUS_CANCELLED:
            self.is_cancelled = True
        elif self.is_cancelled:
            self.status = self.STATUS_CANCELLED
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Venta #{self.id}"

    class Meta:
        verbose_name = "Venta"
        verbose_name_plural = "Ventas"
        ordering = ['-fecha_hora']

class SaleDetail(models.Model):
    sale = models.ForeignKey(Sale, related_name='details', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True)
    quantity = models.DecimalField(max_digits=10, decimal_places=3, verbose_name="Cantidad")
    peso_kg = models.DecimalField(max_digits=8, decimal_places=3, null=True, blank=True, verbose_name="Peso (kg)")
    price = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Precio Unitario")
    # SPEC-FIN-06 §6.2: costo congelado al momento de la venta (rentabilidad histórica)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Costo Unitario (Histórico)")
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=21.00, verbose_name="Tasa de IVA (%)")
    tax_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Monto IVA")
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Subtotal")

    def save(self, *args, **kwargs):
        # El subtotal de un pack (2x1) no es cantidad × precio redondeado: create_sale lo pasa exacto
        # con keep_subtotal=True; en el resto de los casos se recalcula
        if not getattr(self, 'keep_subtotal', False):
            self.subtotal = (self.quantity * self.price).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        super().save(*args, **kwargs)

class SalePayment(models.Model):
    """SPEC-POS-08 §8.1: una venta puede cobrarse con varios medios de pago."""
    sale = models.ForeignKey(Sale, related_name='payments', on_delete=models.CASCADE, verbose_name="Venta")
    payment_method = models.ForeignKey(PaymentMethod, on_delete=models.PROTECT, verbose_name="Método de Pago")
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Monto")
    reference = models.CharField(max_length=100, blank=True, default='', verbose_name="N° de Comprobante")
    # Turno en el que ingresó el dinero (la seña y el saldo de un apartado pueden cobrarse en turnos distintos)
    cash_session = models.ForeignKey(CashSession, on_delete=models.SET_NULL, null=True, blank=True, related_name='sale_payments', verbose_name="Sesión de Caja")
    date = models.DateTimeField(auto_now_add=True, verbose_name="Fecha")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Cobrado por")

    def __str__(self):
        return f"{self.payment_method} ${self.amount} (Venta #{self.sale_id})"

    class Meta:
        verbose_name = "Pago de Venta"
        verbose_name_plural = "Pagos de Venta"
        ordering = ['date', 'id']


class SaleReturn(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='returns', verbose_name="Venta Original")
    date = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de Devolución")
    reason = models.TextField(blank=True, null=True, verbose_name="Motivo")
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Total Devuelto")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, verbose_name="Procesado por")
    # SPEC-27: el reintegro sale por el medio con que se cobró la venta
    cash_session = models.ForeignKey('finance.CashSession', on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='sale_returns', verbose_name="Turno en que se reintegró")
    refund_cash = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Reintegrado en efectivo")
    refund_digital = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Reintegrado por medio digital")
    refund_other = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Reintegrado por otro medio")
    refund_current_account = models.DecimalField(max_digits=10, decimal_places=2, default=0,
                                                 verbose_name="Descontado de la cuenta corriente")
    points_removed = models.PositiveIntegerField(default=0, verbose_name="Puntos descontados")

    def __str__(self):
        return f"Devolución #{self.id} de Venta #{self.sale.id}"

    class Meta:
        verbose_name = "Devolución"
        verbose_name_plural = "Devoluciones"
        ordering = ['-date']

class SaleReturnDetail(models.Model):
    sale_return = models.ForeignKey(SaleReturn, related_name='details', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=10, decimal_places=3, verbose_name="Cantidad Devuelta")
    price_at_return = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Precio Unitario")

    def __str__(self):
        return f"{self.product.name} ({self.quantity})"

class Promotion(models.Model):
    """
    SPEC-37: una promoción. El cálculo vive en sales/promotions/engine.py (y su copia en
    static/js/pos-pricing.js). Campos que se reutilizan según el tipo:
    - discount_percentage: %, 2da unidad, día, horario, grupo, cupón, medio de pago y monto de compra.
    - fixed_qty: N (pack "N por $X" y N×M "llevá N"). pay_qty: M ("pagá M").
    - fixed_price: precio del pack, del combo o precio especial por unidad.
    """
    MODE_AUTO = 'AUTO'
    MODE_CHOOSE = 'CHOOSE'
    MODES = [(MODE_AUTO, 'Automática'), (MODE_CHOOSE, 'Para elegir en el POS')]
    TYPES = [
        ('PERCENT', 'Descuento Porcentual (%)'),
        ('FIXED_QTY', 'Precio Fijo por Cantidad (Ej: 3 por $5.000)'),
        ('NXM', '2x1 / 3x2 (Llevá N, pagá M)'),
        ('SECOND_UNIT', '2da unidad al X %'),
        ('DAY_DISCOUNT', 'Descuento por Día de la Semana'),
        ('HAPPY_HOUR', 'Horario (happy hour)'),
        ('SPECIAL_PRICE', 'Precio especial'),
        ('COMBO', 'Combo'),
        ('PAYMENT_METHOD', 'Por medio de pago'),
        ('GROUP', 'Descuento de grupo'),
        ('COUPON', 'Cupón'),
        ('CART_TOTAL', 'Por monto de compra'),
    ]
    # Tipos que se calculan por cantidad de unidades enteras
    QUANTITY_TYPES = ('FIXED_QTY', 'NXM', 'SECOND_UNIT', 'COMBO')
    WEEKDAYS = [(0, 'Lunes'), (1, 'Martes'), (2, 'Miércoles'), (3, 'Jueves'), (4, 'Viernes'), (5, 'Sábado'), (6, 'Domingo')]
    EXPIRY_PREFIX = 'Liquidación por vencimiento'

    name = models.CharField(max_length=100, verbose_name="Nombre de la Promo")
    promo_type = models.CharField(max_length=20, choices=TYPES, verbose_name="Tipo de Promo")
    mode = models.CharField(max_length=10, choices=MODES, default=MODE_AUTO, verbose_name="Modo")

    # Aplicación
    applies_to_all = models.BooleanField(default=False, verbose_name="Todo el negocio")
    products = models.ManyToManyField(Product, blank=True, related_name='promotions', verbose_name="Productos Incluidos")
    categories = models.ManyToManyField('products.Category', blank=True, related_name='promotions', verbose_name="Categorías Incluidas")
    excluded_products = models.ManyToManyField(Product, blank=True, related_name='excluded_from_promotions',
                                               verbose_name="Productos excluidos")

    # Valores
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name="Porcentaje Descuento")
    fixed_qty = models.IntegerField(default=0, verbose_name="Cantidad Requerida (Ej: 2)")
    pay_qty = models.PositiveIntegerField(default=0, verbose_name="Cantidad que se paga (N×M)")
    fixed_price = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Precio Total del Pack")
    day_of_week = models.IntegerField(null=True, blank=True, choices=WEEKDAYS, verbose_name="Día de Aplicación")
    min_total = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Monto mínimo de compra")
    payment_method = models.ForeignKey(PaymentMethod, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='promotions', verbose_name="Medio de pago")
    coupon_code = models.CharField(max_length=40, null=True, blank=True, unique=True, verbose_name="Código de cupón")
    group_name = models.CharField(max_length=60, blank=True, default='', verbose_name="Grupo (jubilados, docentes…)")
    requires_proof = models.BooleanField(default=False, verbose_name="Pide dato de respaldo")
    only_group_customers = models.BooleanField(default=False, verbose_name="Solo clientes de ese grupo")

    # Vigencia
    start_date = models.DateField(verbose_name="Fecha Inicio")
    end_date = models.DateField(verbose_name="Fecha Fin")
    weekdays = models.JSONField(default=list, blank=True, verbose_name="Días de la semana (vacío: todos)")
    start_time = models.TimeField(null=True, blank=True, verbose_name="Desde la hora")
    end_time = models.TimeField(null=True, blank=True, verbose_name="Hasta la hora")
    active = models.BooleanField(default=True, verbose_name="Activa")

    # Límites
    combinable = models.BooleanField(default=True, verbose_name="Combinable con otras promos")
    max_discount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                       verbose_name="Tope de descuento por venta")
    max_uses = models.PositiveIntegerField(null=True, blank=True, verbose_name="Usos totales")
    one_per_customer = models.BooleanField(default=False, verbose_name="Un uso por cliente")

    created_at = models.DateTimeField(auto_now_add=True, null=True, verbose_name="Creada")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                   verbose_name="Creada por")

    def __str__(self):
        return f"{self.name} ({self.get_promo_type_display()})"

    @property
    def is_liquidation(self):
        return self.name.startswith(self.EXPIRY_PREFIX)

    def clean(self):
        from django.core.exceptions import ValidationError
        errors = {}
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors['end_date'] = 'La fecha de fin no puede ser anterior a la de inicio.'
        uses_percent = self.promo_type not in ('FIXED_QTY', 'NXM', 'SPECIAL_PRICE', 'COMBO')
        if uses_percent and not (Decimal('0.01') <= (self.discount_percentage or 0) <= Decimal('100')):
            errors['discount_percentage'] = 'El porcentaje tiene que estar entre 0,01 y 100.'
        if self.promo_type == 'PAYMENT_METHOD' and (self.discount_percentage or 0) >= 100:
            errors['discount_percentage'] = 'Por medio de pago, el porcentaje tiene que ser menor a 100.'
        if self.promo_type in ('FIXED_QTY', 'SPECIAL_PRICE', 'COMBO') and (self.fixed_price or 0) <= 0:
            errors['fixed_price'] = 'El precio tiene que ser mayor a $0.'
        if self.promo_type in ('FIXED_QTY', 'NXM') and (self.fixed_qty or 0) < 2:
            errors['fixed_qty'] = 'La cantidad tiene que ser 2 o más.'
        if self.promo_type == 'NXM' and not (1 <= (self.pay_qty or 0) < (self.fixed_qty or 0)):
            errors['pay_qty'] = 'Se paga al menos 1 y menos de lo que se lleva (ej.: llevá 3, pagá 2).'
        if self.promo_type == 'DAY_DISCOUNT' and self.day_of_week is None:
            errors['day_of_week'] = 'Elegí el día.'
        if self.promo_type == 'HAPPY_HOUR' and not (self.start_time and self.end_time):
            errors['start_time'] = 'Indicá el horario (desde y hasta).'
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            errors['end_time'] = 'La hora de fin tiene que ser posterior a la de inicio.'
        if self.promo_type == 'PAYMENT_METHOD' and not self.payment_method_id:
            errors['payment_method'] = 'Elegí el medio de pago.'
        if self.promo_type == 'COUPON' and not (self.coupon_code or '').strip():
            errors['coupon_code'] = 'Indicá el código del cupón.'
        if self.promo_type == 'CART_TOTAL' and (self.min_total or 0) <= 0:
            errors['min_total'] = 'Indicá el monto mínimo de compra.'
        if self.coupon_code:
            self.coupon_code = self.coupon_code.strip().upper()
        if self.max_discount is not None and self.max_discount <= 0:
            errors['max_discount'] = 'El tope tiene que ser mayor a $0.'
        if errors:
            raise ValidationError(errors)

    def weighed_conflicts(self, products=None, combo_products=None):
        """Productos por kg, litro o metro en una promo por cantidad (pack, N×M, 2da unidad o combo)."""
        if self.promo_type not in self.QUANTITY_TYPES:
            return []
        if self.promo_type == 'COMBO':
            items = combo_products if combo_products is not None else [i.product for i in self.combo_items.all()]
        else:
            items = products if products is not None else list(self.products.all())
        return [p.name for p in items if p.is_fractional]

    def full_clean_with_relations(self):
        """clean() más las validaciones que dependen de productos y combos (ya guardados)."""
        from django.core.exceptions import ValidationError
        self.full_clean()
        weighed = self.weighed_conflicts()
        if weighed:
            raise ValidationError(
                'Una promo por cantidad (pack, 2x1, 2da unidad o combo) solo admite productos por unidad. '
                'Quitá: ' + ', '.join(weighed) + '. Para pesables usá un descuento porcentual.')

    class Meta:
        verbose_name = "Promoción"
        verbose_name_plural = "Promociones"
        ordering = ['id']


class PromotionComboItem(models.Model):
    """SPEC-37: un producto (y su cantidad) de un combo."""
    promotion = models.ForeignKey(Promotion, on_delete=models.CASCADE, related_name='combo_items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='combo_items', verbose_name="Producto")
    quantity = models.PositiveIntegerField(default=1, verbose_name="Cantidad")

    class Meta:
        verbose_name = "Producto del combo"
        verbose_name_plural = "Productos del combo"
        unique_together = [('promotion', 'product')]


class SalePromotion(models.Model):
    """SPEC-37: una promo usada en una venta (lo que sale en el ticket, cupones y respaldo)."""
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='promotion_uses')
    promotion = models.ForeignKey(Promotion, on_delete=models.SET_NULL, null=True, related_name='uses')
    name = models.CharField(max_length=100, verbose_name="Nombre en el ticket")
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Descuento")
    chosen = models.BooleanField(default=False, verbose_name="Elegida en el POS")
    proof = models.CharField(max_length=120, blank=True, default='', verbose_name="Dato de respaldo")
    coupon_code = models.CharField(max_length=40, blank=True, default='', verbose_name="Cupón")
    customer = models.ForeignKey(Customer, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = "Promoción de la venta"
        verbose_name_plural = "Promociones de la venta"
        ordering = ['id']


class SaleLinePromotion(models.Model):
    """SPEC-37 §5.2: el descuento de una promo en una línea de la venta."""
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name='line_promotions')
    detail = models.ForeignKey(SaleDetail, on_delete=models.CASCADE, related_name='promotion_lines')
    promotion = models.ForeignKey(Promotion, on_delete=models.SET_NULL, null=True, related_name='line_uses')
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Descuento")

    class Meta:
        verbose_name = "Promoción por línea"
        verbose_name_plural = "Promociones por línea"


class POSTerminal(models.Model):
    uuid = models.UUIDField(unique=True, default=uuid4, editable=False)
    name = models.CharField(max_length=100)
    credential_digest = models.CharField(max_length=64, editable=False)
    registered_by = models.ForeignKey(User, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)

    def __str__(self):
        return self.name


class OfflineContext(models.Model):
    uuid = models.UUIDField(unique=True, default=uuid4, editable=False)
    operator = models.ForeignKey(User, on_delete=models.PROTECT)
    terminal = models.ForeignKey(POSTerminal, on_delete=models.PROTECT)
    cash_session = models.ForeignKey(CashSession, on_delete=models.PROTECT)
    issued_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    schema_version = models.PositiveSmallIntegerField(default=2)
    revoked_at = models.DateTimeField(null=True)
    last_seen_at = models.DateTimeField(null=True)
    announced_pending = models.PositiveIntegerField(default=0)


class OfflineOperation(models.Model):
    operation_id = models.UUIDField(unique=True)
    context = models.ForeignKey(OfflineContext, null=True, on_delete=models.PROTECT)
    terminal = models.ForeignKey(POSTerminal, null=True, on_delete=models.PROTECT)
    intake_terminal = models.ForeignKey(
        POSTerminal, null=True, on_delete=models.PROTECT, related_name='offline_intake',
    )
    synced_by = models.ForeignKey(User, on_delete=models.PROTECT)
    payload = models.JSONField()
    payload_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=16)
    sale = models.OneToOneField(Sale, null=True, on_delete=models.PROTECT)
    received_at = models.DateTimeField(auto_now_add=True)
    processed_at = models.DateTimeField(auto_now=True)
    error_code = models.CharField(max_length=40, blank=True)
    error_detail = models.CharField(max_length=300, blank=True)


class OfflineConflict(models.Model):
    operation = models.ForeignKey(OfflineOperation, related_name='conflicts', on_delete=models.PROTECT)
    code = models.CharField(max_length=40)
    submitted_hash = models.CharField(max_length=64)
    submitted_payload = models.JSONField(null=True)
    detected_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True)
    resolved_by = models.ForeignKey(User, null=True, on_delete=models.PROTECT)
    resolution = models.CharField(max_length=24, blank=True)
    notes = models.TextField(blank=True)
    reference = models.CharField(max_length=120, blank=True)
    history = models.JSONField(default=list, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['operation', 'code', 'submitted_hash'], name='offline_conflict_once',
        )]
