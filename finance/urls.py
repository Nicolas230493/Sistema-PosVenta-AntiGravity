from django.urls import path
from . import views

app_name = 'finance'

urlpatterns = [
    path('', views.cash_dashboard, name='cash_dashboard'),
    path('open/', views.open_cash, name='open_cash'),
    path('expense/', views.add_expense, name='add_expense'),
    path('relief/', views.treasury_relief, name='treasury_relief'),
    path('close/', views.close_cash, name='close_cash'),
    path('report/<int:pk>/', views.export_cash_report, name='export_cash_report'),
    path('session/<int:pk>/', views.cash_session_report, name='cash_session_report'),
    path('profit/', views.profit_report, name='profit_report'),
    path('whatsapp-report/<int:pk>/', views.whatsapp_report, name='whatsapp_report'),
    path('fiscal-reports/', views.fiscal_reports, name='fiscal_reports'),
    # SPEC-FIN-22: Caja Grande / Tesorería (solo Administrador)
    path('treasury/', views.treasury_dashboard, name='treasury_dashboard'),
    path('treasury/movement/', views.treasury_movement_create, name='treasury_movement_create'),
    path('treasury/supplier-payment/', views.treasury_supplier_payment, name='treasury_supplier_payment'),
]
