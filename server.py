import html
import os
import re
from typing import Optional

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

IK_BASE = "https://api.indiankanoon.org"
IK_TOKEN = os.environ.get("IK_API_TOKEN", "")
MCP_API_KEY = os.environ.get("MCP_API_KEY", "")
MAX_DOC_CHARS = int(os.environ.get("MAX_DOC_CHARS", "40000"))

mcp = FastMCP(
    "indian-kanoon",
    instructions=(
        "Legal clerk tools for Indian law (Indian Kanoon). Always research before "
        "answering a legal question: search_judgments first (doctypes='allahabad' or "
        "'supremecourt' when relevant), then find_in_judgment for the exact paragraph. "
        "Never invent cases, citations or quotes. For each authority give title, court, "
        "year, principle, paragraph relied on and the indiankanoon.org link."
    ),
    host="0.0.0.0",
    stateless_http=True,
    json_response=True,
)

_client = httpx.AsyncClient(timeout=60)


async def _ik(path: str, params: dict | None = None) -> dict:
    if not IK_TOKEN:
        raise RuntimeError("IK_API_TOKEN is not set on the server.")
    params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
    r = await _client.post(
        f"{IK_BASE}{path}",
        params=params,
        headers={"Authorization": f"Token {IK_TOKEN}", "Accept": "application/json"},
    )
    if r.status_code == 403:
        raise RuntimeError("Indian Kanoon rejected the token (403). Check IK_API_TOKEN / balance.")
    r.raise_for_status()
    return r.json()


def _clean(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<(br|/p|/div|/h\d|/blockquote)[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _link(docid) -> str:
    return f"https://indiankanoon.org/doc/{docid}/"


READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


@mcp.tool(annotations=READ_ONLY)
async def search_judgments(
    query: str,
    doctypes: Optional[str] = None,
    fromdate: Optional[str] = None,
    todate: Optional[str] = None,
    title: Optional[str] = None,
    cite: Optional[str] = None,
    author: Optional[str] = None,
    bench: Optional[str] = None,
    pagenum: int = 0,
) -> dict:
    """Search Indian judgments, statutes and tribunal orders on Indian Kanoon.

    Args:
        query: Keywords or "quoted phrases". Operators ANDD, ORR, NOTT (uppercase,
               spaces around), e.g. '"anticipatory bail" ANDD "section 482"'.
        doctypes: Comma-separated courts/collections, e.g. "supremecourt",
               "allahabad", "highcourts", "judgments", "laws", "tribunals".
        fromdate / todate: DD-MM-YYYY.
        title: Words that must appear in the case title (e.g. a party name).
        cite: Citation, e.g. "2014 AIR" or "(2020) 5 SCC".
        author: Judge who authored the judgment.
        bench: Judge on the bench.
        pagenum: Result page, starting at 0 (10 results per page).
    """
    data = await _ik("/search/", {
        "formInput": query, "pagenum": pagenum, "doctypes": doctypes,
        "fromdate": fromdate, "todate": todate, "title": title,
        "cite": cite, "author": author, "bench": bench,
    })
    return {
        "total_found": data.get("found"),
        "results": [
            {
                "docid": d.get("tid"),
                "title": _clean(d.get("title")),
                "court": d.get("docsource"),
                "snippet": _clean(d.get("headline")),
                "url": _link(d.get("tid")),
            }
            for d in data.get("docs", [])
        ],
    }


@mcp.tool(annotations=READ_ONLY)
async def get_judgment(docid: int, max_chars: int = 0, maxcites: int = 10, maxcitedby: int = 10) -> dict:
    """Get the full text of a judgment/statute by docid, plus cases it cites
    and cases that cite it. Text is cut at max_chars (0 = server default)."""
    data = await _ik(f"/doc/{docid}/", {"maxcites": maxcites, "maxcitedby": maxcitedby})
    text = _clean(data.get("doc"))
    limit = max_chars or MAX_DOC_CHARS
    return {
        "docid": docid,
        "title": _clean(data.get("title")),
        "url": _link(docid),
        "truncated": len(text) > limit,
        "text": text[:limit],
        "cites": [{"docid": c.get("tid"), "title": _clean(c.get("title"))} for c in data.get("citeList", []) or []],
        "cited_by": [{"docid": c.get("tid"), "title": _clean(c.get("title"))} for c in data.get("citedbyList", []) or []],
    }


@mcp.tool(annotations=READ_ONLY)
async def find_in_judgment(docid: int, query: str) -> dict:
    """Return only the paragraphs of a document that match a query - cheaper
    than get_judgment when you need a specific holding or section."""
    data = await _ik(f"/docfragment/{docid}/", {"formInput": query})
    frags = data.get("headline") or []
    if isinstance(frags, str):
        frags = [frags]
    return {
        "docid": docid,
        "title": _clean(data.get("title")),
        "url": _link(docid),
        "fragments": [_clean(f) for f in frags],
    }


@mcp.tool(annotations=READ_ONLY)
async def get_judgment_metadata(docid: int) -> dict:
    """Get metadata for a document (court, date, citations, bench, etc.)."""
    data = await _ik(f"/docmeta/{docid}/")
    data["url"] = _link(docid)
    return data


class ApiKeyAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path == "/health" or not MCP_API_KEY:
            return await call_next(request)
        ok_header = request.headers.get("authorization", "") == f"Bearer {MCP_API_KEY}"
        ok_query = request.query_params.get("key", "") == MCP_API_KEY
        if not (ok_header or ok_query):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


app = mcp.streamable_http_app()
app.router.routes.append(Route("/health", lambda r: PlainTextResponse("ok")))
app.add_middleware(ApiKeyAuth)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
