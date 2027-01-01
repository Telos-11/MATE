"""Standalone local app server. Python 3.11+, no packages needed."""

import json
import re
import sqlite3
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def connect():
    db = sqlite3.connect(ROOT / "records.sqlite3", timeout=10)
    db.execute(
        "CREATE TABLE IF NOT EXISTS records(id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)"
    )
    return db


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, value, html=False):
        data = value if html else json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        self.send_header(
            "Content-Type", "text/html;charset=utf-8" if html else "application/json"
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def handle_app(self):
        host = f"127.0.0.1:{self.server.server_port}"
        verb = self.command
        if self.headers.get("Host") != host or (
            verb != "GET" and self.headers.get("Origin") != "http://" + host
        ):
            self.close_connection = True
            self.reply(403, {})
            # On Windows closing a socket with unread data can discard the 403.
            # Discard only a bounded body after replying, without parsing it.
            try:
                size = int(self.headers.get("Content-Length", 0))
                if 0 < size <= 65536:
                    self.connection.settimeout(0.3)
                    self.rfile.read(size)
            except (ValueError, OSError):
                pass
            return
        path = self.path.split("?")[0]
        if verb == "GET" and path in ("/", "/index.html"):
            return self.reply(200, (ROOT / "index.html").read_bytes(), True)
        match = re.fullmatch(r"/api/records(?:/([1-9][0-9]{0,17}))?", path)
        if not match:
            return self.reply(404, {})
        key = int(match[1]) if match[1] else None
        if (verb in ("GET", "POST")) != (key is None):
            return self.reply(405, {})
        try:
            with closing(connect()) as db, db:
                if verb == "GET":
                    return self.reply(
                        200,
                        [
                            dict(json.loads(d), id=i)
                            for i, d in db.execute(
                                "SELECT id,data FROM records ORDER BY id"
                            )
                        ],
                    )
                if verb in ("PATCH", "POST"):
                    size = int(self.headers.get("Content-Length", 0))
                    if (
                        not 0 < size <= 65536
                        or self.headers.get_content_type() != "application/json"
                    ):
                        return self.reply(400, {})
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict):
                        return self.reply(400, {})
                    body.pop("id", None)
                db.execute("BEGIN IMMEDIATE")
                if key:
                    row = db.execute(
                        "SELECT data FROM records WHERE id=?", (key,)
                    ).fetchone()
                    if not row:
                        return self.reply(404, {})
                    if verb == "DELETE":
                        db.execute("DELETE FROM records WHERE id=?", (key,))
                        db.commit()
                        return self.reply(200, {"id": key})
                    body = {**json.loads(row[0]), **body}
                    db.execute(
                        "UPDATE records SET data=? WHERE id=?",
                        (json.dumps(body, allow_nan=False), key),
                    )
                else:
                    key = db.execute(
                        "INSERT INTO records(data) VALUES(?)",
                        (json.dumps(body, allow_nan=False),),
                    ).lastrowid
                db.commit()
                return self.reply(201 if verb == "POST" else 200, dict(body, id=key))
        except (ValueError, RecursionError):
            return self.reply(400, {})
        except sqlite3.Error:
            return self.reply(503, {"error": "Storage unavailable"})

    do_GET = do_POST = do_PATCH = do_DELETE = handle_app


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, flush=True)
        webbrowser.open(url)
        server.serve_forever()
