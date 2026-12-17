from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.templatetags.static import static as static_url
from django.views.generic import RedirectView
from sales import views as sales_views
from diagnostics import views as diagnostics_views


class FaviconView(RedirectView):
    permanent = True

    def get_redirect_url(self, *args, **kwargs):
        # Se resuelve al pedirlo: con ManifestStaticFilesStorage el nombre con hash existe recién tras collectstatic
        return static_url('img/pos-icon.svg')


urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('core.urls')),
    path('suppliers/', include('suppliers.urls')),
    path('products/', include('products.urls')),
    path('pos/', include('sales.urls')),
    path('promociones/', include('sales.promotions.urls')),
    path('api/sales/sync/', sales_views.sync_sales, name='sales_sync'),
    # SPEC-PWA-11 §11.1: Service Worker y manifiesto en la raíz (alcance '/')
    path('sw.js', sales_views.service_worker, name='service_worker_root'),
    path('manifest.json', sales_views.web_manifest, name='web_manifest'),
    # Los navegadores piden /favicon.ico también en páginas sin base.html (ticket térmico)
    path('favicon.ico', FaviconView.as_view()),
    path('customers/', include('customers.urls')),
    path('finance/', include('finance.urls')),
    path('users/', include('users.urls')),
    # SPEC-38: Centro de diagnóstico, errores del navegador y /health/
    path('', include('diagnostics.urls')),
    path('health/', diagnostics_views.health, name='health'),
]

# SPEC-38 §3.1: página de error con código (errores fuera de las vistas, con DEBUG=False)
handler500 = 'diagnostics.views.server_error'

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
