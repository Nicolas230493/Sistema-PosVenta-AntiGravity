from django import forms
from django.contrib.auth.models import User, Permission
from django.contrib.auth.password_validation import password_validators_help_text_html, validate_password

from core.decorators import ROLE_ADMIN, ROLE_CASHIER, ROLE_MANAGER, set_user_role, user_role


def _validated_password(form, password, instance):
    """
    Auditoría 12-11 §5: las contraseñas que pone el Administrador pasan por los mismos validadores
    que settings.AUTH_PASSWORD_VALIDATORS (largo mínimo, comunes, solo números, parecida al usuario).
    """
    data = form.data
    probe = User(
        username=data.get('username') or instance.username,
        first_name=data.get('first_name') or instance.first_name,
        last_name=data.get('last_name') or instance.last_name,
        email=data.get('email') or instance.email,
    )
    validate_password(password, probe)
    return password

ROLE_CHOICES = [
    (ROLE_CASHIER, 'Cajero/a'),
    (ROLE_MANAGER, 'Encargado/a'),
    (ROLE_ADMIN, 'Administrador/a'),
]

class UserForm(forms.ModelForm):
    password = forms.CharField(
        label='Contraseña', widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}), required=False,
    )
    # SPEC-SEC-23: el rol es el grupo que leen los permisos del sistema
    role = forms.ChoiceField(
        choices=ROLE_CHOICES, initial=ROLE_CASHIER, label='Rol',
        widget=forms.Select(attrs={'aria-describedby': 'pos-role-help'}),
    )
    user_permissions = forms.ModelMultipleChoiceField(
        queryset=Permission.objects.all(),
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-check-input'}),
        required=False,
        label='Permisos específicos',
        help_text='Asignan accesos individuales, además del rol que elegiste.',
    )

    class Meta:
        model = User
        fields = ['username', 'first_name', 'last_name', 'email', 'is_active', 'is_staff', 'is_superuser', 'user_permissions']

    # SPEC-SEC-23: un Administrador que no es superusuario no puede otorgar privilegios mayores a los suyos
    SUPERUSER_ONLY_FIELDS = ('is_staff', 'is_superuser', 'user_permissions')
    SUPERADMIN_LOCKED_FIELDS = ('username', 'is_active', 'is_superuser')

    def __init__(self, *args, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        username = self.fields['username']
        username.label = 'Nombre de usuario'
        username.help_text = 'Se usa para iniciar sesión. Admite letras, números y los signos @ . + - _.'
        self.fields['password'].help_text = password_validators_help_text_html()
        self.fields['is_active'].label = 'Cuenta activa'
        self.fields['is_active'].help_text = 'Permite iniciar sesión con esta cuenta.'
        if self.instance.pk:
            self.fields['password'].label = 'Nueva contraseña'
            self.fields['role'].initial = user_role(self.instance)
        if self.instance.is_superuser:
            # El superusuario tiene acceso total con o sin rol
            self.fields['role'].required = False
            self.fields['role'].choices = [('', 'Sin rol (superusuario)')] + ROLE_CHOICES
        if actor is not None and not actor.is_superuser:
            for name in self.SUPERUSER_ONLY_FIELDS:
                self.fields.pop(name, None)
        else:
            self.fields['is_staff'].label = 'Acceso al administrador de Django'
            self.fields['is_staff'].help_text = 'También habilita el acceso de Encargado en el POS.'
            self.fields['is_superuser'].label = 'Superusuario'
            self.fields['is_superuser'].help_text = 'Otorga todos los permisos, incluido el acceso a la gestión de otros superusuarios.'
        if self.instance.pk and self.instance.is_superuser:
            # SPEC-36 R8: la cuenta técnica no se renombra, ni se desactiva, ni deja de ser Superadmin
            # desde la pantalla (equivale a eliminarla). Un campo deshabilitado ignora lo que llegue por POST.
            for name in self.SUPERADMIN_LOCKED_FIELDS:
                if name in self.fields:
                    self.fields[name].disabled = True
                    self.fields[name].help_text = 'Cuenta técnica protegida: no se puede cambiar desde el sistema.'
        self.order_fields(['username', 'first_name', 'last_name', 'email', 'role'])

    def clean_username(self):
        username = (self.cleaned_data.get('username') or '').strip()
        clash = User.objects.filter(username__iexact=username).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("Ya existe un usuario con ese nombre (sin importar mayúsculas).")
        return username

    def clean_password(self):
        password = self.cleaned_data.get('password')
        if not password:
            if not self.instance.pk:
                raise forms.ValidationError("Ingresá una contraseña para el usuario nuevo.")
            return password  # edición sin cambiar la contraseña
        return _validated_password(self, password, self.instance)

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

    def clean_password(self):
        return _validated_password(self, self.cleaned_data.get('password'), self.instance)

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data['password'])
        if commit:
            user.save()
        return user
