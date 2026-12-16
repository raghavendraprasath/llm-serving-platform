"""The chat web UI, served by the gateway at GET /.

One self-contained HTML file (styles, scripts, and the Markdown, sanitizer, and
code-highlighting libraries are inlined). It calls /v1/chat on the same origin,
so the API needs no CORS settings, and it reads /debug/config for the live
capacity meter. Chats are kept in the browser.
"""
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter()
INDEX_PATH = Path(__file__).resolve().parent / "static" / "index.html"


@lru_cache(maxsize=1)
def _index_html() -> str:
    return INDEX_PATH.read_text(encoding="utf-8")


@router.get("/", include_in_schema=False, response_class=HTMLResponse)
def chat_ui() -> HTMLResponse:
    if not INDEX_PATH.exists():
        return HTMLResponse("Chat UI not built: services/gateway/static/index.html is missing.", status_code=404)
    return HTMLResponse(_index_html(), headers={
        "Cache-Control": "no-cache",            # pick up a new deploy on the next visit
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    })
