"""
SPEC-38 §4.1: las 5 capas de audit_system_bugs como chequeos del catálogo (solo Superadmin).

Lo que una capa detecta y ya cubre un chequeo del catálogo (venta.totales, tesoreria.saldo…) no se
repite acá: cada chequeo declara en `audit_codes` qué códigos del auditor cubre. El resto de los
hallazgos de la capa aparece como un hallazgo 👨‍💻 por código.

Las capas 1 y 2 (datos y código, rápidas) corren todos los días. La 3 (escaneo de plantillas y JS) y
las pruebas en base temporal (capas 4, 5 y la parte dinámica de 1 y 2) son pesadas: corren con
`diagnostico --incluir-pesados` o `diagnostico --solo-auditoria` (= el viejo audit_system_bugs).
"""
from core.audit.findings import ALTO, BAJO, CRITICO, LAYER_NAMES, MEDIO, AuditReport

from .base import AREA_AUDIT, FIX_MANUAL, Check, Hit
from .registry import all_checks, register

SEVERITY_MAP = {CRITICO: 'critico', ALTO: 'importante', MEDIO: 'aviso', BAJO: 'info'}


def covered_codes():
    codes = set()
    for check in all_checks():
        if not check.code.startswith('auditoria.'):
            codes.update(check.audit_codes)
    return codes


def report_to_hits(report, layer):
    covered = covered_codes()
    grouped = {}
    for finding in report.sorted_findings():
        if finding.code in covered:
            continue
        grouped.setdefault(finding.code, []).append(finding)
    hits = []
    for code, findings in grouped.items():
        first = findings[0]
        worst = min(findings, key=lambda f: (CRITICO, ALTO, MEDIO, BAJO).index(f.severity))
        detail = ' | '.join(f.detail for f in findings[:3] if f.detail)
        hits.append(Hit(
            key=f'audit:{code}',
            message=f"{first.title}" + (f" ({len(findings)} casos)" if len(findings) > 1 else ''),
            data={'code': code, 'layer': layer, 'details': [f.as_dict() for f in findings[:5]]},
            severity=SEVERITY_MAP[worst.severity], audit_codes=[code],
            tech=f"{code} capa {layer} ({LAYER_NAMES.get(layer, '')}): {detail[:300]} — {first.location} — {first.fix}"))
    return hits


class _Layer(Check):
    area = AREA_AUDIT
    severity = 'aviso'
    fix_kind = FIX_MANUAL
    layer = 0
    explanation = ''
    why = 'Lo detecta el auditor técnico: lo corrige el programador o el agente, con su spec y sus pruebas.'

    def static(self, report):
        raise NotImplementedError

    def run(self):
        report = AuditReport()
        self.static(report)
        if self.layer in getattr(self, 'sandbox_layers', ()):
            from core.audit import sandbox
            sandbox.run(report, [self.layer], log=lambda *_: None)
        return report_to_hits(report, self.layer)


@register
class Capa1(_Layer):
    code = 'auditoria.capa1'
    layer = 1
    title = 'Auditoría capa 1: integridad contable'
    explanation = 'Controles contables de audit_system_bugs que no tienen un chequeo propio (subtotales, señas, retiros…).'

    def static(self, report):
        from core.audit import layer1_finance
        layer1_finance.run(report)


@register
class Capa2(_Layer):
    code = 'auditoria.capa2'
    layer = 2
    title = 'Auditoría capa 2: stock, pesables y balanza'
    explanation = 'Controles de stock, unidades y etiquetas de balanza de audit_system_bugs.'

    def static(self, report):
        from core.audit import layer2_stock
        layer2_stock.run(report)


@register
class Capa3(_Layer):
    code = 'auditoria.capa3'
    layer = 3
    heavy = True
    title = 'Auditoría capa 3: frontend, DOM y localización'
    explanation = 'Escaneo de plantillas y JavaScript (selectores, URLs, números localizados).'

    def static(self, report):
        from core.audit import layer3_frontend
        layer3_frontend.run(report)


@register
class Capa4(_Layer):
    code = 'auditoria.capa4'
    layer = 4
    heavy = True
    sandbox_layers = (4,)
    title = 'Auditoría capa 4: seguridad y permisos'
    explanation = 'Matriz de acceso por rol y escrituras protegidas, probadas en una base temporal.'

    def static(self, report):
        pass


@register
class Capa5(_Layer):
    code = 'auditoria.capa5'
    layer = 5
    heavy = True
    sandbox_layers = (5,)
    title = 'Auditoría capa 5: PWA offline y concurrencia'
    explanation = 'Sincronización offline repetida, datos corruptos y caja cerrada, probados en una base temporal.'

    def static(self, report):
        pass
