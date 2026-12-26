import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.exception_handlers import register_exception_handlers
from backend.app.api.media import PublicMediaFiles
from backend.app.api.middleware.cache_control import register_cache_control
from backend.app.api.middleware.request_logging import request_logging
from backend.app.api.routers.adaptation import router as adaptation_router
from backend.app.api.routers.admin import router as admin_router
from backend.app.api.routers.attempts import router as attempts_router
from backend.app.api.routers.auth import router as auth_router
from backend.app.api.routers.generation import router as generation_router
from backend.app.api.routers.health import router as health_router
from backend.app.api.routers.quizzes import router as quizzes_router
from backend.app.api.routers.topics import router as topics_router
from backend.app.api.schemas.error_response import ErrorResponse
from backend.app.application.health import check_ready
from backend.app.application.jobs.worker import GenerationWorker
from backend.app.application.security.bootstrap_admin import ensure_admin_user_from_env
from backend.app.application.services.generation_service import GenerationService
from backend.app.application.services.llm_generation import LLMGenerator
from backend.app.application.services.material_provider import (
    TopicMaterials,
    WikimediaProvider,
)
from backend.app.application.services.topic_service import TopicService
from backend.app.config import get_config
from backend.app.infrastructure.clients.http import WikimediaHTTP, create_http_client
from backend.app.infrastructure.clients.llm import OpenAICompatibleClient
from backend.app.infrastructure.db.database import close_database
from backend.app.infrastructure.files.fixture_provider import FixtureProvider
from backend.app.shared.logging_config import (
    get_logger,
    setup_logger,
)

BASE_DIR = Path(__file__).resolve().parents[2]
FRONTEND_DIR = BASE_DIR / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    setup_logger()
    log = get_logger()
    try:
        await check_ready()
        await ensure_admin_user_from_env()
        await asyncio.to_thread(
            (Path(get_config().user_data.base_path) / "media").mkdir,
            parents=True,
            exist_ok=True,
        )
        log.info("App startup completed")
        async with create_http_client() as client:
            config = get_config()
            provider = TopicMaterials(
                FixtureProvider(),
                WikimediaProvider(Path(config.user_data.base_path) / "media"),
            )
            app.state.topic_service = TopicService(
                WikimediaHTTP(client), provider.synthetic, real=provider.real
            )
            llm = (
                LLMGenerator(OpenAICompatibleClient(client, config.llm))
                if config.llm.enabled
                else None
            )
            worker = GenerationWorker(
                GenerationService(
                    provider,
                    Path(config.user_data.base_path) / "media",
                    llm=llm,
                )
            )
            task = asyncio.create_task(worker.run(), name="generation-worker")
            try:
                yield
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
    finally:
        await close_database()
        log.info("App shutdown")


def create_app() -> FastAPI:
    config = get_config()
    application = FastAPI(
        title=config.app.project_name,
        version=config.app.version,
        lifespan=lifespan,
        responses={
            code: {"model": ErrorResponse}
            for code in (400, 401, 403, 404, 409, 422, 429, 500, 503)
        },
    )

    register_cache_control(application)
    application.middleware("http")(request_logging)

    register_exception_handlers(application)
    application.include_router(health_router)

    application.include_router(auth_router)
    application.include_router(admin_router)
    application.include_router(topics_router)
    application.include_router(generation_router)
    application.include_router(quizzes_router)
    application.include_router(attempts_router)
    application.include_router(adaptation_router)
    application.mount(
        "/media",
        PublicMediaFiles(
            directory=Path(config.user_data.base_path) / "media", check_dir=False
        ),
        name="media",
    )

    @application.get("/favicon.svg")
    async def favicon_svg() -> FileResponse:
        path = FRONTEND_DIR / "favicon.svg"
        if not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(
            path,
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )

    if FRONTEND_DIR.is_dir():
        application.mount("/js", StaticFiles(directory=FRONTEND_DIR / "js"), name="js")
        application.mount(
            "/css", StaticFiles(directory=FRONTEND_DIR / "css"), name="css"
        )
        application.mount(
            "/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend"
        )
    return application


app = create_app()
