"""ASGI entry point: uvicorn quality_api.app:app. Seeds the database on first start."""

import os
from pathlib import Path

from . import data
from .main import create_app

DB = os.environ.get("QUALITY_DB", "data/quality.db")
Path(DB).parent.mkdir(parents=True, exist_ok=True)
_conn = data.connect(DB)
if not _conn.execute("SELECT 1 FROM lots LIMIT 1").fetchone():
    data.seed(_conn)
_conn.close()

app = create_app(DB)
