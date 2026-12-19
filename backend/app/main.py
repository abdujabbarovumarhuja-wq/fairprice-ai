"""FairPrice AI — API (FastAPI). Демо-платформа на синтетических данных. Контракт: docs/api-contract.md.

Данные — только синтетика (demodata/generate.py: 420 товаров × 15 вымышленных магазинов), база данных не нужна.
Платформы на одном адресе: Xaridor (/app/ — Vite-приложение; /consumer/ — старая статичная страница и фото),
Qo'mita (/regulator/); API — /demo/* и /consumer/*.
"""
from __future__ import annotations

import asyncio
import importlib
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from starlette.exceptions import HTTPException   # именно starlette: StaticFiles бросает его, а не fastapi.HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from backend.app.assistant import router as _assistant_router
from backend.app.basket import router as _basket_router
from backend.app.consumer import router as _consumer_router
from backend.app.consumer_growth import router as _consumer_growth_router
from backend.app.demo import D, router as _demo_router
from backend.app.regulator_pro import router as _regulator_pro_router
from backend.app.seller import restore as _restore_sellers, router as _seller_router
from backend.app.inspector_auth import require_inspector_auth

log = logging.getLogger("fairprice")
_STARTED = time.time()
_WARM = {"ready": False, "seconds": None}
_OBS = {"requests": 0, "errors_5xx": 0, "latency_ms_sum": 0.0}


def _warm_up() -> None:
    """Собираем демо-набор и индексы заранее: первый посетитель не ждёт ~1 с."""
    t = time.time()
    from backend.app import consumer
    from backend.app.demo import _D_LOCK

    with _D_LOCK:
        D()
        _restore_sellers()                       # do'kon portali: diskdagi do'konlar va takliflarni qayta qo'shish
    consumer.categories()
    consumer.search(limit=1)
    _WARM.update(ready=True, seconds=round(time.time() - t, 2))
    log.info("warm-up done in %.2fs", _WARM["seconds"])


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.get_running_loop().run_in_executor(None, _warm_up)
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="FairPrice AI", version="0.3.0", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)           # /demo/products ~640 КБ -> ~70 КБ
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "HEAD", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def _security_headers(request, call_next):
    """Asosiy xavfsizlik sarlavhalari, HSTS (HTTPS da) va engil metrika yig'ish."""
    t0 = time.perf_counter()
    response = await call_next(request)
    _OBS["requests"] += 1
    _OBS["latency_ms_sum"] += (time.perf_counter() - t0) * 1000.0
    if response.status_code >= 500:
        _OBS["errors_5xx"] += 1
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


app.include_router(_demo_router)
app.include_router(_regulator_pro_router)
app.include_router(_assistant_router)
app.include_router(_seller_router)
app.include_router(_consumer_router)  # /consumer/* — sintetik baza API; mount'dan OLDIN, statik sahifa uni yopib qo'ymasin
app.include_router(_consumer_growth_router)
app.include_router(_basket_router)    # /consumer/basket/* — aqlli savat (mount'dan oldin)

for _mod in ("demo_protocol", "demo_import"):  # демо-роутеры в отдельных файлах: есть файл — подключаем
    try:
        app.include_router(importlib.import_module(f"backend.app.{_mod}").router)
    except ModuleNotFoundError as _e:
        if _e.name != f"backend.app.{_mod}":
            raise


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    """Любая неожиданная ошибка — JSON (не HTML-страница) и запись в журнал."""
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse({"detail": "Server xatosi. Birozdan keyin qayta urinib ko'ring."}, status_code=500)


class SPAStaticFiles(StaticFiles):
    """Статика одностраничного приложения: неизвестный путь без расширения отдаёт index.html (клиентский роутер)."""

    async def get_response(self, path: str, scope):  # type: ignore[override]
        try:
            resp = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or "." in Path(path).name:
                raise
            return await super().get_response("index.html", scope)
        if resp.status_code == 404 and "." not in Path(path).name:
            return await super().get_response("index.html", scope)
        return resp


# Страницы платформ: frontend/consumer (фото + редирект на /app/), frontend/inspector/dist (/regulator/), Vite-приложение — /app/
_FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
_DIST = _FRONTEND / "consumer-app" / "dist"
_INSPECTOR_DIST = _FRONTEND / "inspector" / "dist"
_REGULATOR_LEGACY = _FRONTEND / "regulator"
_STATIC_EXTS = {
    ".js", ".mjs", ".css", ".map", ".png", ".jpg", ".jpeg", ".gif",
    ".webp", ".svg", ".ico", ".woff", ".woff2", ".ttf", ".json", ".html", ".txt",
}


def _resolve_safe(root: Path, rel: str) -> Path | None:
    if not rel:
        return None
    try:
        root_resolved = root.resolve()
        candidate = (root_resolved / rel).resolve()
        if candidate.is_relative_to(root_resolved) and candidate.is_file():
            return candidate
    except OSError:
        return None
    return None


def _private_file(path: Path) -> FileResponse:
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})


if (_DIST / "index.html").exists():
    # Старая страница покупателя → новое приложение (фото /consumer/img/* и API остаются)
    @app.get("/consumer", include_in_schema=False)
    @app.get("/consumer/", include_in_schema=False)
    def _consumer_to_app():
        return RedirectResponse("/app/", status_code=307)

if (_FRONTEND / "consumer").is_dir():
    app.mount("/consumer", StaticFiles(directory=_FRONTEND / "consumer", html=True), name="consumer")


@app.get("/regulator", include_in_schema=False, dependencies=[Depends(require_inspector_auth)])
@app.get("/regulator/{subpath:path}", include_in_schema=False, dependencies=[Depends(require_inspector_auth)])
def _serve_regulator(subpath: str = ""):
    rel = subpath.lstrip("/")
    dist_index = _INSPECTOR_DIST / "index.html"
    if dist_index.is_file():
        if not rel:
            return _private_file(dist_index)
        dist_file = _resolve_safe(_INSPECTOR_DIST, rel)
        if dist_file is not None:
            return _private_file(dist_file)
        if rel != "index.html":
            legacy_file = _resolve_safe(_REGULATOR_LEGACY, rel)
            if legacy_file is not None:
                return _private_file(legacy_file)
        if rel.startswith("assets/") or Path(rel).suffix.lower() in _STATIC_EXTS:
            raise HTTPException(status_code=404, detail="Not Found")
        return _private_file(dist_index)

    if not rel and (_REGULATOR_LEGACY / "index.html").is_file():
        return _private_file(_REGULATOR_LEGACY / "index.html")
    legacy_file = _resolve_safe(_REGULATOR_LEGACY, rel)
    if legacy_file is not None:
        return _private_file(legacy_file)
    raise HTTPException(status_code=404, detail="Not Found")
if (_DIST / "index.html").exists():
    app.mount("/app", SPAStaticFiles(directory=_DIST, html=True), name="app")


@app.get("/", include_in_schema=False)
def _root():
    """Домен открывает витрину (Xaridor, /app/); страница выбора home.html — лишь запасной вариант без собранного приложения."""
    if (_DIST / "index.html").exists():
        return RedirectResponse("/app/", status_code=307)
    home = _FRONTEND / "home.html"
    return FileResponse(home) if home.exists() else RedirectResponse("/consumer/")


@app.get("/health")
def health() -> dict:
    data = None
    if _WARM["ready"]:
        d = D()
        data = {"products": len(d["products"]), "stores": len(d["stores"]), "offers": len(d["offers"]),
                "violations": len(d["violations"])}
    return {"ok": True, "source": "demo", "ready": _WARM["ready"], "warmup_s": _WARM["seconds"], "data": data,
            "app": (_DIST / "index.html").exists(), "uptime_s": round(time.time() - _STARTED),
            "time": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}


@app.get("/health/metrics", include_in_schema=False)
def prometheus_metrics() -> PlainTextResponse:
    """Prometheus-format observability metrics."""
    reqs = _OBS["requests"]
    avg_ms = round(_OBS["latency_ms_sum"] / reqs, 2) if reqs else 0.0
    d = D() if _WARM["ready"] else None
    lines = [
        "# TYPE fairprice_uptime_seconds gauge",
        f"fairprice_uptime_seconds {round(time.time() - _STARTED, 1)}",
        "# TYPE fairprice_http_requests_total counter",
        f"fairprice_http_requests_total {reqs}",
        "# TYPE fairprice_http_errors_5xx_total counter",
        f"fairprice_http_errors_5xx_total {_OBS['errors_5xx']}",
        "# TYPE fairprice_http_request_duration_ms_avg gauge",
        f"fairprice_http_request_duration_ms_avg {avg_ms}",
    ]
    if d is not None:
        lines.extend([
            "# TYPE fairprice_offers_total gauge",
            f"fairprice_offers_total {len(d['offers'])}",
            "# TYPE fairprice_violations_total gauge",
            f"fairprice_violations_total {len(d['violations'])}",
        ])
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
