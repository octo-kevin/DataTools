"""Local operator endpoints. Only configured, trusted topics may be run."""

from datetime import UTC, datetime
from hmac import compare_digest
from pathlib import Path
from tempfile import SpooledTemporaryFile

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StrictBool

from .engine import Run, business_day
from .ledger import Conflict
from .monitor import dashboard, metrics


class SourceToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


ASSETS = Path(__file__).with_name("static")


def create_app(service, access: dict[str, tuple[str, str]], *, upload_limit=64 * 1024**2):
    """Access maps opaque tokens to actor names and platform roles."""
    if not access or any(
        not token or not actor or role not in {"viewer", "operator", "admin"}
        for token, (actor, role) in access.items()
    ):
        raise ValueError("invalid local access configuration")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def require(request, *roles):
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        for key, (actor, role) in access.items():
            if scheme.lower() == "bearer" and compare_digest(key.encode(), token.encode()):
                if roles and role not in roles:
                    raise HTTPException(403, "无操作权限")
                return actor, role
        raise HTTPException(401, "请使用有效的访问令牌")

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": "批次与当前窗口不匹配，或提交的内容与已入库结果冲突"}, 409)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "输入校验失败，请检查日期、字段或文件格式"}, 422)

    @app.middleware("http")
    async def secure_response(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/")
    def home():
        return FileResponse(ASSETS / "index.html")

    app.mount("/static", StaticFiles(directory=ASSETS), name="static")

    def selected(day):
        if day is None:
            return business_day(datetime.now(UTC), service.timezone)
        return Run(day).day

    @app.get("/api/dashboard")
    def board(request: Request, day: str | None = None):
        _, role = require(request)
        return dashboard(service, selected(day)) | {"role": role}

    @app.get("/metrics", response_class=PlainTextResponse)
    def stats(request: Request, day: str | None = None):
        require(request)
        return metrics(service, selected(day))

    @app.patch("/api/sources/{name}")
    def toggle(request: Request, name: str, change: SourceToggle):
        actor, _ = require(request, "admin")
        service.catalog.set_enabled(name, change.enabled, actor=actor)
        return {"name": name, "enabled": change.enabled}

    @app.get("/api/windows/{topic}/{day}/records")
    def records(request: Request, topic: str, day: str, limit: int = 50, offset: int = 0):
        require(request)
        return service.publisher.records(topic, selected(day), limit=limit, offset=offset)

    @app.get("/api/windows/{topic}/{day}/trace/{identity:path}")
    def trace(request: Request, topic: str, day: str, identity: str):
        require(request, "operator", "admin")
        try:
            return service.publisher.trace(topic, selected(day), identity)
        except LookupError:
            raise HTTPException(404, "明细不存在") from None

    @app.get("/api/packages/{pid}/download")
    def download(request: Request, pid: str, topic: str, day: str):
        actor, _ = require(request, "operator", "admin")
        data = service.handoffs.download(pid, topic, day, actor=actor)
        return StreamingResponse(
            data,
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="query.csv"'},
        )

    @app.put("/api/packages/{pid}/results")
    async def results(request: Request, pid: str, topic: str, day: str):
        actor, _ = require(request, "operator", "admin")
        if (
            request.headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/x-ndjson"
        ):
            await run_in_threadpool(service.handoffs.rejected, pid, actor, "unsupported_type")
            raise HTTPException(415, "请上传 JSONL 查询结果")
        with SpooledTemporaryFile(max_size=1024**2) as body:
            async for chunk in request.stream():
                if body.tell() + len(chunk) > upload_limit:
                    await run_in_threadpool(service.handoffs.rejected, pid, actor, "too_large")
                    raise HTTPException(413, "结果文件超过上限")
                body.write(chunk)
            body.seek(0)
            result = await run_in_threadpool(
                service.handoffs.submit,
                pid,
                topic,
                day,
                iter(lambda: body.read(65536), b""),
                actor=actor,
            )
        await run_in_threadpool(service.run, topic, day)
        return result

    return app
