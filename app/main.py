import json
import logging
import os

# local dev only: load .env (never committed) if present
if os.path.exists(".env"):
    for _line in open(".env", encoding="utf-8"):
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .engine import SESSIONS, Session
from .openapi_schema import DECIDE_OPENAPI_EXTRA, DECIDE_RESPONSES
from .validation import Invalid, validate_accounts, validate_envelope

logging.basicConfig(level=logging.WARNING)
logging.getLogger("nightwatch").setLevel(logging.INFO)
app = FastAPI(title="Night Watch", version="1.0.0",
              description="Real-time fraud rule engine (RUET CSE Fest 2K27, Mission 01).")


@app.get("/health")
async def health():
    return {"status": "ok"}


def err(status, code):
    return JSONResponse(status_code=status, content={"error": code})


@app.post("/decide", summary="Decide one event", openapi_extra=DECIDE_OPENAPI_EXTRA,
          responses=DECIDE_RESPONSES)
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except Exception:
        return err(400, "MALFORMED_JSON")
    if not isinstance(ev, dict):
        return err(400, "MALFORMED_JSON")
    try:
        validate_envelope(ev)
    except Invalid as e:
        return err(400, e.code)
    sid = ev["session_id"]
    sess = SESSIONS.get(sid)
    if ev["type"] == "SESSION_START":
        if sess is None:
            sess = Session(sid, ev["config"])
            SESSIONS[sid] = sess
    elif sess is None:
        return err(400, "UNKNOWN_SESSION")
    try:
        validate_accounts(ev, sess.accounts)
    except Invalid as e:
        return err(400, e.code)
    status, body = await sess.submit(ev)
    return JSONResponse(status_code=status, content=body)
