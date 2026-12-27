from __future__ import annotations
from fastapi import FastAPI, Request
from trade_view.common.config import load_config
from trade_view.common.paths import ensure_runtime_dirs
from trade_view.common.logging_utils import configure_logging
from trade_view.observe.service import ObserveService
from trade_view.server.jobs import JobManager, SQLiteJobDatabase
from trade_view.stocklang.services import StockLanguageEngine
from trade_view.fundamentals.services import FundamentalsEngine
from trade_view.shortline.limit_up.services import LimitUpEngine
from trade_view.research.multibagger.services import MultibaggerEngine
from trade_view.knowledge.services import KnowledgeEngine
from trade_view.company_graph.services import CompanyGraphEngine
from trade_view.collection import CollectionService
from trade_view.server.operations import CollectionOperations
from trade_view.collection.legacy import LegacyInventory
from trade_view.collection.coverage import CoverageReport
from trade_view.collection.specialized import SpecializedIncremental
from trade_view.server.incremental_operations import IncrementalOperations


def init_app_state(app: FastAPI, config_path: str | None = None, collection_client=None):
    cfg = load_config(config_path)
    ensure_runtime_dirs(cfg)
    configure_logging(cfg.outputs_dir / 'logs', level=cfg.raw.get('logging', {}).get('level', 'INFO'))
    observe_service = ObserveService(cfg)
    observe_service.initialize()
    job_db = SQLiteJobDatabase(cfg.jobs_db_path)
    job_manager = JobManager(job_db)
    app.state.cfg = cfg
    app.state.observe_service = observe_service
    app.state.job_db = job_db
    app.state.job_manager = job_manager
    app.state.stocklang_engine = StockLanguageEngine(cfg.data_dir)
    app.state.fundamentals_engine = FundamentalsEngine(cfg.data_dir)
    app.state.limit_up_engine = LimitUpEngine(cfg.data_dir)
    app.state.multibagger_engine = MultibaggerEngine(cfg.data_dir)
    app.state.knowledge_engine = KnowledgeEngine(cfg.data_dir)
    app.state.company_graph_engine = CompanyGraphEngine(cfg.data_dir)
    settings = dict(cfg.raw.get("collection", {}))
    app.state.collection_service = CollectionService(cfg.data_dir, settings=settings, client=collection_client)
    app.state.legacy_inventory = LegacyInventory(cfg.data_dir, app.state.collection_service)
    app.state.coverage_report = CoverageReport(app.state.collection_service)
    app.state.specialized_incremental = SpecializedIncremental(
        cfg.data_dir, app.state.fundamentals_engine, app.state.company_graph_engine, app.state.knowledge_engine,
    )
    app.state.collection_operations = CollectionOperations(
        app.state.collection_service, app.state.limit_up_engine, cfg.data_dir, observe_service, legacy=app.state.legacy_inventory,
    )
    app.state.incremental_operations = IncrementalOperations(
        app.state.collection_service, app.state.collection_operations,
        app.state.legacy_inventory, app.state.specialized_incremental,
    )


def get_cfg(request: Request):
    return request.app.state.cfg


def get_observe_service(request: Request) -> ObserveService:
    return request.app.state.observe_service


def get_job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def get_stocklang_engine(request: Request):
    return request.app.state.stocklang_engine



def get_fundamentals_engine(request: Request):
    return request.app.state.fundamentals_engine


def get_limit_up_engine(request: Request):
    return request.app.state.limit_up_engine


def get_multibagger_engine(request: Request):
    return request.app.state.multibagger_engine


def get_knowledge_engine(request: Request):
    return request.app.state.knowledge_engine


def get_company_graph_engine(request: Request):
    return request.app.state.company_graph_engine
