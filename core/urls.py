from django.urls import path
from django.contrib.auth import views as auth_views
from sales import offline_views
from . import views
from .forms import ThrottledAuthenticationForm

urlpatterns = [
    path('api/pos/offline/sync/', offline_views.sync, name='secure_offline_sync'),
    path('', views.dashboard_view, name='dashboard'),
    path('search/', views.global_search, name='global_search'),
    path('cuenta-expirada/', views.cuenta_expirada, name='cuenta_expirada'),
    path('login/', auth_views.LoginView.as_view(template_name='registration/login.html',
                                                authentication_form=ThrottledAuthenticationForm), name='login'),
    path('logout/', auth_views.LogoutView.as_view(next_page='login'), name='logout'),
    path('configuracion/', views.configuracion_view, name='configuracion'),
    path('configuracion/permisos/', views.role_permissions_view, name='role_permissions'),
    path('vencimientos/<int:pk>/descuento/', views.apply_expiry_discount, name='apply_expiry_discount'),
    # SPEC-POS-UX-27 §27.1: rutas legacy de turno, delegan en finance (CashSession)
    path('turno/abrir/', views.abrir_turno, name='abrir_turno'),
    path('turno/cerrar/', views.cerrar_turno, name='cerrar_turno'),
]
