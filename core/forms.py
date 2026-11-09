from django import forms
from django.contrib.auth.forms import AuthenticationForm
from .models import ConfiguracionSistema

class ArqueoCiegoSelect(forms.NullBooleanSelect):
    """NullBooleanSelect (valores 'unknown' / 'true' / 'false') con textos propios."""

    def __init__(self, attrs=None, choices=()):
        super().__init__(attrs)
        if choices:
            self.choices = list(choices)


class ConfiguracionForm(forms.ModelForm):
    class Meta:
        model = ConfiguracionSistema
        fields = ['nombre_empresa', 'color_primario', 'modo_oscuro', 'logo', 'dias_alerta_vencimiento',
                  'balanza_formato', 'balanza_digitos_plu', 'arqueo_ciego']
        widgets = {
            'nombre_empresa': forms.TextInput(attrs={'class': 'form-control'}),
            'color_primario': forms.TextInput(attrs={'class': 'form-control form-control-color', 'type': 'color'}),
            'modo_oscuro': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'dias_alerta_vencimiento': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'balanza_formato': forms.Select(attrs={'class': 'form-select'}),
            'balanza_digitos_plu': forms.Select(attrs={'class': 'form-select'}),
            # SPEC-BLIND-28: tres opciones; vacío = valor del servidor (CASHIER_BLIND_MODE)
            'arqueo_ciego': ArqueoCiegoSelect(attrs={'class': 'form-select'}, choices=[
                ('unknown', 'Valor del servidor (CASHIER_BLIND_MODE)'),
                ('true', 'Ciego: no ven el esperado (recomendado)'),
                ('false', 'Visible: ven el esperado antes de cerrar'),
            ]),
        }


class ThrottledAuthenticationForm(AuthenticationForm):
    """SPEC-PROD-30 §30.2.2: si el login está bloqueado, lo dice (en vez de "usuario o contraseña incorrectos")."""

    def clean(self):
        try:
            return super().clean()
        except forms.ValidationError:
            seconds = getattr(self.request, 'login_locked_seconds', 0)
            if seconds:
                from .throttle import lock_message
                raise forms.ValidationError(lock_message(seconds), code='locked')
            raise
