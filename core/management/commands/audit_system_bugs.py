"""
SPEC-AUDIT-26: auditor de bugs del sistema.

    python manage.py audit_system_bugs                 # las 5 capas
    python manage.py audit_system_bugs --layers 1,2    # solo algunas capas
    python manage.py audit_system_bugs --no-sandbox    # sin pruebas dinámicas (capas 4-5 y fórmulas)
    python manage.py audit_system_bugs --markdown REPORTE.md --json salida.json
    python manage.py audit_system_bugs --fail-on MEDIO

Los controles sobre datos (capas 1 y 2) solo leen la base configurada.
Las pruebas dinámicas (matriz de roles, sync offline, stock, Ganancia Neta) corren en una base
temporal creada para la ocasión (como la de los tests) que se borra al terminar: nunca tocan los datos reales.

Código de salida: 0 sin hallazgos de severidad >= --fail-on (por defecto ALTO); 1 si los hay; 2 si el auditor falló.
"""
import json
import sys
import time
import traceback

from django.core.management.base import BaseCommand, CommandError

from core.audit import layer1_finance, layer2_stock, layer3_frontend
from core.audit.findings import LAYER_NAMES, SEVERITIES, SEVERITY_RANK, AuditReport
from core.audit.render import render_console, render_markdown

STATIC_LAYERS = {1: layer1_finance.run, 2: layer2_stock.run, 3: layer3_frontend.run}


class Command(BaseCommand):
    help = 'SPEC-AUDIT-26: busca bugs contables, de stock, de frontend, de permisos y de sincronización offline.'

    def add_arguments(self, parser):
        parser.add_argument('--layers', default='1,2,3,4,5', help='Capas a correr, separadas por coma (1-5).')
        parser.add_argument('--no-sandbox', action='store_true',
                            help='No crear la base temporal: omite las pruebas dinámicas.')
        parser.add_argument('--markdown', metavar='ARCHIVO', help='Escribe el informe en Markdown.')
        parser.add_argument('--json', metavar='ARCHIVO', help='Escribe los hallazgos en JSON ("-" = salida estándar).')
        parser.add_argument('--fail-on', default='ALTO', help=f"Severidad mínima que devuelve código 1 ({', '.join(SEVERITIES)}).")
        parser.add_argument('--quiet', action='store_true', help='Solo el resumen en consola.')

    def handle(self, *args, **options):
        fail_on = options['fail_on'].upper().replace('CRITICO', 'CRÍTICO')
        if fail_on not in SEVERITY_RANK:
            raise CommandError(f"--fail-on debe ser uno de {', '.join(SEVERITIES)}")
        try:
            layers = sorted({int(x) for x in options['layers'].split(',') if x.strip()})
        except ValueError:
            raise CommandError('--layers: números del 1 al 5 separados por coma.')
        if not set(layers) <= set(LAYER_NAMES):
            raise CommandError('--layers: números del 1 al 5 separados por coma.')

        report = AuditReport()
        started = time.monotonic()
        failed = False
        for layer in layers:
            if layer in STATIC_LAYERS:
                failed |= self._run(report, layer, STATIC_LAYERS[layer])

        dynamic = [layer for layer in layers if layer in (1, 2, 4, 5)]
        if dynamic and options['no_sandbox']:
            for layer in dynamic:
                report.skip(layer, 'Pruebas dinámicas omitidas (--no-sandbox).')
        elif dynamic:
            from core.audit import sandbox
            try:
                sandbox.run(report, dynamic, log=self._log)
            except Exception as e:  # el auditor no debe ocultar su propio fallo
                failed = True
                report.skip(0, f'La base temporal falló: {e}')
                self.stderr.write(traceback.format_exc())
        report.extras['elapsed'] = round(time.monotonic() - started, 1)
        report.extras['layers'] = layers

        if options['json'] != '-':
            self.stdout.write(render_console(report, quiet=options['quiet'], style=self.style))
        if options['markdown']:
            with open(options['markdown'], 'w', encoding='utf-8') as fh:
                fh.write(render_markdown(report))
            self.stdout.write(f"Informe Markdown: {options['markdown']}")
        if options['json']:
            data = json.dumps({
                'findings': [f.as_dict() for f in report.sorted_findings()],
                'accepted': [dict(f.as_dict(), reason=reason) for f, reason in report.accepted],
                'counts': report.count_by_severity(),
                'checks': report.checks, 'skipped': report.skipped,
            }, ensure_ascii=False, indent=2, default=str)
            if options['json'] == '-':
                self.stdout.write(data)
            else:
                with open(options['json'], 'w', encoding='utf-8') as fh:
                    fh.write(data)

        if failed:
            sys.exit(2)
        if report.worst_rank() <= SEVERITY_RANK[fail_on]:
            sys.exit(1)

    def _run(self, report, layer, func):
        self._log(f"Capa {layer}: {LAYER_NAMES[layer]}…")
        try:
            func(report)
            return False
        except Exception as e:
            report.skip(layer, f'Error del auditor: {e}')
            self.stderr.write(traceback.format_exc())
            return True

    def _log(self, message):
        self.stderr.write(message)
