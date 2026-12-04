from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView

urlpatterns = [
    path("", TemplateView.as_view(template_name="web/index.html"), name="home"),
    path("api/", include("pricing.urls")),
    path("admin/", admin.site.urls),
]
