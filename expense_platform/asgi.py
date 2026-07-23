"""ASGI entrypoint for async server deployment."""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "expense_platform.settings")

application = get_asgi_application()
