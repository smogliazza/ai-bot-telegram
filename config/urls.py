from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from config.health import liveness, readiness

admin.site.site_header = "Impulso · Facturas"
admin.site.site_title = "Impulso · Facturas"
admin.site.index_title = "Administración"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("invoices.api.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    path("telegram/", include("bot.urls")),
    path("healthz", liveness, name="liveness"),
    path("readyz", readiness, name="readiness"),
]
