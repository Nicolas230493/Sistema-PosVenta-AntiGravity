"""URLs de prueba (SPEC-38): las del sistema más dos vistas que fallan a propósito."""
from django.urls import path

from pos_system.urls import handler500, urlpatterns as base_urlpatterns  # noqa: F401


def boom(request):
    return 1 / 0


def boom_secret(request):
    raise ValueError(f"No se pudo firmar con {request.POST.get('pem', '')} dni {request.POST.get('dni', '')}")


urlpatterns = [
    path('__boom__/', boom),
    path('__boom_secret__/', boom_secret),
] + base_urlpatterns
