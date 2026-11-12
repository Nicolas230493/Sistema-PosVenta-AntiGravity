from decimal import Decimal

from django import forms

from core.decorators import es_encargado_o_admin

from .models import Customer


class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ['full_name', 'dni_cuit', 'phone', 'email', 'address', 'price_list', 'limite_credito']
        help_texts = {
            'limite_credito': "Tope de deuda en cuenta corriente. En 0, solo un Encargado o Administrador "
                              "puede fiarle (sin tope); un Cajero no.",
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Auditoría 12-11 §3: lista de precios y límite de crédito definen cuánto paga y cuánto se le fía:
        # solo los fija Encargado o Administrador. El Cajero da de alta clientes con los datos de contacto.
        if user is None or not es_encargado_o_admin(user):
            self.fields.pop('price_list')
            self.fields.pop('limite_credito')
        else:
            # El alta rápida del POS no lo manda: vacío = 0
            self.fields['limite_credito'].required = False

    def clean_limite_credito(self):
        value = self.cleaned_data.get('limite_credito')
        if value is None:
            return self.instance.limite_credito if self.instance.pk else Decimal('0')
        return value
