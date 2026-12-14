from django.urls import path

from . import views

app_name = 'promotions'

urlpatterns = [
    path('', views.promotion_list, name='list'),
    path('nueva/', views.gallery, name='gallery'),
    path('nueva/<str:promo_type>/', views.create, name='create'),
    path('<int:pk>/editar/', views.edit, name='edit'),
    path('<int:pk>/duplicar/', views.duplicate, name='duplicate'),
    path('<int:pk>/activar/', views.toggle, name='toggle'),
    path('<int:pk>/ventas/', views.promotion_sales, name='sales'),
    path('resultados/', views.results, name='results'),
    path('api/vista-previa/', views.preview, name='preview'),
    path('api/productos/', views.product_search, name='product_search'),
    path('api/cupon/', views.coupon_check, name='coupon_check'),
]
