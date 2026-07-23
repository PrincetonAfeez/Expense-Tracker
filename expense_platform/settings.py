"""Django settings for the expense platform project."""

from __future__ import annotations

import os
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    SECRET_KEY=(str, ""),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1", "[::1]"]),
    DATABASE_URL=(str, "postgres://expense:expense@localhost:5432/expense_tracker"),
    USE_SQLITE_FOR_TESTS=(bool, False),
    SECURE_SSL_REDIRECT=(bool, None),
    REDIS_URL=(str, ""),
    CSRF_TRUSTED_ORIGINS=(list, []),
    TRUSTED_PROXY_IPS=(list, []),
    INBOUND_EMAIL_WEBHOOK_SECRET=(str, ""),
)

if (BASE_DIR / ".env").exists():
    environ.Env.read_env(BASE_DIR / ".env")

DEBUG = env("DEBUG")
SECRET_KEY = env("SECRET_KEY")
if not SECRET_KEY:
    if DEBUG or env("USE_SQLITE_FOR_TESTS"):
        SECRET_KEY = "dev-insecure-key-not-for-production"
    else:
        raise RuntimeError("SECRET_KEY must be set via the environment in production.")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "django_htmx",
    "apps.core",
]

MIDDLEWARE = [
    "apps.core.middleware.RequestIDMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.core.middleware.LoginRateLimitMiddleware",
    "apps.core.middleware.IdempotencyMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.middleware.SecurityHeadersMiddleware",
]

if not DEBUG:
    MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")

ROOT_URLCONF = "expense_platform.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "expense_platform.wsgi.application"

# PostgreSQL is the production/dev database. SQLite is opt-in for local test
# runs only (USE_SQLITE_FOR_TESTS), never inferred from a leaked env var.
if env("USE_SQLITE_FOR_TESTS"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / ".test-db.sqlite3",
        }
    }
else:
    DATABASES = {"default": env.db("DATABASE_URL")}
    # Persistent connections + liveness check: reuse a pooled connection for up
    # to CONN_MAX_AGE seconds rather than opening one per request. Front with an
    # external pooler (pgbouncer) under high concurrency.
    DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_USE_FINDERS = DEBUG

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

# Storage backends (Django 5 STORAGES API). The default (media/exports/receipts)
# backend is env-swappable: keep FileSystemStorage in dev, point it at S3/GCS via
# django-storages in production without touching application code.
STORAGES = {
    "default": {"BACKEND": env("DEFAULT_FILE_STORAGE", default="django.core.files.storage.FileSystemStorage")},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
if env.bool("DJANGO_TESTING", default=False) or env("USE_SQLITE_FOR_TESTS"):
    # Tests don't run collectstatic; use the non-manifest backend so template
    # rendering (incl. admin) doesn't require a hashed-asset manifest. Applies
    # on both the SQLite and PostgreSQL test suites.
    STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}

# Receipt OCR provider (swap for a real provider in production).
OCR_PROVIDER = env("OCR_PROVIDER", default="apps.core.services.ocr.LocalSimOCRProvider")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

TESTING = env("USE_SQLITE_FOR_TESTS")

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        # Token auth first so a bad/revoked key yields 401 (with an Api-Key
        # challenge) rather than 403; session auth still handles browser flows.
        "apps.core.authentication.APITokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
        "apps.core.authentication.HasTokenScope",
    ],
    "DEFAULT_PAGINATION_CLASS": "apps.core.api_conf.TimestampedCursorPagination",
    "PAGE_SIZE": 50,
    "EXCEPTION_HANDLER": "apps.core.api_conf.exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.AnonRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {"user": "1000/hour", "anon": "100/hour"},
}

# Shared cache. DRF throttling counts against this; with multiple Gunicorn
# workers/instances the per-process LocMemCache would let each worker keep its
# own counter and effectively multiply the limits, so production must set
# REDIS_URL for the limits to hold globally.
_redis_url = env("REDIS_URL")
if _redis_url:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": _redis_url}}
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "expense-tracker"}}
    if not DEBUG and not TESTING:
        raise RuntimeError(
            "REDIS_URL must be set in production for global rate limits and login lockout."
        )

CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS")
TRUSTED_PROXY_IPS = env.list("TRUSTED_PROXY_IPS")
INBOUND_EMAIL_WEBHOOK_SECRET = env("INBOUND_EMAIL_WEBHOOK_SECRET", default="")

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Redirect to HTTPS in production by default; overridable for local HTTP demos
# and disabled under the test client.
_ssl_redirect = env("SECURE_SSL_REDIRECT")
SECURE_SSL_REDIRECT = (not DEBUG and not TESTING) if _ssl_redirect is None else _ssl_redirect
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG
X_FRAME_OPTIONS = "DENY"

# Structured logging with request correlation. Never log raw receipt contents,
# full tokens, or PII-heavy payloads (spec §22.1).
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "format": '{{"level":"%(levelname)s","logger":"%(name)s","message":"%(message)s"}}',
        },
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "json"},
    },
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}

# Optional slow-query visibility: set DB_SLOW_QUERY_LOG=True to surface the
# django.db.backends query log (pair with a slow-query threshold in your DB, or
# an APM in production). Off by default because it is verbose.
if env.bool("DB_SLOW_QUERY_LOG", default=False):
    LOGGING["loggers"] = {
        "django.db.backends": {"handlers": ["console"], "level": "DEBUG", "propagate": False},
    }

# --- Auth / API hardening knobs --------------------------------------------
# API tokens expire after this many days unless issued with an explicit expiry.
# 0 disables expiry (revocation still applies).
API_TOKEN_TTL_DAYS = env.int("API_TOKEN_TTL_DAYS", default=90)
# Interactive-login brute-force lockout: max failed attempts per (IP, username)
# within the window before further attempts are throttled with HTTP 429.
LOGIN_RATELIMIT_MAX_ATTEMPTS = env.int("LOGIN_RATELIMIT_MAX_ATTEMPTS", default=10)
LOGIN_RATELIMIT_WINDOW_SECONDS = env.int("LOGIN_RATELIMIT_WINDOW_SECONDS", default=900)
# Pluggable receipt malware scanner (default no-op). Point at a real scanner
# (e.g. ClamAV wrapper) in production; must raise on a malicious file.
RECEIPT_MALWARE_SCANNER = env("RECEIPT_MALWARE_SCANNER", default="apps.core.services.malware.NoopScanner")
# Cost guardrail for a real AI_PROVIDER (ignored by the local heuristic).
AI_MAX_OUTPUT_TOKENS = env.int("AI_MAX_OUTPUT_TOKENS", default=1024)
# Hard deadline for outbound integration I/O (payment gateway, webhooks, OIDC, etc.).
INTEGRATION_TIMEOUT_SECONDS = env.int("INTEGRATION_TIMEOUT_SECONDS", default=30)

# Error tracking (optional): activates only when SENTRY_DSN is set and the SDK
# is installed, so it's a no-op in dev/CI without adding a hard dependency.
_sentry_dsn = env("SENTRY_DSN", default="")
if _sentry_dsn:
    try:
        import sentry_sdk

        sentry_sdk.init(dsn=_sentry_dsn, traces_sample_rate=0.1, send_default_pii=False)
    except ImportError:
        pass
elif not DEBUG and not TESTING:
    import warnings

    warnings.warn(
        "SENTRY_DSN is unset in production; unhandled exceptions will not be captured centrally.",
        stacklevel=1,
    )

DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@expense.example")
if TESTING:
    EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
else:
    EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
