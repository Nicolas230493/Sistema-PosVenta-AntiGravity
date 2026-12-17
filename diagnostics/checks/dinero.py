"""SPEC-38 §4.2 — Dinero. Nunca se toca el libro mayor ni las cuentas corrientes: solo se reporta."""
from core.audit import layer1_finance as audit1

from .base import AREA_MONEY, FIX_GUIDED, FIX_MANUAL, MAX_HITS, Check, Hit, money, record, url
from .registry import register


@register
class TesoreriaSaldo(Check):
    code = 'tesoreria.saldo'
    title = 'Saldo de Caja Grande distinto de su libro mayor'
    explanation = 'El saldo guardado de la Caja Grande no coincide con la suma de sus movimientos.'
    why = 'No sabés cuánta plata hay realmente en la caja fuerte y en el banco.'
    area = AREA_MONEY
    severity = 'critico'
    fix_kind = FIX_MANUAL
    audit_codes = ('L1-TESORERIA-SALDO',)

    def run(self):
        drift = audit1.treasury_balance_drift()
        if not drift:
            return []
        return [Hit(key='caja-grande',
                    message=(f"La Caja Grande dice efectivo ${drift['cash_balance']} y digital ${drift['digital_balance']}, "
                             f"pero sus movimientos suman efectivo ${drift['ledger_cash']} y digital ${drift['ledger_digital']}."),
                    records=[record('Caja Grande', url('finance:treasury_dashboard'), 'TreasuryAccount', 1)],
                    data={k: str(v) for k, v in drift.items()}, audit_codes=['L1-TESORERIA-SALDO'],
                    tech=f"TreasuryAccount id=1: {drift}")]


@register
class ClienteSaldo(Check):
    code = 'cliente.saldo'
    title = 'Saldo de cliente distinto de su cuenta corriente'
    explanation = 'El saldo deudor de un cliente no coincide con el último movimiento de su cuenta corriente.'
    why = 'Le podés cobrar de más o de menos al cliente.'
    area = AREA_MONEY
    severity = 'critico'
    fix_kind = FIX_MANUAL
    audit_codes = ('L1-CC-CLIENTE',)

    def run(self):
        from customers.models import Customer
        drift, _ = audit1.customer_balance_drift()
        names = dict(Customer.objects.filter(pk__in=[d[0] for d in drift[:MAX_HITS]]).values_list('id', 'full_name'))
        return [Hit(key=f'customer:{cid}',
                    message=f"{names.get(cid, f'Cliente #{cid}')} tiene saldo ${balance}, pero su cuenta corriente dice ${ledger}.",
                    records=[record(names.get(cid, f'Cliente #{cid}'), url('customers:customer_detail', cid), 'Customer', cid)],
                    data={'customer_id': cid, 'balance': str(balance), 'ledger': str(ledger)},
                    audit_codes=['L1-CC-CLIENTE'],
                    tech=f"Customer id={cid}: balance {balance} ≠ último balance_after {ledger}")
                for cid, balance, ledger in drift[:MAX_HITS]]


@register
class ProveedorSaldo(Check):
    code = 'proveedor.saldo'
    title = 'Saldo de proveedor distinto de su cuenta corriente'
    explanation = 'Lo que dice que le debemos a un proveedor no coincide con los movimientos de su cuenta.'
    why = 'Le podés pagar de más o de menos.'
    area = AREA_MONEY
    severity = 'critico'
    fix_kind = FIX_MANUAL
    audit_codes = ('L1-CC-PROVEEDOR',)

    def run(self):
        from suppliers.models import Supplier
        drift, _ = audit1.supplier_balance_drift()
        names = dict(Supplier.objects.filter(pk__in=[d[0] for d in drift[:MAX_HITS]]).values_list('id', 'name'))
        return [Hit(key=f'supplier:{sid}',
                    message=f"{names.get(sid, f'Proveedor #{sid}')} tiene saldo ${balance}, pero su cuenta dice ${ledger}.",
                    records=[record(names.get(sid, f'Proveedor #{sid}'), url('suppliers:supplier_update', sid), 'Supplier', sid)],
                    data={'supplier_id': sid, 'balance': str(balance), 'ledger': str(ledger)},
                    audit_codes=['L1-CC-PROVEEDOR'],
                    tech=f"Supplier id={sid}: balance {balance} ≠ último balance_after {ledger}")
                for sid, balance, ledger in drift[:MAX_HITS]]


@register
class ClienteLimite(Check):
    code = 'cliente.limite'
    title = 'Cliente pasado de su límite de crédito'
    explanation = 'Un cliente debe más que su límite de crédito.'
    why = 'Hay más plata en la calle de la que decidiste fiarle.'
    area = AREA_MONEY
    severity = 'aviso'
    fix_kind = FIX_GUIDED

    def run(self):
        from django.db.models import F
        from customers.models import Customer
        rows = (Customer.objects.filter(balance__gt=F('limite_credito')).filter(balance__gt=0)
                .values_list('id', 'full_name', 'balance', 'limite_credito').order_by('-balance')[:MAX_HITS])
        return [Hit(key=f'customer:{pk}', message=f"{name} debe ${money(balance)} y su límite es ${money(limit)}.",
                    records=[record(name, url('customers:customer_detail', pk), 'Customer', pk)],
                    data={'customer_id': pk, 'balance': str(balance), 'limit': str(limit)},
                    tech=f"Customer id={pk}: balance {balance} > limite_credito {limit}")
                for pk, name, balance, limit in rows]

    def links(self, finding):
        return [('Ver cliente y enviar recordatorio', url('customers:customer_detail', finding.data['customer_id']))]
