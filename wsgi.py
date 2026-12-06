"""Production WSGI entry point for Digital Public Library and Book Exchange System.

Run on Linux/macOS with Gunicorn:
    gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 4 wsgi:app

Run on Windows/Cross-platform with Waitress:
    python wsgi.py
"""

import logging
import os

os.environ.setdefault("APP_ENV", "production")

from app import create_app

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("wsgi")

app = create_app()

if __name__ == "__main__":
    from waitress import serve

    host = os.environ.get("FLASK_HOST", "0.0.0.0")
    port = int(os.environ.get("FLASK_PORT", "8000"))
    logger.info("Starting Waitress production server on %s:%s", host, port)
    serve(app, host=host, port=port, threads=6)
