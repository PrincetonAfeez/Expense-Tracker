"""WSGI entrypoint for traditional server deployment."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "expense_platform.settings")

application = get_wsgi_application()
