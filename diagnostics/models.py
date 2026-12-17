"""
SPEC-38: Centro de diagnóstico.

- ErrorEvent: errores agrupados por huella (servidor, navegador, sincronización, tareas, impresión…).
- CheckRun: cada revisión de los chequeos de salud ("el doctor").
- Finding: un problema detectado por un chequeo sobre un registro, con su estado.
- FixLog: cada arreglo aplicado (quién, cuándo, antes, después y motivo).
"""
from django.conf import settings
from django.db import models
from django.utils import timezone

from .version import version_key

SEV_CRITICAL = 'critico'
SEV_IMPORTANT = 'importante'
SEV_WARNING = 'aviso'
SEV_INFO = 'info'
SEVERITIES = [
    (SEV_CRITICAL, '🔴 Crítico'),
    (SEV_IMPORTANT, '🟠 Importante'),
    (SEV_WARNING, '🟡 Aviso'),
    (SEV_INFO, '🔵 Info'),
]
SEVERITY_RANK = {code: rank for rank, (code, _) in enumerate(SEVERITIES)}


class ErrorEvent(models.Model):
    CAT_SERVER = 'servidor'
    CAT_CLIENT = 'navegador'
    CAT_SYNC = 'sincronizacion'
    CAT_ARCA = 'arca'
    CAT_TASK = 'tarea'
    CAT_PRINT = 'impresion'
    CAT_BROKEN_LINK = 'enlace_roto'
    CATEGORIES = [
        (CAT_SERVER, 'Error del servidor'),
        (CAT_CLIENT, 'Error en el navegador'),
        (CAT_SYNC, 'Sincronización offline'),
        (CAT_ARCA, 'ARCA / factura electrónica'),
        (CAT_TASK, 'Tarea programada'),
        (CAT_PRINT, 'Impresión'),
        (CAT_BROKEN_LINK, 'Enlace roto'),
    ]
    SEV_CRITICAL, SEV_IMPORTANT, SEV_WARNING, SEV_INFO = SEV_CRITICAL, SEV_IMPORTANT, SEV_WARNING, SEV_INFO

    OPEN = 'abierto'
    RESOLVED = 'resuelto'
    REOPENED = 'reabierto'
    STATUSES = [(OPEN, 'Abierto'), (RESOLVED, 'Resuelto'), (REOPENED, 'Reabierto')]

    fingerprint = models.CharField(max_length=64, unique=True)
    code = models.CharField(max_length=12, unique=True, verbose_name="Código")
    category = models.CharField(max_length=20, choices=CATEGORIES, db_index=True, verbose_name="Categoría")
    severity = models.CharField(max_length=12, choices=SEVERITIES, default=SEV_IMPORTANT, verbose_name="Gravedad")
    exc_type = models.CharField(max_length=120, blank=True, default='', verbose_name="Tipo")
    message = models.CharField(max_length=500, blank=True, default='', verbose_name="Mensaje")
    location = models.CharField(max_length=300, blank=True, default='', verbose_name="Archivo y función")
    traceback = models.TextField(blank=True, default='', verbose_name="Traceback (sanitizado)")
    url = models.CharField(max_length=300, blank=True, default='', verbose_name="Última pantalla")
    method = models.CharField(max_length=10, blank=True, default='')
    pages = models.JSONField(default=list, blank=True, verbose_name="Pantallas afectadas")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name='+', verbose_name="Último usuario")
    role = models.CharField(max_length=40, blank=True, default='', verbose_name="Rol")
    device_id = models.CharField(max_length=64, blank=True, default='', verbose_name="Equipo")
    version = models.CharField(max_length=40, blank=True, default='', verbose_name="Última versión")
    first_version = models.CharField(max_length=40, blank=True, default='', verbose_name="Primera versión")
    extra = models.JSONField(default=dict, blank=True)
    count = models.PositiveIntegerField(default=1, verbose_name="Cantidad")
    first_seen = models.DateTimeField(default=timezone.now, verbose_name="Primera vez")
    last_seen = models.DateTimeField(default=timezone.now, db_index=True, verbose_name="Última vez")
    # Ventana de 24 h para el chequeo sistema.errores (más de 10 en 24 h)
    window_start = models.DateTimeField(default=timezone.now)
    window_count = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=10, choices=STATUSES, default=OPEN, verbose_name="Estado")
    resolved_in_version = models.CharField(max_length=40, blank=True, default='', verbose_name="Resuelto en versión")
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Error registrado"
        verbose_name_plural = "Errores registrados"
        ordering = ['-last_seen']

    def __str__(self):
        return f"{self.code} {self.get_category_display()}: {self.message[:60]}"

    @property
    def is_open(self):
        return self.status != self.RESOLVED

    def mark_resolved(self, *, user, version):
        self.status = self.RESOLVED
        self.resolved_in_version = version
        self.resolved_by = user
        self.resolved_at = timezone.now()
        self.save(update_fields=['status', 'resolved_in_version', 'resolved_by', 'resolved_at'])

    def reopens_with(self, version):
        """§5: un error resuelto en la versión X se reabre si vuelve a pasar en una versión posterior."""
        if self.status != self.RESOLVED:
            return False
        return version_key(version) > version_key(self.resolved_in_version)


class CheckRun(models.Model):
    TRIGGER_COMMAND = 'comando'
    TRIGGER_MANUAL = 'manual'
    TRIGGERS = [(TRIGGER_COMMAND, 'Comando / tarea programada'), (TRIGGER_MANUAL, 'Revisar ahora')]

    started_at = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    trigger = models.CharField(max_length=10, choices=TRIGGERS, default=TRIGGER_MANUAL)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    checks = models.JSONField(default=list, blank=True)            # códigos que corrieron
    failed_checks = models.JSONField(default=list, blank=True)     # [{code, title, error}]
    not_applicable = models.JSONField(default=list, blank=True)    # [{code, reason}]
    counts = models.JSONField(default=dict, blank=True)            # {severidad: hallazgos abiertos}
    version = models.CharField(max_length=40, blank=True, default='')

    class Meta:
        verbose_name = "Revisión de diagnóstico"
        verbose_name_plural = "Revisiones de diagnóstico"
        ordering = ['-started_at']


class Finding(models.Model):
    OPEN = 'abierto'
    FIXED = 'arreglado'
    IGNORED = 'ignorado'
    REOPENED = 'reabierto'
    STATUSES = [(OPEN, 'Abierto'), (FIXED, 'Arreglado'), (IGNORED, 'Ignorado'), (REOPENED, 'Reabierto')]
    VISIBLE_STATUSES = (OPEN, REOPENED)

    check_code = models.CharField(max_length=60, db_index=True, verbose_name="Chequeo")
    record_key = models.CharField(max_length=120, default='', blank=True, verbose_name="Registro")
    area = models.CharField(max_length=20, db_index=True)
    severity = models.CharField(max_length=12, choices=SEVERITIES)
    fix_kind = models.CharField(max_length=10)
    message = models.CharField(max_length=500, verbose_name="Qué pasa")
    tech_summary = models.CharField(max_length=500, blank=True, default='', verbose_name="Resumen técnico (sin datos personales)")
    records = models.JSONField(default=list, blank=True)       # [{label, url, model, id}]
    data = models.JSONField(default=dict, blank=True)          # datos para el arreglo y el reporte técnico
    audit_codes = models.JSONField(default=list, blank=True)   # códigos de audit_system_bugs que cubre
    data_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=STATUSES, default=OPEN, db_index=True)
    first_seen = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now)
    last_run = models.ForeignKey(CheckRun, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    ignored_reason = models.CharField(max_length=300, blank=True, default='')
    ignored_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    ignored_at = models.DateTimeField(null=True, blank=True)
    fixed_at = models.DateTimeField(null=True, blank=True)
    fixed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        verbose_name = "Hallazgo"
        verbose_name_plural = "Hallazgos"
        ordering = ['check_code', 'record_key']
        constraints = [models.UniqueConstraint(fields=['check_code', 'record_key'], name='diag_finding_unique')]

    def __str__(self):
        return f"{self.check_code} {self.record_key}: {self.message[:60]}"

    @property
    def is_visible(self):
        return self.status in self.VISIBLE_STATUSES

    @property
    def definition(self):
        from .checks.registry import get_check
        return get_check(self.check_code)


class FixLog(models.Model):
    finding = models.ForeignKey(Finding, null=True, blank=True, on_delete=models.SET_NULL, related_name='fixes')
    check_code = models.CharField(max_length=60, db_index=True)
    record_key = models.CharField(max_length=120, blank=True, default='')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    actor = models.CharField(max_length=60, blank=True, default='', verbose_name="Quién (texto)")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    option = models.CharField(max_length=60, blank=True, default='')
    action = models.CharField(max_length=300, verbose_name="Qué cambió")
    reason = models.CharField(max_length=300, verbose_name="Motivo")
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    bulk_id = models.CharField(max_length=36, blank=True, default='', db_index=True)

    class Meta:
        verbose_name = "Arreglo aplicado"
        verbose_name_plural = "Historial de arreglos"
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.check_code} {self.record_key} ({self.created_at:%d/%m/%Y %H:%M})"
