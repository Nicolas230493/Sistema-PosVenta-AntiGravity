"""SPEC-38 Parte C y D: pantalla del Centro de diagnóstico, arreglos, reportes, /health/ y errores del navegador."""
import json
from collections import OrderedDict
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import DatabaseError, connection
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from core.capabilities import is_superadmin
from core.throttle import client_ip

from . import access
from .capture import record_client_error, record_exception
from .checks.base import AREA_LABELS, AREAS, FIX_LABELS
from .checks.registry import get_check
from .models import SEVERITIES, SEVERITY_RANK, CheckRun, ErrorEvent, Finding, FixLog
from .report import technical_report
from .runner import BULK_BACKUP_THRESHOLD, FixError, apply_bulk, apply_fix, bulk_candidates, ignore_finding, \
    open_counts, preview_fix, run_checks
from .sanitize import sanitize_text
from .version import get_commit, get_version

SEVERITY_LABELS = dict(SEVERITIES)
TABS = ('problemas', 'errores', 'historial')


# ------------------------------------------------------------------ página de error (§3.1)
def error_response(request, code):
    context = {'error_code': code or '', 'support_text': f"decí el código {code}" if code else ''}
    if 'application/json' in request.headers.get('Accept', '') or '/api/' in request.path:
        return JsonResponse({'ok': False, 'error': 'Algo salió mal. Ya quedó registrado.', 'code': code}, status=500)
    try:
        html = render_to_string('500.html', context, request=request)
    except Exception:
        html = (f"<h1>Algo salió mal</h1><p>Ya quedó registrado. Si llamás a soporte, decí el código "
                f"{code}.</p><p><a href='/'>Volver al inicio</a></p>")
    return HttpResponse(html, status=500)


def server_error(request):
    """handler500: errores fuera de las vistas (middleware, plantillas de error) con DEBUG=False."""
    import sys
    code = getattr(request, '_diag_error_code', None)
    if code is None:
        exc = sys.exc_info()[1]
        event = record_exception(exc, request=request) if exc is not None else None
        code = event.code if event else ''
    return error_response(request, code)


@login_required
def test_error(request):
    """Prueba manual (§10): provoca un error solo con DEBUG y para el Superadmin."""
    if not (settings.DEBUG and is_superadmin(request.user)):
        raise Http404
    raise RuntimeError('Error de prueba del Centro de diagnóstico')


# ------------------------------------------------------------------ permisos
def centro_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not access.can_open(request.user):
            if '/api/' in request.path:
                return JsonResponse({'ok': False, 'error': 'Sin permiso.'}, status=403)
            messages.error(request, 'El Centro de diagnóstico es del Dueño.')
            return redirect('dashboard')
        return view(request, *args, **kwargs)
    return wrapped


def fixer_required(view):
    @centro_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not access.can_fix(request.user):
            messages.error(request, 'Solo el Dueño puede arreglar o ignorar problemas.')
            return redirect('diagnostics:centro')
        return view(request, *args, **kwargs)
    return wrapped


def _visible_findings(user):
    return Finding.objects.filter(area__in=access.visible_areas(user))


def _finding_or_404(request, pk):
    return get_object_or_404(_visible_findings(request.user), pk=pk)


# ------------------------------------------------------------------ Centro
def _semaphore(counts):
    critical = counts.get('critico', 0)
    others = sum(v for k, v in counts.items() if k != 'critico')
    if critical:
        return {'level': 'danger', 'icon': '🔴', 'text': f"{critical} problema{'s' if critical != 1 else ''} "
                                                          f"crítico{'s' if critical != 1 else ''}"}
    if others:
        return {'level': 'warning', 'icon': '🟠', 'text': f"{others} cosa{'s' if others != 1 else ''} para revisar"}
    return {'level': 'success', 'icon': '🟢', 'text': 'Todo en orden'}


def _card(finding, user):
    check = get_check(finding.check_code)
    return {
        'finding': finding,
        'check': check,
        'severity_label': SEVERITY_LABELS.get(finding.severity, finding.severity),
        'fix_label': FIX_LABELS.get(finding.fix_kind, ''),
        'can_apply': bool(check and check.can_apply and access.can_fix(user)),
        'links': check.links(finding) if check else [],
        'report': technical_report(finding=finding) if finding.fix_kind == 'manual' or finding.area == 'auditoria' else '',
    }


@centro_required
def centro(request):
    user = request.user
    tab = request.GET.get('tab', 'problemas')
    if tab not in TABS or (tab != 'problemas' and not access.can_see_errors(user)):
        tab = 'problemas'
    areas = access.visible_areas(user)
    visible = _visible_findings(user).filter(status__in=Finding.VISIBLE_STATUSES)
    counts = open_counts(visible)
    last_run = CheckRun.objects.filter(finished_at__isnull=False).first()
    context = {
        'tab': tab, 'semaphore': _semaphore(counts), 'counts': counts, 'last_run': last_run,
        'version': get_version(), 'commit': get_commit(), 'can_fix': access.can_fix(user),
        'can_see_errors': access.can_see_errors(user), 'can_see_traceback': access.can_see_traceback(user),
        'severities': SEVERITIES,
    }
    if tab == 'problemas':
        groups = OrderedDict((code, {'label': AREA_LABELS[code], 'cards': []}) for code, _ in AREAS if code in areas)
        for finding in sorted(visible, key=lambda f: (SEVERITY_RANK.get(f.severity, 9), f.check_code, f.record_key)):
            groups[finding.area]['cards'].append(_card(finding, user))
        bulk = []
        if access.can_fix(user):
            for code in sorted({f.check_code for f in visible}):
                check, items = bulk_candidates(code)
                if len(items) > 1:
                    bulk.append({'check': check, 'count': len(items)})
        failed = []
        if last_run:
            failed = [row for row in last_run.failed_checks
                      if get_check(row['code']) is None or get_check(row['code']).area in areas]
        ignored = _visible_findings(user).filter(status=Finding.IGNORED).order_by('-ignored_at')[:50]
        context.update(groups=[g for g in groups.values() if g['cards']], bulk=bulk, failed=failed, ignored=ignored)
    elif tab == 'errores':
        events = ErrorEvent.objects.select_related('user').order_by('-last_seen')[:200]
        context['events'] = [{'event': e, 'report': technical_report(error=e, include_traceback=context['can_see_traceback'])}
                             for e in events]
    else:
        context['fixes'] = (FixLog.objects.select_related('user')
                            .filter(check_code__in=_visible_codes(user))[:200])
    return render(request, 'diagnostics/centro.html', context)


def _visible_codes(user):
    from .checks.registry import all_checks
    areas = access.visible_areas(user)
    return [c.code for c in all_checks() if c.area in areas]


@centro_required
@require_POST
def run_now(request):
    if not access.can_fix(request.user):
        messages.error(request, 'Solo el Dueño puede correr la revisión.')
        return redirect('diagnostics:centro')
    run = run_checks(user=request.user, trigger=CheckRun.TRIGGER_MANUAL)
    if run.failed_checks:
        messages.warning(request, f"Revisión terminada. No se pudieron revisar {len(run.failed_checks)} chequeos.")
    else:
        messages.success(request, 'Revisión terminada.')
    return redirect('diagnostics:centro')


def _params(request):
    return {'count': request.POST.get('count', request.GET.get('count', ''))}


@fixer_required
def fix(request, pk):
    finding = _finding_or_404(request, pk)
    check = get_check(finding.check_code)
    if check is None or not check.can_apply:
        messages.error(request, 'Este problema no tiene arreglo automático.')
        return redirect('diagnostics:centro')
    option = request.POST.get('option') or request.GET.get('option') or check.default_option(finding)
    preview, error = None, None
    try:
        preview = preview_fix(finding, option=option, params=_params(request))
    except FixError as exc:
        error = str(exc)
    if request.method == 'POST' and request.POST.get('confirm') and not error:
        try:
            apply_fix(finding, user=request.user, reason=request.POST.get('reason', ''), option=option,
                      params=_params(request))
        except FixError as exc:
            error = str(exc)
        else:
            messages.success(request, 'Arreglo aplicado. Quedó en el historial.')
            return redirect('diagnostics:centro')
    return render(request, 'diagnostics/fix.html', {
        'finding': finding, 'check': check, 'options': check.options(finding), 'option': option,
        'preview': preview, 'error': error, 'reason': request.POST.get('reason', ''),
        'count': _params(request)['count'], 'severity_label': SEVERITY_LABELS.get(finding.severity),
    }, status=400 if error and request.method == 'POST' else 200)


@fixer_required
def bulk(request, code):
    check, items = bulk_candidates(code, _visible_findings(request.user).filter(check_code=code))
    if check is None or not items:
        messages.info(request, 'No hay problemas de ese tipo para arreglar en lote.')
        return redirect('diagnostics:centro')
    error = None
    if request.method == 'POST' and request.POST.get('confirm'):
        try:
            logs = apply_bulk(items, user=request.user, reason=request.POST.get('reason', ''))
        except FixError as exc:
            error = str(exc)
        else:
            messages.success(request, f"Se arreglaron {len(logs)} problemas. Quedaron en el historial.")
            return redirect('diagnostics:centro')
    previews = []
    for finding in items:
        try:
            previews.append((finding, check.preview(finding, option=check.bulk_option, params={})))
        except FixError as exc:
            previews.append((finding, [str(exc)]))
    return render(request, 'diagnostics/bulk.html', {
        'check': check, 'items': previews, 'count': len(items), 'error': error,
        'offer_backup': len(items) > BULK_BACKUP_THRESHOLD, 'threshold': BULK_BACKUP_THRESHOLD,
        'can_download_backup': is_superadmin(request.user), 'reason': request.POST.get('reason', ''),
        'backup_check': get_check('sistema.backup'),
    }, status=400 if error else 200)


@fixer_required
@require_POST
def ignore(request, pk):
    finding = _finding_or_404(request, pk)
    try:
        ignore_finding(finding, user=request.user, reason=request.POST.get('reason', ''))
    except FixError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, 'Listo: no va a volver a aparecer hasta que cambien esos datos.')
    return redirect('diagnostics:centro')


@centro_required
@require_POST
def backup_now(request):
    """Antes de un arreglo masivo (§2.5): backup en el servidor para el Dueño (la descarga es del Superadmin)."""
    if not access.can_fix(request.user):
        raise Http404
    from core.backup import create_backup
    from core.models import ActivityLog
    from .checks.sistema import backup_dir
    import os
    try:
        path = create_backup(backup_dir())
    except Exception as exc:
        ActivityLog.objects.create(user=request.user, module='Backup', action='Backup falló', details=str(exc)[:500])
        messages.error(request, f"El backup falló: {exc}")
    else:
        ActivityLog.objects.create(user=request.user, module='Backup', action='Backup creado',
                                   details=f"Antes de un arreglo en lote: {os.path.basename(path)}")
        messages.success(request, f"Backup guardado en el servidor: {os.path.basename(path)}")
    return redirect(request.POST.get('next') or 'diagnostics:centro')


@centro_required
@require_POST
def error_resolve(request, pk):
    if not access.can_see_errors(request.user):
        raise Http404
    event = get_object_or_404(ErrorEvent, pk=pk)
    version = (request.POST.get('version') or get_version()).strip()[:40]
    event.mark_resolved(user=request.user, version=version)
    messages.success(request, f"{event.code} marcado como resuelto en la versión {version}. "
                              "Si vuelve a pasar en una versión posterior, se reabre solo.")
    return redirect(reverse('diagnostics:centro') + '?tab=errores')


@centro_required
@require_GET
def finding_report(request, pk):
    finding = _finding_or_404(request, pk)
    return HttpResponse(technical_report(finding=finding), content_type='text/plain; charset=utf-8')


@centro_required
@require_GET
def error_report(request, pk):
    if not access.can_see_errors(request.user):
        raise Http404
    event = get_object_or_404(ErrorEvent, pk=pk)
    text = technical_report(error=event, include_traceback=access.can_see_traceback(request.user))
    return HttpResponse(text, content_type='text/plain; charset=utf-8')


@centro_required
@require_GET
def findings_api(request):
    findings = _visible_findings(request.user).filter(status__in=Finding.VISIBLE_STATUSES)
    return JsonResponse({'version': get_version(), 'counts': open_counts(findings), 'findings': [
        {'id': f.pk, 'code': f.check_code, 'area': f.area, 'severity': f.severity, 'fix_kind': f.fix_kind,
         'message': f.message, 'records': f.records, 'status': f.status} for f in findings]})


# ------------------------------------------------------------------ errores del navegador (§3.2)
MAX_BODY = 16 * 1024


def _rate_limited(key, limit, seconds=60):
    added = cache.add(key, 1, seconds)
    if added:
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:
        cache.set(key, 1, seconds)
        return False


@require_POST
def client_error(request):
    if not request.user.is_authenticated:
        return JsonResponse({'ok': False, 'error': 'Sin sesión.'}, status=401)
    limit = int(getattr(settings, 'DIAG_CLIENT_ERRORS_PER_MINUTE', 20))
    if _rate_limited(f"diag-client-ip:{client_ip(request)}", limit):
        return JsonResponse({'ok': False, 'error': 'Demasiados errores informados; se descartan por un minuto.'}, status=429)
    if len(request.body or b'') > MAX_BODY:
        return JsonResponse({'ok': False, 'error': 'Demasiado grande.'}, status=413)
    try:
        payload = json.loads(request.body or b'{}')
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        return JsonResponse({'ok': False, 'error': 'Datos inválidos.'}, status=400)

    def text(name, size):
        value = payload.get(name, '')
        return str(value)[:size] if isinstance(value, (str, int, float)) else ''

    message = text('message', 500).strip()
    if not message:
        return JsonResponse({'ok': False, 'error': 'Falta el mensaje.'}, status=400)
    event_id = text('event_id', 64)
    if event_id and not cache.add(f"diag-client-event:{event_id}", 1, 24 * 3600):
        return JsonResponse({'ok': True, 'duplicate': True})
    kind = text('kind', 10) if text('kind', 10) in ('js', 'print', 'sync') else 'js'
    # Solo la ruta: la búsqueda puede tener nombres o documentos de clientes
    url = text('url', 300).split('?')[0].split('#')[0]
    event = record_client_error(user=request.user, kind=kind, message=message, stack=text('stack', 4000), url=url,
                                device_id=text('device_id', 64), version=text('version', 40),
                                browser=sanitize_text(request.headers.get('User-Agent', ''), limit=200))
    return JsonResponse({'ok': True, 'code': event.code if event else ''}, status=201)


# ------------------------------------------------------------------ salud (§6.3)
@require_GET
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except (DatabaseError, Exception):
        return JsonResponse({'status': 'error', 'db': 'error', 'version': get_version()}, status=503)
    return JsonResponse({'status': 'ok', 'db': 'ok', 'version': get_version()})
