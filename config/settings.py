"""Local-first project settings. Web requests never require a model credential."""
import os
import secrets
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def read_env(path):
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, value = line.split("=", 1)
                if name.strip().isidentifier():
                    os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


read_env(BASE_DIR / ".env")
VAR_DIR = Path(os.environ.get("PRICE_VAR_DIR", BASE_DIR / "var")).expanduser().resolve()
VAR_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
DEBUG = os.environ.get("DJANGO_DEBUG", "true").lower() in {"true", "1", "yes"}
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("Set DJANGO_SECRET_KEY when DJANGO_DEBUG=false")
    keyfile = VAR_DIR / ".django-key"
    # Create the value atomically and preserve local sessions between restarts.
    from tempfile import NamedTemporaryFile
    if not keyfile.exists():
        with NamedTemporaryFile(dir=VAR_DIR, delete=False) as temporary:
            temporary.write(secrets.token_urlsafe(48).encode())
        try:
            os.link(temporary.name, keyfile)
        except FileExistsError:
            pass
        finally:
            os.unlink(temporary.name)
    SECRET_KEY = keyfile.read_text(encoding="utf-8")

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",") if h.strip()]
PRICE_DATA_MODE = os.environ.get("PRICE_DATA_MODE", "demo")
if PRICE_DATA_MODE not in {"demo", "live"}:
    raise ImproperlyConfigured("PRICE_DATA_MODE must be demo or live")
OFFER_TTL_HOURS = int(os.environ.get("OFFER_TTL_HOURS", "24"))
if OFFER_TTL_HOURS < 1:
    raise ImproperlyConfigured("OFFER_TTL_HOURS must be positive")

DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3", "NAME": VAR_DIR / "catalog.sqlite3",
    "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20},
}}
if os.environ.get("DATABASE_URL"):
    db = urlsplit(os.environ["DATABASE_URL"])
    if db.scheme not in {"postgres", "postgresql"} or not db.path.strip("/"):
        raise ImproperlyConfigured("Expected postgresql://user:password@host:port/database")
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql", "NAME": unquote(db.path[1:]),
        "USER": unquote(db.username or ""), "PASSWORD": unquote(db.password or ""),
        "HOST": db.hostname, "PORT": db.port or 5432, "OPTIONS": dict(parse_qsl(db.query)),
    }

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "pricing", "collection",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware", "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware", "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware", "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "web/templates"], "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request", "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_TZ = True
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "web/static"]
STATIC_ROOT = VAR_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
