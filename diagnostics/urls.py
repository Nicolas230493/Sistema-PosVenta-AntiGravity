from django.urls import path

from . import views

app_name = 'diagnostics'

urlpatterns = [
    path('diagnostico/', views.centro, name='centro'),
    path('diagnostico/revisar/', views.run_now, name='run'),
    path('diagnostico/backup/', views.backup_now, name='backup_now'),
    path('diagnostico/hallazgo/<int:pk>/arreglar/', views.fix, name='fix'),
    path('diagnostico/hallazgo/<int:pk>/ignorar/', views.ignore, name='ignore'),
    path('diagnostico/hallazgo/<int:pk>/reporte/', views.finding_report, name='finding_report'),
    path('diagnostico/masivo/<str:code>/', views.bulk, name='bulk'),
    path('diagnostico/error/<int:pk>/resuelto/', views.error_resolve, name='error_resolve'),
    path('diagnostico/error/<int:pk>/reporte/', views.error_report, name='error_report'),
    path('diagnostico/probar-error/', views.test_error, name='test_error'),
    path('api/diagnostico/hallazgos/', views.findings_api, name='findings_api'),
    path('api/diagnostico/client-error/', views.client_error, name='client_error'),
]
