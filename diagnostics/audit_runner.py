"""
SPEC-38 §4.1: el viejo `audit_system_bugs` (SPEC-AUDIT-26) corre ahora como `diagnostico --solo-auditoria`.

Mismo comportamiento, opciones y códigos de salida que antes:
0 sin hallazgos de severidad >= --fail-on (por defecto ALTO); 1 si los hay; 2 si el auditor falló.
Las capas viven en core/audit/ y también alimentan los chequeos del catálogo (diagnostics/checks/).
"""
import json
import sys
import time
import traceback

from django.core.management.base import CommandError

from core.audit import layer1_finance, layer2_stock, layer3_frontend
from core.audit.findings import LAYER_NAMES, SEVERITIES, SEVERITY_RANK, AuditReport
from core.audit.render import render_console, render_markdown

STATIC_LAYERS = {1: layer1_finance.run, 2: layer2_stock.run, 3: layer3_frontend.run}


def add_audit_arguments(parser, json_flag=True):
    parser.add_argument('--layers', default='1,2,3,4,5', help='Capas a correr, separadas por coma (1-5).')
    parser.add_argument('--no-sandbox', action='store_true',
                        help='No crear la base temporal: omite las pruebas dinámicas.')
    parser.add_argument('--markdown', metavar='ARCHIVO', help='Escribe el informe en Markdown.')
    if json_flag:
        parser.add_argument('--json', metavar='ARCHIVO', help='Escribe los hallazgos en JSON ("-" = salida estándar).')
    parser.add_argument('--fail-on', default='ALTO', help=f"Severidad mínima que devuelve código 1 ({', '.join(SEVERITIES)}).")
    parser.add_argument('--quiet', action='store_true', help='Solo el resumen en consola.')


def run_audit(command, options):
    fail_on = options['fail_on'].upper().replace('CRITICO', 'CRÍTICO')
    if fail_on not in SEVERITY_RANK:
        raise CommandError(f"--fail-on debe ser uno de {', '.join(SEVERITIES)}")
    try:
        layers = sorted({int(x) for x in options['layers'].split(',') if x.strip()})
    except ValueError:
        raise CommandError('--layers: números del 1 al 5 separados por coma.')
    if not set(layers) <= set(LAYER_NAMES):
        raise CommandError('--layers: números del 1 al 5 separados por coma.')

    def log(message):
        command.stderr.write(message)

    report = AuditReport()
    started = time.monotonic()
    failed = False
    for layer in layers:
        if layer in STATIC_LAYERS:
            log(f"Capa {layer}: {LAYER_NAMES[layer]}…")
            try:
                STATIC_LAYERS[layer](report)
            except Exception as e:
                report.skip(layer, f'Error del auditor: {e}')
                command.stderr.write(traceback.format_exc())
                failed = True

    dynamic = [layer for layer in layers if layer in (1, 2, 4, 5)]
    if dynamic and options['no_sandbox']:
        for layer in dynamic:
            report.skip(layer, 'Pruebas dinámicas omitidas (--no-sandbox).')
    elif dynamic:
        from core.audit import sandbox
        try:
            sandbox.run(report, dynamic, log=log)
        except Exception as e:  # el auditor no debe ocultar su propio fallo
            failed = True
            report.skip(0, f'La base temporal falló: {e}')
            command.stderr.write(traceback.format_exc())
    report.extras['elapsed'] = round(time.monotonic() - started, 1)
    report.extras['layers'] = layers

    json_target = options.get('json')
    if json_target != '-':
        command.stdout.write(render_console(report, quiet=options['quiet'], style=command.style))
    if options['markdown']:
        with open(options['markdown'], 'w', encoding='utf-8') as fh:
            fh.write(render_markdown(report))
        command.stdout.write(f"Informe Markdown: {options['markdown']}")
    if json_target:
        data = json.dumps({
            'findings': [f.as_dict() for f in report.sorted_findings()],
            'accepted': [dict(f.as_dict(), reason=reason) for f, reason in report.accepted],
            'counts': report.count_by_severity(),
            'checks': report.checks, 'skipped': report.skipped,
        }, ensure_ascii=False, indent=2, default=str)
        if json_target == '-':
            command.stdout.write(data)
        else:
            with open(json_target, 'w', encoding='utf-8') as fh:
                fh.write(data)

    if failed:
        sys.exit(2)
    if report.worst_rank() <= SEVERITY_RANK[fail_on]:
        sys.exit(1)
