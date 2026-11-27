from django import forms
from django.contrib import admin
from .models import Sale, SaleDetail, SalePayment, SaleReturn, SaleReturnDetail, Promotion


class PromotionAdminForm(forms.ModelForm):
    class Meta:
        model = Promotion
        fields = '__all__'
        help_texts = {
            'fixed_qty': 'Unidades enteras. Las promos por pack no se aplican bien a productos por kg, litro o metro.',
        }

    def clean(self):
        data = super().clean()
        # Auditoría 27-11 (L2-PACK-ENTERO): un "2x1" sobre un producto pesable se evalúa contra kilos enteros
        if data.get('promo_type') == 'FIXED_QTY':
            weighed = [p.name for p in data.get('products') or [] if p.is_fractional]
            if weighed:
                raise forms.ValidationError(
                    'Una promo por cantidad (pack) solo admite productos por unidad. Quitá: ' + ', '.join(weighed)
                    + '. Para pesables usá un descuento porcentual.')
        return data


@admin.register(Promotion)
class PromotionAdmin(admin.ModelAdmin):
    form = PromotionAdminForm
    list_display = ('name', 'promo_type', 'start_date', 'end_date', 'active')
    list_filter = ('promo_type', 'active', 'start_date')
    search_fields = ('name',)
    filter_horizontal = ('products', 'categories')

class SaleDetailInline(admin.TabularInline):
    model = SaleDetail
    extra = 0
    readonly_fields = ('subtotal',)

class SalePaymentInline(admin.TabularInline):
    model = SalePayment
    extra = 0

@admin.register(Sale)
class SaleAdmin(admin.ModelAdmin):
    list_display = ('id', 'customer', 'fecha_hora', 'total_amount', 'payment_method', 'status', 'user')
    list_filter = ('fecha_hora', 'status', 'payment_method')
    search_fields = ('id', 'customer__full_name')
    inlines = [SaleDetailInline, SalePaymentInline]

class SaleReturnDetailInline(admin.TabularInline):
    model = SaleReturnDetail
    extra = 0

@admin.register(SaleReturn)
class SaleReturnAdmin(admin.ModelAdmin):
    list_display = ('id', 'sale', 'date', 'total_amount', 'user')
    list_filter = ('date',)
    inlines = [SaleReturnDetailInline]
