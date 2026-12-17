"""
SPEC-38 §3.1: captura de errores del servidor.

- Toda excepción no manejada de una vista se guarda en ErrorEvent y el usuario ve una página amable
  con un código corto (E-7F3A), nunca el traceback. Con DIAG_DEBUG_PAGE=1 (y DEBUG) se deja la página
  técnica de Django para el programador; el error igual queda registrado.
- Los 404 de enlaces internos (el pedido vino de una pantalla del propio sistema, con sesión iniciada)
  se registran como aviso. Los de bots o enlaces externos no se guardan.
"""
import os
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404

from .capture import record_broken_link, record_exception

HANDLED = (Http404, PermissionDenied, SuspiciousOperation, BadRequest)


def debug_page_wanted():
    return settings.DEBUG and os.getenv('DIAG_DEBUG_PAGE', '').lower() in ('1', 'true', 'yes')


def wants_json(request):
    accept = request.headers.get('Accept', '')
    return ('/api/' in request.path or request.headers.get('X-POS-Ajax') == '1'
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or ('application/json' in accept and 'text/html' not in accept))


class ErrorCaptureMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.status_code == 404 and self._internal_link(request):
            record_broken_link(request)
        return response

    @staticmethod
    def _internal_link(request):
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return False
        referer = request.headers.get('Referer', '')
        if not referer:
            return False
        host = urlparse(referer).netloc
        return bool(host) and host == request.get_host()

    def process_exception(self, request, exception):
        if isinstance(exception, HANDLED):
            return None
        event = record_exception(exception, request=request)
        request._diag_error_code = event.code if event else ''
        if debug_page_wanted():
            return None
        from .views import error_response
        return error_response(request, request._diag_error_code)
