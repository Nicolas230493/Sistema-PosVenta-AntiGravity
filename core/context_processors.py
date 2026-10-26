import re

from django.conf import settings
from django.utils.functional import SimpleLazyObject

from .decorators import ADMIN_GROUPS, CASHIER_GROUPS, MANAGER_GROUPS, es_administrador
from .models import ConfiguracionSistema

DEFAULT_ACCENT = '#0ea5e9'
HEX_COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')


def accent_tokens(hex_color):
    """SPEC-UX-18: acento de Configuración como RGB y color de texto legible encima (WCAG)."""
    color = hex_color if hex_color and HEX_COLOR.match(hex_color) else DEFAULT_ACCENT
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))

    def channel(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    luminance = 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
    # Contraste contra blanco vs. contra el texto oscuro (#0f172a, luminancia ~0.0089)
    contrast_white = 1.05 / (luminance + 0.05)
    contrast_dark = (luminance + 0.05) / 0.0589
    return {
        'hex': color,
        'rgb': f'{r}, {g}, {b}',
        'contrast': '#ffffff' if contrast_white >= contrast_dark else '#0f172a',
    }


def _role(user):
    """Rol principal que se muestra en la barra superior (mismo criterio que core.decorators)."""
    if user.is_superuser:
        return {'label': 'Administrador', 'css': 'role-admin'}
    groups = set(user.groups.values_list('name', flat=True))
    if groups & set(ADMIN_GROUPS):
        return {'label': 'Administrador', 'css': 'role-admin'}
    if groups & set(MANAGER_GROUPS) or user.is_staff:
        return {'label': 'Encargado', 'css': 'role-manager'}
    if groups & set(CASHIER_GROUPS):
        return {'label': 'Cajero', 'css': 'role-cashier'}
    return {'label': 'Usuario', 'css': 'role-cashier'}


def _active_session():
    from finance.models import CashSession
    return CashSession.get_active()


def global_config_processor(request):
    user = getattr(request, 'user', None)
    authenticated = bool(user and user.is_authenticated)
    config = ConfiguracionSistema.get_config()
    return {
        'config': config,
        # Mismo criterio de rol que las vistas (Superuser o grupo Administrador/Administradores)
        'es_admin': bool(authenticated and es_administrador(user)),
        'ui_accent': accent_tokens(config.color_primario),
        # Perezosos: solo consultan si la plantilla los usa (barra superior de usuarios logueados)
        'ui_role': SimpleLazyObject(lambda: _role(user)) if authenticated else None,
        'ui_cash_session': SimpleLazyObject(_active_session) if authenticated else None,
        'trial_expiration_enabled': settings.ENABLE_TRIAL_EXPIRATION,
    }
