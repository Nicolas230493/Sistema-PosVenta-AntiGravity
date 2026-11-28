from django.urls import path
from . import views
from pricing import views as price_views

app_name = 'products'

urlpatterns = [
    path('', views.product_list, name='product_list'),
    path('new/', views.product_create, name='product_create'),
    path('<int:pk>/edit/', views.product_update, name='product_update'),
    path('<int:pk>/delete/', views.product_delete, name='product_delete'),
    path('<int:pk>/reactivate/', views.product_reactivate, name='product_reactivate'),
    path('<int:pk>/movements/', views.product_kardex, name='product_kardex'),
    # Categorías
    path('categories/', views.category_list, name='category_list'),
    path('categories/new/', views.category_create, name='category_create'),
    path('categories/<int:pk>/edit/', views.category_update, name='category_update'),
    path('categories/<int:pk>/delete/', views.category_delete, name='category_delete'),
    path('inventory/history/', views.inventory_history, name='inventory_history'),
    path('stock-adjust/', views.stock_adjust, name='stock_adjust'),
    path('export/excel/', views.export_inventory_excel, name='export_inventory_excel'),
    path('export/csv/', views.export_inventory_csv, name='export_inventory_csv'),
    path('export/pdf/', views.export_inventory_pdf, name='export_inventory_pdf'),
    path('export/excel-advanced/', views.export_advanced_excel, name='export_advanced_excel'),
    path('import/excel/', views.import_inventory_excel, name='import_inventory_excel'),
    path('stock-entry/', views.stock_entry_scanner, name='stock_entry_scanner'),
    path('reception/', views.stock_reception, name='stock_reception'),
    path('api/barcode/', views.barcode_lookup, name='barcode_lookup'),
    path('api/quick-create/', views.product_quick_create, name='product_quick_create'),
    path('purchases/', views.purchase_list, name='purchase_list'),
    path('purchases/new/', views.purchase_create, name='purchase_create'),
    path('purchases/<int:pk>/', views.purchase_detail, name='purchase_detail'),
    path('admin-tools/', views.bulk_price_update, name='admin_tools'),
    # SPEC-34: Productos → Actualizar precios
    path('precios/', price_views.price_update, name='price_update'),
    path('precios/buscar/', price_views.product_search, name='price_update_search'),
    path('precios/vista-previa/', price_views.price_preview, name='price_update_preview'),
    path('precios/vista-previa/exportar/', price_views.preview_export, name='price_update_export'),
    path('precios/aplicar/', price_views.price_apply, name='price_update_apply'),
    path('precios/lotes/', price_views.batch_list, name='price_batch_list'),
    path('precios/lotes/<int:pk>/', price_views.batch_detail, name='price_batch_detail'),
    path('precios/lotes/<int:pk>/exportar/', price_views.batch_export, name='price_batch_export'),
    path('precios/lotes/<int:pk>/deshacer/', price_views.batch_revert, name='price_batch_revert'),
    path('admin-tools/backup/', views.download_backup, name='download_backup'),
    path('stock-loss/', views.stock_loss_create, name='stock_loss_create'),
    path('bi/', views.business_intelligence, name='bi_dashboard'),
    path('orders/', views.order_assistant, name='order_assistant'),
    path('purchase-orders/', views.purchase_order_list, name='purchase_order_list'),
    path('purchase-orders/<int:pk>/status/', views.update_purchase_order_status, name='update_purchase_order_status'),
    path('export/labels/', views.export_labels, name='export_labels'),
    path('supplier-ranking/', views.supplier_ranking, name='supplier_ranking'),
]
