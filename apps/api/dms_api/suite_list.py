"""The Netie apps of one install: the list read from its file, checked, and who of them answers.

The contract is ``docs/SUITE.md`` of Netie Crew. Standard library only, and nothing of Crew in it,
so that another Netie app takes this one file as it is (``packages/netie_bar/README.md``). Three
rules:

- The file is only data. What goes out is built again from the parts that were checked, never copied
  from the file, and a reason for leaving something out never repeats what stood there: it may be a
  password.
- A line that is wrong is left out and told. It never takes the others with it, and no file breaks
  the menu.
- Health is asked on this machine and private networks only. The address that was checked is the one
  that is called, so a name cannot point somewhere else in between. No redirect, two seconds in all,
  and only the first line of the answer is read.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

#: The seven apps there are: what a list calls them when it gives no name, and what each is for.
IDS: dict[str, tuple[str, str]] = {
    "crew": ("Crew", "Helpers, jobs, mail, tasks"),
    "dms": ("DMS", "Ask your business data"),
    "airgpt": ("AirGPT", "Chat on your own computer"),
    "deck": ("Deck Studio", "Slides and documents"),
    "meet": ("Meetings", "Record, minutes, to-dos"),
    "track": ("Tracker", "Projects and goals"),
    "vault": ("OpenVault", "Keys and passwords"),
}
MOST_BYTES, MOST_LINES = 64 * 1024, 20
NAME_CHARS, ABOUT_CHARS, URL_CHARS = 40, 80, 300
EVERY_S, WAIT_S = 60.0, 2.0

#: This machine, home and office networks, a tailnet, and the same for IPv6. Whatever is not here is
#: not asked.
NEAR = tuple(
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
    )
)
#: Inside those, and still not ours: where two clouds hand out the keys of a machine.
NEVER = frozenset({ipaddress.ip_address("100.100.100.200"), ipaddress.ip_address("fd00:ec2::254")})
_NEAR_NAMES = (".local", ".lan", ".internal", ".localhost", ".ts.net", ".home.arpa")

_HOST = re.compile(
    r"(?=.{1,253}\Z)[a-z0-9_](?:[a-z0-9_-]{0,62})(?:\.[a-z0-9_](?:[a-z0-9_-]{0,62}))*"
)
_SIGNS = re.compile(r"[!$%&'()*+,\-./0-9:;=@A-Z\[\]_a-z~]+")
_STATUS = re.compile(rb"HTTP/1\.[01] ([1-5]\d\d)\b")


class ListError(ValueError):
    """One plain sentence about a line of the list. It never repeats what stood in the line."""


@dataclass(frozen=True)
class App:
    id: str
    name: str
    url: str
    about: str = ""
    health: str = ""  # where the server asks; empty means the address itself, when that is near
    viewers: bool = False


@dataclass(frozen=True)
class LeftOut:
    line: int  # from 1
    id: str  # one of IDS, or nothing
    why: str
    kept: bool = False  # the app itself stays, only its health address is not used


@dataclass(frozen=True)
class Listed:
    apps: tuple[App, ...] = ()
    left_out: tuple[LeftOut, ...] = ()
    state: str = "none"  # none: there is no file. ok, broken, big, closed (it cannot be read)
    seen: str = ""  # stands for exactly what was read, so that a change made meanwhile is noticed
    whole: Mapping[str, Any] = field(
        default_factory=dict
    )  # as it stood, for the one who writes the file again. Never for a page

    @property
    def lines(self) -> list[Any]:
        return list(self.whole.get("apps") or [])


# -- one line ----------------------------------------------------------------------------


def words(value: Any, most: int) -> str:
    """One line of text without hidden signs, or nothing."""
    if not isinstance(value, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in value[:400]).split())[
        :most
    ].strip()


def _like_a_key(part: str) -> bool:
    """A long run of letters and digits in a path is a key or a share link, not the front page."""
    return (
        len(part) >= 24
        and bool(re.fullmatch(r"[A-Za-z0-9_.~%=+-]+", part))
        and sum(c.isdigit() for c in part) >= 4
        and sum(c.isalpha() for c in part) >= 4
    )


def clean_url(raw: Any) -> str:
    """The address built again from its parts, or ``ListError``.

    No sign-in, no question mark, no # and nothing like a key.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ListError("It has no address.")
    text = raw.strip()
    if not re.match(r"https?://", text, re.I):
        raise ListError("An address starts with http:// or https://.")
    if "?" in text or "#" in text:
        raise ListError(
            "The address has a ? or a # in it. A key could stand there, so write it without."
        )
    try:
        parts = urlsplit(text)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise ListError("That is not an address.") from None
    if "@" in parts.netloc:
        raise ListError("The address has a sign-in in it. Write it without.")
    if len(text) > URL_CHARS or not _SIGNS.fullmatch(text) or not _known_host(host) or port == 0:
        raise ListError("That is not an address.")
    if any(_like_a_key(p) for p in parts.path.split("/")):
        raise ListError("There may be a key in the address. Write the front page of the app.")
    at = f"[{host}]" if ":" in host else host
    return f"{parts.scheme.lower()}://{at}{f':{port}' if port else ''}{parts.path}"


def _known_host(host: str) -> bool:
    if ":" not in host:
        return bool(_HOST.fullmatch(host.removesuffix(".")))
    try:
        return ipaddress.ip_address(host).version == 6 and "%" not in host
    except ValueError:
        return False


def clean_app(raw: Any) -> App:
    """One line of the list, checked. A bad health address is for ``clean_health`` to say."""
    if not isinstance(raw, Mapping):
        raise ListError("This line is not an app.")
    key = raw.get("id")
    if not isinstance(key, str) or key not in IDS:
        raise ListError("This copy does not know this app.")
    name, about = IDS[key]
    return App(
        key,
        words(raw.get("name"), NAME_CHARS) or name,
        clean_url(raw.get("url")),
        words(raw.get("about"), ABOUT_CHARS) or about,
        "",
        raw.get("viewers") is True,
    )


def clean_health(raw: Any) -> str:
    if raw is None or raw == "":
        return ""
    try:
        url = clean_url(raw)
    except ListError as exc:
        raise ListError(f"Its health address is not used. {exc}") from None
    host = urlsplit(url).hostname or ""
    try:
        far = not is_near(host)
    except ValueError:  # a name: what it points to is looked up when it is asked
        far = False
    if far:
        raise ListError(
            "Its health address is not used. It is not on this machine or a private network."
        )
    return url


# -- the file ----------------------------------------------------------------------------


def _bytes(path: Path) -> bytes:
    """At most one more than is allowed. Not a pipe or a device: those could hold the server up."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise OSError("not a file")
        return file.read(MOST_BYTES + 1)


def read(path: Path | str) -> Listed:
    """The list. It never raises: a file that is missing, too long or broken gives an empty one, and
    ``state`` says which."""
    try:
        data = _bytes(Path(path))
    except FileNotFoundError:
        return Listed()
    except (OSError, ValueError):
        return Listed(state="closed")
    seen = hashlib.sha256(data).hexdigest()[:20]
    if len(data) > MOST_BYTES:
        return Listed(state="big", seen=seen)
    try:
        got = json.loads(data.decode("utf-8-sig"))
        lines = got["apps"]
        if not isinstance(lines, list):
            raise TypeError
    except (ValueError, KeyError, TypeError, RecursionError):
        return Listed(state="broken", seen=seen)
    apps: list[App] = []
    out: list[LeftOut] = []
    for n, raw in enumerate(lines[:MOST_LINES], 1):
        key = raw.get("id") if isinstance(raw, Mapping) else None
        known = key if isinstance(key, str) and key in IDS else ""
        try:
            app = clean_app(raw)
            if any(a.id == app.id for a in apps):
                raise ListError("It is in the list twice. The first one is used.")
        except ListError as exc:
            out.append(LeftOut(n, known, str(exc)))
            continue
        try:
            health = clean_health(raw.get("health"))
        except ListError as exc:
            health = ""
            out.append(LeftOut(n, known, str(exc), kept=True))
        apps.append(App(app.id, app.name, app.url, app.about, health, app.viewers))
    if len(lines) > MOST_LINES:
        out.append(LeftOut(MOST_LINES + 1, "", "The list is too long. The rest is not read."))
    return Listed(tuple(apps), tuple(out), "ok", seen, got)


# -- who answers -------------------------------------------------------------------------


def is_near(address: str) -> bool:
    """Whether an address in digits is on this machine or a private network. ``ValueError`` for a
    name."""
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip not in NEVER and any(ip in net for net in NEAR if net.version == ip.version)


def _near_name(host: str) -> bool:
    return "." not in host or host.endswith(_NEAR_NAMES)


def on_this_computer(address: str) -> bool:
    """127.0.0.1 and its other names: it sends whoever reads it to the computer they sit at."""
    host = (urlsplit(address).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def asked_at(app: App, here: App | None) -> str:
    """Where the server asks if an app runs, or nothing.

    An app on a person's own computer (127.0.0.1) in the list of an app that people open from
    elsewhere cannot be seen from the server: that address there is the server itself.
    """
    if (
        not app.health
        and here is not None
        and on_this_computer(app.url)
        and not on_this_computer(here.url)
    ):
        return ""
    return app.health or app.url


def by_own_name(app: App, here: App | None) -> bool:
    """An app beside this one, asked at the name people use for this machine because the list gives
    no health address.

    A machine often cannot reach itself by that name (from inside a container, or behind a tunnel
    that only lets others in), so a "no" there proves nothing.
    """
    return (
        here is not None
        and not app.health
        and urlsplit(app.url).hostname == urlsplit(here.url).hostname
        and not on_this_computer(app.url)
    )


def answers(address: str, seconds: float = WAIT_S) -> bool | None:
    """Whether something answers there. None: it is not near, or nobody can tell, so it was not
    asked."""
    end = time.monotonic() + seconds
    parts = urlsplit(address)
    host, secure = parts.hostname or "", parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    try:
        found = sorted(
            {str(i[4][0]) for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)},
            key=lambda a: ":" in a,
        )
    except (OSError, UnicodeError):
        return False if _near_name(host) else None
    if not found or not all(
        is_near(a) for a in found
    ):  # one far address among them is enough to stay away
        return None
    ask = (
        f"GET {parts.path or '/'} HTTP/1.1\r\nHost: {parts.netloc}\r\n"
        "User-Agent: netie-suite\r\nAccept: */*\r\nConnection: close\r\n\r\n"
    )
    return any(
        _first_line(a, port, host if secure else "", ask.encode("ascii"), end) for a in found[:4]
    )


def _first_line(address: str, port: int, secure_as: str, ask: bytes, end: float) -> bool:
    left = end - time.monotonic()
    if left <= 0:
        return False
    try:
        with socket.create_connection((address, port), timeout=left) as line:
            # A server that sends one letter a second would reset a plain timeout for ever. This
            # ends it.
            stop = threading.Timer(max(0.01, end - time.monotonic()), _hang_up, (line,))
            stop.daemon = True
            stop.start()
            try:
                if secure_as:
                    with ssl.create_default_context().wrap_socket(
                        line, server_hostname=secure_as
                    ) as covered:
                        return _said(covered, ask)
                return _said(line, ask)
            finally:
                stop.cancel()
    except ssl.SSLCertVerificationError:
        # Something answers, with a certificate that this machine does not know. A browser says so.
        return True
    except (OSError, ValueError):
        return False


def _hang_up(line: socket.socket) -> None:
    try:
        line.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _said(line: socket.socket, ask: bytes) -> bool:
    """The number in the first line is all that is read. A redirect is an answer, and nobody
    follows it."""
    line.sendall(ask)
    got = b""
    while b"\n" not in got and len(got) < 256:
        more = line.recv(256 - len(got))
        if not more:
            break
        got += more
    status = _STATUS.match(got)
    return status is not None and int(status[1]) < 500


class Health:
    """Who answers now. An address is asked at most once a minute, all of them side by side, and
    nobody waits much over two seconds."""

    def __init__(
        self,
        ask: Callable[[str], bool | None] = answers,
        every: float = EVERY_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ask, self._every, self._clock = ask, every, clock
        self._lock = threading.Lock()
        self._kept: dict[str, tuple[float, bool | None]] = {}
        self._busy: dict[str, threading.Event] = {}

    def look(
        self, apps: Iterable[App], wait: float = WAIT_S + 0.5, here: App | None = None
    ) -> dict[str, bool | None]:
        """``{id: True, False or None}``. ``here`` is the app that asks, as the list names it."""
        apps = list(apps)
        where = {a.id: asked_at(a, here) for a in apps}
        now = self._clock()
        with self._lock:
            if len(self._kept) > 100:  # addresses of lists that were changed since
                self._kept = {k: v for k, v in self._kept.items() if k in where.values()}
            for address in {w for w in where.values() if w}:
                kept = self._kept.get(address)
                if address in self._busy or (kept and now - kept[0] < self._every):
                    continue
                self._busy[address] = threading.Event()
                threading.Thread(
                    target=self._one, args=(address, self._busy[address]), daemon=True
                ).start()
            waiting = [self._busy[a] for a in set(where.values()) if a in self._busy]
        end = time.monotonic() + wait
        for done in waiting:
            done.wait(max(0.0, end - time.monotonic()))
        doubt = {a.id for a in apps if by_own_name(a, here)}
        with self._lock:
            got = {key: self._kept.get(address, (0.0, None))[1] for key, address in where.items()}
        return {key: None if up is False and key in doubt else up for key, up in got.items()}

    def now(self, address: str, unless: float = 5.0) -> bool | None:
        """Asked at once, because a person pressed for it. What is known for a few seconds is not
        asked again."""
        with self._lock:
            kept = self._kept.get(address)
        if kept and self._clock() - kept[0] < unless:
            return kept[1]
        self._one(address, threading.Event())
        with self._lock:
            return self._kept[address][1]

    def _one(self, address: str, done: threading.Event) -> None:
        got: bool | None = False
        try:
            got = self._ask(address)
        except Exception:  # noqa: BLE001 - whatever goes wrong while asking is no answer
            got = False
        finally:
            with self._lock:
                self._kept[address] = (self._clock(), got)
                self._busy.pop(address, None)
            done.set()


# -- what goes out -----------------------------------------------------------------------


def public(
    apps: Iterable[App],
    up: Mapping[str, bool | None],
    *,
    here: str,
    needs: Mapping[str, int | None] | None = None,
    viewer: bool = False,
) -> list[dict[str, Any]]:
    """The apps as a browser gets them: no health address, and for a viewer only what an owner
    opened to viewers."""
    return [
        {
            "id": a.id,
            "name": a.name,
            "url": a.url,
            "about": a.about,
            "up": True if a.id == here else up.get(a.id),
            "needs": (needs or {}).get(a.id),
        }
        for a in apps
        if a.id == here or a.viewers or not viewer
    ]
