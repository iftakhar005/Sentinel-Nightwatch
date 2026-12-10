"""Night Watch HTTP service: GET /health and POST /decide."""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .sessions import Registry
from .validation import ApiError, parse_event

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
registry = Registry()


@app.exception_handler(ApiError)
async def api_error(_: Request, exc: ApiError):
    return JSONResponse({"error": exc.code}, status_code=exc.status)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    # The raw body is parsed by hand so FastAPI's own 422 / "detail" shape can never appear.
    event, fingerprint = parse_event(await request.body())
    status, body = await registry.decide(event, fingerprint)
    return JSONResponse(body, status_code=status)
