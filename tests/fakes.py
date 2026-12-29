"""Stand-ins for what the app talks to, on 127.0.0.1: an OpenAI-compatible server (/v1) and an Open WebUI (/api).

The Open WebUI copies the habits of 0.14 that broke the app once: it takes cookie sessions only, refuses requests
whose Origin/Sec-Fetch-Site do not fit (after a front proxy has joined repeated headers, as Apache does), merges a
saved history into its own, and has a call of its own for deleting a message.

The model does what the last question says, one line at a time: "RUN <command>", "WRITE <file>=<text>", "READ <file>",
"LS"; "SLEEP <s>" (before answering), "LONG <characters>", "FAIL".  Else it repeats the question and how many it knows.
"""
import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "session-token"
MODELS = [{"id": "plain"}, {"id": "small", "max_model_len": 9000}, {"id": "secretive"}]
SECRET_LIMIT = 7000         # "secretive" does not list its limit, only names it when it is passed


def text_of(content) -> str:
    return content if isinstance(content, str) else "".join(p.get("text", "") for p in content or [])


class Services(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.requests: list[dict] = []      # chat completions asked for
        self.saves: list[dict] = []         # headers of what was written to Open WebUI
        self.chats: dict[str, dict] = {}
        self.knows_delete = True            # False: an Open WebUI without the call for deleting a message
        self.broken = False                 # writing to Open WebUI fails
        self.slow_new = 0.0                 # seconds a new chat takes
        self.verdict = {"safe": True, "reason": "Liest nur."}      # of the safety check; a str is sent as it is
        self.verdict_delay = 0.0
        self.lock = threading.Lock()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def reset(self) -> None:
        self.requests.clear()
        self.saves.clear()
        self.knows_delete, self.broken, self.slow_new = True, False, 0.0
        self.verdict, self.verdict_delay = {"safe": True, "reason": "Liest nur."}, 0.0

    def questions(self) -> list[dict]:
        """The requests of answers: without titles, summaries and safety checks."""
        return [r for r in self.requests if r["kind"] == "answer"]

    def of_kind(self, kind: str) -> list[dict]:
        return [r for r in self.requests if r["kind"] == kind]


class Handler(BaseHTTPRequestHandler):
    server: Services
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, status: int, data) -> None:
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return json.loads(raw) if raw else {}

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")

    def route(self, method: str) -> None:
        path, data = self.path.split("?")[0], self.body()
        if path.startswith("/v1/"):
            if path == "/v1/models":
                return self.reply(200, {"data": MODELS})
            if path == "/v1/chat/completions":
                return self.complete(data)
        elif path.startswith("/api/"):
            return self.open_webui(method, path[5:].rstrip("/"), data)
        self.reply(404, {"detail": "Not Found"})

    # ---- the model ----------------------------------------------------------------------------
    def complete(self, d: dict) -> None:
        msgs, size = d["messages"], len(json.dumps(d))
        system = text_of(msgs[0]["content"]) if msgs[0]["role"] == "system" else ""
        kind = ("title" if "Write a short title" in system else "summary" if "You sum up the earlier part" in system
                else "check" if "You are a safety check" in system else "answer")
        self.server.requests.append({"kind": kind, "model": d["model"], "tokens": size // 3, "messages": msgs,
                                     "tools": [t["function"]["name"] for t in d.get("tools") or []]})
        if d["model"] == "secretive" and size // 3 > SECRET_LIMIT:
            return self.reply(400, {"error": {"message": f"This model's maximum context length is {SECRET_LIMIT} tokens. "
                                                         f"However, your messages resulted in {size // 3} tokens."}})
        if kind == "check":
            time.sleep(self.server.verdict_delay)
            v = self.server.verdict
            return self.stream({"content": v if isinstance(v, str) else json.dumps(v)})
        if kind == "title":
            answer = {"content": "Ein Titel"}
            return self.stream(answer) if d.get("stream") else self.reply(
                200, {"choices": [{"index": 0, "message": {"role": "assistant", **answer}, "finish_reason": "stop"}]})
        if kind == "summary":
            return self.stream({"content": "KURZFASSUNG"})
        asked = [text_of(m["content"]) for m in msgs if m["role"] == "user"]
        done = 0
        for m in reversed(msgs):
            if m["role"] == "user":
                break
            done += m["role"] == "tool"
        if m := re.search(r"SLEEP ([\d.]+)", asked[-1]):
            time.sleep(float(m.group(1)) if not done else 0)
        if "FAIL" in asked[-1]:
            return self.reply(500, {"error": {"message": "kaputt"}})
        steps = re.findall(r"^(RUN|WRITE|READ|LS) ?(.*)$", asked[-1], re.M)
        if done < len(steps):
            verb, arg = steps[done]
            name, args = {"RUN": ("bash", {"command": arg}), "READ": ("read_file", {"path": arg}), "LS": ("list_dir", {"path": "."}),
                          "WRITE": ("write_file", {"path": arg.partition("=")[0], "content": arg.partition("=")[2]})}[verb]
            return self.stream({"content": "MODELLTEXT", "tool_calls": [{"index": 0, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                                                                       "function": {"name": name, "arguments": json.dumps(args)}}]})
        if m := re.search(r"LONG (\d+)", asked[-1]):
            return self.stream({"content": "Lorem " * (int(m.group(1)) // 6)})
        self.stream({"content": f"Antwort auf „{asked[-1][-60:]}“, ich kenne {len(asked)}"})

    def stream(self, delta: dict) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            for x in ({"index": 0, "delta": delta}, {"index": 0, "delta": {}, "finish_reason": "stop"}):
                self.wfile.write(f"data: {json.dumps({'choices': [x]})}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
        except OSError:
            pass                            # the app stopped listening

    # ---- Open WebUI ---------------------------------------------------------------------------
    def header(self, name: str) -> str | None:
        return ", ".join(self.headers.get_all(name) or []) or None

    def open_webui(self, method: str, path: str, data: dict) -> None:
        s = self.server
        if path == "config":
            return self.reply(200, {"version": "0.14.3", "features": {"auth": True}})
        if f"token={TOKEN}" not in (self.header("Cookie") or "") or self.header("Authorization"):
            return self.reply(401, {"detail": "401 Unauthorized"})
        if method != "GET":
            site, origin = self.header("Sec-Fetch-Site"), self.header("Origin")
            if site != "same-origin" and (site or origin != s.url):
                return self.reply(403, {"detail": "Invalid request origin."})
        if path == "models":
            return self.reply(200, {"data": [{"id": "web", "name": "Web"}, {"id": "web-small", "name": "Klein", "max_input_tokens": 9000}]})
        if path == "chat/completions":
            return self.complete(data)
        if path == "v1/auths":
            return self.reply(200, {"name": "Test Person", "email": "test@example.org"})
        if not path.startswith("v1/chats"):
            return self.reply(404, {"detail": "Not Found"})
        if method != "GET":
            s.saves.append({"path": path, "method": method, "origin": self.header("Origin"), "site": self.header("Sec-Fetch-Site")})
            if s.broken:
                return self.reply(500, {"detail": "kaputt"})
        parts = path.split("/")[2:]
        with s.lock:
            if not parts or parts == ["pinned"]:
                first = "page=2" not in self.path and not parts
                return self.reply(200, [self.public(c, False) for c in sorted(s.chats.values(), key=lambda c: -c["updated_at"])] if first else [])
            if parts == ["new"]:
                cid = str(uuid.uuid4())
                s.chats[cid] = {"id": cid, "updated_at": int(time.time()), "chat": {**data["chat"], "history": self.merge({}, data["chat"]["history"])}}
                answer = self.public(s.chats[cid])
        if parts == ["new"]:
            time.sleep(s.slow_new)
            return self.reply(200, answer)
        with s.lock:
            c = s.chats.get(parts[0])
            if not c:
                return self.reply(401, {"detail": "not found"})
            if len(parts) == 1 and method == "POST":
                h = self.merge(c["chat"]["history"], data["chat"].get("history") or {})
                c["chat"] = {**c["chat"], **data["chat"], "history": h}
                c["updated_at"] = int(time.time())
            elif len(parts) == 1 and method == "DELETE":
                del s.chats[parts[0]]
                return self.reply(200, True)
            elif len(parts) == 3 and parts[1] == "messages" and method == "DELETE":
                if not s.knows_delete:
                    return self.reply(405, {"detail": "Method Not Allowed"})
                self.drop(c["chat"]["history"], parts[2])
            elif len(parts) == 2 and parts[1] == "pinned":
                return self.reply(200, {"pinned": False})
            elif method != "GET":
                return self.reply(404, {"detail": "Not Found"})
            answer = self.public(c)
        self.reply(200, answer)

    @staticmethod
    def public(c: dict, whole: bool = True) -> dict:
        out = {"id": c["id"], "title": c["chat"].get("title") or "Chat", "updated_at": c["updated_at"]}
        return json.loads(json.dumps({**out, "chat": c["chat"]} if whole else out))

    @staticmethod
    def merge(old: dict, new: dict) -> dict:
        """Open WebUI 0.14: messages missing from a saved history stay (Chats.merge_history)."""
        msgs = {k: {**m, "childrenIds": []} for k, m in {**(old.get("messages") or {}), **(new.get("messages") or {})}.items()}
        for k, m in msgs.items():
            if m.get("parentId") in msgs:
                msgs[m["parentId"]]["childrenIds"].append(k)
        cur = new.get("currentId")
        return {"messages": msgs, "currentId": cur if cur in msgs else None}

    @staticmethod
    def drop(h: dict, mid: str) -> None:
        """The message and its answers go, what follows them moves up (Chats.delete_message_from_history)."""
        msgs = h["messages"]
        if not (m := msgs.get(mid)):
            return
        kids = [k for k in m["childrenIds"] if k in msgs]
        grand = [g for k in kids for g in msgs[k]["childrenIds"]]
        for g in grand:
            msgs[g]["parentId"] = m.get("parentId")
        if m.get("parentId") in msgs:
            p = msgs[m["parentId"]]
            p["childrenIds"] = [k for k in p["childrenIds"] if k != mid] + grand
        for k in (mid, *kids):
            msgs.pop(k, None)
        h["currentId"] = m.get("parentId") if m.get("parentId") in msgs else None
