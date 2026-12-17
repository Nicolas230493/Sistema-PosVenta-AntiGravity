import re

from django.conf import settings
from django.utils.functional import SimpleLazyObject

from .access import allows
from .capabilities import is_owner_or_superadmin
from .decorators import role_badge
from .models import ConfiguracionSistema
from diagnostics import access as diag_access
from diagnostics.version import get_commit, get_version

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


def _active_session():
    from finance.models import CashSession
    return CashSession.get_active()


def global_config_processor(request):
    user = getattr(request, 'user', None)
    authenticated = bool(user and user.is_authenticated)
    config = ConfiguracionSistema.get_config()
    return {
        'config': config,
        'secure_offline_enabled': settings.SECURE_OFFLINE_ENABLED,
        # Mismo criterio de rol que las vistas (Superuser o grupo Administrador/Administradores)
        'es_admin': bool(authenticated and is_owner_or_superadmin(user)),
        # SPEC-27: Encargado o Administrador (gestión de inventario, compras, exportaciones)
        'es_encargado': bool(authenticated and allows(user, 'view_other_sales')),
        'ui_accent': accent_tokens(config.color_primario),
        # Perezosos: solo consultan si la plantilla los usa (barra superior de usuarios logueados)
        'ui_role': SimpleLazyObject(lambda: role_badge(user)) if authenticated else None,
        'ui_cash_session': SimpleLazyObject(_active_session) if authenticated else None,
        'trial_expiration_enabled': settings.ENABLE_TRIAL_EXPIRATION,
        # SPEC-38 §7: versión visible (pie del menú de usuario)
        'app_version': get_version(),
        'app_commit': get_commit(),
        'diag_can_open': SimpleLazyObject(lambda: diag_access.can_open(user)) if authenticated else False,
    }
