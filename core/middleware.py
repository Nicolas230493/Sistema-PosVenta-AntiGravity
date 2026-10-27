from django.conf import settings
from django.shortcuts import redirect
from django.contrib import messages
from django.urls import resolve, reverse, Resolver404
from django.contrib.auth import logout
from django.utils import timezone
from datetime import timedelta

from core.decorators import es_administrador

class RoleAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.user.is_superuser:
            # Rutas restringidas para Cajeros
            restricted_for_cajeros = [
                'finance:cash_dashboard',
                'products:business_intelligence',
                'products:admin_tools',
                'products:supplier_ranking',
                'products:product_delete',
                'products:category_delete',
                'sales:sale_return', # Solo Supervisores/Admin pueden anular/devolver
            ]
            
            # Rutas restringidas para Supervisores (Encargados)
            restricted_for_supervisors = [
                'products:business_intelligence', # Solo Admin ve utilidades brutas
                'products:admin_tools', # Solo Admin descarga backups/actualización masiva
                'finance:profit_report', # Ganancia Neta Real (SPEC-FIN-06 §6.2)
            ]

            try:
                match = resolve(request.path_info)
            except Resolver404:
                return self.get_response(request)
            current_url_name = f"{match.app_name}:{match.url_name}"

            is_cajero = request.user.groups.filter(name__in=['Cajero', 'Cajeros']).exists()
            is_supervisor = request.user.groups.filter(name__in=['Encargado', 'Encargados']).exists()

            if is_cajero and current_url_name in restricted_for_cajeros:
                messages.error(request, "Acceso Denegado: Su rol de Cajero no permite esta acción.")
                return redirect('sales:pos')
                
            if is_supervisor and current_url_name in restricted_for_supervisors:
                messages.error(request, "Acceso Denegado: Solo el Administrador puede ver métricas de rentabilidad.")
                return redirect('dashboard')

            # SPEC-SEC-23 §23.2: toda la Gestión de Usuarios (/users/) es solo para Administradores.
            # Login y logout viven en core, fuera de este espacio de nombres.
            if match.app_name == 'users' and not es_administrador(request.user):
                messages.error(request, "Acceso Denegado: Solo el Administrador gestiona usuarios.")
                return redirect('dashboard')

        response = self.get_response(request)
        return response

class ExpirationCheckMiddleware:
    """
    Bloqueo por período de prueba (30 días desde date_joined).
    SPEC-FIX-15 §15.1: desactivado salvo ENABLE_TRIAL_EXPIRATION=True en el entorno,
    para que cajeros y encargados nunca queden bloqueados por antigüedad.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not getattr(settings, 'ENABLE_TRIAL_EXPIRATION', False):
            return self.get_response(request)
        if request.user.is_authenticated and not request.user.is_superuser:
            if request.path_info == reverse('cuenta_expirada'):
                return self.get_response(request)
            # Check trial expiration (30 days from date_joined)
            if request.user.date_joined:
                expiration_date = request.user.date_joined + timedelta(days=30)
                if timezone.now() > expiration_date:
                    logout(request)
                    messages.error(request, 'Tu período de prueba de 30 días ha vencido. Contacta al administrador para renovar tu acceso.')
                    return redirect('cuenta_expirada')
        
        return self.get_response(request)


class CurrentUserMiddleware:
    """Deja el usuario del pedido disponible para el historial de precios (products.signals)."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from products.signals import set_current_user
        user = getattr(request, 'user', None)
        set_current_user(user if user is not None and user.is_authenticated else None)
        try:
            return self.get_response(request)
        finally:
            set_current_user(None)
