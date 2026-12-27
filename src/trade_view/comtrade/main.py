"""Manage Trade-View's embedded Comtrade database and worker."""
from contextlib import asynccontextmanager
import asyncio
from functools import partial
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from .core.config import settings
from .db.database import SessionLocal
from .db.migrations import initialize_database
from .services.global_sync import global_sync
from trade_view.server.routes.comtrade_sync import submit_catalog_job


@asynccontextmanager
async def lifespan(root, manager):
    settings.data_dir = Path(os.getenv("TRADE_VIEW_COMTRADE_DATA_DIR", root / "comtrade")).resolve()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    url = settings.database_url or f"sqlite:///{settings.data_dir / 'collector.db'}"
    parsed = make_url(url)
    # Allow the atomic directory refresh and short queue writes to share SQLite;
    # an operator-supplied URL timeout still takes precedence.
    connect_args = {"timeout": 60} if parsed.get_backend_name() == "sqlite" and "timeout" not in parsed.query else {}
    engine = create_engine(parsed, pool_pre_ping=True, connect_args=connect_args)
    SessionLocal.configure(bind=engine)
    try:
        initialize_database(engine, settings.max_task_attempts)
        global_sync.worker.reset_runtime()
        global_sync.attach(engine, partial(submit_catalog_job, manager, engine), manager.get_job)
        yield
    finally:
        await asyncio.to_thread(global_sync.shutdown)
        engine.dispose()
