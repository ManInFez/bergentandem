"""Django settings for the tandem booking site.

All deployment-specific values are read from environment variables so the same
image can be used for different clubs/environments.
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(path):
    """Load KEY=value lines (docker --env-file format) without overriding existing variables."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


# .dockerignore excludes .env, so in containers only `docker run --env-file` applies.
load_env_file(Path(os.environ.get("DJANGO_ENV_FILE", BASE_DIR / ".env")))


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def env_list(name, default=""):
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is false")
    SECRET_KEY = "insecure-development-key"

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "booking",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "booking.middleware.LanguagePrefixMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "tandembooking.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "booking.context_processors.site_content",
            ],
        },
    },
]

WSGI_APPLICATION = "tandembooking.wsgi.application"

# DATABASE_URL selects the deployed database, e.g. postgres://user:password@host:5432/dbname
# (Cloud SQL socket: postgres://user:password@%2Fcloudsql%2FPROJECT%3AREGION%3AINSTANCE/dbname).
# Without it, a local SQLite file is used.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL:
    import dj_database_url

    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=int(os.environ.get("DB_CONN_MAX_AGE", "60")),
            conn_health_checks=True,
        )
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.environ.get("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
            "OPTIONS": {
                # WAL + a busy timeout make SQLite behave well with several gunicorn workers.
                "init_command": "PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;",
                "timeout": 20,
                "transaction_mode": "IMMEDIATE",
            },
        }
    }

AUTH_USER_MODEL = "booking.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 6}},
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "home"

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.environ.get("TIME_ZONE", "Europe/Oslo")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# Hashed/compressed static files require ``collectstatic``; skip them in development and tests.
_TESTING = sys.argv[1:2] == ["test"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        if DEBUG or _TESTING
        else "booking.storage.StaticFilesStorage"
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

if env_bool("DJANGO_SECURE_COOKIES", not DEBUG):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
# Only trust X-Forwarded-Proto behind a TLS-terminating reverse proxy. Development port forwarders
# (e.g. Codespaces) send it for plain-http requests, which breaks CSRF origin checks.
if env_bool("DJANGO_BEHIND_TLS_PROXY", not DEBUG):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# --- Mail -------------------------------------------------------------------
MAIL_ENABLE = env_bool("MAIL_ENABLE", False)
if MAIL_ENABLE:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
else:
    # When mail is disabled, messages are written to the log/console instead.
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
EMAIL_HOST = os.environ.get("SMTP_SERVER", "smtp.sendgrid.net")
EMAIL_PORT = int(os.environ.get("SMTP_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("SMTP_USER", "apikey")
EMAIL_HOST_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
EMAIL_USE_TLS = env_bool("SMTP_USE_TLS", True)
MAIL_FROM_NAME = os.environ.get("MAIL_FROM_NAME", "Tandembooking Bergen HPK")
MAIL_FROM_ADDRESS = os.environ.get("MAIL_FROM_ADDRESS", "booking@bergentandem.no")
DEFAULT_FROM_EMAIL = f"{MAIL_FROM_NAME} <{MAIL_FROM_ADDRESS}>"

# --- SMS (Nexmo / Vonage) ---------------------------------------------------
NEXMO_ENABLE = env_bool("NEXMO_ENABLE", False)
NEXMO_API_KEY = os.environ.get("NEXMO_API_KEY", "")
NEXMO_API_SECRET = os.environ.get("NEXMO_API_SECRET", "")

# --- Booking coordinator / site ---------------------------------------------
BOOKING_COORDINATOR = {
    "name": os.environ.get("BOOKING_COORDINATOR_NAME", "Tandem Coordinator"),
    "phone_number": os.environ.get("BOOKING_COORDINATOR_PHONE", "4792819387"),
    "email": os.environ.get("BOOKING_COORDINATOR_EMAIL", "booking@bergentandem.no"),
    "default_passenger_fee": int(os.environ.get("DEFAULT_PASSENGER_FEE", "1700")),
    "video_fee": int(os.environ.get("VIDEO_FEE", "200")),
}
SITE_CONTENT = os.environ.get("SITE_CONTENT", "bergen")
DEFAULT_SITE_LANGUAGE = os.environ.get("DEFAULT_SITE_LANGUAGE", "no")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
SITE_URL = os.environ.get("SITE_URL", "")
