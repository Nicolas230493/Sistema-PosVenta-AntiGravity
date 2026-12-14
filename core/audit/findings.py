"""SPEC-AUDIT-26: hallazgos del auditor y su clasificación por severidad."""
from dataclasses import asdict, dataclass, field

CRITICO = 'CRÍTICO'
ALTO = 'ALTO'
MEDIO = 'MEDIO'
BAJO = 'BAJO'
SEVERITIES = (CRITICO, ALTO, MEDIO, BAJO)
SEVERITY_RANK = {name: rank for rank, name in enumerate(SEVERITIES)}

LAYER_NAMES = {
    1: 'Integridad contable',
    2: 'Stock, pesables y balanza',
    3: 'Frontend, DOM y localización',
    4: 'Seguridad y permisos',
    5: 'PWA offline y concurrencia',
}


@dataclass
class Finding:
    layer: int
    severity: str
    code: str
    title: str
    detail: str = ''
    file: str = ''
    line: int = 0
    reproduce: str = ''
    fix: str = ''

    @property
    def location(self):
        if not self.file:
            return ''
        return f"{self.file}:{self.line}" if self.line else self.file

    def as_dict(self):
        data = asdict(self)
        data['location'] = self.location
        return data


# SPEC-PROD-30 §30.4.2: falsos positivos revisados. Se aceptan por firma exacta (código + archivo +
# fragmento del código señalado): si aparece otro caso con el mismo código, se sigue reportando.
ACCEPTED = [
    {
        'code': 'L2-TRUNCA',
        'file': 'templates/sales/pos.html',
        'detail_contains': 'item.fractional ? Math.round(value * 1000) / 1000 : Math.round(value)',
        'reason': ('Falso positivo (revisado 05-11 y 09-11): el redondeo a entero es solo para productos por unidad; '
                   'los fraccionables (kg, l, m) redondean a 3 decimales en la misma línea.'),
    },
    {
        'code': 'L2-BALANZA-TOPE',
        'file': 'products/barcodes.py',
        'detail_contains': 'importe máximo $99.999',
        'reason': ('Límite del formato EAN-13 de balanza (revisado 27-11): queda explicado en Configuración, '
                   'junto al formato de etiqueta; las piezas caras se etiquetan por peso.'),
    },
    {
        'code': 'L2-PACK-ENTERO',
        'file': 'sales/models.py',
        'detail_contains': 'Promotion.fixed_qty es IntegerField',
        'reason': ('Revisado 27-11: el alta de promos (sales/admin.py) rechaza un pack con productos pesables y el '
                   'campo indica que son unidades enteras. Para pesables se usa descuento porcentual.'),
    },
    {
        'code': 'L2-TRUNCA',
        'file': 'sales/models.py',
        'detail_contains': 'pay_qty = models.PositiveIntegerField',
        'reason': ('Revisado 14-12 (SPEC-37): cantidades de un pack, N×M o combo, que por definición son unidades '
                   'enteras ("llevá 3, pagá 2"). El formulario, el Admin y el modelo rechazan esas promos con '
                   'productos por kg, litro o metro.'),
    },
    {
        'code': 'L2-TRUNCA',
        'file': 'sales/models.py',
        'detail_contains': 'quantity = models.PositiveIntegerField(default=1, verbose_name="Cantidad")',
        'reason': ('Revisado 14-12 (SPEC-37): cantidades de un pack, N×M o combo, que por definición son unidades '
                   'enteras ("llevá 3, pagá 2"). El formulario, el Admin y el modelo rechazan esas promos con '
                   'productos por kg, litro o metro.'),
    },
    {
        'code': 'L2-TRUNCA',
        'file': 'sales/promotions/engine.py',
        'detail_contains': "qty=int(get('fixed_qty') or 0), pay=int(get('pay_qty') or 0)",
        'reason': ('Revisado 14-12 (SPEC-37): cantidades de un pack, N×M o combo, que por definición son unidades '
                   'enteras ("llevá 3, pagá 2"). El formulario, el Admin y el modelo rechazan esas promos con '
                   'productos por kg, litro o metro.'),
    },
    {
        'code': 'L2-TRUNCA',
        'file': 'sales/promotions/forms.py',
        'detail_contains': "int(row['qty'])",
        'reason': ('Revisado 14-12 (SPEC-37): cantidades de un pack, N×M o combo, que por definición son unidades '
                   'enteras ("llevá 3, pagá 2"). El formulario, el Admin y el modelo rechazan esas promos con '
                   'productos por kg, litro o metro.'),
    },
    {
        'code': 'L2-TRUNCA',
        'file': 'static/js/pos-pricing.js',
        'detail_contains': 'Math.trunc(Number(promo.fixed_qty) || 0)',
        'reason': ('Revisado 14-12 (SPEC-37): cantidades de un pack, N×M o combo, que por definición son unidades '
                   'enteras ("llevá 3, pagá 2"). El formulario, el Admin y el modelo rechazan esas promos con '
                   'productos por kg, litro o metro.'),
    },
    {
        'code': 'L2-TRUNCA',
        'file': 'sales/promotions/views.py',
        'detail_contains': 'return str(int(qty)) if qty == qty.to_integral_value()',
        'reason': 'Revisado 14-12 (SPEC-37): solo da formato al texto de la vista previa; int() se usa cuando la cantidad ya es entera.',
    },
    {
        'code': 'L5-CAJA-CERRADA-COLA',
        'file': 'sales/services.py',
        'detail_contains': 'No hay una caja abierta',
        'reason': ('Revisado 27-11: el cierre de caja se bloquea mientras un equipo informa ventas sin sincronizar '
                   '(solo el Administrador lo fuerza y queda auditado). Con el modo offline seguro, lo que llegue '
                   'después queda en Conciliación offline, no en el turno siguiente.'),
    },
]


def accepted_reason(finding):
    for rule in ACCEPTED:
        if (finding.code == rule['code'] and finding.file == rule['file']
                and rule['detail_contains'] in (finding.detail or '')):
            return rule['reason']
    return None


@dataclass
class AuditReport:
    findings: list = field(default_factory=list)
    checks: list = field(default_factory=list)   # (layer, nombre del control, cantidad de casos revisados)
    skipped: list = field(default_factory=list)  # (layer, motivo)
    extras: dict = field(default_factory=dict)   # datos de apoyo (p. ej. matriz de acceso por rol)
    accepted: list = field(default_factory=list)  # (Finding, motivo): falsos positivos aceptados, no cuentan

    def add(self, *args, **kwargs):
        finding = Finding(*args, **kwargs)
        reason = accepted_reason(finding)
        if reason:
            self.accepted.append((finding, reason))
        else:
            self.findings.append(finding)
        return finding

    def check(self, layer, name, count=None):
        self.checks.append((layer, name, count))

    def skip(self, layer, reason):
        self.skipped.append((layer, reason))

    def sorted_findings(self):
        return sorted(self.findings, key=lambda f: (SEVERITY_RANK[f.severity], f.layer, f.code, f.file, f.line))

    def count_by_severity(self):
        counts = {name: 0 for name in SEVERITIES}
        for finding in self.findings:
            counts[finding.severity] += 1
        return counts

    def worst_rank(self):
        return min((SEVERITY_RANK[f.severity] for f in self.findings), default=len(SEVERITIES))
