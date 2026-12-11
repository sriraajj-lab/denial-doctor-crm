"""FastAPI backend hosting APScheduler, all 7 Console Screen endpoints, and the localhost:3000 UI."""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from src.api.routes_auth import router as auth_router
from src.api.routes_calls import router as calls_router
from src.api.routes_health_settings import router as health_settings_router
from src.api.routes_leads import router as leads_router
from src.api.routes_opportunities import router as opportunities_router
from src.api.routes_profile_docs import router as profile_docs_router
from src.api.routes_reports_quality import router as reports_quality_router
from src.api.routes_research_approvals import router as research_approvals_router
from src.api.routes_today import router as today_router
from src.api.routes_workspace import router as workspace_router
from src.common import DATA_DIR, load_env
from src.crm.auth import require_authenticated_user
from src.crm.tenancy import resolve_request_tenant
from src.db.schema import DEFAULT_TENANT_ID, create_schema
from src.db.session import create_db_engine
from src.jobs.scheduler import ConsoleScheduler

logger = logging.getLogger("denialsdoctor.api")
FRONTEND_DIST_DIR = DATA_DIR.parent / "frontend" / "dist"


def _port_in_use(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def mount_frontend_spa(app: FastAPI, dist_dir: Path = FRONTEND_DIST_DIR) -> bool:
    """Attach compiled Vite SPA routes (/, /calls, /assets/*) cleanly behind /api routes."""
    index_file = dist_dir / "index.html"
    if not index_file.exists():
        return False

    assets_dir = dist_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    def serve_root():
        return FileResponse(str(index_file))

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa_fallback(full_path: str):
        if full_path.startswith("api/") or full_path == "api":
            return JSONResponse({"detail": "Not found"}, status_code=404)
        candidate = (dist_dir / full_path).resolve()
        if candidate.is_file() and str(candidate).startswith(str(dist_dir.resolve())):
            return FileResponse(str(candidate))
        return FileResponse(str(index_file))

    return True


def create_app(
    *,
    database_url: str | None = None,
    enable_scheduler: bool | None = None,
    run_catchup_on_start: bool = True,
    keep_wsl_alive: bool | None = None,
    start_frontend: bool | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
    sync_csv: bool = True,
    strict_host_routing: bool | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    load_env()
    sched_flag = (
        enable_scheduler
        if enable_scheduler is not None
        else (os.getenv("SCHEDULER_ENABLED") or "true").strip().lower() == "true"
    )
    wsl_flag = (
        keep_wsl_alive
        if keep_wsl_alive is not None
        else (os.getenv("KEEP_WSL_ALIVE") or "true").strip().lower() == "true"
    )
    in_pytest = "PYTEST_CURRENT_TEST" in os.environ
    fe_flag = (
        start_frontend
        if start_frontend is not None
        else (not in_pytest and (os.getenv("FRONTEND_AUTOSTART") or "true").strip().lower() == "true")
    )
    fe_port = int((os.getenv("FRONTEND_PORT") or "3000").strip() or "3000")
    fe_host = (os.getenv("CONSOLE_HOST") or "127.0.0.1").strip()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        engine = create_db_engine(database_url)
        create_schema(engine)
        application.state.engine = engine
        application.state.tenant_id = tenant_id
        application.state.sync_csv = sync_csv
        application.state.data_dir = data_dir
        application.state.strict_host_routing = (
            strict_host_routing
            if strict_host_routing is not None
            else (os.getenv("STRICT_HOST_ROUTING") or "false").strip().lower() == "true"
        )
        scheduler = ConsoleScheduler(
            engine,
            tenant_id=tenant_id,
            run_catchup_on_start=run_catchup_on_start,
            keep_wsl_alive=wsl_flag,
        )
        application.state.scheduler = scheduler
        if sched_flag:
            scheduler.start()

        fe_server = None
        fe_thread = None
        if fe_flag and FRONTEND_DIST_DIR.exists() and not _port_in_use(fe_host, fe_port):
            try:
                import uvicorn

                config = uvicorn.Config(
                    application,
                    host=fe_host,
                    port=fe_port,
                    log_level="warning",
                    lifespan="off",
                )
                fe_server = uvicorn.Server(config)
                fe_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
                fe_thread = threading.Thread(target=fe_server.run, name="dd-frontend-3000", daemon=True)
                fe_thread.start()
                for _ in range(25):
                    if _port_in_use(fe_host, fe_port):
                        break
                    time.sleep(0.1)
                logger.info("Frontend console serving on http://localhost:%s", fe_port)
            except Exception as exc:
                logger.warning("Could not start frontend listener on %s:%s: %s", fe_host, fe_port, exc)

        try:
            yield
        finally:
            if fe_server is not None:
                fe_server.should_exit = True
            if fe_thread is not None:
                fe_thread.join(timeout=3)
            scheduler.shutdown()
            engine.dispose()

    app = FastAPI(title="Sales CRM Console API", version="0.3.0", lifespan=lifespan)
    cors_origins = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://crm.denialsdoctor.com",
        "https://crm.dharmasolutions.com",
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def enforce_host_and_security_headers(request: Request, call_next):
        try:
            if request.url.path != "/api/system/ping":
                resolve_request_tenant(request)
        except Exception as exc:
            status_code = getattr(exc, "status_code", 403)
            detail = getattr(exc, "detail", "Invalid CRM host request")
            return JSONResponse({"detail": detail}, status_code=status_code)

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/system/ping", include_in_schema=False)
    def system_ping() -> dict[str, str]:
        return {"status": "ok"}

    auth_deps = [Depends(require_authenticated_user)]
    app.include_router(auth_router)
    app.include_router(today_router, dependencies=auth_deps)
    app.include_router(leads_router, dependencies=auth_deps)
    app.include_router(calls_router, dependencies=auth_deps)
    app.include_router(opportunities_router, dependencies=auth_deps)
    app.include_router(health_settings_router, dependencies=auth_deps)
    app.include_router(profile_docs_router, dependencies=auth_deps)
    app.include_router(workspace_router, dependencies=auth_deps)
    app.include_router(reports_quality_router, dependencies=auth_deps)
    app.include_router(research_approvals_router, dependencies=auth_deps)
    mount_frontend_spa(app)
    return app


app = create_app()
