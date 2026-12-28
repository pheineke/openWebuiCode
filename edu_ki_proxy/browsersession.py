"""Open WebUI browser sessions (0.14.2+): cookies instead of a bearer token.

Since 0.14.2 the website signs in as a browser and keeps a short-lived access token in an
HTTP-only ``token`` cookie plus a rotating ``refresh_token`` cookie.  Instances with
``ENABLE_BEARER_SESSIONS=false`` (EDU-KI-RLP) accept only sessions of that kind, so the app
mimics the website's requests: browser headers, cookie-only credentials, and the browser
refresh endpoint when the access token expires.  With browser session binding enabled the
first refresh registers an ECDSA P-256 key and later refreshes sign the server's challenge.
"""
import base64
import hashlib
import json
import uuid
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urlparse

import httpx

from . import trace


class BrowserRefreshError(Exception):
    """The browser session could not be refreshed."""


def browser_headers(base_url: str, json_body: bool = False) -> dict:
    """Headers the Open WebUI website sends with its own fetch() calls."""
    p = urlparse(base_url)
    origin = f"{p.scheme}://{p.netloc}"
    headers = {
        "Origin": origin,
        "Referer": origin + "/",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "X-WebUI-Client": "browser",
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def cookie_header(cookies: list[dict]) -> str:
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies or [] if c.get("name"))


def cookie_value(cookies: list[dict], name: str) -> str:
    return next((c.get("value", "") for c in cookies or [] if c.get("name") == name), "")


def _host_match(host: str, domain: str) -> bool:
    d = (domain or "").lstrip(".")
    return not d or host == d or host.endswith("." + d)


def merge_cookies(cookies: list[dict], resp: httpx.Response, host: str) -> list[dict]:
    """Apply a response's Set-Cookie headers to the stored cookie list."""
    out = [dict(c) for c in cookies or []]
    for raw in resp.headers.get_list("set-cookie"):
        parsed = SimpleCookie()
        try:
            parsed.load(raw)
        except CookieError:
            continue
        for name, morsel in parsed.items():
            path = morsel["path"] or "/"
            domain = morsel["domain"] or host
            matches = [i for i, c in enumerate(out)
                       if c.get("name") == name and (c.get("path") or "/") == path
                       and _host_match(host, c.get("domain") or domain)]
            max_age = (morsel["max-age"] or "").strip()
            try:
                expired = max_age != "" and int(max_age) <= 0
            except ValueError:
                expired = False
            if not expired and not morsel.value and (max_age or morsel["expires"]):
                expired = True
            if expired:
                out = [c for i, c in enumerate(out) if i not in matches]
                continue
            rec = {"name": name, "value": morsel.value, "domain": domain, "path": path}
            if morsel["secure"]:
                rec["secure"] = True
            if max_age and max_age.lstrip("-").isdigit():
                rec["max_age"] = int(max_age)
            if matches:
                out[matches[0]] = rec
                out = [c for i, c in enumerate(out) if i == matches[0] or i not in matches[1:]]
            else:
                out.append(rec)
    return out


def _sign_challenge(detail: dict, key_pem: str | None) -> tuple[str, dict]:
    """(key PEM, proof) for the server's browser-binding challenge."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    except ImportError as e:     # only needed when the instance binds browser sessions
        raise BrowserRefreshError("cryptography fehlt (siehe requirements.txt).") from e
    register = bool(detail.get("register"))
    if key_pem:
        key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    elif register:
        key = ec.generate_private_key(ec.SECP256R1())
        key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()).decode()
    else:
        raise BrowserRefreshError("Browser-Schlüssel fehlt.")
    challenge = str(detail.get("challenge") or "")
    issued_at = int(detail.get("issued_at") or 0)
    der = key.sign(challenge.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    proof = {
        "issued_at": issued_at,
        "signature": base64.b64encode(r.to_bytes(32, "big") + s.to_bytes(32, "big")).decode(),
    }
    if register:
        point = key.public_key().public_bytes(serialization.Encoding.X962,
                                              serialization.PublicFormat.UncompressedPoint)
        proof["public_key"] = base64.b64encode(point).decode()
    return key_pem, proof


async def refresh_browser(base_url: str, cookies: list[dict], key_pem: str | None = None) -> dict:
    """Rotate the browser session cookies; returns {"cookies", "key", "expires_at"}."""
    base = base_url.rstrip("/")
    host = urlparse(base).hostname or ""
    request_id = str(uuid.uuid4())

    headers = {**browser_headers(base, True), "Cookie": cookie_header(cookies),
               "Accept": "application/json", "Accept-Encoding": "identity"}

    async def post(body: dict) -> httpx.Response:
        return await client.post(f"{base}/api/v1/auths/sessions/refresh/browser",
                                 headers=headers, content=json.dumps(body).encode())

    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=15), follow_redirects=False) as client:
        resp = await post({"request_id": request_id})
        trace.log("browser refresh", host=host, status=resp.status_code)
        if resp.status_code == 428:
            try:
                detail = resp.json().get("detail")
            except (ValueError, AttributeError):
                detail = None
            if not isinstance(detail, dict) or not detail.get("challenge"):
                raise BrowserRefreshError("Unerwartete Antwort beim Auffrischen der Sitzung.")
            key_pem, proof = _sign_challenge(detail, key_pem)
            resp = await post({"request_id": request_id, "proof": proof})
            trace.log("browser refresh", host=host, status=resp.status_code, proof=True)
        if resp.status_code != 200:
            try:
                d = resp.json().get("detail")
                why = d if isinstance(d, str) else ""
            except (ValueError, AttributeError):
                why = ""
            raise BrowserRefreshError(why or f"HTTP {resp.status_code}")
        updated = merge_cookies(cookies, resp, host)
        if not cookie_value(updated, "token"):
            raise BrowserRefreshError("Die Auffrischung hat kein Sitzungs-Cookie geliefert.")
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {}
        return {"cookies": updated, "key": key_pem, "expires_at": data.get("expires_at")}
