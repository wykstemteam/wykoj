"""Vercel entrypoint.

Vercel's Python framework preset (detected from requirements.txt /
pyproject.toml) imports this module and routes every request to the ASGI
application exported as ``app``.  Locally the same application is served by
uvicorn (``uvicorn app:app``) or by the Docker image.
"""

from wykoj import create_app

app = create_app()
