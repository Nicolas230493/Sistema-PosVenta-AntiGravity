from django.db import models
from django.contrib.auth.models import User

class ActivityLog(models.Model):
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, verbose_name="Usuario")
    action = models.CharField(max_length=255, verbose_name="Acción")
    module = models.CharField(max_length=100, verbose_name="Módulo")
    timestamp = models.DateTimeField(auto_now_add=True, verbose_name="Fecha y Hora")
    details = models.TextField(blank=True, null=True, verbose_name="Detalles")
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        verbose_name = "Log de Auditoría"
        verbose_name_plural = "Logs de Auditoría"
        ordering = ['-timestamp']

    def __str__(self):
        return f"{self.user} - {self.action} ({self.timestamp})"

class LoginThrottle(models.Model):
    """
    SPEC-PROD-30 §30.2.2: intentos fallidos de login por usuario ("user:<nombre>") o por IP ("ip:<dirección>").
    En la base y no en memoria: con varios procesos de gunicorn un contador en memoria se reparte.
    """
    key = models.CharField(max_length=190, unique=True)
    failures = models.PositiveIntegerField(default=0)
    first_failure = models.DateTimeField(null=True, blank=True)
    locked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Bloqueo de login"
        verbose_name_plural = "Bloqueos de login"

    def __str__(self):
        return f"{self.key} ({self.failures} fallos)"


class ConfiguracionSistema(models.Model):
    nombre_empresa = models.CharField(max_length=100, default="Impulso Smart")
    color_primario = models.CharField(max_length=7, default="#0ea5e9")
    modo_oscuro = models.BooleanField(default=True)
    logo = models.ImageField(upload_to='logos/', blank=True, null=True)
    # SPEC-INV-09 §9.1: ventana de alerta de vencimientos en el Dashboard
    dias_alerta_vencimiento = models.PositiveIntegerField(default=7, verbose_name="Días de alerta de vencimiento")
    # Etiquetas de balanza EAN-13 (prefijo 20-29): 2X + PLU + valor (peso o importe) + dígito verificador
    BALANZA_PESO = 'peso'
    BALANZA_IMPORTE = 'importe'
    BALANZA_FORMATOS = [
        (BALANZA_PESO, 'Peso en gramos'),
        (BALANZA_IMPORTE, 'Importe en pesos'),
    ]
    balanza_formato = models.CharField(max_length=10, choices=BALANZA_FORMATOS, default=BALANZA_PESO,
                                       verbose_name="La etiqueta de la balanza trae")
    # SPEC-BLIND-28 §28.2: None = usar settings.CASHIER_BLIND_MODE; True = ciego; False = visible
    arqueo_ciego = models.BooleanField(
        null=True, blank=True, default=None, verbose_name="Arqueo ciego para Cajeros y Encargados",
        help_text="Ciego: no ven el efectivo esperado ni lo recaudado. Visible: lo ven antes de cerrar.")
    balanza_digitos_plu = models.PositiveSmallIntegerField(choices=[(4, '4 dígitos'), (5, '5 dígitos'), (6, '6 dígitos')],
                                                           default=5, verbose_name="Dígitos del PLU en la etiqueta")

    class Meta:
        verbose_name = "Configuración del Sistema"

    def __str__(self):
        return self.nombre_empresa

    @classmethod
    def get_config(cls):
        config, created = cls.objects.get_or_create(id=1)
        return config



class RoleCapability(models.Model):
    """
    SPEC-33: qué funciones del catálogo (core/capabilities.py) tiene cada rol configurable.
    Si falta la fila se usa el valor de fábrica del catálogo.
    """
    ROLE_CHOICES = [("cajero", "Cajero"), ("encargado", "Encargado")]

    role = models.CharField(max_length=20, choices=ROLE_CHOICES, verbose_name="Rol")
    code = models.CharField(max_length=60, verbose_name="Función")
    enabled = models.BooleanField(verbose_name="Habilitada")
    updated_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+', verbose_name="Modificado por")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="Última modificación")

    class Meta:
        verbose_name = "Permiso por rol"
        verbose_name_plural = "Permisos por rol"
        constraints = [models.UniqueConstraint(fields=["role", "code"], name="role_capability_unique")]

    def __str__(self):
        return f"{self.get_role_display()} · {self.code}: {'sí' if self.enabled else 'no'}"
