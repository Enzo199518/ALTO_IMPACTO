from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    raise ImproperlyConfigured("Falta DJANGO_SECRET_KEY en el archivo .env.")
DEBUG = os.getenv("DJANGO_DEBUG", "False").lower() in {"1", "true", "yes", "on"}
ALLOWED_HOSTS = [host.strip() for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if host.strip()]

INSTALLED_APPS = [
    "django.contrib.staticfiles",
    "alto",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
]

# Permite mostrar la aplicación dentro de un iframe.
X_FRAME_OPTIONS = "ALLOWALL"

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# El aplicativo no usa modelos: los datos salen de Oracle y el estado de trabajo se guarda en RUN_DIR.
DATABASES: dict = {}
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"

LANGUAGE_CODE = "es-co"
TIME_ZONE = "America/Bogota"
USE_I18N = True
USE_TZ = False  # los datos de S0019_DATA son horas locales sin zona

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_USE_FINDERS = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Archivos de trabajo (estado de la consulta, IUA cargado) y copias de los informes generados.
RUN_DIR = Path(os.getenv("RUN_DIR", str(BASE_DIR / "run")))
SALIDAS_DIR = Path(os.getenv("SALIDAS_DIR", str(BASE_DIR / "salidas")))
for _carpeta in (RUN_DIR, SALIDAS_DIR):
    _carpeta.mkdir(parents=True, exist_ok=True)

# Archivo de IUA: máximo 25 MB.
DATA_UPLOAD_MAX_MEMORY_SIZE = 25 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 25 * 1024 * 1024
IUA_MAX_BYTES = 25 * 1024 * 1024

# Lectura automática de S0019_DATA: eventos abiertos en los últimos N días y vigencia de la lectura (minutos).
DIAS_CONSULTA = int(os.getenv("ALTO_DIAS_CONSULTA", "30"))
MINUTOS_ACTUALIZACION = int(os.getenv("ALTO_MINUTOS_ACTUALIZACION", "10"))

DB_TABLE_CAUSAS_SP7 = os.getenv("DB_TABLE_CAUSAS_SP7", "BRAE.QA_TFDDCAUSAS_SP7@BRAEPROD")
