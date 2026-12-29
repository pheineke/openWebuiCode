"""Local proxy and web app backend.

OpenAI-compatible clients talk to /v1/*; the app itself uses /app/* and /ow/*.
A request's model id is ``providerId/modelName``.  Unprefixed ids go to the
default provider, so old configurations keep working.  Everything that depends
on the kind of provider lives in backends/.
"""
import asyncio
import fcntl
import json
import mimetypes
import os
import re
import secrets
import signal
import struct
import subprocess
import termios
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel

from . import auth, backends, chats, extract, mcp, providers, remote, sandbox, shibboleth, skills, tools, trace, undo, updater, usage
from .backends import ProxyError, emulate, openwebui


def _sandbox_info() -> dict:
    """What this computer can do for the model's shell commands (the checks run once)."""
    return sandbox.status()


@asynccontextmanager
async def lifespan(_app):
    usage.meta()   # live usage capture starts the first time the server runs, not the first time the page is opened
    asyncio.get_running_loop().run_in_executor(None, _sandbox_info)   # checked before the first command needs it
    for p in providers.load():         # today's list of universities, before the login form asks for it
        if p.get("type") == "openwebui" and p.get("base_url"):
            asyncio.ensure_future(shibboleth.info(p["base_url"])).add_done_callback(lambda t: t.cancelled() or t.exception())
    yield
    await openwebui.close_clients()
    await mcp.close_all()


app = FastAPI(lifespan=lifespan)
PORT = 8787
_login_tasks: dict[str, asyncio.Task] = {}
_shib_flows: dict[str, shibboleth.Flow] = {}    # provider id -> login waiting for the person's next step
# provider id -> (entity id, flow, its way to the password form): gone while the person types (shib_prepare)
_shib_ready: dict[str, tuple[str, shibboleth.Flow, asyncio.Task]] = {}
SHIB_READY_FOR = 300       # seconds a prepared way is used; the university's step may expire after that


@app.exception_handler(ProxyError)
async def _proxy_error(request: Request, exc: ProxyError):
    trace.log("error", path=request.url.path, status=exc.status, message=exc.message)
    return JSONResponse({"error": {"message": exc.message}}, status_code=exc.status)


def _ok_hosts() -> set[str]:
    return {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


@app.middleware("http")
async def local_only(request: Request, call_next):
    """The server holds live sessions: refuse DNS-rebinding and cross-site requests."""
    ok_hosts = _ok_hosts()
    origin = request.headers.get("origin")
    preview = request.url.path.startswith("/app/preview/") and request.method == "GET"
    if origin == "null" and preview:  # sandboxed preview iframe fetching its own assets
        origin = None
    if request.headers.get("host") not in ok_hosts or (origin and origin.split("//", 1)[-1] not in ok_hosts):
        return JSONResponse({"error": {"message": "forbidden"}}, 403)
    resp = await call_next(request)
    if not request.url.path.startswith(("/v1/", "/ow/", "/app/model-icon")):
        resp.headers["Cache-Control"] = "no-cache"  # UI files: always revalidate, so updates show up immediately
    return resp


# ---- provider helpers -------------------------------------------------------------------------
def _provider(pid: str | None = None) -> dict:
    if pid:
        p = providers.get(pid)
        if not p:
            raise ProxyError("Anbieter nicht gefunden.", 404)
        return p
    p = providers.default()
    if not p:
        raise ProxyError("Kein Anbieter angemeldet.", 401)
    return p


def _logged_in(p: dict) -> dict:
    if not providers.logged_in(p):
        raise ProxyError(f"Bei {p.get('name') or p.get('id')} nicht angemeldet.", 401)
    return p


def _ow_provider(pid: str | None) -> dict:
    """The Open WebUI instance for raw pass-through calls."""
    p = _provider(pid) if pid else providers.default_openwebui()
    if not p or p.get("type") != "openwebui":
        raise ProxyError("Kein Open-WebUI-Anbieter.", 400)
    return _logged_in(p)


def _history_providers() -> list[dict]:
    return [p for p in providers.load() if providers.logged_in(p) and backends.of(p).keeps_history(p)]


async def _each(items: list, fn) -> list:
    """fn over items concurrently; a failing provider contributes nothing instead of failing the request."""
    results = await asyncio.gather(*(fn(x) for x in items), return_exceptions=True)
    return [r for r in results if not isinstance(r, BaseException)]


# ---- models -----------------------------------------------------------------------------------
def _model_item(p: dict, mid: str, name: str) -> dict:
    return {"id": f"{p['id']}/{mid}", "name": name or mid, "model": mid, "provider": p["id"],
            "provider_name": p.get("name"), "type": p.get("type"), "object": "model", "created": 0,
            "owned_by": p.get("name") or p["id"], "context": backends.of(p).limits.get((p["id"], mid), 0)}


async def _models_for(p: dict) -> list[dict]:
    if not providers.logged_in(p):
        return []
    pairs = await asyncio.wait_for(backends.of(p).models(p), 45)
    return [_model_item(p, mid, name) for mid, name in pairs]


# ---- OpenAI-compatible API --------------------------------------------------------------------
@app.get("/v1/models")
async def v1_models():
    return {"object": "list", "data": [m for ms in await _each(providers.load(), _models_for) for m in ms]}


@app.post("/v1/chat/completions")
async def v1_chat(request: Request):
    try:
        data = json.loads(await request.body())
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        raise ProxyError("Ungültiger JSON-Body.", 400)
    trace.start()
    if trace.on():
        trace.log("request", model=data.get("model"), stream=data.get("stream"),
                  tools=[(t.get("function") or {}).get("name") for t in data.get("tools") or [] if isinstance(t, dict)],
                  messages=trace.messages(data.get("messages")))
    pid, model_name = providers.split_model(str(data.get("model") or ""))
    p = _logged_in(_provider(pid))
    data["model"] = model_name
    b = backends.of(p)
    try:
        if not b.native_tools:
            trace.log("route", how=f"{b.type} backend", provider=p["id"])
            return trace.response(await b.chat(p, data))
        in_prompt = emulate.wanted(p, model_name) or (p["id"], model_name.lower()) in _prompt_tools
        if in_prompt and data.get("tools"):
            trace.log("route", how="tools in the prompt (emulate.py)", provider=p["id"])
            return trace.response(await emulate.chat(b, p, data))
        if in_prompt and _tool_turns(data.get("messages")):    # no tools this time, but earlier calls in the chat
            trace.log("route", how="no tools; earlier tool calls as text", provider=p["id"])
            return trace.response(await b.chat(p, {**data, "messages": emulate.messages(data["messages"], [])}))
        trace.log("route", how="native tools", provider=p["id"])
        resp = await b.chat(p, data)
        if resp.status_code < 400:
            if data.get("tools") and data.get("stream") and "text/event-stream" in resp.headers.get("content-type", ""):
                async def retry():                 # the model wrote "Tool: name" + JSON: it never got the tools
                    _prompt_tools.add((p["id"], model_name.lower()))
                    return await emulate.chat(b, p, data)
                resp = StreamingResponse(emulate.watch_text_calls(resp.body_iterator, retry),
                                         media_type="text/event-stream", headers={"Cache-Control": "no-cache"})
            return trace.response(resp)
        if not _tool_turns(data.get("messages")):
            return trace.response(resp)
        body = await _read_body(resp)
        if not TOOL_ROLE_REJECTED.search(body.decode("utf-8", "replace")):
            return Response(body, status_code=resp.status_code, media_type=resp.headers.get("content-type"))
        # The upstream takes no tool turns (e.g. Claude behind a gateway that passes OpenAI messages on as
        # they are): from now on this model gets its tools and their results as text.
        _prompt_tools.add((p["id"], model_name.lower()))
        trace.log("route", how="upstream rejects role 'tool': retrying with tools in the prompt", provider=p["id"])
        if data.get("tools"):
            return trace.response(await emulate.chat(b, p, data))
        return trace.response(await b.chat(p, {**data, "messages": emulate.messages(data["messages"], [])}))
    except ProxyError:
        raise
    except Exception:
        trace.log("crash", error=traceback.format_exc(), cap=8000)
        raise


# Models whose upstream refused tool turns during this run (provider id, lower-case model id).
_prompt_tools: set[tuple[str, str]] = set()
# 'Unexpected role "tool"' (Anthropic via LiteLLM), "invalid role: tool", "role 'tool' is not supported", ...
TOOL_ROLE_REJECTED = re.compile(r"(unexpected|invalid|unsupported|unknown)\W+role\W+tool\b"
                                r"|\brole\W+tool\W+(is\s+)?(not\s+allowed|not\s+supported|invalid|unsupported)", re.I)


def _tool_turns(msgs) -> bool:
    return any(isinstance(m, dict) and (m.get("role") == "tool" or m.get("tool_calls")) for m in msgs or [])


async def _read_body(resp) -> bytes:
    """The whole body of an (error) response; a streamed one is consumed, which closes its upstream."""
    if not hasattr(resp, "body_iterator"):
        return resp.body
    chunks = []
    async for c in resp.body_iterator:
        chunks.append(c if isinstance(c, bytes) else c.encode())
    return b"".join(chunks)


async def _ow_forward(path: str, request: Request):
    p = _ow_provider(request.query_params.get("provider"))
    tap = None
    if request.method == "POST" and path.strip("/") == "chat/completions":
        try:
            tap = json.loads(await request.body()).get("model")
        except (ValueError, AttributeError):
            tap = None
    return await backends.of(p).forward(p, path, request, tap_model=tap)


@app.api_route("/v1/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def forward_v1(path: str, request: Request):
    return await _ow_forward(path, request)


@app.api_route("/ow/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def forward_ow(path: str, request: Request):
    return await _ow_forward(path, request)


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/app/websearch")
async def web_search_providers():
    """Logged-in providers that can search the web (Open WebUI with web search on), with the notice to confirm."""
    async def one(p: dict) -> list[dict]:
        info = await backends.of(p).web_search_info(p)
        return [{"provider": p["id"], "provider_name": p.get("name"), "notice": info.get("notice") or ""}] if info else []
    out: list[dict] = []
    for items in await _each([p for p in providers.load() if providers.logged_in(p)], one):
        out += items
    return {"providers": out}


@app.post("/app/websearch")
async def web_search(req: dict):
    """The app's web_search tool: the pages for the query the answering model wrote, whichever model that is."""
    p = _logged_in(_provider(str(req.get("provider") or "")))
    return await backends.of(p).web_search(p, str(req.get("query") or ""))


@app.get("/app/skills")
async def skill_list():
    """The user's own skills, then those of all logged-in providers (Open WebUI workspaces), for the
    composer's + menu and the skills view."""
    async def one(p: dict) -> list[dict]:
        return [{**s, "provider": p["id"], "provider_name": p.get("name")} for s in await backends.of(p).skills(p)]
    out: list[dict] = [{**s, "provider": skills.PROVIDER, "provider_name": "Eigene"} for s in skills.list_all()]
    for items in await _each([p for p in providers.load() if providers.logged_in(p)], one):
        out += items
    return {"skills": out}


@app.get("/app/skills/{pid}/{sid}")
async def skill_get(pid: str, sid: str):
    if pid == skills.PROVIDER:
        text = skills.content(sid)
        if text is None:
            raise ProxyError("Skill nicht gefunden.", 404)
        return {"content": text}
    p = _logged_in(_provider(pid))
    return {"content": await backends.of(p).skill(p, sid)}


# ---- the user's own skills (skills.py): instructions and the text of files ----------------------
@app.get("/app/local-skills/{sid}")
async def local_skill_get(sid: str):
    s = skills.get(sid)
    if not s:
        raise ProxyError("Skill nicht gefunden.", 404)
    return {"skill": s}


@app.get("/app/local-skills/{sid}/files/{fid}")
async def local_skill_file(sid: str, fid: str):
    text = skills.file_text(sid, fid)
    if text is None:
        raise ProxyError("Datei nicht gefunden.", 404)
    return {"text": text}


def _skill_save(sid: str | None, req: dict) -> dict:
    try:
        return {"skill": skills.save(sid, req)}
    except ValueError as e:
        raise ProxyError(str(e), 400) from e
    except KeyError as e:
        raise ProxyError("Skill nicht gefunden.", 404) from e


@app.post("/app/local-skills")
async def local_skill_add(req: dict):
    return await asyncio.to_thread(_skill_save, None, req)


@app.put("/app/local-skills/{sid}")
async def local_skill_put(sid: str, req: dict):
    return await asyncio.to_thread(_skill_save, sid, req)


@app.delete("/app/local-skills/{sid}")
async def local_skill_delete(sid: str):
    if not skills.delete(sid):
        raise ProxyError("Skill nicht gefunden.", 404)
    return {"ok": True}


_icons: dict[tuple[str, str], tuple[bytes, str] | None] = {}    # (provider, model) -> picture, or None: has none


@app.get("/app/model-icon")
async def model_icon(provider: str, model: str):
    """A model's picture from its provider (Open WebUI), fetched once per run."""
    key = (provider, model)
    if key not in _icons:
        p = providers.get(provider)
        if not p or not providers.logged_in(p):
            return Response(status_code=404)
        _icons[key] = await backends.of(p).model_icon(p, model)
    if not _icons[key]:
        return Response(status_code=404)
    body, ctype = _icons[key]
    return Response(body, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})


# A provider's symbol for the chat list (its icon_url, else e.g. the Open WebUI site's favicon), fetched through
# here: the page loads nothing from other hosts. Per run; a failed fetch is tried again after a few minutes.
_provider_icons: dict[str, tuple[str, float, tuple[bytes, str] | None]] = {}   # provider -> (source, when, picture)
ICON_MAX = 1_000_000


async def _fetch_icon(url: str) -> tuple[bytes, str] | None:
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as c:
            r = await c.get(url, headers={"Accept": "image/*"})
    except httpx.HTTPError:
        return None
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if r.status_code != 200 or not ctype.startswith("image/") or not r.content or len(r.content) > ICON_MAX:
        return None
    return r.content, ctype


@app.get("/app/provider-icon/{pid}")
async def provider_icon(pid: str):
    p = providers.get(pid)
    src = providers.icon_source(p) if p else ""
    if not src:
        return Response(status_code=404)
    hit = _provider_icons.get(pid)
    if not hit or hit[0] != src or (hit[2] is None and time.time() - hit[1] > 300):
        hit = _provider_icons[pid] = (src, time.time(), await _fetch_icon(src))
    if not hit[2]:
        return Response(status_code=404)
    body, ctype = hit[2]
    # an SVG opened on its own must not run as a page of this origin
    return Response(body, media_type=ctype, headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff",
                                                      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})


# ---- app: status, providers, models -----------------------------------------------------------
@app.get("/app/status")
async def status():
    logged = [p for p in providers.load() if providers.logged_in(p)]
    user = None
    for p in sorted(logged, key=lambda p: p.get("type") != "openwebui"):   # the university account first
        try:
            user = await backends.of(p).user(p)
        except Exception:
            user = None
        if user:
            break
    default = providers.default()
    return {"logged_in": bool(logged), "providers": providers.all_public(), "user": user,
            "default": default["id"] if default else None, "debug": trace.on(), "home": str(Path.home()),
            "sandbox": await asyncio.to_thread(_sandbox_info)}


@app.get("/app/providers")
async def provider_list():
    return {"providers": providers.all_public(), "types": backends.types()}


@app.post("/app/providers/check")
async def provider_check(req: dict):
    """Try a provider's settings before they are saved (start screen): {ok, models, base_url} or {ok: False, error}."""
    b = backends.get(str(req.get("type") or ""))
    if not b:
        raise ProxyError("Unbekannter Anbieter-Typ.", 400)
    try:
        base = providers.clean_base(req.get("base_url") or b.default_base)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not base:
        return {"ok": False, "error": "Bitte eine Basis-URL angeben."}
    p = {"type": b.type, "name": str(req.get("name") or "").strip() or "Der Server", "base_url": base,
         "api_key": str(req.get("api_key") or "").strip()}
    try:
        return await b.test(p)
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.post("/app/providers")
async def provider_add(req: dict):
    try:
        p = providers.add(req)
    except ValueError as e:
        raise ProxyError(str(e), 400) from e
    return {"provider": providers.public(p), "providers": providers.all_public()}


@app.patch("/app/providers/{pid}")
async def provider_update(pid: str, req: dict):
    try:
        p = providers.edit(pid, req)
    except ValueError as e:
        raise ProxyError(str(e), 400) from e
    if not p:
        raise ProxyError("Anbieter nicht gefunden.", 404)
    return {"provider": providers.public(p)}


@app.delete("/app/providers/{pid}")
async def provider_remove(pid: str):
    providers.remove(pid)
    return {"ok": True, "providers": providers.all_public()}


@app.post("/app/providers/{pid}/login")
async def provider_login(pid: str):
    """Log in in a Chromium window (blocks until done).  The app window logs in by itself instead
    for providers whose login is "window", and hands the result to install_session()."""
    p = _provider(pid)
    b = backends.of(p)
    if not b.login:
        raise ProxyError("Dieser Anbieter braucht keine Anmeldung, nur einen API-Schlüssel.", 400)
    if p.get("type") == "openwebui" and not (await shibboleth.info(p["base_url"]))["logins"]["website"]:
        raise ProxyError(f"{p.get('name') or pid} gibt die Anmeldung der Webseite nicht mehr an Apps weiter. "
                         "Bitte einen API-Schlüssel verwenden.", 400)
    task = _login_tasks.get(pid)
    if not task or task.done():
        task = asyncio.create_task(asyncio.to_thread(auth.interactive_login, p, b))
        _login_tasks[pid] = task
    try:
        state = await asyncio.shield(task)
    except auth.LoginRequired as e:
        return JSONResponse({"error": {"message": str(e)}}, status_code=408)
    except Exception as e:
        return JSONResponse({"error": {"message": str(e)}}, status_code=500)
    providers.set_session(pid, state)
    return {"logged_in": True, "provider": providers.public(providers.get(pid) or p)}


class KeyReq(BaseModel):
    api_key: str


@app.post("/app/providers/{pid}/key")
async def provider_key(pid: str, body: KeyReq):
    """An Open WebUI instance with a personal API key instead of a login; tried first, stored only when it works."""
    p, key = _provider(pid), body.api_key.strip()
    if p.get("type") != "openwebui":
        raise ProxyError("Nur für Open WebUI.", 400)
    if not key.isascii() or not key.isprintable() or " " in key or not key:
        raise ProxyError("Bitte den API-Schlüssel einfügen.", 400)
    try:
        await backends.of(p).check_key({**p, "api_key": key, "session": None})
    except ProxyError as e:             # 401 would mean "log in" to the page; here it is just a wrong key
        raise ProxyError(e.message, 400 if e.status == 401 else e.status) from e
    providers.set_key(pid, key)
    return {"logged_in": True, "provider": providers.public(providers.get(pid) or p)}


# ---- Shibboleth login in the app's own form (no browser) ----------------------------------------
def _shib_provider(pid: str) -> dict:
    p = _provider(pid)
    if p.get("type") != "openwebui":
        raise ProxyError("Die Hochschul-Anmeldung gibt es nur für Open WebUI.", 400)
    return p


@app.get("/app/providers/{pid}/shib")
async def shib_info(pid: str):
    """Can this provider log in through our own form, with which universities, the last choice, and which
    logins the service takes at all ("logins"; none: an API key)."""
    p = _shib_provider(pid)
    info = await shibboleth.info(p["base_url"])
    last = p.get("shib") or {}
    return {**info, "last": {**last, "entity_id": shibboleth.current(last, info["idps"])} if last else {}}


class ShibStart(BaseModel):
    entity_id: str
    username: str
    password: str


class ShibAnswer(BaseModel):
    button: str | None = None
    values: dict = {}


class ShibPrepare(BaseModel):
    entity_id: str


def _idp_cookies(p: dict, entity_id: str) -> list | None:
    """The university's session from earlier logins, reused (it may skip consent pages)."""
    keep = (p.get("session") or {}).get("shib") or {}
    return keep.get("cookies") if keep.get("entity_id") == entity_id else None


async def _closing(flow: shibboleth.Flow, step) -> tuple[shibboleth.Flow, dict]:
    """(flow, result of the step); a flow whose step fails is closed."""
    try:
        return flow, await step
    except BaseException:
        await flow.close()
        raise


async def _shib_step(pid: str, run) -> dict:
    """The outcome of a login step for the app: run gives (flow, result) and closes the flow if it fails."""
    try:
        flow, result = await run
    except shibboleth.ShibError as e:
        return JSONResponse({"error": {"message": str(e), "kind": type(e).__name__}}, status_code=400)
    except Exception as e:
        trace.log("shib", error=repr(e))
        return JSONResponse({"error": {"message": f"Anmeldung fehlgeschlagen: {e}"}}, status_code=502)
    if "ask" in result:
        _shib_flows[pid] = flow
        return {"ask": result["ask"]}
    await flow.close()
    state = result["done"]
    providers.set_session(pid, state)
    providers.update(pid, shib={"entity_id": flow.entity_id, "username": flow.username,
                                "name": shibboleth.listed_name(flow.base, flow.entity_id)})
    return {"logged_in": True, "provider": providers.public(providers.get(pid))}


async def _drop_ready(pid: str) -> None:
    if ready := _shib_ready.pop(pid, None):
        ready[2].cancel()
        await ready[1].close()


@app.post("/app/providers/{pid}/shib/prepare")
async def shib_prepare(pid: str, body: ShibPrepare):
    """While the person types: the way from the service to the university's password form (redirects
    at both ends, over a second), so that the login itself only has to send the password."""
    p = _shib_provider(pid)
    entity = body.entity_id.strip()
    ready = _shib_ready.get(pid)
    if ready and ready[0] == entity and time.time() - ready[1].started < SHIB_READY_FOR:
        return {"ok": True}
    await _drop_ready(pid)
    if entity:
        flow = shibboleth.Flow(p["base_url"], entity, idp_cookies=_idp_cookies(p, entity))
        task = asyncio.create_task(flow.start(pause_at_login=True))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())    # a failure shows at the login, not here
        _shib_ready[pid] = (entity, flow, task)
    return {"ok": True}


async def _prepared(pid: str, entity: str) -> tuple[shibboleth.Flow, dict] | None:
    """The prepared way for this university, once it has arrived; None if there is none or it failed."""
    ready = _shib_ready.pop(pid, None)
    if not ready:
        return None
    e, flow, task = ready
    if e == entity and time.time() - flow.started < SHIB_READY_FOR:
        await asyncio.wait({task})
        if not task.cancelled() and not task.exception():
            return flow, task.result()
    task.cancel()
    await flow.close()
    return None


async def _shib_login(p: dict, entity: str, username: str, password: str) -> tuple[shibboleth.Flow, dict]:
    if ready := await _prepared(p["id"], entity):
        flow, result = ready
        if "login" not in result:     # the university still knew the person, or asks something first
            flow.username, flow.password, flow.pause = username, password, False
            if "done" in result:
                result["done"]["shib"]["username"] = username
            return flow, result
        try:
            return await _closing(flow, flow.login(username, password))
        except shibboleth.BadLogin:
            raise
        except Exception as e:                  # e.g. the university's step expired after all: once more from the start
            trace.log("shib", prepared_failed=repr(e))
    flow = shibboleth.Flow(p["base_url"], entity, username, password, _idp_cookies(p, entity))
    return await _closing(flow, flow.start())


@app.post("/app/providers/{pid}/shib")
async def shib_login(pid: str, body: ShibStart):
    p = _shib_provider(pid)
    if not body.entity_id.strip() or not body.username.strip() or not body.password:
        raise ProxyError("Bitte Hochschule, Benutzername und Passwort angeben.", 400)
    if old := _shib_flows.pop(pid, None):
        await old.close()
    return await _shib_step(pid, _shib_login(p, body.entity_id.strip(), body.username.strip(), body.password))


@app.post("/app/providers/{pid}/shib/answer")
async def shib_answer(pid: str, body: ShibAnswer):
    flow = _shib_flows.pop(pid, None)
    if not flow or time.time() - flow.started > 900:
        if flow:
            await flow.close()
        raise ProxyError("Dieser Anmeldeschritt ist abgelaufen. Bitte noch einmal anmelden.", 400)
    return await _shib_step(pid, _closing(flow, flow.answer(body.button, body.values)))


@app.delete("/app/providers/{pid}/shib")
async def shib_cancel(pid: str):
    if flow := _shib_flows.pop(pid, None):
        await flow.close()
    await _drop_ready(pid)
    return {"ok": True}


@app.post("/app/providers/{pid}/logout")
async def provider_logout(pid: str):
    p = _provider(pid)
    providers.clear_session(pid)
    await asyncio.to_thread(auth.clear_profile, p)
    return {"logged_in": False, "providers": providers.all_public()}


@app.post("/app/providers/{pid}/test")
async def provider_test(pid: str):
    p = _logged_in(_provider(pid))
    try:
        return await backends.of(p).test(p)
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/app/models")
async def app_models():
    async def one(p: dict) -> dict:
        try:
            models = await _models_for(p)
        except Exception:
            models = []
        return {"id": p.get("id"), "name": p.get("name"), "type": p.get("type"),
                "logged_in": providers.logged_in(p), "history": backends.of(p).keeps_history(p), "models": models}
    return {"providers": await _each(providers.load(), one)}


@app.post("/app/login")
async def login(provider: str | None = None):
    p = providers.get(provider) if provider else (providers.default_openwebui() or providers.default())
    if not p:
        raise ProxyError("Kein Anbieter konfiguriert.", 400)
    return await provider_login(p["id"])


@app.post("/app/logout")
async def logout():
    for p in providers.load():
        providers.clear_session(p["id"])
        await asyncio.to_thread(auth.clear_profile, p)
    auth.clear_state()
    return {"logged_in": False}


def install_session(pid: str, state: dict) -> None:
    """Adopt a session captured elsewhere (the native window's own login)."""
    if not providers.set_session(pid, state):
        raise ProxyError("Anbieter nicht gefunden.", 404)


# ---- app: chats (stored locally, or in the provider's own history) ----------------------------
@app.get("/app/chats")
async def chat_list():
    out = chats.list_all()
    known = chats.chat_meta()                # their folders and projects, for the sidebar's projects
    for items in await _each(_history_providers(), lambda p: backends.of(p).chat_list(p)):
        for c in items:
            c.update({k: v for k, v in known.get(f"{c.get('provider')}/{c.get('id')}", {}).items() if k in chats.META_FIELDS})
        out += items
    out.sort(key=lambda c: c.get("updated_at") or 0, reverse=True)
    return {"chats": out[:300]}


@app.get("/app/chats/search")
async def chat_search(q: str = ""):
    hits = chats.search(q)
    if q.strip():
        for items in await _each(_history_providers(), lambda p: backends.of(p).chat_search(p, q)):
            hits += items
    hits.sort(key=lambda c: c.get("updated_at") or 0, reverse=True)
    return hits


@app.post("/app/chats")
async def chat_save(req: dict):
    try:
        rec = chats.save(req)
    except ValueError as e:
        raise ProxyError(str(e), 400) from e
    return {"id": rec["id"], "updated_at": rec["updated_at"], "chat": rec}


def _chat_candidates(provider: str | None) -> list[dict]:
    if provider:
        p = providers.get(provider)
        return [p] if p and providers.logged_in(p) and backends.of(p).keeps_history(p) else []
    return _history_providers()


@app.get("/app/chats/{cid}")
async def chat_get(cid: str, provider: str | None = None):
    if cid.startswith("local-"):
        c = chats.load(cid)
        if not c:
            raise ProxyError("Chat nicht gefunden.", 404)
        return {"id": cid, "title": c.get("title") or "Chat", "updated_at": c.get("updated_at") or 0,
                "model": c.get("model"), "provider": c.get("provider"), "source": "local", "chat": c}
    for p in _chat_candidates(provider):
        try:
            return await backends.of(p).chat_get(p, cid)
        except ProxyError:
            continue
    raise ProxyError("Chat nicht gefunden.", 404)


@app.patch("/app/chats/{cid}")
async def chat_update(cid: str, req: dict, provider: str | None = None):
    """Rename ({"title"}) or pin ({"pinned"}) a chat, local or in the provider's history."""
    fields = {}
    if "title" in req:
        fields["title"] = " ".join(str(req.get("title") or "").split())[:200]
        if not fields["title"]:
            raise ProxyError("Der Name darf nicht leer sein.", 400)
    if "pinned" in req:
        fields["pinned"] = bool(req["pinned"])
    if "project" in req:
        fields["project"] = str(req.get("project") or "") or None
    if not fields:
        raise ProxyError("Nichts zu ändern.", 400)
    if cid.startswith("local-"):
        if not chats.update(cid, **fields):
            raise ProxyError("Chat nicht gefunden.", 404)
        return {"ok": True, **fields}
    if set(fields) == {"project"} and provider and providers.get(provider):     # kept by the app, not the provider
        chats.set_meta(f"{provider}/{cid}", project=fields["project"])
        return {"ok": True, **fields}
    for p in _chat_candidates(provider):
        b = backends.of(p)
        try:
            if "project" in fields:
                chats.set_meta(f"{p['id']}/{cid}", project=fields["project"])
            if "title" in fields:
                await b.chat_rename(p, cid, fields["title"])
            if "pinned" in fields:
                await b.chat_pin(p, cid, fields["pinned"])
            return {"ok": True, **fields}
        except ProxyError:
            continue
    raise ProxyError("Chat nicht gefunden.", 404)


@app.post("/app/chats/{cid}/meta")
async def chat_meta(cid: str, req: dict, provider: str = ""):
    """Folder, connection and project of a chat kept by a provider (its chat list does not say), for the sidebar."""
    if cid.startswith("local-") or not chats.ID_RE.fullmatch(cid) or not providers.get(provider):
        raise ProxyError("Nur für Chats eines Anbieters.", 400)
    chats.set_meta(f"{provider}/{cid}", **{k: str(req.get(k) or "") or None for k in chats.META_FIELDS if k in req})
    return {"ok": True}


@app.get("/app/projects")
async def project_list():
    return {"projects": chats.projects()}


def _project_name(req: dict) -> str:
    name = " ".join(str(req.get("name") or "").split())[:120]
    if not name:
        raise ProxyError("Das Projekt braucht einen Namen.", 400)
    return name


@app.post("/app/projects")
async def project_add(req: dict):
    return {"project": chats.project_add(_project_name(req))}


@app.patch("/app/projects/{pid}")
async def project_update(pid: str, req: dict):
    if not chats.project_update(pid, _project_name(req)):
        raise ProxyError("Projekt nicht gefunden.", 404)
    return {"ok": True}


@app.delete("/app/projects/{pid}")
async def project_delete(pid: str):
    if not chats.project_delete(pid):
        raise ProxyError("Projekt nicht gefunden.", 404)
    return {"ok": True}


@app.delete("/app/chats/{cid}")
async def chat_delete(cid: str, provider: str | None = None):
    if cid.startswith("local-"):
        chats.delete(cid)
        return {"ok": True}
    for p in _chat_candidates(provider):
        try:
            await backends.of(p).chat_delete(p, cid)
            chats.set_meta(f"{p['id']}/{cid}", workdir=None, conn=None, project=None)
            return {"ok": True}
        except ProxyError:
            continue
    raise ProxyError("Chat nicht gefunden.", 404)


# ---- app: updates (git checkout) --------------------------------------------------------------
@app.get("/app/update")
async def update_status(check: bool = False):
    """Installed version and what is new upstream; check=true asks GitHub even if the last answer is recent."""
    return await updater.status(check)


@app.post("/app/update")
async def update_apply():
    try:
        return await updater.update()
    except updater.UpdateError as e:
        raise ProxyError(str(e), 409) from e


@app.post("/app/update/restart")
async def update_restart():
    """Close the window and start the new version; the answer reaches the page first."""
    if not updater.can_restart():
        raise ProxyError("Bitte die App neu starten.", 400)
    asyncio.get_running_loop().call_later(0.3, updater.request_restart)
    return {"ok": True}


# ---- app: usage -------------------------------------------------------------------------------
@app.get("/app/usage")
async def usage_report():
    return usage.report({p["id"]: p.get("name") for p in providers.load()})


@app.post("/app/usage/backfill")
async def backfill():
    """One-off: take token/cost figures from earlier Open WebUI chats (older than live capture)."""
    meta = usage.meta()
    if meta["backfilled"]:
        return {"added": 0}
    p = providers.default_openwebui()
    added = 0
    if p and providers.logged_in(p):
        added = await backends.of(p).backfill(p, meta["since"])
    meta["backfilled"] = True
    usage.save_meta(meta)
    return {"added": added}


@app.get("/app/budget")
async def budget():
    p = providers.default_openwebui()
    if not p or not providers.logged_in(p):
        return {"text": None, "at": None, "percent": None}
    return await backends.of(p).budget(p)


def _conn(conn_id: str | None) -> dict | None:
    """Saved SSH connection for an id (None = this machine)."""
    if not conn_id:
        return None
    c = remote.get(conn_id)
    if not c:
        raise tools.ToolError("unknown SSH connection (it may have been removed)")
    return c


@app.get("/app/mcp")
async def mcp_list():
    """The MCP servers (settings and state); the first look checks the sandbox, which takes a moment."""
    return {"servers": await asyncio.to_thread(mcp.public)}


@app.post("/app/mcp")
async def mcp_add(req: dict):
    try:
        return {"server": await mcp.put(None, req)}
    except ValueError as e:
        raise ProxyError(str(e), 400) from e


@app.put("/app/mcp/{sid}")
async def mcp_change(sid: str, req: dict):
    try:
        return {"server": await mcp.put(sid, req)}
    except ValueError as e:
        raise ProxyError(str(e), 400) from e


@app.delete("/app/mcp/{sid}")
async def mcp_remove(sid: str):
    try:
        await mcp.remove(sid)
    except ValueError as e:
        raise ProxyError(str(e), 400) from e
    return {"ok": True}


@app.post("/app/mcp/{sid}/connect")
async def mcp_connect(sid: str, restart: bool = False):
    """Starts the server if it is not running (anew: ``restart``); its tools for the model, and whether each call
    is asked for."""
    try:
        if restart:
            await mcp.stop(sid)
        return await mcp.tools(sid)
    except mcp.McpError as e:
        raise ProxyError(str(e), 502) from e


class McpCallReq(BaseModel):
    server: str
    tool: str
    args: dict = {}


@app.post("/app/mcp/call")
async def mcp_call(req: McpCallReq):
    t0 = time.monotonic()
    try:
        output, is_error = await mcp.call(req.server, req.tool, req.args)
    except mcp.McpError as e:
        output, is_error = f"Error: {e}", True
    trace.log("mcp", server=req.server, tool=req.tool, args=req.args, output=output, error=is_error,
              t=round(time.monotonic() - t0, 1), cap=600)
    return {"output": output, "is_error": is_error}


class ToolReq(BaseModel):
    workdir: str
    name: str
    args: dict = {}
    conn: str | None = None
    net: bool = False             # the chat allows network access for sandboxed commands
    box: bool = True              # the chat keeps commands in the sandbox (the person can switch it off)
    turn: str | None = None       # the answer it belongs to: its file changes can be undone (undo.py)


@app.post("/app/tool")
async def run_tool(req: ToolReq):
    t0 = time.monotonic()
    try:
        output, meta = await tools.run(req.workdir, req.name, req.args, _conn(req.conn), network=req.net, box=req.box,
                                       turn=req.turn)
        trace.log("tool", name=req.name, args=req.args, output=output, t=round(time.monotonic() - t0, 1), cap=600)
        return {"output": output, "is_error": False, "meta": meta}
    except tools.ToolError as e:
        trace.log("tool", name=req.name, args=req.args, error=str(e), t=round(time.monotonic() - t0, 1), cap=600)
        return {"output": f"Error: {e}", "is_error": True,
                "meta": {"undo": await asyncio.to_thread(undo.count, req.turn)} if req.turn and not req.conn else None}


class UndoReq(BaseModel):
    turn: str
    workdir: str
    redo: bool = False            # the other way: back to what the model left
    force: bool = False           # also files that have changed since


@app.get("/app/undo/{turn}")
async def undo_info(turn: str):
    try:
        found = await asyncio.to_thread(undo.info, turn)
    except undo.UndoError as e:
        raise ProxyError(str(e), 400)
    if not found:
        raise ProxyError("Zu dieser Antwort gibt es auf diesem Rechner keine Sicherung (mehr).", 404)
    return found


@app.post("/app/undo")
async def undo_restore(req: UndoReq):
    try:
        done = await asyncio.to_thread(undo.restore, req.turn, req.workdir, req.redo, req.force)
    except (undo.UndoError, OSError) as e:
        raise ProxyError(str(e), 400)
    trace.log("undo", turn=req.turn, redo=req.redo, force=req.force, **done)
    return done


MAX_ATTACHMENT = 100 * 1024 * 1024


@app.post("/app/extract")
async def extract_text(request: Request, name: str = ""):
    """Text of an attached document (PDF, Word, PowerPoint, OpenDocument) for the chat."""
    if int(request.headers.get("content-length") or 0) > MAX_ATTACHMENT:
        return JSONResponse({"error": {"message": "Die Datei ist zu groß (höchstens 100 MB)."}}, 413)
    data = await request.body()
    try:
        return await asyncio.to_thread(extract.text_of, name, data)
    except extract.Unsupported as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)


def _downloads() -> Path:
    """The desktop's downloads folder (xdg-user-dirs), else ~/Downloads, else the home folder."""
    home = Path.home()
    try:
        cfg = (Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs").read_text()
        m = re.search(r'^XDG_DOWNLOAD_DIR="(.+)"', cfg, re.M)
        if m and (d := Path(m.group(1).replace("$HOME", str(home)))).is_dir():
            return d
    except OSError:
        pass
    return home / "Downloads" if (home / "Downloads").is_dir() else home


@app.post("/app/export")
async def export(req: dict):
    """A chat as a Markdown file in the downloads folder; an existing file is never replaced."""
    name = re.sub(r"[^\w .()-]+", " ", str(req.get("name") or ""))
    name = re.sub(r"\s+", " ", name).strip(" .")[:80].strip(" .") or "Chat"
    folder = _downloads()
    for i in range(1, 1000):
        f = folder / (f"{name}.md" if i == 1 else f"{name} ({i}).md")
        try:
            with open(f, "x", encoding="utf-8") as out:
                out.write(str(req.get("text") or ""))
            return {"path": str(f)}
        except FileExistsError:
            continue
        except OSError as e:
            raise ProxyError(f"{folder}: {e.strerror or e}", 400) from e
    raise ProxyError("Zu viele Dateien mit diesem Namen.", 400)


@app.post("/app/log")
async def app_log(req: dict):
    """Debug lines from the app window: its errors and what it made of each answer."""
    trace.log("app " + str(req.get("what") or ""), data=req.get("data"))
    return {"ok": True}


_previews: dict[str, tuple[Path | str, str | None]] = {}  # unguessable id -> (working folder, SSH connection id)


@app.post("/app/preview")
async def preview_session(req: dict):
    conn_id = req.get("conn") or None
    try:
        c = _conn(conn_id)
        if c:
            await remote.fs_list(c, req.get("workdir", ""))        # fails if the folder does not exist
            root = str(req.get("workdir", ""))
        else:
            root = tools._root(req.get("workdir", ""))
    except tools.ToolError as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)
    pid = next((k for k, v in _previews.items() if v == (root, conn_id)), None) or secrets.token_urlsafe(16)
    _previews[pid] = (root, conn_id)
    return {"id": pid}


@app.get("/app/preview/{pid}/{path:path}")
async def preview(pid: str, path: str):
    """Serve files of the working folder so a previewed HTML page can load its own css/js/images."""
    entry = _previews.get(pid)
    if not entry:
        return JSONResponse({"error": {"message": "unknown preview"}}, 404)
    root, conn_id = entry
    headers = {"Content-Security-Policy": "sandbox allow-scripts allow-forms", "Cache-Control": "no-store",
               "Access-Control-Allow-Origin": "*"}
    if conn_id:                                                        # file lives on the SSH host
        try:
            data = await remote.read_bytes(_conn(conn_id), root, path)
        except tools.ToolError as e:
            return JSONResponse({"error": {"message": str(e)}}, 403 if "outside" in str(e) else 404)
        ctype = mimetypes.guess_type(path)[0] or ("text/html" if data.lstrip()[:1] == b"<" else "application/octet-stream")
        return Response(data, media_type=ctype, headers=headers)
    try:
        f = tools._path(root, path or ".")
    except tools.ToolError:
        return JSONResponse({"error": {"message": "outside working folder"}}, 403)
    if f.is_dir():
        f = f / "index.html"
    if not f.is_file():
        return JSONResponse({"error": {"message": "not found"}}, 404)
    # CSP sandbox keeps the page in an opaque origin even if it is opened as a top-level document
    return FileResponse(f, headers=headers)  # preview pages may fetch() their own files


def _winsize(fd: int, rows: int, cols: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(rows, 1), max(cols, 1), 0, 0))


@app.websocket("/app/term")
async def terminal(ws: WebSocket, workdir: str = "", cols: int = 80, rows: int = 24, conn: str = ""):
    """Interactive shell on a PTY. This is arbitrary code execution as the user, so the
    WebSocket handshake must come from our own page: browsers send Origin on every WebSocket
    and the HTTP middleware does not cover them."""
    origin = ws.headers.get("origin", "")
    if ws.headers.get("host") not in _ok_hosts() or origin.split("//", 1)[-1] not in _ok_hosts():
        await ws.close(code=1008)
        return
    try:
        c = _conn(conn)
    except tools.ToolError:
        await ws.close(code=1008)
        return
    await ws.accept()
    if c:                                  # shell on the SSH host (ssh -tt inside the PTY)
        shell, cwd = remote.terminal_argv(c, workdir), Path.home()
    else:
        shell = [os.environ.get("SHELL") or "/bin/bash"]
        cwd = Path(workdir).expanduser() if workdir else Path.home()
        if not cwd.is_dir():
            cwd = Path.home()
    master, slave = os.openpty()
    _winsize(master, rows, cols)
    proc = subprocess.Popen(
        shell, stdin=slave, stdout=slave, stderr=slave, cwd=cwd,
        env={**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}, close_fds=True,
        start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))  # make the PTY its controlling terminal
    os.close(slave)
    loop = asyncio.get_running_loop()
    out: asyncio.Queue[bytes] = asyncio.Queue()

    def readable():
        try:
            data = os.read(master, 65536)
        except OSError:
            data = b""
        out.put_nowait(data)
        if not data:
            loop.remove_reader(master)

    loop.add_reader(master, readable)

    async def to_client():
        while data := await out.get():
            await ws.send_bytes(data)

    async def from_client():
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes"):
                os.write(master, msg["bytes"])
            elif msg.get("text"):
                size = json.loads(msg["text"]).get("resize")
                if size:
                    _winsize(master, size[1], size[0])

    tasks = [asyncio.create_task(to_client()), asyncio.create_task(from_client())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        try:
            loop.remove_reader(master)
        except Exception:
            pass
        for sig in (signal.SIGHUP, signal.SIGKILL):   # polite first, then force
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                break
            try:
                await asyncio.wait_for(asyncio.to_thread(proc.wait), 2)
                break
            except asyncio.TimeoutError:
                continue
        os.close(master)
        try:
            await ws.close()
        except Exception:
            pass


@app.get("/app/file")
async def file(workdir: str, path: str, conn: str = ""):
    try:
        c = _conn(conn)
        if c:
            return {"content": await remote.read_raw(c, workdir, path)}
        return {"content": await asyncio.to_thread(tools.read_raw, workdir, path)}
    except (tools.ToolError, OSError) as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)


@app.get("/app/ls")
async def ls(workdir: str, path: str = ".", conn: str = ""):
    try:
        c = _conn(conn)
        if c:
            return {"entries": await remote.ls_entries(c, workdir, path)}
        return {"entries": await asyncio.to_thread(tools.ls, workdir, path)}
    except (tools.ToolError, OSError) as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)


@app.get("/app/fs")
async def fs(path: str = "", conn: str = ""):
    """Directory listing for the folder picker."""
    try:
        c = _conn(conn)
        if c:
            return await remote.fs_list(c, path)
    except tools.ToolError as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)
    p = Path(path or "~").expanduser().resolve()
    try:
        dirs = sorted((d.name for d in p.iterdir() if d.is_dir() and not d.name.startswith(".")), key=str.lower)
    except OSError as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None, "dirs": dirs}


@app.post("/app/fs/mkdir")
async def fs_mkdir(req: dict):
    """New folder in the folder picker's current directory."""
    name = str(req.get("name") or "").strip()
    if not name or "/" in name or "\0" in name or name in (".", ".."):
        return JSONResponse({"error": {"message": "Ungültiger Ordnername."}}, 400)
    try:
        c = _conn(req.get("conn") or None)
        if c:
            return await remote.mkdir(c, str(req.get("path") or ""), name)
    except tools.ToolError as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)
    target = Path(str(req.get("path") or "~")).expanduser().resolve() / name
    try:
        target.mkdir()
    except FileExistsError:
        return JSONResponse({"error": {"message": f"„{name}“ gibt es hier schon."}}, 400)
    except OSError as e:
        return JSONResponse({"error": {"message": e.strerror or str(e)}}, 400)
    return {"path": str(target)}


@app.get("/app/ssh")
async def ssh_list():
    return {"connections": remote.load()}


@app.post("/app/ssh")
async def ssh_add(req: dict):
    try:
        return remote.add(req)
    except tools.ToolError as e:
        return JSONResponse({"error": {"message": str(e)}}, 400)


@app.delete("/app/ssh/{conn_id}")
async def ssh_remove(conn_id: str):
    remote.remove(conn_id)
    return {"ok": True}


@app.post("/app/ssh/test")
async def ssh_test(req: dict):
    """Try a connection (not saved): who/where/what, and which tools the host lacks."""
    try:
        return await remote.test(req)
    except tools.ToolError as e:
        return {"ok": False, "error": str(e)}


app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="ui")
