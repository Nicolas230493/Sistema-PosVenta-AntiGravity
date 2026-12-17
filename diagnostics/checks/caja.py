"""SPEC-38 §4.2 — Caja y ventas. Las ventas y los turnos cerrados nunca se tocan: solo se reportan."""
from datetime import timedelta

from django.utils import timezone

from core.audit import layer1_finance as audit1

from .base import AREA_CASH, FIX_GUIDED, FIX_MANUAL, MAX_HITS, Check, Hit, money, record, url
from .registry import register


def _local(dt):
    return timezone.localtime(dt).strftime('%d/%m/%Y %H:%M') if dt else '—'


@register
class TurnoViejo(Check):
    code = 'caja.turno_viejo'
    title = 'Turno abierto hace más de 24 h'
    explanation = 'Hay una caja abierta desde hace más de un día.'
    why = 'Las ventas de varios días quedan en un mismo turno y el arqueo deja de servir para controlar.'
    area = AREA_CASH
    severity = 'importante'
    fix_kind = FIX_GUIDED

    def run(self):
        from finance.models import CashSession
        limit = timezone.now() - timedelta(hours=24)
        rows = CashSession.objects.filter(is_open=True, start_date__lt=limit).values_list('id', 'start_date', 'user_id')
        return [Hit(key=f'session:{pk}', message=f"La caja #{pk} está abierta desde el {_local(start)}.",
                    records=[record(f"Caja #{pk}", url('finance:cash_dashboard'), 'CashSession', pk)],
                    data={'session_id': pk, 'start': str(start)},
                    tech=f"CashSession id={pk} abierta desde {start} (user_id={user_id})")
                for pk, start, user_id in rows]

    def links(self, finding):
        return [('Ir a Cerrar caja', url('finance:close_cash'))]


@register
class OfflinePendiente(Check):
    code = 'caja.offline_pendiente'
    title = 'Equipo con ventas sin sincronizar'
    explanation = 'Un equipo tiene ventas guardadas sin conexión desde hace más de 12 horas.'
    why = 'Esas ventas no están en la caja ni en el stock hasta que el equipo se conecte.'
    area = AREA_CASH
    severity = 'critico'
    fix_kind = FIX_GUIDED

    def run(self):
        from django.db.models import Q
        from finance.models import PosDevice
        limit = timezone.now() - timedelta(hours=12)
        devices = PosDevice.objects.filter(pending_sales__gt=0).filter(
            Q(pending_since__lt=limit) | Q(pending_since__isnull=True, last_seen__lt=limit))
        hits = []
        for device in devices.order_by('pending_since'):
            name = device.label or f"Equipo {device.device_id[:8]}"
            since = device.pending_since or device.last_seen
            hits.append(Hit(
                key=f'device:{device.device_id}',
                message=f"{name} tiene {device.pending_sales} ventas sin sincronizar desde el {_local(since)}.",
                records=[record(name, '', 'PosDevice', device.pk)],
                data={'device_pk': device.pk, 'device_id': device.device_id, 'label': name,
                      'pending': device.pending_sales, 'since': str(since)},
                tech=f"PosDevice id={device.pk} ({device.device_id}): {device.pending_sales} pendientes desde {since}"))
        return hits

    def options(self, finding):
        return [{'value': 'avisar', 'label': 'Avisar al equipo: la próxima vez que se conecte muestra un aviso para sincronizar',
                 'input': None}]

    def preview(self, finding, option=None, params=None):
        return [f"{finding.data['label']} va a mostrar el aviso \"Tenés ventas sin sincronizar: conectate y abrí el POS\" "
                "la próxima vez que informe al servidor.", 'No se cambia ninguna venta.']

    def apply(self, finding, *, option=None, params=None, user=None):
        from finance.models import PosDevice
        device = PosDevice.objects.select_for_update().filter(pk=finding.data['device_pk']).first()
        if device is None:
            from ..runner import FixError
            raise FixError('El equipo ya no existe.')
        before = device.reminder_requested_at
        device.reminder_requested_at = timezone.now()
        device.save(update_fields=['reminder_requested_at'])
        return {'action': f"Aviso de sincronización para {finding.data['label']}",
                'before': {'reminder_requested_at': str(before) if before else None},
                'after': {'reminder_requested_at': str(device.reminder_requested_at)}}


@register
class VentaTotales(Check):
    code = 'venta.totales'
    title = 'Venta con total que no cierra'
    explanation = 'El total de una venta no coincide con la suma de sus líneas, descuentos, recargos y pagos.'
    why = 'La caja, los informes y la ganancia no reflejan lo que realmente se cobró.'
    area = AREA_CASH
    severity = 'critico'
    fix_kind = FIX_MANUAL
    audit_codes = ('L1-TOTAL', 'L1-PAGOS')

    def run(self):
        issues = audit1.sale_total_issues()
        by_sale = {}
        for sale_id, expected, total in issues['mismatch']:
            by_sale.setdefault(sale_id, {'lines': None, 'paid': None, 'total': total, 'codes': []})
            by_sale[sale_id].update(lines=expected)
            by_sale[sale_id]['codes'].append('L1-TOTAL')
        for sale_id, paid, total in issues['unpaid']:
            by_sale.setdefault(sale_id, {'lines': None, 'paid': None, 'total': total, 'codes': []})
            by_sale[sale_id].update(paid=paid)
            by_sale[sale_id]['codes'].append('L1-PAGOS')
        hits = []
        for sale_id in sorted(by_sale)[:MAX_HITS]:
            row = by_sale[sale_id]
            parts = []
            if row['lines'] is not None:
                parts.append(f"líneas − descuentos + recargo = ${money(row['lines'])}")
            if row['paid'] is not None:
                parts.append(f"pagos = ${money(row['paid'])}")
            detail = '; '.join(parts)
            hits.append(Hit(
                key=f'sale:{sale_id}',
                message=f"La venta #{sale_id} tiene total ${money(row['total'])}, pero {detail}.",
                records=[record(f"Venta #{sale_id}", url('sales:export_sale_pdf', sale_id), 'Sale', sale_id)],
                data={'sale_id': sale_id, 'total': str(row['total']),
                      'lines': str(row['lines']) if row['lines'] is not None else None,
                      'paid': str(row['paid']) if row['paid'] is not None else None},
                audit_codes=sorted(set(row['codes'])),
                tech=f"Sale id={sale_id}: total {row['total']} ≠ {detail}"))
        return hits

    def report_data(self, finding):
        """Datos relevantes para el reporte técnico (§6.1): líneas, descuentos, pagos y promos, sin clientes."""
        from sales.models import Sale
        sale = (Sale.objects.filter(pk=finding.data['sale_id'])
                .prefetch_related('details', 'payments', 'promotion_uses').first())
        if sale is None:
            return {}
        return {
            'turno': sale.cash_session_id, 'cajero_id': sale.user_id, 'estado': sale.status,
            'offline': bool(sale.client_uuid), 'flags': sale.offline_flags,
            'lineas': [{'producto_id': d.product_id, 'cantidad': str(d.quantity), 'precio': str(d.price),
                        'subtotal': str(d.subtotal)} for d in sale.details.all()],
            'descuento': str(sale.discount_amount), 'puntos': str(sale.points_discount),
            'promos': str(sale.promo_discount), 'recargo': str(sale.surcharge_amount),
            'pagos': [{'medio_id': p.payment_method_id, 'monto': str(p.amount)} for p in sale.payments.all()],
            'promos_aplicadas': [{'promo_id': u.promotion_id, 'monto': str(u.amount)} for u in sale.promotion_uses.all()],
        }


@register
class VentaSinLineas(Check):
    code = 'venta.sin_lineas'
    title = 'Venta sin productos'
    explanation = 'Una venta completada (o un pedido con seña) no tiene ningún producto.'
    why = 'Se cobró algo que no figura en el stock ni en los informes por producto.'
    area = AREA_CASH
    severity = 'critico'
    fix_kind = FIX_MANUAL
    audit_codes = ('L1-SIN-RENGLONES',)

    def run(self):
        issues = audit1.sale_total_issues()
        return [Hit(key=f'sale:{sale_id}', message=f"La venta #{sale_id} no tiene productos.",
                    records=[record(f"Venta #{sale_id}", url('sales:export_sale_pdf', sale_id), 'Sale', sale_id)],
                    data={'sale_id': sale_id}, audit_codes=['L1-SIN-RENGLONES'],
                    tech=f"Sale id={sale_id} sin SaleDetail") for sale_id in sorted(issues['empty'])[:MAX_HITS]]


@register
class Rendicion(Check):
    code = 'caja.rendicion'
    title = 'Turno cerrado sin rendición a Caja Grande'
    explanation = 'Un turno se cerró, pero su efectivo o su digital no ingresó a la Caja Grande.'
    why = 'La Caja Grande muestra menos plata de la que entró.'
    area = AREA_CASH
    severity = 'critico'
    fix_kind = FIX_MANUAL
    audit_codes = ('L1-RENDICION-FALTA',)

    def run(self):
        _altered, missing, _wrong, _count = audit1.shift_close_issues()
        by_session = {}
        for session_id, category, want in missing:
            by_session.setdefault(session_id, []).append((category, want))
        labels = {'SHIFT_CLOSE_CASH': 'efectivo', 'SHIFT_CLOSE_DIGITAL': 'digital'}
        return [Hit(key=f'session:{sid}',
                    message=f"El turno #{sid} no rindió a Caja Grande: "
                            + ', '.join(f"{labels.get(c, c)} ${money(w)}" for c, w in rows) + '.',
                    records=[record(f"Turno #{sid}", url('finance:cash_session_report', sid), 'CashSession', sid)],
                    data={'session_id': sid, 'missing': [[c, str(w)] for c, w in rows]},
                    audit_codes=['L1-RENDICION-FALTA'],
                    tech=f"CashSession id={sid}: faltan {rows}") for sid, rows in sorted(by_session.items())][:MAX_HITS]
