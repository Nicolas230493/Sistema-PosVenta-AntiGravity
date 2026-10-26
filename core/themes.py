"""
SPEC-UX-18 §18.1.3: selector de interfaz "Propuesta C" / "Clásica".

La Propuesta C vive en templates/; las plantillas de la interfaz clásica que se rediseñaron
quedan intactas en templates_classic/. Con el tema clásico ese directorio se busca primero,
así que cada pantalla vuelve a su versión anterior sin tocar vistas, base de datos ni tests.
El tema se elige con ?theme=classic | ?theme=proposal_c (queda en una cookie por equipo);
sin cookie se usa settings.UI_THEME.
"""
import threading
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpResponseRedirect
from django.template.loaders import cached, filesystem

PROPOSAL_C = 'proposal_c'
CLASSIC = 'classic'
THEMES = (PROPOSAL_C, CLASSIC)
COOKIE_NAME = 'ui_theme'
COOKIE_MAX_AGE = 60 * 60 * 24 * 365

_state = threading.local()


def default_theme():
    theme = getattr(settings, 'UI_THEME', PROPOSAL_C)
    return theme if theme in THEMES else PROPOSAL_C


def get_current_theme():
    return getattr(_state, 'theme', None) or default_theme()


def set_current_theme(theme):
    _state.theme = theme


class UIThemeMiddleware:
    """Resuelve el tema del pedido; ?theme=... lo guarda en la cookie y redirige sin el parámetro."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        requested = request.GET.get('theme')
        if requested in THEMES and request.method == 'GET':
            query = request.GET.copy()
            del query['theme']
            url = request.path + (f'?{urlencode(query, doseq=True)}' if query else '')
            response = HttpResponseRedirect(url)
            response.set_cookie(COOKIE_NAME, requested, max_age=COOKIE_MAX_AGE, samesite='Lax')
            return response

        theme = request.COOKIES.get(COOKIE_NAME)
        request.ui_theme = theme if theme in THEMES else default_theme()
        set_current_theme(request.ui_theme)
        try:
            return self.get_response(request)
        finally:
            set_current_theme(None)


class ThemeFilesystemLoader(filesystem.Loader):
    """Con el tema clásico busca primero en settings.UI_CLASSIC_TEMPLATES_DIR."""

    def get_dirs(self):
        dirs = list(super().get_dirs())
        if get_current_theme() == CLASSIC:
            return [settings.UI_CLASSIC_TEMPLATES_DIR, *dirs]
        return dirs


class ThemeCachedLoader(cached.Loader):
    """La caché de plantillas separa los temas: el mismo nombre resuelve a archivos distintos."""

    def cache_key(self, template_name, skip=None):
        return f'{get_current_theme()}:{super().cache_key(template_name, skip)}'
