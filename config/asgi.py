"""ASGI entry point for the panel."""

import os
import sys
from pathlib import Path

# The bundled embeddable Python (runtime/) does not put the project root on
# sys.path, so add it explicitly before Django is imported.
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from django.core.asgi import get_asgi_application  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

application = get_asgi_application()
