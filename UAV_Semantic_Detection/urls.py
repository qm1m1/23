"""
UAV_Semantic_Detection URL Configuration.
"""

from django.contrib import admin
from django.urls import include, path
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.views.generic import RedirectView

urlpatterns = [
    path("", RedirectView.as_view(url="/recognition/", permanent=False), name="root"),
    path("admin/", admin.site.urls),
    path("users/", include("users.urls")),
    path("recognition/", include("recognition.urls")),
]

if settings.DEBUG:
    urlpatterns += staticfiles_urlpatterns()
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
