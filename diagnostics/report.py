"""
SPEC-38 §6.1: reporte técnico en Markdown, listo para un issue de GitHub o para el agente.

Va sanitizado: los registros se identifican por modelo e id (nunca por nombre), y los datos pasan por
el sanitizador (sin DNI, teléfonos, correos, tokens ni claves).
"""
import json
import re

from django.utils import timezone

from .checks.base import FIX_LABELS
from .checks.registry import get_check
from .models import SEVERITIES
from .sanitize import sanitize_mapping, sanitize_text
from .version import get_commit, get_version

SEVERITY_LABELS = dict(SEVERITIES)


def _when(dt):
    return timezone.localtime(dt).strftime('%d/%m/%Y %H:%M') if dt else '—'


def _header():
    commit = get_commit()
    commit_text = f" (commit {commit})" if commit else ''
    return f"## Reporte técnico — Impulso Smart v{get_version()}{commit_text} — {_when(timezone.now())}"


def _json(data):
    return json.dumps(sanitize_mapping(data), ensure_ascii=False, default=str, sort_keys=True)


def _test_name(code, key=''):
    slug = re.sub(r'[^a-z0-9]+', '_', f"{code} {key.split(':')[0]}".lower()).strip('_')
    return f"test_{slug}"


def finding_report(finding):
    check = get_check(finding.check_code)
    records = ', '.join(f"{r.get('model') or 'Registro'} id={r.get('id')}" for r in finding.records if r.get('id') is not None)
    data = dict(finding.data)
    if check is not None and hasattr(check, 'report_data'):
        data['detalle'] = check.report_data(finding)
    # Los nombres de clientes y proveedores no van: solo ids
    for key in ('name', 'names'):
        if finding.area in ('dinero', 'maestros') and key in data:
            data.pop(key)
    lines = [
        _header(),
        f"Problema: {finding.check_code} — {sanitize_text(finding.tech_summary or finding.check_code)}",
        f"Severidad: {SEVERITY_LABELS.get(finding.severity, finding.severity)} · Arreglo: "
        f"{FIX_LABELS.get(finding.fix_kind, finding.fix_kind)} · Estado: {finding.get_status_display()}",
        f"Registros: {records or '—'}",
        f"Desde: {_when(finding.first_seen)} · Última revisión: {_when(finding.last_seen)}",
        f"Datos relevantes: {_json(data)}",
    ]
    if finding.audit_codes:
        lines.append(f"Códigos de audit_system_bugs: {', '.join(finding.audit_codes)}")
    lines += [
        "Pasos sugeridos para reproducir: "
        f"`python manage.py diagnostico --solo {finding.check_code}` sobre una copia de la base; "
        "revisar los registros indicados y quién los modificó (log de actividad).",
        f"Prueba sugerida: {_test_name(finding.check_code, finding.record_key)}",
    ]
    return '\n'.join(lines) + '\n'


def error_report(event, include_traceback=False):
    lines = [
        _header(),
        f"Problema: {event.code} — {event.get_category_display()}: {sanitize_text(event.message)}",
        f"Dónde: {event.location or '—'} · Pantalla: {event.url or '—'} ({event.method or '—'})",
        f"Desde: {_when(event.first_seen)} · Última vez: {_when(event.last_seen)} · Ocurrencias: {event.count}",
        f"Versiones: primera {event.first_version or '—'}, última {event.version or '—'}"
        + (f" · Resuelto en {event.resolved_in_version}" if event.resolved_in_version else ''),
        f"Pantallas afectadas: {', '.join(event.pages) or '—'}",
        f"Equipo: {event.device_id or '—'} · Rol: {event.role or '—'} · Usuario id={event.user_id or '—'}",
        f"Datos relevantes: {_json(event.extra)}",
    ]
    if include_traceback and event.traceback:
        lines += ['Traceback:', '```', sanitize_text(event.traceback), '```']
    elif event.traceback:
        lines.append('Traceback: lo ve el Superadmin en el Centro de diagnóstico.')
    lines += [
        f"Pasos sugeridos para reproducir: abrir {event.url or 'la pantalla indicada'} con el rol {event.role or 'indicado'}"
        " en la misma versión y repetir la acción.",
        f"Prueba sugerida: {_test_name(event.category, event.exc_type or 'error')}",
    ]
    return '\n'.join(lines) + '\n'


def technical_report(finding=None, error=None, include_traceback=False):
    if finding is not None:
        return finding_report(finding)
    return error_report(error, include_traceback=include_traceback)
