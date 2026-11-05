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


@dataclass
class AuditReport:
    findings: list = field(default_factory=list)
    checks: list = field(default_factory=list)   # (layer, nombre del control, cantidad de casos revisados)
    skipped: list = field(default_factory=list)  # (layer, motivo)
    extras: dict = field(default_factory=dict)   # datos de apoyo (p. ej. matriz de acceso por rol)

    def add(self, *args, **kwargs):
        finding = Finding(*args, **kwargs)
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
