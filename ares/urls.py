from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    path("", include("core.urls")),  # default route to core
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(
        getattr(settings, "PROJECTS_BASE_URL", "/project-files/"),
        document_root=getattr(settings, "PROJECTS_ROOT", settings.MEDIA_ROOT),
    )
