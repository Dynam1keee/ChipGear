"""
URL configuration for site_app project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples
--------
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

# This project is the backend only: the admin panel and the JSON API.
# The React app (frontend/) is served separately: by Vite in development, by Nginx in production.
urlpatterns = [
    # localhost/admin/
    path('admin/', admin.site.urls),
    # localhost/api/
    path('api/', include('api.urls', namespace='api')),
]

if settings.DEBUG:
    if settings.SHOW_TOOLBAR:
        urlpatterns += [
            path('__debug__/', include('debug_toolbar.urls')),
        ]
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
