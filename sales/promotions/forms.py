"""SPEC-37 §3.2–3.3: galería de tipos y formulario único (cambian solo los campos del tipo elegido)."""
from decimal import Decimal

from django import forms

from finance.models import PaymentMethod
from products.models import Category, Product

from ..models import Promotion

COMMON = ('name', 'start_date', 'end_date', 'mode', 'combinable', 'max_discount', 'max_uses', 'one_per_customer')

# tipo: (título, ícono, ejemplo, modo por defecto, campos del tipo, usa alcance, usa horario/días)
TYPES = {
    'PERCENT': ('% de descuento', 'bi-percent', '15 % en Lácteos', 'AUTO', ('discount_percentage',), True, True),
    'FIXED_QTY': ('Pack / N por $X', 'bi-box-seam', '3 por $5.000', 'AUTO', ('fixed_qty', 'fixed_price'), True, True),
    'NXM': ('2x1 / 3x2 (N×M)', 'bi-gift', 'Llevá 3, pagá 2', 'AUTO', ('fixed_qty', 'pay_qty'), True, True),
    'SECOND_UNIT': ('2da unidad al X %', 'bi-layers', '2da al 50 %', 'AUTO', ('discount_percentage',), True, True),
    'DAY_DISCOUNT': ('Día de la semana', 'bi-calendar-week', 'Martes 10 % en Panadería', 'AUTO',
                     ('discount_percentage', 'day_of_week'), True, False),
    'HAPPY_HOUR': ('Horario (happy hour)', 'bi-clock', 'De 18 a 20 h, 20 % en Facturas', 'AUTO',
                   ('discount_percentage',), True, True),
    'SPECIAL_PRICE': ('Precio especial', 'bi-tag', 'Coca 1,5 L a $2.200 esta semana', 'AUTO', ('fixed_price',), True, True),
    'COMBO': ('Combo', 'bi-basket', 'Pollo + papas + gaseosa $9.900', 'AUTO', ('fixed_price',), False, True),
    'PAYMENT_METHOD': ('Por medio de pago', 'bi-credit-card', '10 % pagando con Mercado Pago', 'CHOOSE',
                       ('discount_percentage', 'payment_method'), True, True),
    'GROUP': ('Descuento de grupo', 'bi-people', 'Jubilados 10 % los miércoles', 'CHOOSE',
              ('discount_percentage', 'group_name', 'requires_proof', 'only_group_customers'), True, True),
    'COUPON': ('Cupón', 'bi-ticket-perforated', 'Código VERANO10: 10 %', 'CHOOSE',
               ('discount_percentage', 'coupon_code'), True, True),
    'CART_TOTAL': ('Por monto de compra', 'bi-cart-check', 'Superando $30.000, 5 % en todo', 'AUTO',
                   ('discount_percentage', 'min_total'), True, True),
}
COMBO_ROWS = 6
NUMERIC = ('discount_percentage', 'fixed_qty', 'pay_qty', 'fixed_price', 'min_total')


def type_cards():
    return [{'code': code, 'title': t[0], 'icon': t[1], 'example': t[2],
             'mode': 'Para elegir' if t[3] == 'CHOOSE' else 'Automática'} for code, t in TYPES.items()]


class PromotionForm(forms.ModelForm):
    # 'all' = todo el negocio; cualquier otro valor ('some', 'products', 'categories') = lo elegido abajo
    scope = forms.CharField(required=False, initial='some', widget=forms.RadioSelect(
        choices=[('all', 'Todo el negocio'), ('some', 'Productos o categorías')]))
    weekdays = forms.TypedMultipleChoiceField(choices=Promotion.WEEKDAYS, coerce=int, required=False,
                                              widget=forms.CheckboxSelectMultiple, label='Solo estos días')

    class Meta:
        model = Promotion
        fields = ('name', 'mode', 'products', 'categories', 'excluded_products', 'discount_percentage', 'fixed_qty',
                  'pay_qty', 'fixed_price', 'day_of_week', 'min_total', 'payment_method', 'coupon_code', 'group_name',
                  'requires_proof', 'only_group_customers', 'start_date', 'end_date', 'start_time', 'end_time',
                  'combinable', 'max_discount', 'max_uses', 'one_per_customer')
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'end_date': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'start_time': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
            'end_time': forms.TimeInput(attrs={'type': 'time'}, format='%H:%M'),
            'products': forms.MultipleHiddenInput, 'excluded_products': forms.MultipleHiddenInput,
            'categories': forms.CheckboxSelectMultiple,
        }
        labels = {
            'name': 'Nombre (sale en el ticket)', 'discount_percentage': 'Porcentaje', 'fixed_qty': 'Cantidad',
            'fixed_price': 'Precio', 'pay_qty': 'Pagá', 'min_total': 'A partir de ($)',
        }

    def __init__(self, *args, promo_type, **kwargs):
        super().__init__(*args, **kwargs)
        self.promo_type = promo_type
        meta = TYPES[promo_type]
        self.type_fields = meta[4]
        self.uses_scope = meta[5]
        self.uses_schedule = meta[6]
        self.fields['payment_method'].queryset = PaymentMethod.objects.filter(active=True)
        self.fields['products'].queryset = Product.objects.all()
        self.fields['excluded_products'].queryset = Product.objects.all()
        self.fields['categories'].queryset = Category.objects.order_by('name')
        if promo_type == 'NXM':
            self.fields['fixed_qty'].label = 'Llevá'
        if promo_type == 'FIXED_QTY':
            self.fields['fixed_price'].label = 'Precio del pack ($)'
        if promo_type == 'COMBO':
            self.fields['fixed_price'].label = 'Precio del combo ($)'
        if promo_type == 'SPECIAL_PRICE':
            self.fields['fixed_price'].label = 'Precio especial por unidad ($)'
        if promo_type == 'SECOND_UNIT':
            self.fields['discount_percentage'].label = 'Descuento de la 2da unidad (%)'
        if not self.is_bound and not self.instance.pk:
            self.initial.setdefault('mode', meta[3])
            self.initial.setdefault('combinable', True)
        if self.instance.pk:
            self.initial['scope'] = 'all' if self.instance.applies_to_all else 'some'
            self.initial['weekdays'] = self.instance.weekdays or []
        self.combo_rows = self._combo_rows()
        for name in NUMERIC:
            self.fields[name].required = False
        for name, field in self.fields.items():
            widget = field.widget
            if isinstance(widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.RadioSelect,
                                   forms.MultipleHiddenInput)):
                continue
            widget.attrs.setdefault('class', 'form-select' if isinstance(widget, forms.Select) else 'form-control')
        for name in ('discount_percentage', 'fixed_price', 'min_total', 'max_discount'):
            self.fields[name].widget.attrs.update({'inputmode': 'decimal', 'step': '0.01', 'min': '0'})

    def _combo_rows(self):
        rows = []
        if self.is_bound:
            for i in range(COMBO_ROWS):
                rows.append((self.data.get(f'combo_product_{i}') or '', self.data.get(f'combo_qty_{i}') or '1'))
        elif self.instance.pk:
            rows = [(str(item.product_id), str(item.quantity)) for item in self.instance.combo_items.all()]
        rows += [('', '1')] * (COMBO_ROWS - len(rows))
        products = {str(p.pk): p for p in Product.objects.filter(pk__in=[r[0] for r in rows if r[0].isdigit()])}
        return [{'index': i, 'product': products.get(pid), 'qty': qty} for i, (pid, qty) in enumerate(rows)]

    def combo_items(self):
        return [(row['product'], int(row['qty'])) for row in self.combo_rows
                if row['product'] and str(row['qty']).isdigit() and int(row['qty']) > 0]

    def clean(self):
        data = super().clean()
        data['scope'] = 'all' if data.get('scope') == 'all' else 'some'
        for name in NUMERIC:
            if name in self.type_fields and data.get(name) in (None, '') and name in self.fields:
                self.add_error(name, 'Completá este dato.')
        if self.promo_type == 'COMBO':
            items = self.combo_items()
            if len(items) < 2:
                self.add_error(None, 'Un combo lleva al menos 2 productos.')
            weighed = [p.name for p, _ in items if p.is_fractional]
            if weighed:
                self.add_error(None, 'Un combo solo admite productos por unidad. Quitá: ' + ', '.join(weighed) + '.')
        elif data['scope'] != 'all' and not (data.get('products') or data.get('categories')):
            self.add_error(None, 'Elegí a qué productos o categorías aplica, o "Todo el negocio".')
        if self.promo_type in ('FIXED_QTY', 'NXM', 'SECOND_UNIT'):
            weighed = [p.name for p in data.get('products') or [] if p.is_fractional]
            if weighed:
                self.add_error('products', 'Un pack, 2x1 o 2da unidad solo admite productos por unidad. Quitá: '
                               + ', '.join(weighed) + '. Para pesables usá un descuento porcentual.')
        if self.promo_type == 'SECOND_UNIT':
            data['fixed_qty'] = 2
        if not self.uses_schedule:
            data['start_time'] = data['end_time'] = None
        return data

    def _post_clean(self):
        self.instance.promo_type = self.promo_type
        # Lo que el tipo no usa vuelve al valor neutro (no queda un % viejo en un precio especial)
        for name in ('discount_percentage', 'fixed_qty', 'pay_qty', 'fixed_price', 'min_total'):
            if name not in self.type_fields and name in self.cleaned_data and not (
                    name == 'fixed_qty' and self.promo_type == 'SECOND_UNIT'):
                self.cleaned_data[name] = Decimal('0') if name in ('discount_percentage', 'fixed_price', 'min_total') else 0
        for name in ('day_of_week', 'payment_method'):
            if name not in self.type_fields:
                self.cleaned_data[name] = None
        if 'coupon_code' not in self.type_fields:
            self.cleaned_data['coupon_code'] = None
        for name in ('group_name',):
            if name not in self.type_fields:
                self.cleaned_data[name] = ''
        self.instance.applies_to_all = self.cleaned_data.get('scope') == 'all' and self.promo_type != 'COMBO'
        self.instance.weekdays = sorted(set(self.cleaned_data.get('weekdays') or []))
        super()._post_clean()

    def save(self, commit=True):
        promo = super().save(commit=commit)
        if commit:
            if promo.applies_to_all or self.promo_type == 'COMBO':
                promo.products.clear()
                promo.categories.clear()
            if self.promo_type == 'COMBO':
                promo.combo_items.all().delete()
                for product, qty in self.combo_items():
                    promo.combo_items.create(product=product, quantity=qty)
        return promo
