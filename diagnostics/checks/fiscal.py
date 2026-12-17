"""
SPEC-38 §4.2 — Fiscal (factura electrónica, ARCA).

Este repositorio todavía no tiene factura electrónica: los tres chequeos quedan registrados y aparecen
como "No aplica" hasta que exista la app `fiscal` (con comprobantes y certificado). Cuando se sume,
cada chequeo implementa su run() sobre esos modelos.
"""
from django.apps import apps

from .base import AREA_FISCAL, FIX_GUIDED, Check, NotApplicable
from .registry import register

REASON = 'El sistema todavía no emite factura electrónica (ARCA).'


class _Fiscal(Check):
    area = AREA_FISCAL
    severity = 'critico'
    fix_kind = FIX_GUIDED

    def applicable(self):
        if not apps.is_installed('fiscal'):
            raise NotApplicable(REASON)

    def run(self):
        return []


@register
class SinCae(_Fiscal):
    code = 'fiscal.sin_cae'
    title = 'Comprobantes sin CAE'
    explanation = 'Hay comprobantes esperando el CAE de ARCA hace más de 2 horas.'
    why = 'Sin CAE el comprobante no es válido ante ARCA.'


@register
class Rechazados(_Fiscal):
    code = 'fiscal.rechazados'
    title = 'Comprobantes rechazados por ARCA'
    explanation = 'ARCA rechazó comprobantes; cada uno muestra el motivo y qué corregir.'
    why = 'Esas ventas no están facturadas.'


@register
class Certificado(_Fiscal):
    code = 'fiscal.certificado'
    title = 'Certificado de ARCA vencido o por vencer'
    explanation = 'El certificado digital vence en menos de 30 días (o ya venció).'
    why = 'Con el certificado vencido no se puede facturar.'
