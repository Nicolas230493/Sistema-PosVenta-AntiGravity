"""Salida del auditor: consola y Markdown."""
from django.utils import timezone

from .findings import ALTO, BAJO, CRITICO, LAYER_NAMES, MEDIO, SEVERITIES


def render_console(report, quiet=False, style=None):
    colors = {
        CRITICO: getattr(style, 'ERROR', str), ALTO: getattr(style, 'ERROR', str),
        MEDIO: getattr(style, 'WARNING', str), BAJO: getattr(style, 'NOTICE', str),
    }
    lines = []
    if not quiet:
        for f in report.sorted_findings():
            paint = colors[f.severity]
            lines.append(paint(f"[{f.severity}] C{f.layer} {f.code} — {f.title}"))
            if f.location:
                lines.append(f"    {f.location}")
            if f.detail:
                lines.append(f"    {f.detail}")
        lines.append('')
    for layer, reason in report.skipped:
        lines.append(f"(omitido) Capa {layer or '-'}: {reason}")
    counts = report.count_by_severity()
    summary = ' | '.join(f"{name}: {counts[name]}" for name in SEVERITIES)
    for finding, reason in report.accepted:
        lines.append(f"(aceptado) {finding.code} {finding.location}: {reason}")
    lines.append(f"Controles ejecutados: {len(report.checks)} — Hallazgos: {len(report.findings)} ({summary})"
                 + (f" — Aceptados como falso positivo: {len(report.accepted)}" if report.accepted else ''))
    lines.append(f"Duración: {report.extras.get('elapsed', '?')} s")
    return '\n'.join(lines)


def _cell(text):
    return str(text or '').replace('|', '\\|').replace('\n', ' ')


def render_markdown(report):
    counts = report.count_by_severity()
    out = [
        '# Reporte de caza de bugs (SPEC-AUDIT-26)',
        '',
        f"Generado por `python manage.py audit_system_bugs` el {timezone.localtime():%d/%m/%Y %H:%M}.",
        '',
        '| Severidad | Hallazgos |',
        '|---|---|',
    ]
    out += [f"| {name} | {counts[name]} |" for name in SEVERITIES]
    out.append('')
    for severity in SEVERITIES:
        items = [f for f in report.sorted_findings() if f.severity == severity]
        if not items:
            continue
        out += [f"## {severity}", '', '| # | Capa | Código | Hallazgo | Archivo:línea | Cómo reproducir | Corrección recomendada |',
                '|---|---|---|---|---|---|---|']
        for i, f in enumerate(items, 1):
            title = f"**{_cell(f.title)}**" + (f"<br>{_cell(f.detail)}" if f.detail else '')
            out.append(f"| {i} | {f.layer} | `{f.code}` | {title} | `{_cell(f.location)}` | {_cell(f.reproduce)} | {_cell(f.fix)} |")
        out.append('')
    if report.accepted:
        out += ['## Aceptados (falsos positivos revisados)', '', '| Código | Archivo:línea | Motivo |', '|---|---|---|']
        out += [f"| `{f.code}` | `{_cell(f.location)}` | {_cell(reason)} |" for f, reason in report.accepted]
        out.append('')
    matrix = report.extras.get('access_matrix')
    if matrix:
        roles = matrix['roles']
        out += ['## Matriz de acceso por rol (GET)', '', '| Ruta | ' + ' | '.join(roles) + ' |',
                '|---|' + '---|' * len(roles)]
        for row in matrix['rows']:
            out.append(f"| `{row['name']}` | " + ' | '.join(str(row[r]) for r in roles) + ' |')
        out.append('')
    out += ['## Controles ejecutados', '', '| Capa | Control | Casos |', '|---|---|---|']
    for layer, name, count in report.checks:
        out.append(f"| {layer} {LAYER_NAMES.get(layer, '')} | {_cell(name)} | {'' if count is None else count} |")
    if report.skipped:
        out += ['', '## Omitido', '']
        out += [f"- Capa {layer}: {reason}" for layer, reason in report.skipped]
    out.append('')
    return '\n'.join(out)
