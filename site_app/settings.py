"""
Django settings for site_app project.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/topics/settings/

For the full list of settings and their values, see
https://docs.djangoproject.com/en/6.1/ref/settings/
"""

import os
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/6.1/howto/deployment/checklist/


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")

if not SECRET_KEY:
    raise ValueError("DJANGO_SECRET_KEY is not set")

DEBUG = os.environ.get("DJANGO_DEBUG", "False").lower() == "true"

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get(
        "DJANGO_ALLOWED_HOSTS",
        "localhost,127.0.0.1",
    ).split(",")
    if host.strip()
]

SHOW_TOOLBAR = False # for django toolbar

# For prod
# CORS_ALLOWED_ORIGINS = ALLOWED_HOSTS

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    'rest_framework',

    'goods',
    'users',
    'carts',
    'orders',
    'api',
    'builder',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'site_app.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'site_app.wsgi.application'


# Database
# https://docs.djangoproject.com/en/6.1/ref/settings/#databases

DB_ENGINE = os.environ.get('DB_ENGINE')

if DB_ENGINE is None:
    if DEBUG or os.environ.get('GITHUB_ACTIONS', '').lower() == 'true':
        DB_ENGINE = 'sqlite'
    else:
        raise ImproperlyConfigured(
            "DB_ENGINE must be set to 'sqlite' or 'postgres' when DEBUG is disabled."
        )
else:
    DB_ENGINE = DB_ENGINE.strip().lower()

if DB_ENGINE not in {'sqlite', 'postgres', 'postgresql'}:
    raise ImproperlyConfigured(
        f"Invalid DB_ENGINE {DB_ENGINE!r}; expected 'sqlite', 'postgres', or 'postgresql'."
    )

if DB_ENGINE in {'postgres', 'postgresql'}:
    postgres_db = os.environ.get('POSTGRES_DB', '').strip()
    postgres_user = os.environ.get('POSTGRES_USER', '').strip()
    postgres_password = os.environ.get('POSTGRES_PASSWORD', '')
    postgres_host = os.environ.get('POSTGRES_HOST', 'localhost').strip() or 'localhost'
    postgres_port = os.environ.get('POSTGRES_PORT', '5432').strip() or '5432'

    if not postgres_db or not postgres_user or not postgres_password:
        raise ImproperlyConfigured(
            "POSTGRES_DB, POSTGRES_USER, and POSTGRES_PASSWORD must be set when DB_ENGINE is PostgreSQL."
        )
    if not postgres_port.isdigit() or not 1 <= int(postgres_port) <= 65535:
        raise ImproperlyConfigured(
            f"Invalid POSTGRES_PORT {postgres_port!r}; expected an integer from 1 to 65535."
        )

    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': postgres_db,
            'USER': postgres_user,
            'PASSWORD': postgres_password,
            'HOST': postgres_host,
            'PORT': postgres_port,
            'OPTIONS': {
                'sslmode': 'require',
            },
            'CONN_MAX_AGE': 60,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }


# Password validation
# https://docs.djangoproject.com/en/6.1/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization
# https://docs.djangoproject.com/en/6.1/topics/i18n/

LANGUAGE_CODE = 'en'

TIME_ZONE = 'Europe/Kyiv'  # same offset and DST as EET; a real zone name also exists on minimal Linux systems

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.1/howto/static-files/

STATIC_URL = '/static/'
# On the server these folders are outside the project, so Nginx can read them (see deploy/README.md)
STATIC_ROOT = Path(os.environ.get('DJANGO_STATIC_ROOT', BASE_DIR / 'staticfiles'))  # collectstatic: admin panel files

MEDIA_URL = '/media/'
MEDIA_ROOT = Path(os.environ.get('DJANGO_MEDIA_ROOT', BASE_DIR / 'media'))

# Default primary key field type
# https://docs.djangoproject.com/en/6.1/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Shared cache for throttling across Gunicorn workers on this host.
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.filebased.FileBasedCache',
        'LOCATION': os.environ.get('DJANGO_CACHE_LOCATION', str(BASE_DIR / '.cache')),
        'OPTIONS': {'MAX_ENTRIES': 10000},
    },
}

# Django REST Framework (JSON API used by the React frontend)
REST_FRAMEWORK = {
    # JSON only: the browsable API needs extra static files on the server
    'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer'],
    # Same cookie session as the Django site; it also enforces CSRF on POST
    'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework.authentication.SessionAuthentication'],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,  # same as the catalog page
    # Nginx is the single trusted proxy and appends the actual client IP to X-Forwarded-For.
    'NUM_PROXIES': 1,
    'DEFAULT_THROTTLE_RATES': {
        'auth_login': '5/min',
        'auth_register': '3/hour',
    },
}

AUTH_USER_MODEL = 'users.User'

INTERNAL_IPS = [
    # ...
    "127.0.0.1",
    # ...
]

if DEBUG and SHOW_TOOLBAR:
    INSTALLED_APPS += ['debug_toolbar']
    MIDDLEWARE += ['debug_toolbar.middleware.DebugToolbarMiddleware']
