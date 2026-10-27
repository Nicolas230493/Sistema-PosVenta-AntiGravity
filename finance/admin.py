from django.contrib import admin
from .models import PaymentMethod, CashSession, CashExpense, TreasuryAccount, TreasuryMovement

@admin.register(PaymentMethod)
class PaymentMethodAdmin(admin.ModelAdmin):
    list_display = ('name', 'is_digital', 'active')
    list_filter = ('is_digital', 'active')
    search_fields = ('name',)

@admin.register(CashSession)
class CashSessionAdmin(admin.ModelAdmin):
    list_display = ('id', 'user', 'start_date', 'end_date', 'initial_amount', 'expected_cash', 'declared_cash', 'difference', 'is_open')
    list_filter = ('is_open', 'start_date')

@admin.register(CashExpense)
class CashExpenseAdmin(admin.ModelAdmin):
    list_display = ('description', 'amount', 'kind', 'session', 'date')
    list_filter = ('kind',)


class ReadOnlyAdmin(admin.ModelAdmin):
    """SPEC-FIN-22: los saldos de Caja Grande solo cambian por finance.treasury (con asiento)."""
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

@admin.register(TreasuryAccount)
class TreasuryAccountAdmin(ReadOnlyAdmin):
    list_display = ('__str__', 'cash_balance', 'digital_balance', 'updated_at')

@admin.register(TreasuryMovement)
class TreasuryMovementAdmin(ReadOnlyAdmin):
    list_display = ('date', 'category', 'direction', 'channel', 'amount', 'cash_balance_after', 'digital_balance_after', 'related_session', 'user')
    list_filter = ('direction', 'channel', 'category')
