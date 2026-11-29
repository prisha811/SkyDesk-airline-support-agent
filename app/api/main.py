from dotenv import load_dotenv
import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import auth_routes, chat_routes, data_routes
from app.auth import get_secret
from app.business.policy_config import load_policy_config
from app.db import SessionLocal, init_db
from app.errors import AppError
from app.llm import llm_from_env
from app.rag.retriever import build_default_retriever
from app.ratelimit import RateLimiter
import os

STATIC_DIR = Path(__file__).resolve().parents[2] / "static"
NOT_FOUND = {"BOOKING_NOT_FOUND", "PROPOSAL_NOT_FOUND", "CONVERSATION_NOT_FOUND", "FLIGHT_NOT_FOUND"}
BAD_INPUT = {"UNKNOWN_AIRPORT", "SAME_AIRPORT", "DATE_IN_PAST"}
SERVER_FAILURE = {"VERIFICATION_FAILED", "CANCEL_FAILED"}


def status_for(code: str) -> int:
    if code in NOT_FOUND:
        return 404
    if code in BAD_INPUT:
        return 400
    if code in SERVER_FAILURE:
        return 500
    return 409  # a valid request that conflicts with the current state (expired, already cancelled...)


def create_app(*, session_factory=None, llm=None, retriever=None, policy=None) -> FastAPI:
    """Builds the app from parts, so tests can plug in a fake LLM and a throwaway database."""
    get_secret()  # fail fast if JWT_SECRET is missing or weak

    app = FastAPI(title="SkyDesk Support API", version="0.1.0")
    app.state.session_factory = session_factory or SessionLocal
    app.state.policy = policy or load_policy_config()
    app.state.llm = llm if llm is not None else llm_from_env()
    app.state.retriever = retriever
    app.state.login_limiter = RateLimiter(max_calls=5, per_seconds=300)   # per email
    app.state.chat_limiter = RateLimiter(max_calls=15, per_seconds=60)    # per user

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError):
        return JSONResponse(status_code=status_for(exc.code),
                            content={"error": {"code": exc.code, "message": exc.message}})

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        # The page may only load its own scripts and styles. (/docs needs a CDN, so it is exempt.)
        if not request.url.path.startswith(("/docs", "/redoc", "/openapi.json")):
            response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        return response

    app.include_router(auth_routes.router)
    app.include_router(chat_routes.router)
    app.include_router(data_routes.router)

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(STATIC_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app

def build_app() -> FastAPI:
    """Used by uvicorn:  uvicorn app.api.main:build_app --factory"""
    load_dotenv()  # read .env BEFORE anything checks JWT_SECRET
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if os.getenv("POLICY_MIN_SCORE"):
        logging.getLogger(__name__).warning(
            "POLICY_MIN_SCORE=%s is set. Reranker scores are raw numbers (about -9 to +9 here), not "
            "probabilities, so a threshold can hide correct answers.", os.getenv("POLICY_MIN_SCORE"))
    init_db()
    retriever = build_default_retriever()
    retriever.warm_up()  # load the models once, before any request arrives
    return create_app(retriever=retriever)