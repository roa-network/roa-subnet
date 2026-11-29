"""The local, read-only Gazette of the demo (docs/14, step 7).

A small standard-library server, so that the package's base dependencies are enough.

- It listens on 127.0.0.1 only (rule S8). It holds no key and needs no login.
- It answers GET, HEAD and OPTIONS. Every other method gets 405.
- The JSON routes are those of the public interface. They come from roa.api.routes,
  the same functions the FastAPI service calls, so a route cannot mean one thing on
  the Republic's server and another in the demo.
- The pages are plain HTML made on the server. They carry no script, and the
  Content-Security-Policy forbids scripts. The banner is a fixed part of every page,
  the "not found" page included: nothing on a page can close it or hide it.

This is not the dashboard of the Dashboard Specification (19), which is not built.
It is the smallest honest view of the published record.

How the Gazette stops. It watches the demo's run.json. When that file is gone, or
names another instance, the server shuts itself down. "roa down" therefore stops the
Gazette by removing one file in the data directory: no signal is sent to any process.
"""

from __future__ import annotations

import html
import http.client
import http.server
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from importlib import resources
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import parse_qsl, urlsplit

from roa.api import routes
from roa.api.store import PublishStore
from roa.cli.errors import Missing, Stop

LOOPBACK = "127.0.0.1"
INSTANCE_HEADER = "X-ROA-Demo"
BANNER_HEADER = "X-ROA-Banner"
DEFAULT_BANNER = "DEMO. No real value. This is not the public network."
STYLE_PATH = "/static/gazette.css"
MAX_PATH_CHARS = 2048

PAGE_CSP = "default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
JSON_CSP = "default-src 'none'; frame-ancestors 'none'"
COMMON_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
READ_METHODS = "GET, HEAD, OPTIONS"

HTML = "text/html; charset=utf-8"
JSON = "application/json"
CSS = "text/css; charset=utf-8"

SHOWS = (
    ("The daily cycle: evidence, hash, scores, seats, ladder, weights", "Real time: the clock is compressed"),
    ("That anyone can rebuild the ranking and get the same hash", "Real customers, real prices, real value"),
    ("A key that can send weights and nothing else", "Strangers trying to break the rules"),
    ("The Oath as a record on a chain", "AI judges"),
    ("The public record: this Gazette and its JSON routes", "Votes, the Treasury, buybacks"),
)


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _table(headers: tuple[str, ...], rows: list[tuple[Any, ...]]) -> str:
    head = "".join(f"<th>{esc(name)}</th>" for name in headers)
    body = "".join("<tr>" + "".join(f"<td>{esc(cell)}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _yes(value: Any) -> str:
    return "yes" if value is True else "no" if value is False else "not checked"


class Gazette:
    """The answers: pages and JSON. No socket here, so every page can be tested directly."""

    def __init__(self, publish_dir: str | os.PathLike[str]) -> None:
        self.store = PublishStore(publish_dir)

    # -- reading the published record ---------------------------------------------

    def _data(self, path: str, query: Optional[Mapping[str, str]] = None) -> Optional[dict[str, Any]]:
        status, body = routes.answer(self.store, path, dict(query or {}))
        if status != 200 or not isinstance(body, dict) or not isinstance(body.get("data"), dict):
            return None
        return body["data"]

    def banner(self) -> str:
        meta = self._data("/v1/meta")
        text = meta.get("banner") if meta else None
        return text if isinstance(text, str) and text.strip() else DEFAULT_BANNER

    def days(self) -> list[str]:
        data = self._data("/v1/days")
        return list(data.get("days") or []) if data else []

    def page_paths(self) -> list[str]:
        """Every page of the local Gazette."""
        return ["/", "/days", *[f"/days/{day}" for day in self.days()], "/citizens", "/verify", "/about"]

    # -- pages --------------------------------------------------------------------

    def _page(self, title: str, body: str) -> bytes:
        banner = esc(self.banner())
        links = " ".join(f'<a href="{esc(path)}">{esc(name)}</a>' for path, name in (("/", "Gazette"), ("/days", "Days"), ("/citizens", "Citizens"), ("/verify", "Check it"), ("/about", "About")))
        return (
            '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            f"<title>{esc(title)} - ROA demo</title>"
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<link rel="stylesheet" href="{STYLE_PATH}"></head><body>'
            f'<div class="banner" role="alert">{banner}</div>'
            f"<nav>{links}</nav><main>{body}</main>"
            f'<footer>ROA demo on this machine. Read-only. No key, no login. {banner}</footer>'
            "</body></html>\n"
        ).encode("utf-8")

    def _day_body(self, day: Optional[str]) -> Optional[str]:
        query = {"day": day} if day else {}
        weights = self._data("/v1/weights", query)
        if weights is None:
            return None
        shown = weights.get("day")
        ranking = weights.get("ranking") or []
        seats = [row for row in ranking if row.get("seat") is not None]
        ladder = [row for row in ranking if row.get("seat") is None]
        parts = [
            f"<h2>The seats on {esc(shown)}</h2>",
            f"<p>{esc(weights.get('seats'))} of 12 seats are taken. The owner's UID {esc(weights.get('owner_uid'))} carries {esc(weights.get('owner_units'))} units for empty seats.</p>",
            _table(("Seat", "Rank", "UID", "Hotkey", "Q", "Share", "Units"), [(row.get("seat"), row.get("rank"), row.get("uid"), row.get("hotkey"), row.get("q"), row.get("share"), row.get("units")) for row in seats]),
            "<h2>The rank ladder</h2>",
            "<p>Citizens outside the seats. The lowest-ranked citizen carries the smallest entry.</p>",
            _table(("Rank", "UID", "Hotkey", "Q", "Eligible for a seat", "Units"), [(row.get("rank"), row.get("uid"), row.get("hotkey"), row.get("q"), _yes(row.get("eligible")), row.get("units")) for row in ladder]),
            "<h2>The record of the day</h2>",
            _table(
                ("What", "Value"),
                [
                    ("Status", weights.get("status")),
                    ("Weight vector, SHA-256", weights.get("vector_sha256")),
                    ("Evidence file, SHA-256", weights.get("evidence_sha256")),
                    ("Written on the chain by", weights.get("anchor_address")),
                    ("At block", weights.get("anchor_block")),
                    ("Head of the anchor chain", weights.get("anchor_head")),
                ],
            ),
            "<h2>Checks anyone can repeat on the vector</h2>",
            _table(("Check", "Passed"), [(name, _yes(value)) for name, value in sorted((weights.get("checks") or {}).items())]),
        ]
        scores = self._data("/v1/scores", {"day": shown} if isinstance(shown, str) else {})
        if scores is not None:
            parts += [
                "<h2>Scores</h2>",
                _table(("Hotkey", "V", "C", "D", "S", "Factor", "Q"), [(row.get("hotkey"), row.get("v"), row.get("c"), row.get("d"), row.get("s"), row.get("factor"), row.get("q")) for row in scores.get("scores") or []]),
                "<ul>" + "".join(f"<li>{esc(key)}: {esc(text)}</li>" for key, text in sorted((scores.get("legend") or {}).items())) + "</ul>",
            ]
        if isinstance(shown, str):
            parts.append(f'<p>The same as data: <a href="/v1/weights?day={esc(shown)}">weights</a>, <a href="/v1/scores?day={esc(shown)}">scores</a>, <a href="/v1/evidence?day={esc(shown)}">the evidence file</a>.</p>')
        return "".join(parts)

    def _home(self) -> bytes:
        meta = self._data("/v1/meta") or {}
        days = self.days()
        body = "<h1>The Gazette of the demo Republic</h1>"
        body += f"<p>Subnet {esc(meta.get('netuid'))} on {esc(meta.get('network'))}. Block-0 hash {esc(meta.get('genesis_hash'))}. {len(days)} demo day(s) published.</p>"
        latest = self._day_body(None)
        body += latest if latest is not None else "<p>No day is published yet.</p>"
        return self._page("Gazette", body)

    def _days_page(self) -> bytes:
        items = "".join(f'<li><a href="/days/{esc(day)}">{esc(day)}</a></li>' for day in reversed(self.days()))
        return self._page("Days", "<h1>Demo days</h1>" + (f"<ul>{items}</ul>" if items else "<p>No day is published yet.</p>"))

    def _citizens_page(self) -> bytes:
        data = self._data("/v1/citizens") or {}
        rows = [(row.get("citizen_number"), row.get("uid"), row.get("hotkey"), row.get("operator_pseudonym"), _yes(row.get("founder_run")), _yes(row.get("has_vote")), row.get("oath_block")) for row in data.get("citizens") or []]
        body = "<h1>The demo Registry</h1><p>Every citizen here is run by you. On the public network the Republic would start the same way, founder-run, and would say so.</p>"
        body += _table(("Number", "UID", "Hotkey", "Operator", "Founder-run", "Has the vote", "Oath at block"), rows)
        body += '<p>The same as data: <a href="/v1/citizens">citizens</a>.</p>'
        return self._page("Citizens", body)

    def _verify_page(self) -> bytes:
        body = (
            "<h1>Check it yourself</h1>"
            "<p>In a terminal, in the folder where you started the demo, type <code>roa verify</code>. "
            "Your machine reads each day's evidence file, checks every signature again, runs every program check again, "
            "computes scores, ranking and weight vector, and compares the result with what is published here. "
            "If one byte of an evidence file was changed, it says which day and exits with code 4.</p>"
            "<h2>The read routes</h2><ul>"
            + "".join(f'<li><a href="{esc(path)}">{esc(path)}</a></li>' if "{" not in path else f"<li>{esc(path)}</li>" for path in routes.ROUTE_PATHS)
            + "</ul>"
        )
        return self._page("Check it", body)

    def _about_page(self) -> bytes:
        body = "<h1>What this demo shows, and what it does not</h1>" + _table(("It shows", "It does not show"), list(SHOWS))
        body += "<p>No wallet was made or read. The public network was not contacted. No AI model was called. Nothing here has any value.</p>"
        return self._page("About", body)

    def _not_found(self) -> bytes:
        return self._page("Not found", "<h1>Not found</h1><p>There is no such page in the local Gazette.</p>")

    # -- one answer ----------------------------------------------------------------

    def respond(self, path: str, query: Mapping[str, str]) -> tuple[int, str, bytes]:
        """Status, content type and body for a GET of 'path'."""
        if len(path) > MAX_PATH_CHARS:
            return 404, HTML, self._not_found()
        if path == STYLE_PATH:
            try:
                return 200, CSS, resources.files("roa.cli").joinpath("static/gazette.css").read_bytes()
            except (FileNotFoundError, OSError):
                return 404, CSS, b""
        if path == "/health" or path.startswith("/v1/"):
            status, body = routes.answer(self.store, path, dict(query))
            return status, JSON, json.dumps(body, ensure_ascii=False).encode("utf-8")
        if path == "/":
            return 200, HTML, self._home()
        if path == "/days":
            return 200, HTML, self._days_page()
        if path.startswith("/days/"):
            day = path[len("/days/"):]
            body = self._day_body(day) if day in self.days() else None
            if body is not None:
                return 200, HTML, self._page(f"Day {day}", f"<h1>Demo day {esc(day)}</h1>" + body)
            return 404, HTML, self._not_found()
        if path == "/citizens":
            return 200, HTML, self._citizens_page()
        if path == "/verify":
            return 200, HTML, self._verify_page()
        if path == "/about":
            return 200, HTML, self._about_page()
        return 404, HTML, self._not_found()


# -- the server ------------------------------------------------------------------------


class _Handler(http.server.BaseHTTPRequestHandler):
    server_version = "roa-demo-gazette"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the base class's name
        return None  # no access log: the terminal shows the demo's own lines only

    def _send(self, status: int, content_type: str, payload: bytes, *, body: bool = True, extra: Optional[Mapping[str, str]] = None) -> None:
        owner = self.server.gazette  # type: ignore[attr-defined]
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for name, value in COMMON_HEADERS.items():
                self.send_header(name, value)
            self.send_header("Content-Security-Policy", PAGE_CSP if content_type == HTML else JSON_CSP)
            self.send_header(INSTANCE_HEADER, owner.instance)
            self.send_header(BANNER_HEADER, owner.app.banner().encode("ascii", "replace").decode("ascii"))
            for name, value in (extra or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if body:
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read(self, body: bool) -> None:
        owner = self.server.gazette  # type: ignore[attr-defined]
        parts = urlsplit(self.path)
        query: dict[str, str] = {}
        for name, value in parse_qsl(parts.query, keep_blank_values=True):
            query.setdefault(name, value)
        try:
            status, content_type, payload = owner.app.respond(parts.path, query)
        except Exception:  # a broken file must not take the server down
            status, content_type, payload = 503, JSON, json.dumps(routes.BAD_PUBLICATION_BODY).encode("utf-8")
        self._send(status, content_type, payload, body=body)

    def do_GET(self) -> None:  # noqa: N802 - the base class's names
        self._read(True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._read(False)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(204, JSON, b"", extra={"Allow": READ_METHODS})

    def _refuse(self) -> None:
        self._send(405, JSON, json.dumps(routes.READ_ONLY_BODY).encode("utf-8"), extra={"Allow": READ_METHODS})

    do_POST = do_PUT = do_PATCH = do_DELETE = _refuse  # noqa: N815


class _HTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    address_family = socket.AF_INET

    def server_bind(self) -> None:
        """Bind without the name lookup the standard class makes: nothing is asked of any resolver (rule S9)."""
        import socketserver

        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


class GazetteServer:
    """The Gazette on 127.0.0.1:<port>. Nothing else is ever bound (rule S8)."""

    def __init__(self, publish_dir: str | os.PathLike[str], port: int, *, instance: str, run_file: Optional[str | os.PathLike[str]] = None) -> None:
        self.app = Gazette(publish_dir)
        self.instance = instance
        self.run_file = Path(run_file) if run_file is not None else None
        try:
            self._httpd = _HTTPServer((LOOPBACK, port), _Handler)
        except OSError as exc:
            raise Missing(f"port {port} on {LOOPBACK} cannot be used for the Gazette: {exc}") from None
        self._httpd.gazette = self  # type: ignore[attr-defined]
        self._thread: Optional[threading.Thread] = None
        self._stopping = threading.Event()

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def host(self) -> str:
        return str(self._httpd.server_address[0])

    def start(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.1}, name="roa-gazette", daemon=True)
        self._thread.start()
        if self.run_file is not None:
            threading.Thread(target=self._watch, name="roa-gazette-watch", daemon=True).start()

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stopping.set()
        if self.running():
            self._httpd.shutdown()
            self._thread.join(timeout=5)  # type: ignore[union-attr]
        self._httpd.server_close()

    def _record_is_ours(self) -> bool:
        try:
            if self.run_file is None or self.run_file.is_symlink():
                return False
            record = json.loads(self.run_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return isinstance(record, dict) and record.get("instance") == self.instance

    def _watch(self) -> None:
        """Stop serving when the demo's run record is gone or names another instance."""
        misses = 0
        while not self._stopping.wait(0.2):
            misses = 0 if self._record_is_ours() else misses + 1
            if misses >= 2:
                self._httpd.shutdown()
                return


make_server = GazetteServer


def new_instance() -> str:
    """A name for one run of the Gazette. It is no secret: it only tells two runs apart."""
    return secrets.token_hex(8)


def probe(port: int, instance: str, timeout: float = 1.0) -> bool:
    """True when the Gazette of this very run answers on 127.0.0.1:<port>."""
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        response.read()
        return response.status == 200 and response.getheader(INSTANCE_HEADER) == instance
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def wait_until_up(port: int, instance: str, seconds: float = 20.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if probe(port, instance, timeout=0.5):
            return True
        time.sleep(0.1)
    return False


def spawn(datadir: Any, port: int, instance: str, *, environ: Mapping[str, str]) -> int:
    """Start the Gazette as its own process ("roa up --detach"). Returns its process number.

    It is this same program with an internal command. Its output goes to
    logs/gazette.log in the data directory. It stops when run.json is removed.
    """
    import roa

    package_root = os.path.dirname(os.path.dirname(os.path.abspath(roa.__file__)))
    env = dict(environ)
    env["PYTHONPATH"] = package_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    datadir.logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "roa.cli", "_gazette", "--data-dir", str(datadir.path), "--port", str(port), "--instance", instance]
    with open(os.open(datadir.logs / "gazette.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as log:
        process = subprocess.Popen(  # noqa: S603 - our own interpreter and module, no shell
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            env=env,
            cwd=str(datadir.path),
            start_new_session=True,
            close_fds=True,
        )
    return int(process.pid)


def _gone(pid: Any) -> bool:
    """True when the process is gone (or is this very process, or was never named)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return True
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)  # collects it when it was started by this process
        if done == pid:
            return True
    except OSError:
        pass  # not a child of this process: ask the system below
    try:
        os.kill(pid, 0)  # signal 0 sends nothing; it only asks whether the process exists
    except ProcessLookupError:
        return True
    except OSError:
        return True  # a process of another user: not ours
    return False


def stop(run_file: str | os.PathLike[str], record: Mapping[str, Any], seconds: float = 10.0) -> None:
    """Stop the Gazette of a run by removing its run record; wait until it is gone."""
    port, instance, pid = record.get("port"), record.get("instance"), record.get("pid")
    try:
        Path(run_file).unlink()
    except FileNotFoundError:
        pass
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not probe(int(port), str(instance), timeout=0.3) and _gone(pid):
            return
        time.sleep(0.1)
    raise Stop(f"the Gazette on port {port} (process {pid}) did not stop within {seconds:.0f} seconds. Stop that process yourself.")
