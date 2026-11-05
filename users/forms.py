from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm, UserChangeForm

from django.contrib.auth.models import User, Permission

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role, user_role

ROLE_CHOICES = [
    (ROLE_CASHIER, 'Cajero/a — vende en el POS y cierra su caja a ciegas'),
    (ROLE_MANAGER, 'Encargado/a — además caja, anulaciones, devoluciones y reportes'),
    (ROLE_ADMIN, 'Administrador/a — acceso total: precios, Caja Grande, usuarios'),
]

class UserForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput, required=False)
    # SPEC-SEC-23: el rol es el grupo que leen los permisos del sistema
    role = forms.ChoiceField(choices=ROLE_CHOICES, initial=ROLE_CASHIER, label="Rol")
    user_permissions = forms.ModelMultipleChoiceField(
        queryset=Permission.objects.all(),
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
        required=False,
        label="Permisos Específicos"
    )

    class Meta:
        model = User
        fields = ['username', 'first_name', 'last_name', 'email', 'is_active', 'is_staff', 'is_superuser', 'user_permissions']

    # SPEC-SEC-23: un Administrador que no es superusuario no puede otorgar privilegios mayores a los suyos
    SUPERUSER_ONLY_FIELDS = ('is_staff', 'is_superuser', 'user_permissions')

    def __init__(self, *args, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        if self.instance.pk:
            self.fields['role'].initial = user_role(self.instance)
        if self.instance.is_superuser:
            # El superusuario tiene acceso total con o sin rol
            self.fields['role'].required = False
            self.fields['role'].choices = [('', 'Sin rol (superusuario)')] + ROLE_CHOICES
        if actor is not None and not actor.is_superuser:
            for name in self.SUPERUSER_ONLY_FIELDS:
                self.fields.pop(name, None)
        self.order_fields(['username', 'first_name', 'last_name', 'email', 'role'])

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()
        clash = User.objects.filter(username__iexact=username).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("Ya existe un usuario con ese nombre (sin importar mayúsculas).")
        return username

    def clean_role(self):
        role = self.cleaned_data.get('role', '')
        actor = self.actor
        if (actor is not None and self.instance.pk == actor.pk and not actor.is_superuser
                and role != ROLE_ADMIN):
            raise forms.ValidationError("No podés quitarte el rol de Administrador a vos mismo.")
        return role

    def save(self, commit=True):
        user = super().save(commit=False)
        if self.cleaned_data.get('password'):
            user.set_password(self.cleaned_data['password'])
        if commit:
            user.save()
            self.save_m2m() # Important for many-to-many fields
            set_user_role(user, self.cleaned_data.get('role', ''))
        return user

class UserPasswordForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput, label="Nueva Contraseña")

    class Meta:
        model = User
        fields = ['password']

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data['password'])
        if commit:
            user.save()
        return user
