from django import forms
from django.contrib import admin
from .models import (Promotion, PromotionComboItem, Sale, SaleDetail, SaleLinePromotion, SalePayment, SalePromotion,
                     SaleReturn, SaleReturnDetail)


class PromotionAdminForm(forms.ModelForm):
    class Meta:
        model = Promotion
        fields = '__all__'
        help_texts = {
            'fixed_qty': 'Unidades enteras. Las promos por pack no se aplican bien a productos por kg, litro o metro.',
        }

    # SPEC-37: los campos nuevos con valor por defecto no son obligatorios (vacíos = su valor de fábrica)
    DEFAULTED = ('mode', 'pay_qty', 'min_total', 'discount_percentage', 'fixed_qty', 'fixed_price')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.DEFAULTED:
            if name in self.fields:
                self.fields[name].required = False

    def clean(self):
        data = super().clean()
        for name in self.DEFAULTED:
            if name in self.fields and data.get(name) in (None, ''):
                data[name] = Promotion._meta.get_field(name).get_default()
        # Auditoría 27-11 (L2-PACK-ENTERO): un "2x1" sobre un producto pesable se evalúa contra kilos enteros
        if data.get('promo_type') in ('FIXED_QTY', 'NXM', 'SECOND_UNIT'):
            weighed = [p.name for p in data.get('products') or [] if p.is_fractional]
            if weighed:
                raise forms.ValidationError(
                    'Una promo por cantidad (pack) solo admite productos por unidad. Quitá: ' + ', '.join(weighed)
                    + '. Para pesables usá un descuento porcentual.')
        return data


class PromotionComboItemInline(admin.TabularInline):
    """SPEC-37: productos del combo."""
    model = PromotionComboItem
    extra = 0
    autocomplete_fields = ()


@admin.register(Promotion)
class PromotionAdmin(admin.ModelAdmin):
    form = PromotionAdminForm
    list_display = ('name', 'promo_type', 'mode', 'start_date', 'end_date', 'active')
    list_filter = ('promo_type', 'mode', 'active', 'start_date')
    search_fields = ('name', 'coupon_code')
    filter_horizontal = ('products', 'categories', 'excluded_products')
    inlines = [PromotionComboItemInline]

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
