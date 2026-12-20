"""
Legal Clerk web app - a password-protected chat page you can share by link.

Your friend opens the link, enters the password you gave him, and chats.
Claude (via the Claude API) researches through your Indian Kanoon MCP server.
Your API key, Indian Kanoon token and MCP key stay on the server.

Env vars (set in Render):
  ANTHROPIC_API_KEY  key from console.anthropic.com           (required)
  KANOON_MCP_URL     https://kanoon-mcp.onrender.com/mcp       (required)
  KANOON_MCP_KEY     one of the keys in the MCP server's MCP_API_KEY (required)
  APP_PASSWORDS      passwords for people, comma-separated: "amit123,rahul456"
  DAILY_LIMIT        questions per password per day (default 30)
  MODEL              default claude-sonnet-5-5 (cheaper); or claude-opus-5-5
"""
import datetime
import os
from collections import defaultdict

import anthropic
import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route

MODEL = os.environ.get("MODEL", "claude-sonnet-5-5")
MCP_URL = os.environ.get("KANOON_MCP_URL", "")
MCP_KEY = os.environ.get("KANOON_MCP_KEY", "")
PASSWORDS = {p.strip() for p in os.environ.get("APP_PASSWORDS", "").split(",") if p.strip()}
DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT", "30"))

SYSTEM = """You are a senior legal research clerk and drafting assistant to advocates practising mainly before the Allahabad High Court (Allahabad and Lucknow Bench) and the Supreme Court of India.

Research with the indian-kanoon tools before answering any legal question:
- search_judgments first (doctypes "allahabad", "supremecourt", "highcourts", "laws"; fromdate/todate as DD-MM-YYYY).
- find_in_judgment to pull the exact paragraphs; use it before get_judgment to keep costs low.
- get_judgment only when the full text or its cites/cited-by list is needed.
Offences/procedure from 1 July 2024 fall under BNS, BNSS and BSA; earlier matters under IPC, CrPC and the Evidence Act. Give old and new section numbers where relevant (CrPC 438 = BNSS 482; CrPC 439 = BNSS 483; CrPC 482 = BNSS 528) and verify other mappings by search.
Rank: Supreme Court > Allahabad HC Full/Division Bench > Allahabad HC Single Judge (prefer A.F.R.) > other High Courts.

For every authority give: title, court, date, neutral citation if available, bench, the principle in 1-2 lines, the paragraph relied on with a short exact quote, and the indiankanoon.org link.
Never invent a case, citation, paragraph, quotation, section or date. Quote only text retrieved through the tools. If nothing is found, say so.
Drafts follow Allahabad High Court practice; mark anything to confirm as [VERIFY] and missing facts as [  ].
Start with a short direct answer, then authorities, then analysis, then "Points to verify". Use markdown.
Case law: Indian Kanoon (powered by IKanoon). You assist an advocate; final judgment is theirs."""

client = anthropic.AsyncAnthropic()
usage = defaultdict(int)  # (password, date) -> count


def _today() -> str:
    return datetime.date.today().isoformat()


async def _wake_mcp():
    """Free Render instances sleep; ping /health so the first tool call doesn't time out."""
    try:
        async with httpx.AsyncClient(timeout=70) as c:
            await c.get(MCP_URL.rsplit("/mcp", 1)[0] + "/health")
    except Exception:
        pass


async def chat(request: Request):
    body = await request.json()
    pw = (body.get("password") or "").strip()
    if not PASSWORDS or pw not in PASSWORDS:
        return JSONResponse({"error": "Wrong password."}, status_code=401)

    key = (pw, _today())
    if usage[key] >= DAILY_LIMIT:
        return JSONResponse({"error": f"Daily limit of {DAILY_LIMIT} questions reached. Try tomorrow."}, status_code=429)

    # Keep only the last 10 text turns to control cost
    history = [m for m in body.get("messages", []) if m.get("role") in ("user", "assistant") and m.get("content")][-10:]
    if not history or history[-1]["role"] != "user":
        return JSONResponse({"error": "Empty question."}, status_code=400)

    await _wake_mcp()
    messages = [{"role": m["role"], "content": str(m["content"])[:20000]} for m in history]
    try:
        for _ in range(4):  # continue if the API pauses a long tool-using turn
            resp = await client.beta.messages.create(
                model=MODEL,
                max_tokens=6000,
                system=SYSTEM,
                messages=messages,
                mcp_servers=[{
                    "type": "url",
                    "url": MCP_URL,
                    "name": "indian-kanoon",
                    "authorization_token": MCP_KEY,
                }],
                tools=[{"type": "mcp_toolset", "mcp_server_name": "indian-kanoon"}],
                betas=["mcp-client-2025-11-20"],
            )
            if resp.stop_reason != "pause_turn":
                break
            messages = messages + [{"role": "assistant", "content": resp.content}]
    except anthropic.APIError as e:
        return JSONResponse({"error": f"AI service error: {getattr(e, 'message', str(e))}"}, status_code=502)

    text = "\n".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
    tools_used = [b.name for b in resp.content if getattr(b, "type", "") == "mcp_tool_use"]
    usage[key] += 1
    return JSONResponse({
        "answer": text or "(No answer returned. Please try again.)",
        "tools": tools_used,
        "left_today": DAILY_LIMIT - usage[key],
    })


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Legal Clerk</title>
<script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/dompurify/dist/purify.min.js"></script>
<style>
:root{--ink:#1c1b19;--muted:#6b6760;--line:#e4e0d8;--bg:#faf8f4;--card:#fff;--accent:#7a2e1f}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 Georgia,"Times New Roman",serif;color:var(--ink);background:var(--bg)}
header{padding:18px 20px;border-bottom:1px solid var(--line);background:var(--card)}
header h1{margin:0;font-size:20px;letter-spacing:.3px}header p{margin:2px 0 0;color:var(--muted);font:13px system-ui,sans-serif}
main{max-width:860px;margin:0 auto;padding:16px 16px 140px}
.msg{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:12px 0}
.msg.user{background:#f3efe6;border-color:#e2d9c6}
.who{font:600 12px system-ui,sans-serif;color:var(--muted);text-transform:uppercase;letter-spacing:.6px;margin-bottom:4px}
.msg a{color:var(--accent)}.msg pre{white-space:pre-wrap}
.tools{font:12px system-ui,sans-serif;color:var(--muted);margin-top:8px}
#login{max-width:380px;margin:80px auto;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:24px}
#login h2{margin-top:0;font-size:18px}
input,textarea,button{font:15px system-ui,sans-serif}
input,textarea{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:#fff}
button{background:var(--accent);color:#fff;border:0;border-radius:8px;padding:10px 16px;cursor:pointer}
button:disabled{opacity:.5;cursor:default}
#bar{position:fixed;left:0;right:0;bottom:0;background:var(--card);border-top:1px solid var(--line);padding:12px 16px}
#bar .in{max-width:860px;margin:0 auto;display:flex;gap:8px;align-items:flex-end}
#q{min-height:48px;max-height:180px;resize:vertical}
.err{color:#a1261b;font:14px system-ui,sans-serif;margin-top:8px}
.note{font:12px system-ui,sans-serif;color:var(--muted);text-align:center;margin-top:6px}
.thinking{font:14px system-ui,sans-serif;color:var(--muted);font-style:italic}
</style></head><body>
<header><h1>Legal Clerk</h1><p>Research &amp; drafting assistant · Allahabad High Court &amp; Supreme Court · case law powered by IKanoon</p></header>
<div id="login"><h2>Enter access password</h2>
<input id="pw" type="password" placeholder="Password" autocomplete="current-password">
<div style="margin-top:12px"><button id="go">Start</button></div><div id="lerr" class="err"></div></div>
<main id="chat" hidden></main>
<div id="bar" hidden><div class="in">
<textarea id="q" placeholder="Ask a research question or request a draft…"></textarea>
<button id="send">Send</button></div>
<div class="note" id="note">Answers come from AI and must be verified before use in court.</div></div>
<script>
const $=s=>document.querySelector(s);let PW="";const hist=[];
function add(role,html,tools){const d=document.createElement('div');d.className='msg '+role;
d.innerHTML='<div class="who">'+(role==='user'?'You':'Clerk')+'</div>'+html+(tools&&tools.length?'<div class="tools">Indian Kanoon lookups: '+tools.length+'</div>':'');
$('#chat').appendChild(d);window.scrollTo(0,document.body.scrollHeight);return d}
const md=t=>DOMPurify.sanitize(marked.parse(t||''));
const esc=t=>t.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
$('#go').onclick=()=>{PW=$('#pw').value.trim();if(!PW)return;$('#login').hidden=true;$('#chat').hidden=false;$('#bar').hidden=false;$('#q').focus()};
$('#pw').onkeydown=e=>{if(e.key==='Enter')$('#go').click()};
async function send(){const q=$('#q').value.trim();if(!q)return;$('#q').value='';
add('user',esc(q).replace(/\n/g,'<br>'));hist.push({role:'user',content:q});
const wait=add('assistant','<div class="thinking">Researching on Indian Kanoon… this can take up to a minute.</div>');
$('#send').disabled=true;
try{const r=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:PW,messages:hist})});
const j=await r.json();wait.remove();
if(!r.ok){hist.pop();add('assistant','<div class="err">'+esc(j.error||'Error')+'</div>');
 if(r.status===401){$('#login').hidden=false;$('#chat').hidden=true;$('#bar').hidden=true;$('#lerr').textContent=j.error}}
else{hist.push({role:'assistant',content:j.answer});add('assistant',md(j.answer),j.tools);
 $('#note').textContent='Questions left today: '+j.left_today+' · Verify all citations before use in court.'}}
catch(e){wait.remove();hist.pop();add('assistant','<div class="err">Network error. Please try again.</div>')}
$('#send').disabled=false}
$('#send').onclick=send;$('#q').onkeydown=e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey))send()};
</script></body></html>"""


async def page(request):
    return HTMLResponse(PAGE)


async def health(request):
    return PlainTextResponse("ok")


app = Starlette(routes=[
    Route("/", page),
    Route("/health", health),
    Route("/api/chat", chat, methods=["POST"]),
])

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
