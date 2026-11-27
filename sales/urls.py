from django.urls import path
from . import offline_views, views

app_name = 'sales'

urlpatterns = [
    path('offline/live/', offline_views.sync, {'live': True}, name='offline_live'),
    path('offline/context/', offline_views.context, name='offline_context'),
    path('offline/status/', offline_views.conflict_status, name='offline_status'),
    path('offline/heartbeat/', offline_views.heartbeat, name='offline_heartbeat'),
    path('offline/terminals/', offline_views.terminals, name='offline_terminals'),
    path('offline/conflicts/', offline_views.reconciliation, name='offline_conflicts'),
    path('offline/shell/', views.offline_shell, name='offline_shell'),
    path('', views.pos_view, name='pos'),
    path('sw.js', views.service_worker, name='service_worker'),
    path('api/catalog/', views.pos_catalog, name='pos_catalog'),
    path('api/device-status/', views.device_status, name='device_status'),
    path('history/', views.sale_list, name='sale_list'),
    path('<int:pk>/return/', views.sale_return, name='sale_return'),
    path('<int:pk>/cancel/', views.sale_cancel, name='sale_cancel'),
    path('<int:pk>/pdf/', views.export_sale_pdf, name='export_sale_pdf'),
    path('<int:pk>/ticket/', views.export_thermal_ticket, name='export_thermal_ticket'),
    path('<int:pk>/ticket/escpos/', views.ticket_escpos, name='ticket_escpos'),
    path('reservations/', views.reservation_list, name='reservation_list'),
    path('reservations/<int:pk>/complete/', views.reservation_complete, name='reservation_complete'),
    path('<int:pk>/whatsapp/', views.whatsapp_ticket, name='whatsapp_ticket'),
    path('report/consolidated/', views.export_consolidated_report, name='export_consolidated_report'),
]
