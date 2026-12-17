from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator

class PaymentMethod(models.Model):
    name = models.CharField(max_length=50, unique=True, verbose_name="Nombre")
    is_digital = models.BooleanField(default=False, verbose_name="¿Es Digital/Banco?")
    active = models.BooleanField(default=True, verbose_name="Activo")

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Método de Pago"
        verbose_name_plural = "Métodos de Pago"

class CashSession(models.Model):
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, verbose_name="Cajero")
    start_date = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="Apertura")
    end_date = models.DateTimeField(null=True, blank=True, verbose_name="Cierre")
    initial_amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], verbose_name="Monto Inicial")
    total_sales_cash = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)], verbose_name="Ventas Efectivo")
    total_sales_digital = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)], verbose_name="Ventas Digital/Otros")
    total_expenses = models.DecimalField(max_digits=10, decimal_places=2, default=0, validators=[MinValueValidator(0)], verbose_name="Egresos")
    expected_final_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0, verbose_name="Final Esperado")
    real_final_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)], verbose_name="Final Real")
    is_open = models.BooleanField(default=True, verbose_name="¿Caja Abierta?")
    notes = models.TextField(null=True, blank=True, verbose_name="Observaciones")
    # SPEC-FIN-06 §6.1: arqueo ciego. Lo declarado lo informa el cajero; lo esperado se calcula en el servidor al cerrar.
    declared_cash = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)], verbose_name="Efectivo Declarado")
    declared_digital = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)], verbose_name="Digital Declarado")
    expected_cash = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, verbose_name="Efectivo Esperado")
    expected_digital = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, verbose_name="Digital Esperado")
    difference = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, verbose_name="Diferencia (Sobrante/Faltante)")
    # SPEC-FIN-22 §22.2: cambio que queda en el cajón; el resto del efectivo declarado se rinde a Caja Grande
    next_shift_float = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)], verbose_name="Fondo para el Próximo Turno")

    @classmethod
    def get_active(cls, *, for_update=False):
        """SPEC-POS-03 §4.2: turno activo = última sesión abierta, sin filtrar por fecha ni usuario."""
        sessions = cls.objects.filter(is_open=True).order_by('-id')
        if for_update:
            sessions = sessions.select_for_update()
        return sessions.first()

    def __str__(self):
        return f"Caja {self.id} - {self.user.username if self.user else 'N/A'} ({'Abierta' if self.is_open else 'Cerrada'})"

    class Meta:
        verbose_name = "Arqueo de Caja"
        verbose_name_plural = "Arqueos de Caja"
        ordering = ['-start_date']
        constraints = [
            models.UniqueConstraint(
                fields=['is_open'],
                condition=models.Q(is_open=True),
                name='unique_open_cash_session'
            )
        ]

class CashExpense(models.Model):
    KIND_EXPENSE = 'EXPENSE'
    KIND_SUPPLIER_PAYMENT = 'SUPPLIER_PAYMENT'
    KIND_TREASURY_TRANSFER = 'TREASURY_TRANSFER'
    KIND_REFUND = 'SALE_REFUND'
    KINDS = [
        (KIND_EXPENSE, 'Gasto de Caja'),
        (KIND_SUPPLIER_PAYMENT, 'Pago a Proveedor'),
        (KIND_TREASURY_TRANSFER, 'Retiro a Caja Grande'),
        (KIND_REFUND, 'Devolución a cliente'),
    ]
    session = models.ForeignKey(CashSession, related_name='expenses', on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)], verbose_name="Monto")
    description = models.CharField(max_length=255, verbose_name="Concepto")
    # Los pagos a proveedores salen de la caja pero no son gasto: el costo ya está en el CMV.
    # Los retiros a Caja Grande (SPEC-FIN-22) tampoco: el dinero solo cambia de caja.
    kind = models.CharField(max_length=20, choices=KINDS, default=KIND_EXPENSE, verbose_name="Tipo")
    date = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Egreso: {self.description} (${self.amount})"


class TreasuryAccount(models.Model):
    """
    SPEC-FIN-22 §22.1: Caja Grande / Tesorería. Registro único con los saldos acumulados;
    solo cambia a través de finance.treasury (cada cambio deja un TreasuryMovement).
    """
    cash_balance = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Efectivo en Caja Fuerte")
    digital_balance = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="Saldo Digital / Bancos")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Última actualización")

    @classmethod
    def get(cls):
        account, _ = cls.objects.get_or_create(pk=1)
        return account

    @property
    def total_balance(self):
        return self.cash_balance + self.digital_balance

    def __str__(self):
        return "Caja Grande"

    class Meta:
        verbose_name = "Caja Grande (Tesorería)"
        verbose_name_plural = "Caja Grande (Tesorería)"


class TreasuryMovement(models.Model):
    """SPEC-FIN-22: libro mayor continuo de la Caja Grande."""
    IN = 'IN'
    OUT = 'OUT'
    DIRECTIONS = [(IN, 'Ingreso'), (OUT, 'Egreso')]

    CASH = 'CASH'
    DIGITAL = 'DIGITAL'
    CHANNELS = [(CASH, 'Efectivo'), (DIGITAL, 'Digital / Banco')]

    SHIFT_CLOSE_CASH = 'SHIFT_CLOSE_CASH'
    SHIFT_CLOSE_DIGITAL = 'SHIFT_CLOSE_DIGITAL'
    SHIFT_RELIEF = 'SHIFT_RELIEF'
    CAPITAL_IN = 'CAPITAL_IN'
    OTHER_IN = 'OTHER_IN'
    SUPPLIER_PAYMENT = 'SUPPLIER_PAYMENT'
    PAYROLL = 'PAYROLL'
    PURCHASE_EXPENSE = 'PURCHASE_EXPENSE'
    FIXED_EXPENSE = 'FIXED_EXPENSE'
    ADMIN_EXPENSE = 'ADMIN_EXPENSE'
    OWNER_DRAW = 'OWNER_DRAW'
    FLOAT_TO_POS = 'FLOAT_TO_POS'
    CATEGORIES = [
        (SHIFT_CLOSE_CASH, 'Rendición de Turno (Efectivo)'),
        (SHIFT_CLOSE_DIGITAL, 'Rendición de Turno (Digital)'),
        (SHIFT_RELIEF, 'Alivio de Caja'),
        (CAPITAL_IN, 'Aporte de Capital'),
        (OTHER_IN, 'Otros Ingresos'),
        (SUPPLIER_PAYMENT, 'Pago a Proveedor'),
        (PAYROLL, 'Sueldos y Adelantos'),
        (PURCHASE_EXPENSE, 'Compras de Mercadería / Insumos'),
        (FIXED_EXPENSE, 'Servicios / Alquiler / Impuestos'),
        (ADMIN_EXPENSE, 'Gastos Varios de Administración'),
        (OWNER_DRAW, 'Retiro Personal del Dueño'),
        (FLOAT_TO_POS, 'Fondeo a Caja Chica'),
    ]
    IN_CATEGORIES = (SHIFT_CLOSE_CASH, SHIFT_CLOSE_DIGITAL, SHIFT_RELIEF, CAPITAL_IN, OTHER_IN)
    # §22.4: únicos egresos que restan en la Ganancia Neta
    OPERATING_EXPENSE_CATEGORIES = (PAYROLL, PURCHASE_EXPENSE, FIXED_EXPENSE, ADMIN_EXPENSE)
    # Asientos automáticos: no se cargan a mano desde el panel
    AUTOMATIC_CATEGORIES = (SHIFT_CLOSE_CASH, SHIFT_CLOSE_DIGITAL, SHIFT_RELIEF, SUPPLIER_PAYMENT)

    direction = models.CharField(max_length=3, choices=DIRECTIONS, verbose_name="Sentido")
    channel = models.CharField(max_length=10, choices=CHANNELS, verbose_name="Canal")
    category = models.CharField(max_length=25, choices=CATEGORIES, verbose_name="Categoría")
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0)], verbose_name="Monto")
    description = models.CharField(max_length=255, blank=True, default='', verbose_name="Concepto")
    date = models.DateTimeField(auto_now_add=True, verbose_name="Fecha")
    related_session = models.ForeignKey(CashSession, on_delete=models.PROTECT, null=True, blank=True, related_name='treasury_movements', verbose_name="Turno de Caja Chica")
    cash_expense = models.OneToOneField(CashExpense, on_delete=models.PROTECT, null=True, blank=True, related_name='treasury_movement', verbose_name="Retiro de Caja Chica")
    cash_balance_after = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Efectivo Resultante")
    digital_balance_after = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Digital Resultante")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Registrado por")

    @property
    def signed_amount(self):
        return self.amount if self.direction == self.IN else -self.amount

    def __str__(self):
        return f"{self.get_category_display()} {self.get_direction_display()} ${self.amount}"

    class Meta:
        verbose_name = "Movimiento de Caja Grande"
        verbose_name_plural = "Movimientos de Caja Grande"
        ordering = ['-date', '-id']
        constraints = [
            # §22.2: un turno cerrado rinde a Caja Grande una sola vez por canal
            models.UniqueConstraint(
                fields=['related_session', 'category'],
                condition=models.Q(category__in=['SHIFT_CLOSE_CASH', 'SHIFT_CLOSE_DIGITAL']),
                name='unique_shift_close_transfer',
            ),
        ]


class PosDevice(models.Model):
    """
    SPEC-PROD-30 §30.3.1: cada navegador con el POS informa cuántas ventas offline tiene sin sincronizar
    (static/js/device-report.js). close_session no cierra la caja mientras algún equipo informe pendientes.
    """
    device_id = models.CharField(max_length=64, unique=True, verbose_name="Equipo")
    label = models.CharField(max_length=80, blank=True, default='', verbose_name="Descripción")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Último usuario")
    pending_sales = models.PositiveIntegerField(default=0, verbose_name="Ventas sin sincronizar")
    last_seen = models.DateTimeField(db_index=True, verbose_name="Último aviso")
    # SPEC-38: desde cuándo tiene ventas sin sincronizar (caja.offline_pendiente) y aviso pedido desde el Centro
    pending_since = models.DateTimeField(null=True, blank=True, verbose_name="Con pendientes desde")
    reminder_requested_at = models.DateTimeField(null=True, blank=True, verbose_name="Aviso de sincronizar pedido")

    class Meta:
        verbose_name = "Equipo POS"
        verbose_name_plural = "Equipos POS"

    def __str__(self):
        who = self.user.username if self.user else 'sin usuario'
        return f"{self.label or 'Equipo'} ({who})"
