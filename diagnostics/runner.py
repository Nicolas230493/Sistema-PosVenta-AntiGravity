"""
SPEC-38: corre los chequeos, guarda los hallazgos con su estado y aplica los arreglos.

Reglas de oro (§2), que se cumplen acá para todos los chequeos:
- todo arreglo pide motivo, tiene vista previa y queda en FixLog y en el log de actividad;
- es atómico (todo o nada, también en lote) e idempotente: antes de aplicar se vuelve a detectar el
  problema y se compara con lo que vio la persona; si ya no está o cambió, no se toca nada;
- un chequeo que falla al ejecutarse no frena a los demás ("No se pudo revisar X").
"""
import logging
import traceback
import uuid

from django.db import transaction
from django.utils import timezone

from core.models import ActivityLog

from .checks.base import FIX_AUTO, FIX_MANUAL, NotApplicable, data_hash, stable
from .checks.registry import all_checks, get_check
from .models import SEVERITY_RANK, CheckRun, Finding, FixLog
from .version import get_version

logger = logging.getLogger('diagnostics')

BULK_BACKUP_THRESHOLD = 20


class FixError(Exception):
    """El arreglo no se aplicó (motivo para mostrarle a la persona)."""


# ------------------------------------------------------------------ revisión
def selected_checks(codes=None, include_heavy=False):
    if codes:
        unknown = [c for c in codes if get_check(c) is None]
        if unknown:
            raise ValueError(f"Chequeos desconocidos: {', '.join(unknown)}")
        return [get_check(c) for c in codes]
    return [c for c in all_checks() if include_heavy or not c.heavy]


def run_checks(codes=None, *, include_heavy=False, user=None, trigger=CheckRun.TRIGGER_MANUAL):
    run = CheckRun.objects.create(trigger=trigger, user=user, version=get_version())
    ran, failed, not_applicable = [], [], []
    for check in selected_checks(codes, include_heavy):
        try:
            check.applicable()
        except NotApplicable as exc:
            not_applicable.append({'code': check.code, 'title': check.title, 'reason': str(exc)})
            continue
        try:
            hits = check.run()
        except Exception as exc:
            logger.exception("El chequeo %s falló", check.code)
            failed.append({'code': check.code, 'title': f"No se pudo revisar: {check.title}",
                           'error': f"{type(exc).__name__}: {exc}"[:300],
                           'traceback': traceback.format_exc()[-4000:]})
            continue
        ran.append(check.code)
        _store_hits(check, hits, run)
    run.checks = ran
    run.failed_checks = failed
    run.not_applicable = not_applicable
    run.finished_at = timezone.now()
    run.counts = open_counts()
    run.save()
    return run


def _store_hits(check, hits, run):
    now = timezone.now()
    seen = set()
    for hit in hits:
        data = stable(hit.data)
        digest = data_hash(data)
        seen.add(hit.key)
        values = {
            'area': check.area, 'severity': hit.severity or check.severity, 'fix_kind': check.fix_kind,
            'message': hit.message[:500], 'tech_summary': (hit.tech or '')[:500], 'records': stable(hit.records),
            'data': data, 'audit_codes': list(hit.audit_codes), 'last_seen': now, 'last_run': run,
        }
        finding = Finding.objects.filter(check_code=check.code, record_key=hit.key).first()
        if finding is None:
            Finding.objects.create(check_code=check.code, record_key=hit.key, data_hash=digest, first_seen=now,
                                   status=Finding.OPEN, **values)
            continue
        status = finding.status
        if status == Finding.IGNORED:
            if finding.data_hash != digest:
                status = Finding.REOPENED       # §5: ignorado vuelve a aparecer si cambian los datos
        elif status == Finding.FIXED:
            status = Finding.REOPENED           # el problema volvió
        Finding.objects.filter(pk=finding.pk).update(status=status, data_hash=digest, **values)
    # Lo que ya no aparece se resolvió (a mano, o con un arreglo)
    (Finding.objects.filter(check_code=check.code, status__in=Finding.VISIBLE_STATUSES)
     .exclude(record_key__in=seen).update(status=Finding.FIXED, fixed_at=now))


def open_counts(findings=None):
    findings = Finding.objects.filter(status__in=Finding.VISIBLE_STATUSES) if findings is None else findings
    counts = {code: 0 for code in SEVERITY_RANK}
    for severity in findings.values_list('severity', flat=True):
        counts[severity] = counts.get(severity, 0) + 1
    return counts


# ------------------------------------------------------------------ arreglos
def _check_for(finding):
    check = get_check(finding.check_code)
    if check is None:
        raise FixError('Este chequeo ya no existe.')
    if check.fix_kind == FIX_MANUAL or not check.can_apply:
        raise FixError('Este problema no tiene arreglo automático: copiá el reporte técnico para el programador.')
    return check


def _current_hits(check):
    return {hit.key: hit for hit in check.run()}


def _verify(finding, check, hits):
    if finding.status not in Finding.VISIBLE_STATUSES:
        raise FixError('Este problema ya no está pendiente (arreglado o ignorado).')
    hit = hits.get(finding.record_key)
    if hit is None:
        Finding.objects.filter(pk=finding.pk).update(status=Finding.FIXED, fixed_at=timezone.now())
        raise FixError('El problema ya no aparece: se resolvió por otro lado. No se cambió nada.')
    if data_hash(stable(hit.data)) != finding.data_hash:
        raise FixError('Los datos cambiaron desde la última revisión. Tocá "Revisar ahora" y volvé a mirar la vista previa.')


def preview_fix(finding, option=None, params=None):
    check = _check_for(finding)
    option = option or check.default_option(finding)
    check.validate_option(finding, option)
    return {'lines': check.preview(finding, option=option, params=params or {}), 'option': option}


def _apply_one(finding, check, *, user, reason, option, params, bulk_id=''):
    option = option or check.default_option(finding)
    check.validate_option(finding, option)
    params = dict(params or {}, reason=reason)
    result = check.apply(finding, option=option, params=params, user=user)
    now = timezone.now()
    log = FixLog.objects.create(
        finding=finding, check_code=finding.check_code, record_key=finding.record_key, user=user,
        actor=user.username if user else 'comando diagnostico', created_at=now, option=option or '',
        action=result['action'][:300], reason=reason[:300], before=stable(result.get('before', {})),
        after=stable(result.get('after', {})), bulk_id=bulk_id)
    ActivityLog.objects.create(
        user=user, module='Diagnóstico', action=f"Arreglo: {finding.check_code}"[:255],
        details=(f"{result['action']} | Motivo: {reason} | Antes: {log.before} | Después: {log.after}"
                 + (f" | Lote {bulk_id}" if bulk_id else '')))
    Finding.objects.filter(pk=finding.pk).update(status=Finding.FIXED, fixed_at=now, fixed_by=user)
    return log


def _clean_reason(reason):
    reason = (reason or '').strip()
    if not reason:
        raise FixError('Escribí el motivo del arreglo.')
    return reason


def apply_fix(finding, *, user, reason, option=None, params=None):
    reason = _clean_reason(reason)
    check = _check_for(finding)
    with transaction.atomic():
        finding = Finding.objects.select_for_update().get(pk=finding.pk)
        _verify(finding, check, _current_hits(check))
        try:
            return _apply_one(finding, check, user=user, reason=reason, option=option, params=params)
        except FixError:
            raise
        except Exception as exc:
            logger.exception("Falló el arreglo de %s", finding.check_code)
            raise FixError(f"No se pudo aplicar el arreglo: {exc}") from exc


def bulk_candidates(check_code, findings=None):
    check = get_check(check_code)
    if check is None or not check.can_apply or (check.fix_kind != FIX_AUTO and not check.bulk_option):
        return check, []
    qs = Finding.objects.filter(check_code=check_code, status__in=Finding.VISIBLE_STATUSES)
    return check, list(qs if findings is None else qs.filter(pk__in=[f.pk for f in findings]))


def apply_bulk(findings, *, user, reason, option=None):
    """§5: "Arreglar los N". Todo o nada: si falla uno, no se aplica ninguno."""
    reason = _clean_reason(reason)
    findings = list(findings)
    if not findings:
        raise FixError('No hay problemas para arreglar.')
    codes = {f.check_code for f in findings}
    if len(codes) != 1:
        raise FixError('El arreglo en lote es para un solo tipo de problema.')
    check = _check_for(findings[0])
    if check.fix_kind != FIX_AUTO and not check.bulk_option:
        raise FixError('Este tipo de problema se resuelve de a uno.')
    option = option or check.bulk_option
    bulk_id = str(uuid.uuid4())
    logs = []
    try:
        with transaction.atomic():
            locked = list(Finding.objects.select_for_update().filter(pk__in=[f.pk for f in findings]).order_by('pk'))
            hits = _current_hits(check)
            for finding in locked:
                _verify(finding, check, hits)
            for finding in locked:
                logs.append(_apply_one(finding, check, user=user, reason=reason, option=option, params={},
                                       bulk_id=bulk_id))
    except FixError:
        raise
    except Exception as exc:
        logger.exception("Falló el arreglo en lote de %s", check.code)
        raise FixError(f"No se aplicó ningún arreglo: falló uno ({exc}).") from exc
    return logs


def ignore_finding(finding, *, user, reason):
    reason = (reason or '').strip()
    if not reason:
        raise FixError('Para ignorar un problema escribí el motivo (ej. "Es mercadería en consignación").')
    with transaction.atomic():
        finding = Finding.objects.select_for_update().get(pk=finding.pk)
        if finding.status not in Finding.VISIBLE_STATUSES:
            raise FixError('Este problema ya no está pendiente.')
        finding.status = Finding.IGNORED
        finding.ignored_reason = reason[:300]
        finding.ignored_by = user
        finding.ignored_at = timezone.now()
        finding.save(update_fields=['status', 'ignored_reason', 'ignored_by', 'ignored_at'])
        ActivityLog.objects.create(user=user, module='Diagnóstico', action=f"Ignorado: {finding.check_code}"[:255],
                                   details=f"{finding.message} | Motivo: {reason}")
    return finding
