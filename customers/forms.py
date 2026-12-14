from decimal import Decimal

from django import forms

from core.access import allows

from .models import Customer


class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ['full_name', 'dni_cuit', 'phone', 'email', 'address', 'price_list', 'promo_group', 'limite_credito']
        help_texts = {
            'limite_credito': "Tope de deuda en cuenta corriente. En 0, solo un Encargado o Administrador "
                              "puede fiarle (sin tope); un Cajero no.",
            'promo_group': "SPEC-37: por ejemplo Jubilados o Docentes. Las promos de grupo marcadas "
                           "\"Solo clientes de ese grupo\" aparecen en el cobro solo para estos clientes.",
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Auditoría 12-11 §3: lista de precios y límite de crédito definen cuánto paga y cuánto se le fía:
        # solo los fija Encargado o Administrador. El Cajero da de alta clientes con los datos de contacto.
        if user is None or not allows(user, 'manage_customer_credit'):
            self.fields.pop('price_list')
            self.fields.pop('limite_credito')
            self.fields.pop('promo_group')   # da acceso a descuentos de grupo
        else:
            # El alta rápida del POS no lo manda: vacío = 0
            self.fields['limite_credito'].required = False

    def clean_limite_credito(self):
        value = self.cleaned_data.get('limite_credito')
        if value is None:
            return self.instance.limite_credito if self.instance.pk else Decimal('0')
        return value
