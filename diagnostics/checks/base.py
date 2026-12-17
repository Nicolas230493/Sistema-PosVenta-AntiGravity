"""
SPEC-38 §4.1: base de los chequeos de salud.

Cada chequeo es una clase con su código, título, explicación simple, por qué importa, área, severidad,
tipo de arreglo y quién lo ve. run() devuelve los hallazgos (Hit), uno por registro afectado.
Los chequeos con arreglo (✅ automático o 🛠 guiado) implementan preview() y apply(); el runner se
encarga de la confirmación, el motivo, la atomicidad, la idempotencia y el registro.

Agregar un chequeo nuevo = una clase nueva (con @register) y su prueba.
"""
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal

from django.urls import NoReverseMatch, reverse

# Áreas y quién las ve (§5 y §5.1)
AREA_INVENTORY = 'inventario'
AREA_CASH = 'caja'
AREA_MONEY = 'dinero'
AREA_PROMOS = 'promociones'
AREA_FISCAL = 'fiscal'
AREA_MASTER = 'maestros'
AREA_SYSTEM = 'sistema'
AREA_AUDIT = 'auditoria'
AREAS = [
    (AREA_INVENTORY, 'Inventario'),
    (AREA_CASH, 'Caja y ventas'),
    (AREA_MONEY, 'Dinero'),
    (AREA_PROMOS, 'Promociones'),
    (AREA_FISCAL, 'Fiscal'),
    (AREA_MASTER, 'Datos maestros'),
    (AREA_SYSTEM, 'Sistema'),
    (AREA_AUDIT, 'Auditoría técnica'),
]
AREA_LABELS = dict(AREAS)
DELEGABLE_AREAS = (AREA_INVENTORY, AREA_PROMOS)            # Encargado con diagnostico.ver
SUPERADMIN_AREAS = (AREA_SYSTEM, AREA_AUDIT)               # solo Superadmin

FIX_AUTO = 'auto'        # ✅ Automático seguro
FIX_GUIDED = 'guided'    # 🛠 Guiado
FIX_MANUAL = 'manual'    # 👨‍💻 Manual / programador
FIX_LABELS = {FIX_AUTO: '✅ Automático seguro', FIX_GUIDED: '🛠 Guiado', FIX_MANUAL: '👨‍💻 Manual / programador'}

MAX_HITS = 200


def url(name, *args):
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        return ''


def money(value):
    return Decimal(str(value if value is not None else 0)).quantize(Decimal('0.01'))


def qty(value):
    """Cantidad para mostrar: 28, 1.5, −2 (sin ceros de más)."""
    value = Decimal(str(value if value is not None else 0)).quantize(Decimal('0.001')).normalize()
    text = f"{value:f}"
    return text.replace('-', '−')


def record(label, link='', model='', pk=None):
    return {'label': str(label)[:120], 'url': link, 'model': model, 'id': pk}


def stable(data):
    return json.loads(json.dumps(data, sort_keys=True, default=str))


def data_hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class Hit:
    key: str
    message: str
    records: list = field(default_factory=list)
    data: dict = field(default_factory=dict)
    tech: str = ''               # resumen técnico sin datos personales (para el reporte)
    severity: str = None         # si el chequeo tiene severidad variable (🔴/🟠)
    audit_codes: list = field(default_factory=list)


class NotApplicable(Exception):
    """El chequeo no aplica en esta instalación (p. ej. no hay factura electrónica)."""


class Check:
    code = ''
    title = ''
    explanation = ''      # qué detecta, en simple
    why = ''              # por qué importa
    area = AREA_INVENTORY
    severity = 'aviso'
    fix_kind = FIX_MANUAL
    heavy = False         # se corre aparte (--incluir-pesados o --solo-auditoria)
    audit_codes = ()      # códigos de audit_system_bugs que este chequeo cubre
    bulk_option = None    # opción usada al arreglar en lote (los ✅ no la necesitan)

    # ------------------------------------------------------------ detección
    def applicable(self):
        """Lanza NotApplicable(motivo) si el chequeo no corresponde en esta instalación."""

    def run(self):
        raise NotImplementedError

    # ------------------------------------------------------------ arreglo
    @property
    def can_apply(self):
        return self.fix_kind != FIX_MANUAL and type(self).apply is not Check.apply

    def options(self, finding):
        """Opciones del arreglo guiado: [{'value', 'label', 'input': None|'number'|'text'}]."""
        return []

    def links(self, finding):
        """Atajos para resolver a mano (Ir a la ficha, Ir a Cerrar caja…): [(texto, url)]."""
        return []

    def preview(self, finding, option=None, params=None):
        """Líneas de "Esto va a pasar: …"."""
        return []

    def apply(self, finding, *, option=None, params=None, user=None):
        """Aplica el arreglo (dentro de la transacción del runner). Devuelve {action, before, after}."""
        raise NotImplementedError

    def default_option(self, finding):
        opts = self.options(finding)
        return opts[0]['value'] if opts else None

    def validate_option(self, finding, option):
        values = [o['value'] for o in self.options(finding)]
        if values and option not in values:
            from ..runner import FixError
            raise FixError('Elegí una de las opciones del arreglo.')

    def __repr__(self):
        return f"<Check {self.code}>"
