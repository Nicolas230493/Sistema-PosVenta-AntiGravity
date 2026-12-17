"""
SPEC-38 §6.2: Centro de diagnóstico desde la consola (y la tarea programada diaria).

    python manage.py diagnostico                  # corre todo e imprime un resumen
    python manage.py diagnostico --json           # para automatizar
    python manage.py diagnostico --solo stock.kardex,promo.vencida_activa
    python manage.py diagnostico --arreglar-seguros --confirmar   # aplica solo los ✅
    python manage.py diagnostico --incluir-pesados   # suma la auditoría de código y las pruebas en base temporal
    python manage.py diagnostico --solo-auditoria  # equivale al viejo audit_system_bugs (acepta sus opciones)

Además borra los errores registrados hace más de DIAG_RETENTION_DAYS días (90 por defecto).
Código de salida: 0 sin críticos abiertos, 1 con críticos (sirve para CI y build.sh).
Con --solo-auditoria, los códigos del viejo comando (0, 1 o 2).
"""
import json
import sys

from django.core.management.base import BaseCommand, CommandError

from diagnostics.audit_runner import add_audit_arguments, run_audit
from diagnostics.capture import purge_old_events
from diagnostics.checks.base import FIX_AUTO, FIX_LABELS
from diagnostics.checks.registry import get_check
from diagnostics.models import SEVERITIES, CheckRun, Finding
from diagnostics.runner import FixError, apply_fix, open_counts, preview_fix, run_checks
from diagnostics.version import get_commit, get_version

SEVERITY_LABELS = dict(SEVERITIES)
REASON = 'Arreglo automático seguro desde el comando diagnostico'


class Command(BaseCommand):
    help = 'SPEC-38: revisa la salud de los datos y del sistema (Centro de diagnóstico).'

    def add_arguments(self, parser):
        parser.add_argument('--json', nargs='?', const='-', default=None, metavar='ARCHIVO',
                            help='Salida en JSON (sin valor: en pantalla). Con --solo-auditoria, como en audit_system_bugs.')
        parser.add_argument('--solo', default='', help='Códigos de chequeo separados por coma.')
        parser.add_argument('--incluir-pesados', action='store_true',
                            help='Suma los chequeos pesados (auditoría de código y pruebas en base temporal).')
        parser.add_argument('--arreglar-seguros', action='store_true',
                            help='Arregla los hallazgos ✅ (automáticos seguros). Sin --confirmar solo muestra qué haría.')
        parser.add_argument('--confirmar', action='store_true', help='Confirma --arreglar-seguros.')
        parser.add_argument('--solo-auditoria', action='store_true',
                            help='Corre las 5 capas del auditor (el viejo audit_system_bugs).')
        add_audit_arguments(parser, json_flag=False)

    def handle(self, *args, **options):
        if options['solo_auditoria']:
            run_audit(self, options)
            return

        codes = [c.strip() for c in options['solo'].split(',') if c.strip()] or None
        purged = purge_old_events()
        try:
            run = run_checks(codes, include_heavy=options['incluir_pesados'], trigger=CheckRun.TRIGGER_COMMAND)
        except ValueError as exc:
            raise CommandError(str(exc))

        fixes = []
        if options['arreglar_seguros']:
            fixes = self._safe_fixes(run, confirm=options['confirmar'])
            if options['confirmar'] and fixes:
                run = run_checks(codes, include_heavy=options['incluir_pesados'], trigger=CheckRun.TRIGGER_COMMAND)

        findings = Finding.objects.filter(status__in=Finding.VISIBLE_STATUSES)
        if codes:
            findings = findings.filter(check_code__in=codes)
        counts = open_counts(findings)
        if options['json']:
            self._write_json(options['json'], run, findings, counts, fixes, purged)
        else:
            self._print(run, findings, counts, fixes, purged, options)
        if counts.get('critico'):
            sys.exit(1)

    # ------------------------------------------------------------------
    def _safe_fixes(self, run, confirm):
        done = []
        for finding in Finding.objects.filter(status__in=Finding.VISIBLE_STATUSES, fix_kind=FIX_AUTO,
                                              check_code__in=run.checks).order_by('check_code', 'record_key'):
            check = get_check(finding.check_code)
            if check is None or not check.can_apply:
                continue
            try:
                lines = preview_fix(finding)['lines']
                if confirm:
                    apply_fix(finding, user=None, reason=REASON)
                done.append({'code': finding.check_code, 'record': finding.record_key, 'lines': lines,
                             'applied': confirm})
            except FixError as exc:
                done.append({'code': finding.check_code, 'record': finding.record_key, 'error': str(exc),
                             'applied': False})
        return done

    def _write_json(self, target, run, findings, counts, fixes, purged):
        data = {
            'version': get_version(), 'commit': get_commit(), 'run_id': run.pk,
            'counts': counts, 'checks': run.checks, 'failed_checks': [
                {k: v for k, v in row.items() if k != 'traceback'} for row in run.failed_checks],
            'not_applicable': run.not_applicable,
            'findings': [{'code': f.check_code, 'record': f.record_key, 'area': f.area, 'severity': f.severity,
                          'fix_kind': f.fix_kind, 'message': f.message, 'status': f.status} for f in findings],
            'fixes': fixes, 'purged_errors': purged,
        }
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
        if target == '-':
            self.stdout.write(text)
        else:
            with open(target, 'w', encoding='utf-8') as fh:
                fh.write(text)

    def _print(self, run, findings, counts, fixes, purged, options):
        out = self.stdout
        out.write(f"Centro de diagnóstico — Impulso Smart v{get_version()}"
                  + (f" ({get_commit()})" if get_commit() else ''))
        for finding in sorted(findings, key=lambda f: (list(SEVERITY_LABELS).index(f.severity), f.check_code)):
            style = self.style.ERROR if finding.severity == 'critico' else (
                self.style.WARNING if finding.severity == 'importante' else str)
            out.write(style(f"[{SEVERITY_LABELS[finding.severity]}] {finding.check_code} — {finding.message}"))
            out.write(f"    Arreglo: {FIX_LABELS.get(finding.fix_kind, finding.fix_kind)}")
        for row in run.failed_checks:
            out.write(self.style.ERROR(f"{row['title']} ({row['code']}): {row['error']}"))
        for row in run.not_applicable:
            out.write(f"(no aplica) {row['code']}: {row['reason']}")
        if fixes:
            verb = 'Aplicado' if options['confirmar'] else 'Se aplicaría (falta --confirmar)'
            for fix in fixes:
                detail = fix.get('error') or ' '.join(fix['lines'])
                out.write(f"{verb if not fix.get('error') else 'No se aplicó'}: {fix['code']} {fix['record']} — {detail}")
        summary = ' | '.join(f"{label}: {counts.get(code, 0)}" for code, label in SEVERITIES)
        out.write(f"Chequeos: {len(run.checks)} — Problemas abiertos: {sum(counts.values())} ({summary})")
        if purged:
            out.write(f"Errores viejos borrados: {purged}")
