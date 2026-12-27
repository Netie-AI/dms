"""DMS-OV-WAIT-01: the one OpenVault chat call every DMS model call site uses.

This is the ``ao_vendor`` resilient transport (``ao_vendor.llm.ov_client``)
moved down to ``dms_core`` so that ``dms_core``, ``dms_executor`` and
``ao_vendor`` all send through the same code. It is not a second client:
``ao_vendor``'s ``default_transport`` now calls :func:`post_chat`.

What it does on every call:

- sends ``X-OpenVault-Max-Wait-S``: the whole seconds left on the caller's
  deadline (the ask deadline bound with :func:`bind_deadline`, else an
  explicit ``deadline``, else ``default_wait_s``);
- uses an HTTP timeout of that wait plus the caller's upstream budget, with a
  5 s connect timeout. No call is sent without a timeout;
- reads ``error.type``, ``error.limited_by`` and ``Retry-After`` on a refusal;
- a 429, or a 503 that names a wait, is :class:`OvBusy` (code ``ov_busy``)
  with its retry seconds. It is never ``ov_unreachable``;
- retries a busy answer only when ``Retry-After`` plus 0-20% jitter fits in
  the time left, and at most :data:`MAX_RETRIES` times. Nothing else is
  retried: 400, 401, 402, 403 and 422 go straight back to the caller. A 400
  for a conversation with tool calls in it is the exception: it is sent once
  more without the signatures beside them (SIGNED-CALLS-01);
- a 402 with ``error.type`` ``openvault_ask_budget_exceeded`` is
  :class:`OvBudgetStop`, a typed budget stop, not busy.

Optional per-ask headers (OpenVault COST-ROUTER-01, behind its
``OV_ASK_BUDGET`` flag) are sent only when the caller passes them:
``X-OV-Ask-Id``, ``X-OV-Ask-Budget-Usd`` and ``X-OV-Escalate``.

Credential: the ``ov_`` key from ``OPENVAULT_API_KEY``, else
``CORTEX_API_KEY``, unless the caller passes its own. The error code never
carries the key, the body or the reply. Nothing is read at import time.

``DMS_LLM_DIRECT=1`` (digit 1 only, default off) is demo/test hops without
OpenVault. A customer tenant (``DMS_TENANT_ID`` not the demo id) refuses it
and keeps the OpenVault path. Hops are ``DMS_LLM_DIRECT_HOPS``
(``url|model`` list). Unset, the list is the local CLI shim only
(claude, then cursor-agent). No provider keys are added. Loopback hops
send no key. The ``ov_`` key check is skipped only in this mode. Swap: a
customer install leaves the flag off and uses OpenVault.

EGRESS-GATE-01 (F-TBD-69 under dms#272): every call carries a typed
:class:`Egress` declaration, the role and the content classes it sends
(:class:`Sends`). A call without one is a ``TypeError`` before anything is
sent. With ``DMS_EGRESS_GATE`` set to the digit 1, an off-box call first asks
OpenVault's leave-machine gate (``POST /api/gate/check``, action ``leave``,
the same gate Cortex's ``freeroute.leave_gate`` asks). Anything but an allow
refuses the leg as :class:`EgressDenied`, code ``egress_denied:<why>``. A
declared local hop is not a leave (founder decision F20 pending), but it is
still declared. Any other flag value sends as before, without asking.
Swap scenario (CLAUDE.md rule 6): the flag goes away, and the gate always
runs, once a live stack has shown the gate answers allow while unsealed.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import re
import stat
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dms_core import model_pin, ov_line
from dms_core.request_owner import current_owner

CHAT_PATH = "/v1/chat/completions"
API_KEY_ENVS = ("OPENVAULT_API_KEY", "CORTEX_API_KEY")
API_KEY_PREFIX = "ov_"
URL_ENV = "OPENVAULT_URL"

MAX_WAIT_HEADER = "X-OpenVault-Max-Wait-S"
ASK_ID_HEADER = "X-OV-Ask-Id"
ASK_BUDGET_HEADER = "X-OV-Ask-Budget-Usd"
ESCALATE_HEADER = "X-OV-Escalate"
ESCALATE_VALUES = frozenset({"retry_heavier"})
ASK_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

#: Busy answers retried after their Retry-After, at most this many times.
MAX_RETRIES = 2
#: Jitter added to a Retry-After wait, as a fraction of it (0 to 20%).
JITTER_MAX = 0.20
#: Connect timeout, from the OpenVault client contract (Netie-AI/OpenVault#201).
CONNECT_TIMEOUT_S = 5.0
#: OpenVault's own queue cap when no header is sent. A caller with no ask
#: deadline sends this, so its wait is still bounded and stated.
DEFAULT_MAX_WAIT_S = 120.0
#: Upstream budget when a caller names none: the model time after the queue.
DEFAULT_UPSTREAM_S = 60.0

CODE_BUSY = "ov_busy"
CODE_BUDGET = "ov_ask_budget_exceeded"
CODE_UNAUTHORIZED = "ov_unauthorized"
CODE_UNREACHABLE = "ov_unreachable"
CODE_KEY_MISSING = "ov_api_key_missing"
CODE_URL_MISSING = "openvault_url_missing"
CODE_DEADLINE = "ov_deadline_spent"
CODE_TENANT_BUDGET = "tenant_budget_denied"
CODE_UNREADABLE = "ov_reply_unreadable"
BUDGET_ERROR_TYPE = "openvault_ask_budget_exceeded"

#: ``1`` refuses a leg OpenVault's leave gate does not allow. Anything else is off.
EGRESS_FLAG = "DMS_EGRESS_GATE"
GATE_PATH = "/api/gate/check"
CODE_EGRESS_DENIED = "egress_denied"
#: The gate is a local OpenVault call. Cortex's gate client uses the same cap.
GATE_TIMEOUT_S = 5.0

#: Demo/test hops without OpenVault. Digit 1 only. Off is the OpenVault path.
DIRECT_FLAG = "DMS_LLM_DIRECT"
DIRECT_HOPS_ENV = "DMS_LLM_DIRECT_HOPS"
SHIM_POOL_ENV = "DMS_SHIM_POOL"
DIRECT_KEYS_FILE_ENV = "DMS_LLM_DIRECT_KEYS_FILE"
CODE_DIRECT_KEYS_PERMS = "llm_direct_keys_perms"
CODE_DIRECT_HOPS_INVALID = "llm_direct_hops_invalid"
DEFAULT_HOP_COOLDOWN_S = 2.0
#: Seeded demo tenant (control_plane.seed) and the in-memory demo id.
DEMO_TENANT_IDS = frozenset(
    {
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "tenant_demo",
        "demo",
    }
)
DEFAULT_SHIM_BASE = "http://127.0.0.1:8091/v1"
NVIDIA_BASE = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
GEMINI_MODEL = "gemini-3.1-flash-lite"
WALK_STATUSES = frozenset({429, 402, 404, 410})

_LOG = logging.getLogger(__name__)
_DEADLINE: ContextVar[float | None] = ContextVar("dms_ov_chat_deadline", default=None)
#: Output tokens the caller asks for (F-TBD-89). None sends no ``max_tokens``,
#: and OpenVault then holds its default of 1024 and bounds the upstream call to
#: it: the ontology draft and the judge were cut at finish_reason=length
#: (A2, A1, lane G, 2026-12-02).
_OUTPUT_BUDGET: ContextVar[int | None] = ContextVar("dms_ov_output_budget", default=None)
MAX_OUTPUT_BUDGET = 32000
#: F-TBD-89: the output budget a reasoning-role call that answers in JSON asks for
#: (judge, loop_call, join repair, compile honour, shape check). Under OpenVault's
#: 1024 default a reasoning model spends most of it before the reply, and the
#: JSON comes back cut (F4/W1 judge_unparseable, finish_reason=length).
JSON_REPLY_BUDGET = 4096
#: The wait between busy retries. A module name so a test can record it
#: without patching ``time.sleep`` for the whole process.
_sleep = time.sleep

Sleep = Callable[[float], None]
Post = Callable[..., Any]
#: The leave-gate POST. None means ``httpx.post``. A module name so a test can
#: stand in for OpenVault's gate without patching ``httpx.post`` for the chat.
_gate_post: Post | None = None


class Sends(StrEnum):
    """A content class a model call carries off the machine."""

    QUESTION = "question"
    SCHEMA = "schema"
    SAMPLES = "samples"
    ROWS = "rows"
    DOCS = "docs"


@dataclass(frozen=True)
class Egress:
    """What one model call sends, and for which role. Required on every call.

    ``sends`` may be empty only for a fixed text that carries no customer
    content (the strict-pin probe). ``local`` is a hop to a model on this
    machine; it is declared but is not a leave (F20 pending). Every call that
    OpenVault routes is not local: DMS cannot see which hop OpenVault picks.
    """

    role: str
    sends: frozenset[Sends]
    local: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.role, str) or not self.role.strip():
            raise TypeError("egress_role_missing")
        if not isinstance(self.sends, frozenset) or not all(
            isinstance(item, Sends) for item in self.sends
        ):
            raise TypeError("egress_sends_not_typed")
        if not isinstance(self.local, bool):
            raise TypeError("egress_local_not_bool")


class OvCallError(RuntimeError):
    """An OpenVault chat call that did not return a reply.

    ``code`` is stable and never carries a key, a body or a cell value.
    """

    def __init__(
        self,
        code: str,
        *,
        status: int | None = None,
        error_type: str = "",
        limited_by: str = "",
        retry_after_s: float | None = None,
        timed_out: bool = False,
        attempts: int = 1,
    ) -> None:
        self.code = code
        self.status = status
        self.error_type = error_type
        self.limited_by = limited_by
        self.retry_after_s = retry_after_s
        self.timed_out = timed_out
        self.attempts = attempts
        super().__init__(code)


class OvBusy(OvCallError):
    """OpenVault is busy (429, or a parked 503). Distinct from unreachable."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(CODE_BUSY, **kwargs)

    @property
    def retry_s(self) -> int | None:
        """Whole seconds to wait, rounded up. None when OpenVault named none."""
        if self.retry_after_s is None:
            return None
        return max(1, math.ceil(self.retry_after_s))

    def text(self) -> str:
        return busy_text(self.retry_after_s)


class OvBudgetStop(OvCallError):
    """402 ``openvault_ask_budget_exceeded``: this ask spent its budget. Not busy."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(CODE_BUDGET, **kwargs)


CODE_MODEL_GONE = "model_gone"
CODE_MODEL_NOT_PINNED = "model_not_pinned"
CODE_MODEL_PIN_INVALID = "model_pin_invalid"
#: What the person is told. No figure is worked out in any of these cases.
MODEL_PIN_TEXT = {
    CODE_MODEL_GONE: (
        "The AI model this install was tested with is no longer available, so no figure "
        "was worked out. Ask your administrator to test and adopt a new model."
    ),
    CODE_MODEL_NOT_PINNED: (
        "A different AI model answered than the one this install was tested with, so its "
        "answer was not used. Ask your administrator to check the model setting."
    ),
    CODE_MODEL_PIN_INVALID: (
        "The setting that names this install's AI model cannot be read, so no figure was "
        "worked out. Ask your administrator to check it."
    ),
}


class OvModelPin(OvCallError):
    """MODEL-PIN-01: the reply did not come from the model this install adopted."""


class TenantBudgetDenied(OvCallError):
    """This tenant's limit refused the call (DMS_HARNESS_SEC). Nothing was sent."""

    def __init__(self) -> None:
        super().__init__(CODE_TENANT_BUDGET)


class CallCountUnwritable(OvCallError):
    """The daily count cannot be written (disk full or read-only). Nothing was sent."""

    def __init__(self) -> None:
        super().__init__("call_count_unwritable")


def _require_budget() -> None:
    """Every model call spends one unit of the tenant budget. Flag off allows."""
    from dms_core.harness_sec import budget_allows

    tenant = os.environ.get("DMS_TENANT_ID", "").strip() or "default"
    if not budget_allows(tenant):
        from dms_core import call_budget

        if not call_budget.writable():
            raise CallCountUnwritable()
        raise TenantBudgetDenied()


class EgressDenied(OvCallError):
    """OpenVault's leave gate did not allow this leg. Nothing was sent.

    ``code`` is ``egress_denied:<why>``. ``why`` is a short slug, never the
    gate's own text, a key or a body. ``status`` stays None: the chat itself
    never answered, so no caller reads a gate status as a model status.
    """

    def __init__(self, why: str, **kwargs: Any) -> None:
        super().__init__(f"{CODE_EGRESS_DENIED}:{why}", **kwargs)


def is_egress_denied(code: str) -> bool:
    return str(code or "").split(":", 1)[0].strip() == CODE_EGRESS_DENIED


def busy_text(retry_after_s: float | None) -> str:
    """The sentence a user sees on a busy abstain or reconfirm."""
    if retry_after_s is None:
        return "The AI service is busy, retry in a few seconds. No figure was returned."
    seconds = max(1, math.ceil(retry_after_s))
    return f"The AI service is busy, retry in {seconds} s. No figure was returned."


def busy_reason(retry_after_s: float | None) -> str:
    """Stable reason code: ``ov_busy`` or ``ov_busy:<seconds>``."""
    if retry_after_s is None:
        return CODE_BUSY
    return f"{CODE_BUSY}:{max(1, math.ceil(retry_after_s))}"


def retry_from_reason(reason: str) -> float | None:
    """Seconds from a ``ov_busy:<n>`` reason. None when absent."""
    head, _, tail = str(reason or "").partition(":")
    if head.strip() != CODE_BUSY:
        return None
    try:
        return float(tail.strip())
    except ValueError:
        return None


def is_busy_reason(reason: str) -> bool:
    return str(reason or "").split(":", 1)[0].strip() == CODE_BUSY


# ------------------------------------------------------------------ deadline
def bind_deadline(deadline: float | None) -> Token[float | None]:
    """This ask must finish by ``deadline`` (``time.monotonic`` seconds)."""
    return _DEADLINE.set(deadline)


def reset_deadline(token: Token[float | None]) -> None:
    _DEADLINE.reset(token)


def current_deadline() -> float | None:
    return _DEADLINE.get()


# ------------------------------------------------------------- output budget
@contextmanager
def output_budget(max_tokens: int) -> Iterator[None]:
    """Ask for ``max_tokens`` of output on every call made inside the block.

    :func:`post_chat` adds it to a body that names none; a body that names
    its own ``max_tokens`` keeps it. ``ao_vendor``'s request body reads the
    same value. Bounded to 1..``MAX_OUTPUT_BUDGET``.
    """
    token = _OUTPUT_BUDGET.set(max(1, min(int(max_tokens), MAX_OUTPUT_BUDGET)))
    try:
        yield
    finally:
        _OUTPUT_BUDGET.reset(token)


def current_output_budget() -> int | None:
    return _OUTPUT_BUDGET.get()


def time_left_s(deadline: float | None = None) -> float | None:
    """Seconds left on ``deadline``, else on the bound ask deadline. None if neither."""
    chosen = deadline if deadline is not None else _DEADLINE.get()
    if chosen is None:
        return None
    return chosen - time.monotonic()


# ------------------------------------------------------------------ config
def load_api_key() -> str:
    """The ``ov_`` key OpenVault accepts for chat. Empty when none is set."""
    for name in API_KEY_ENVS:
        raw = os.environ.get(name, "").strip()
        if raw.startswith(API_KEY_PREFIX):
            return raw
    return ""


def base_url(default: str = "") -> str:
    return (os.environ.get(URL_ENV, "").strip() or default).rstrip("/")


def ask_headers(
    *,
    ask_id: str | None = None,
    ask_budget_usd: float | None = None,
    escalate: str | None = None,
) -> dict[str, str]:
    """The optional COST-ROUTER-01 headers. Empty when the caller passes none."""
    out: dict[str, str] = {}
    if ask_id is not None:
        if not ASK_ID_RE.fullmatch(ask_id):
            raise ValueError("ov_ask_id_invalid")
        out[ASK_ID_HEADER] = ask_id
    if ask_budget_usd is not None:
        value = float(ask_budget_usd)
        if not math.isfinite(value) or value <= 0:
            raise ValueError("ov_ask_budget_invalid")
        out[ASK_BUDGET_HEADER] = f"{value:.6f}".rstrip("0").rstrip(".")
    if escalate is not None:
        if escalate not in ESCALATE_VALUES:
            raise ValueError("ov_escalate_invalid")
        out[ESCALATE_HEADER] = escalate
    return out


# ------------------------------------------------------------------ leave gate
def leave_check_enabled() -> bool:
    """True only when ``DMS_EGRESS_GATE`` is the digit 1."""
    return os.environ.get(EGRESS_FLAG, "").strip() == "1"


def vault_locked(base: str = "") -> bool:
    """True only when OpenVault itself says its vault is sealed (no key can be read)."""
    url = base_url(base)
    if not url:
        return False
    import httpx

    try:
        response = httpx.get(f"{url}/api/freeroute/status", timeout=1.5)
        return response.status_code == 200 and response.json().get("sealed") is True
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def _leave_why(reasons: Any) -> str:
    text = " ".join(str(r) for r in reasons) if isinstance(reasons, list) else ""
    lowered = text.lower()
    if "sealed" in lowered:
        return "vault_sealed"
    if "no enabled keys" in lowered:
        return "no_keys"
    if "need one of providers" in lowered:
        return "no_provider_key"
    if "unreachable" in lowered:
        return "gate_unreachable"
    return "denied"


def require_leave(
    egress: Egress, *, api_key: str | None = None, default_base: str = ""
) -> None:
    """Raise :class:`EgressDenied` unless this call may leave the machine.

    Off (the flag is not the digit 1), or a declared local hop: returns at
    once, nothing is asked. On: ``POST {OPENVAULT_URL}/api/gate/check`` with
    action ``leave``. Only ``allowed: true`` allows. No URL, no answer, a
    refusal, or any other body is a denial, as in Cortex's gate client.
    """
    if not isinstance(egress, Egress):
        raise TypeError("egress_declaration_required")
    if egress.local or not leave_check_enabled():
        return
    base = base_url(default_base)
    if not base:
        raise EgressDenied("gate_unconfigured")
    headers = {"Content-Type": "application/json"}
    key = api_key if api_key and api_key.startswith(API_KEY_PREFIX) else load_api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {"action": "leave", "destination": f"dms:{egress.role}", "required_providers": []}
    import httpx

    sender = _gate_post or httpx.post
    try:
        response = sender(
            base + GATE_PATH, headers=headers, json=payload, timeout=GATE_TIMEOUT_S
        )
    except httpx.HTTPError:
        raise EgressDenied("gate_unreachable") from None
    status = int(getattr(response, "status_code", 0) or 0)
    if status in (401, 403):
        raise EgressDenied("gate_unauthorized")
    if status >= 300 or not status:
        raise EgressDenied(f"gate_http_{status}")
    try:
        data = response.json()
    except ValueError:
        raise EgressDenied("gate_unreadable") from None
    if isinstance(data, dict) and data.get("allowed") is True:
        return
    reasons = data.get("reasons") if isinstance(data, dict) else None
    raise EgressDenied(_leave_why(reasons))


# ------------------------------------------------------------------ demo hops
@dataclass(frozen=True)
class DirectHop:
    """One OpenAI-compatible hop. ``key_name`` is nvidia, gemini, or empty."""

    url: str
    model: str
    key_name: str = ""


def direct_requested() -> bool:
    """True only when ``DMS_LLM_DIRECT`` is the digit 1."""
    return os.environ.get(DIRECT_FLAG, "") == "1"


def is_production_tenant() -> bool:
    """True when ``DMS_TENANT_ID`` is set to something other than a demo id."""
    raw = os.environ.get("DMS_TENANT_ID", "").strip()
    if not raw:
        return False
    return raw not in DEMO_TENANT_IDS


def direct_enabled() -> bool:
    """True when the flag is on and the tenant is not a customer tenant."""
    return direct_requested() and not is_production_tenant()


def warn_direct_startup(log: logging.Logger | None = None) -> str | None:
    """Log the flag at process start. Never includes a key. None when off."""
    sink = log or _LOG
    if not direct_requested():
        return None
    if is_production_tenant():
        msg = (
            "DMS_LLM_DIRECT=1 refused: this tenant is a customer tenant. "
            "Direct hops stay off. OpenVault remains the model path."
        )
        sink.error(msg)
        return msg
    msg = (
        "DMS_LLM_DIRECT=1 is on: demo/test hops without OpenVault. "
        "Do not use on a customer tenant. Keys are never logged."
    )
    sink.warning(msg)
    return msg


def _is_loopback(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _chat_url(base: str) -> str:
    url = base.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1") or url.endswith("/openai"):
        return url + "/chat/completions"
    return url + CHAT_PATH


def _infer_key_name(url: str, model: str) -> str:
    if _is_loopback(url):
        return ""
    blob = f"{url} {model}".lower()
    if "nvidia" in blob or "nemotron" in blob:
        return "nvidia"
    if "gemini" in blob or "googleapis" in blob or "google" in blob:
        return "gemini"
    return ""


def load_direct_keys() -> dict[str, str]:
    """Keys from ``DMS_LLM_DIRECT_KEYS_FILE``. Empty when unset or absent.

    A present file must be mode 600. Values are never logged.
    """
    raw = os.environ.get(DIRECT_KEYS_FILE_ENV, "").strip()
    if not raw:
        return {}
    path = Path(raw)
    try:
        info = path.stat()
    except OSError:
        return {}
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        raise OvCallError(CODE_DIRECT_KEYS_PERMS)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise OvCallError(CODE_DIRECT_KEYS_PERMS) from None
    from dms_core.harness_sec import note_secret

    out: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].strip()
        if "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        name = name.strip()
        value = value.strip().strip("'").strip('"')
        if name and value:
            out[name] = value
            note_secret(value)
    return out


def _parse_hops(raw: str) -> list[DirectHop]:
    text = raw.strip()
    if text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise OvCallError(CODE_DIRECT_HOPS_INVALID) from None
        if not isinstance(data, list) or not data:
            raise OvCallError(CODE_DIRECT_HOPS_INVALID)
        hops: list[DirectHop] = []
        for item in data:
            if not isinstance(item, dict):
                raise OvCallError(CODE_DIRECT_HOPS_INVALID)
            url = str(item.get("url") or "").strip()
            model = str(item.get("model") or "").strip()
            if not url or not model:
                raise OvCallError(CODE_DIRECT_HOPS_INVALID)
            key_name = str(item.get("key") or "").strip() or _infer_key_name(url, model)
            hops.append(DirectHop(url, model, key_name))
        return hops
    hops = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        bits = [bit.strip() for bit in part.split("|")]
        url = bits[0]
        model = bits[1] if len(bits) > 1 else ""
        if url and not model and _is_loopback(url):
            model = "claude"
        if not url or not model:
            raise OvCallError(CODE_DIRECT_HOPS_INVALID)
        key_name = bits[2] if len(bits) > 2 else _infer_key_name(url, model)
        hops.append(DirectHop(url, model, key_name))
    if not hops:
        raise OvCallError(CODE_DIRECT_HOPS_INVALID)
    return hops


def direct_hops() -> list[DirectHop]:
    """The hop list for this process. Raises on a bad hops string or keys mode."""
    raw = os.environ.get(DIRECT_HOPS_ENV, "").strip()
    if raw:
        return _parse_hops(raw)
    pool_raw = os.environ.get(SHIM_POOL_ENV, "").strip()
    if pool_raw:
        parsed = _parse_hops(pool_raw)
        if not any("cursor" in hop.model.lower() for hop in parsed):
            parsed.append(DirectHop(parsed[0].url, "cursor-agent"))
        return parsed
    # CLI shim is the demo model path. Provider hops are opt-in via HOPS env.
    return [
        DirectHop(DEFAULT_SHIM_BASE, "claude"),
        DirectHop(DEFAULT_SHIM_BASE, "cursor-agent"),
    ]


_POOL_LOCK = threading.Lock()
_POOL_IN_FLIGHT: dict[tuple[str, str], int] = {}
_POOL_COOLDOWN_UNTIL: dict[tuple[str, str], float] = {}
_POOL_SEQ: dict[tuple[str, str], int] = {}
_POOL_COUNTER = 0


def _hop_pool_key(hop: DirectHop) -> tuple[str, str]:
    return (_chat_url(hop.url), hop.model.strip().casefold())


def reset_direct_pool() -> None:
    """Clear in-flight and cooldown state for the direct hop pool."""
    global _POOL_COUNTER
    with _POOL_LOCK:
        _POOL_IN_FLIGHT.clear()
        _POOL_COOLDOWN_UNTIL.clear()
        _POOL_SEQ.clear()
        _POOL_COUNTER = 0


def direct_hop_stats() -> dict[tuple[str, str], dict[str, Any]]:
    """Snapshot of per-hop in-flight counts and cooldown state."""
    now = time.monotonic()
    with _POOL_LOCK:
        keys = set(_POOL_IN_FLIGHT) | set(_POOL_COOLDOWN_UNTIL) | set(_POOL_SEQ)
        return {
            key: {
                "in_flight": _POOL_IN_FLIGHT.get(key, 0),
                "cooling_down": now < _POOL_COOLDOWN_UNTIL.get(key, 0.0),
                "seq": _POOL_SEQ.get(key, -1),
            }
            for key in keys
        }


def _acquire_direct_hop(
    hops: Sequence[DirectHop], tried: set[int]
) -> tuple[int, DirectHop, int] | None:
    """Atomically select and reserve the least-busy untried hop in the first active tier."""
    global _POOL_COUNTER
    tiers: list[list[tuple[int, DirectHop]]] = []
    tier_by_model: dict[str, list[tuple[int, DirectHop]]] = {}
    for idx, hop in enumerate(hops):
        label = hop.model.strip().casefold()
        bucket = tier_by_model.get(label)
        if bucket is None:
            bucket = []
            tier_by_model[label] = bucket
            tiers.append(bucket)
        bucket.append((idx, hop))
    chosen_tier: list[tuple[int, DirectHop]] | None = None
    candidates: list[tuple[int, DirectHop]] = []
    for tier in tiers:
        rem = [pair for pair in tier if pair[0] not in tried]
        if rem:
            chosen_tier = tier
            candidates = rem
            break
    if not candidates or chosen_tier is None:
        return None
    with _POOL_LOCK:
        now = time.monotonic()
        idx, hop = min(
            candidates,
            key=lambda pair: (
                now < _POOL_COOLDOWN_UNTIL.get(_hop_pool_key(pair[1]), 0.0),
                _POOL_IN_FLIGHT.get(_hop_pool_key(pair[1]), 0),
                _POOL_SEQ.get(_hop_pool_key(pair[1]), -1),
                pair[0],
            ),
        )
        key = _hop_pool_key(hop)
        _POOL_COUNTER += 1
        _POOL_IN_FLIGHT[key] = _POOL_IN_FLIGHT.get(key, 0) + 1
        _POOL_SEQ[key] = _POOL_COUNTER
        return idx, hop, len(chosen_tier)


def _release_direct_hop(
    hop: DirectHop,
    *,
    ok: bool,
    retry_after_s: float | None = None,
    pool_size: int = 1,
) -> None:
    key = _hop_pool_key(hop)
    with _POOL_LOCK:
        cur = _POOL_IN_FLIGHT.get(key, 0)
        if cur <= 1:
            _POOL_IN_FLIGHT.pop(key, None)
        else:
            _POOL_IN_FLIGHT[key] = cur - 1
        if ok:
            _POOL_COOLDOWN_UNTIL.pop(key, None)
        elif pool_size > 1:
            wait = (
                retry_after_s
                if retry_after_s is not None and retry_after_s > 0
                else DEFAULT_HOP_COOLDOWN_S
            )
            until = time.monotonic() + min(float(wait), 60.0)
            if until > _POOL_COOLDOWN_UNTIL.get(key, 0.0):
                _POOL_COOLDOWN_UNTIL[key] = until


def _note_direct_stage(stage: str, status: str) -> None:
    """Studio live steps when an ask slot is bound. No-op otherwise."""
    try:
        from dms_core.ask_stream import note_stage

        note_stage(stage, status)
    except Exception:
        return


def _hop_key(hop: DirectHop, keys: Mapping[str, str]) -> str:
    if _is_loopback(hop.url) or not hop.key_name:
        return ""
    if hop.key_name == "nvidia":
        return str(keys.get("NVIDIA_API_KEY") or "")
    if hop.key_name == "gemini":
        return str(keys.get("GEMINI_API_KEY") or keys.get("GOOGLE_API_KEY") or "")
    return str(keys.get(hop.key_name) or "")


def _openai_body(body: Mapping[str, Any], model: str) -> dict[str, Any]:
    sent = dict(body)
    sent.pop("role", None)
    sent["model"] = model
    return sent


def _openai_empty(reply: Any) -> bool:
    """True when a 200 completion has no assistant text and no tool calls."""
    if not isinstance(reply, dict):
        return True
    choices = reply.get("choices")
    if not isinstance(choices, list) or not choices:
        return True
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else first
    if not isinstance(message, dict):
        return True
    if message.get("tool_calls"):
        return False
    content = message.get("content")
    return not (isinstance(content, str) and content.strip())


def _stamp_direct(reply: Any, hop: DirectHop) -> Any:
    """Fill served_provider / served_model on a hop reply. Never logs keys."""
    if not isinstance(reply, dict):
        return reply
    if hop.key_name:
        provider = hop.key_name
    elif "cursor" in hop.model.lower():
        provider = "cursor-agent"
    elif _is_loopback(hop.url):
        provider = "claude-code"
    else:
        provider = "llm_direct"
    raw_model = str(reply.get("served_model") or reply.get("model") or "").strip()
    if "/" in raw_model:
        head, _, tail = raw_model.partition("/")
        if not reply.get("served_provider"):
            provider = str(reply.get("served_provider") or head or provider)
        raw_model = tail or raw_model
    if not str(reply.get("served_provider") or "").strip():
        reply["served_provider"] = provider
    if not raw_model:
        # The provider named no model. The asked name is not evidence of which ran.
        return reply
    if not str(reply.get("served_model") or "").strip():
        reply["served_model"] = raw_model
    if not str(reply.get("model") or "").strip() or "/" not in str(reply.get("model") or ""):
        reply["model"] = f"{reply['served_provider']}/{reply['served_model']}"
    return reply


def _walkable(exc: OvCallError) -> bool:
    if exc.timed_out or exc.code in {CODE_UNREACHABLE, CODE_UNREADABLE}:
        return True
    status = exc.status
    if status is None:
        return False
    if status in WALK_STATUSES:
        return True
    return status >= 500


def _post_direct(
    body: Mapping[str, Any],
    *,
    upstream_s: float,
    deadline: float | None,
    default_wait_s: float,
    post: Post | None,
    model: str = "",
) -> Any:
    hops = direct_hops()
    if model:
        hops = list(dict.fromkeys(DirectHop(hop.url, model, hop.key_name) for hop in hops))
    keys = load_direct_keys()
    sent_base = dict(body)
    budget = _OUTPUT_BUDGET.get()
    if budget is not None and sent_base.get("max_tokens") is None:
        sent_base["max_tokens"] = budget
    end = deadline if deadline is not None else _DEADLINE.get()
    if end is None:
        end = time.monotonic() + max(0.0, float(default_wait_s))
    upstream = max(1.0, float(upstream_s))
    last: OvCallError | None = None
    tried: set[int] = set()
    attempts = 0
    while True:
        picked = _acquire_direct_hop(hops, tried)
        if picked is None:
            break
        index, hop, pool_size = picked
        tried.add(index)
        attempts += 1
        left = end - time.monotonic()
        if left <= 0:
            _release_direct_hop(hop, ok=False, pool_size=pool_size)
            raise OvCallError(CODE_DEADLINE, attempts=attempts - 1)
        headers = {"Content-Type": "application/json"}
        key = _hop_key(hop, keys)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        target = _chat_url(hop.url)
        payload = _openai_body(sent_base, hop.model)
        _note_direct_stage("find", "started")
        hop_started = time.monotonic()
        _LOG.info("llm_direct hop=%s model=%s", index, hop.model)
        ok_hop = False
        retry_hint: float | None = None
        try:
            reply = _send(target, headers, payload, min(upstream, left + upstream), post)
        except OvCallError as exc:
            last = exc
            last.attempts = attempts
            retry_hint = exc.retry_after_s
            _LOG.info(
                "llm_direct hop=%s model=%s status=%s latency_ms=%.0f",
                index,
                hop.model,
                exc.status,
                (time.monotonic() - hop_started) * 1000.0,
            )
            if len(tried) < len(hops) and _walkable(exc):
                _LOG.info("llm_direct walk hop=%s status=%s", hop.model, exc.status)
                continue
            _note_direct_stage("find", "failed")
            raise
        else:
            if _openai_empty(reply):
                _LOG.info(
                    "llm_direct empty_reply hop=%s model=%s latency_ms=%.0f",
                    index,
                    hop.model,
                    (time.monotonic() - hop_started) * 1000.0,
                )
                if len(tried) < len(hops):
                    continue
                raise OvCallError(CODE_UNREADABLE, status=200)
            ok_hop = True
            reply["served_reported"] = reply.get("served_model") or reply.get("model") or ""
            _LOG.info(
                "llm_direct hop=%s model=%s status=200 latency_ms=%.0f",
                index,
                hop.model,
                (time.monotonic() - hop_started) * 1000.0,
            )
            _note_direct_stage("find", "done")
            return _stamp_direct(reply, hop)
        finally:
            _release_direct_hop(
                hop, ok=ok_hop, retry_after_s=retry_hint, pool_size=pool_size
            )
    if last is not None:
        raise last
    raise OvCallError(CODE_DIRECT_HOPS_INVALID)


# ------------------------------------------------------------------ signed calls
#: What Gemini takes where a signature is missing (its own documentation:
#: https://ai.google.dev/gemini-api/docs/thought-signatures).
UNSIGNED = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def _called(messages: Any) -> bool:
    """True when an earlier answer in this conversation called a tool."""
    return isinstance(messages, list) and any(
        isinstance(m, Mapping) and m.get("tool_calls") for m in messages
    )


def _signed(messages: list[Any], *, sign: bool) -> list[Any]:
    """The conversation with a signature beside the first call of each answer, or with none.

    Gemini 3 refuses the whole conversation (HTTP 400) without it, also when
    another model made the call. A signature that came with the call is kept.
    """
    out: list[Any] = []
    for message in messages:
        calls = message.get("tool_calls") if isinstance(message, Mapping) else None
        if not calls:
            out.append(message)
        elif sign:
            first = {"extra_content": UNSIGNED, **calls[0]}
            out.append({**message, "tool_calls": [first, *calls[1:]]})
        else:
            bare = [{k: v for k, v in call.items() if k != "extra_content"} for call in calls]
            out.append({**message, "tool_calls": bare})
    return out


# ------------------------------------------------------------------ the call
def post_chat(body: Mapping[str, Any], **kwargs: Any) -> Any:
    """:func:`_post_chat`, held to the adopted model when a pin is set (MODEL-PIN-01).

    Off (no ``DMS_MODEL_PIN_FILE``) this is one plain pass through. Pinned, the
    direct hops carry the pinned name, the OpenVault path still sends none, and
    a reply naming any other model is refused. ``last_good`` stands in for a
    pinned name that is gone only inside a lane that says so on its answer
    (``model_pin.noting_fallback``). Everywhere else that is ``model_gone``.
    """
    try:
        pin = model_pin.load()
    except model_pin.PinInvalid:
        raise OvModelPin(CODE_MODEL_PIN_INVALID) from None
    if pin is None:
        return _post_chat(body, **kwargs)
    wanted = pin.model
    try:
        reply = _post_chat(body, model=wanted, **kwargs)
    except OvCallError as exc:
        if exc.status not in (404, 410):
            raise
        if not pin.last_good or not model_pin.can_say_fallback():
            raise OvModelPin(CODE_MODEL_GONE, status=exc.status) from None
        wanted = pin.last_good
        try:
            reply = _post_chat(body, model=wanted, **kwargs)
        except OvCallError as again:
            if again.status not in (404, 410):
                raise
            raise OvModelPin(CODE_MODEL_GONE, status=again.status) from None
    served = model_pin.served_name(reply)
    if not model_pin.same(served, wanted, pin):
        if not model_pin.same(served, pin.last_good, pin):
            _LOG.warning("model_pin refused wanted=%s served=%s", wanted, served[:80] or "-")
            raise OvModelPin(CODE_MODEL_NOT_PINNED, status=200)
        wanted = pin.last_good
    if wanted != pin.model:
        if not model_pin.can_say_fallback():
            raise OvModelPin(CODE_MODEL_NOT_PINNED, status=200)
        _LOG.warning("model_pin fallback gone_or_other=%s used=%s", pin.model, wanted)
        model_pin.note_fallback(f"{pin.model} -> {wanted}")
    return reply


def _post_chat(
    body: Mapping[str, Any],
    *,
    egress: Egress,
    upstream_s: float = DEFAULT_UPSTREAM_S,
    deadline: float | None = None,
    default_wait_s: float = DEFAULT_MAX_WAIT_S,
    api_key: str | None = None,
    url: str | None = None,
    default_base: str = "",
    ask_id: str | None = None,
    ask_budget_usd: float | None = None,
    escalate: str | None = None,
    extra_headers: Mapping[str, str] | None = None,
    auth: bool = True,
    post: Post | None = None,
    sleep: Sleep | None = None,
    model: str = "",
) -> Any:
    """POST one chat body to OpenVault and return the decoded JSON reply.

    ``upstream_s`` is the model time the caller allows once OpenVault has
    a slot. ``deadline`` (monotonic) overrides the bound ask deadline. With
    neither, OpenVault may queue for ``default_wait_s``. ``post`` and
    ``sleep`` are test seams; the default is ``httpx.post`` and
    ``time.sleep``. ``auth=False`` sends the caller's ``extra_headers`` as
    the whole credential (``ao_vendor`` builds its own bearer).

    ``egress`` is required: the role and the content classes this call sends.
    When ``body`` names a role, it must be the declared one. With the leave
    gate on, :func:`require_leave` runs after the credential and URL checks
    and before the first byte goes out.

    With ``DMS_LLM_DIRECT=1`` on a demo tenant, the OpenVault URL and ``ov_``
    key are not required and the leave gate is not asked. Hops walk on
    429/402/404/410/5xx/timeout.
    """
    if not isinstance(egress, Egress):
        raise TypeError("egress_declaration_required")
    named = body.get("role") if isinstance(body, Mapping) else None
    if named is not None and named != egress.role:
        raise ValueError("egress_role_mismatch")
    if direct_enabled():
        _require_budget()
        return _post_direct(
            body,
            upstream_s=upstream_s,
            deadline=deadline,
            default_wait_s=default_wait_s,
            post=post,
            model=model,
        )
    fixed: dict[str, str] = {"Content-Type": "application/json"}
    if auth:
        key = api_key if api_key is not None else load_api_key()
        if not key:
            raise OvCallError(CODE_KEY_MISSING)
        fixed["Authorization"] = f"Bearer {key}"
    target = url or ""
    if not target:
        base = base_url(default_base)
        if not base:
            raise OvCallError(CODE_URL_MISSING)
        target = base + CHAT_PATH
    if extra_headers:
        fixed.update(extra_headers)
    fixed.update(ask_headers(ask_id=ask_id, ask_budget_usd=ask_budget_usd, escalate=escalate))
    require_leave(egress, api_key=api_key if auth else None, default_base=default_base)
    _require_budget()
    end = deadline if deadline is not None else _DEADLINE.get()
    if end is None:
        end = time.monotonic() + max(0.0, float(default_wait_s))
    upstream = max(1.0, float(upstream_s))
    nap = sleep or _sleep
    sent = dict(body)
    budget = _OUTPUT_BUDGET.get()
    if budget is not None and sent.get("max_tokens") is None:
        sent["max_tokens"] = budget
    # SIGNED-CALLS-01: OpenVault picks the model for each turn and does not try the next one
    # after a 400. What one model needs and another refuses is sent both ways, once each.
    signed = _called(sent.get("messages"))
    if signed:
        sent["messages"] = _signed(sent["messages"], sign=True)
    # BUSY-LINE-01: with the setting on, a busy answer waits its turn. Time in the
    # line is not counted against this call's own deadline (the 3 s first hop finds a
    # dead OpenVault; a 429 shows it is alive).
    lined = ov_line.wait_budget_s() > 0
    person = current_owner() or ""
    allowance = end - time.monotonic()
    waiting = lined and ov_line.LINE.crowded()
    busy_seen: OvBusy | None = None
    attempt = 0
    while True:
        # BUSY-LINE-02: nobody is there to read the answer, so nothing more is sent.
        if ov_line.client_gone():
            raise OvCallError(CODE_DEADLINE, attempts=attempt)
        if waiting:
            if not ov_line.LINE.take_turn(person, ov_line.ask_end(_DEADLINE.get())):
                raise busy_seen or OvBusy(status=429, retry_after_s=None)
            end = time.monotonic() + allowance
            bound = _DEADLINE.get()
            if bound is not None:
                end = min(end, bound)
        attempt += 1
        left = end - time.monotonic()
        if left <= 0:
            if waiting:
                ov_line.LINE.gave_up()
            raise OvCallError(CODE_DEADLINE, attempts=attempt - 1)
        # OpenVault clamps the queue wait at 120 s itself (OV#201). Say so here
        # too, and never let one send run past the caller's deadline.
        wait_s = max(0, min(int(left), int(DEFAULT_MAX_WAIT_S)))
        headers = dict(fixed)
        headers[MAX_WAIT_HEADER] = str(wait_s)
        try:
            return _send(target, headers, dict(sent), min(wait_s + upstream, left + upstream), post)
        except OvCallError as exc:
            if not isinstance(exc, OvBusy):
                if exc.status != 400 or not signed:
                    raise
                signed = False
                sent["messages"] = _signed(sent["messages"], sign=False)
                continue
            busy = exc
            busy.attempts = attempt
            if lined:
                busy_seen, waiting = busy, True
                ov_line.LINE.hold(busy.retry_after_s)
                continue
            pause = _retry_pause(busy.retry_after_s, end, attempt)
            if pause is None:
                raise
            nap(pause)
        finally:
            if lined:
                ov_line.LINE.settled()


def _retry_pause(retry_after_s: float | None, end: float, attempt: int) -> float | None:
    """Seconds to wait before another send, or None when it must not retry."""
    if retry_after_s is None or attempt > MAX_RETRIES:
        return None
    pause = max(0.0, retry_after_s) * (1.0 + random.uniform(0.0, JITTER_MAX))
    if pause >= end - time.monotonic():
        return None
    return pause


#: Public name for callers that read a busy answer on another leg (the
#: Cortex ``/v1/insights`` generate post): one retry rule for every leg.
retry_pause = _retry_pause


def _send(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout_s: float,
    post: Post | None,
) -> Any:
    import httpx

    sender = post or httpx.post
    timeout = httpx.Timeout(timeout_s, connect=min(CONNECT_TIMEOUT_S, timeout_s))
    try:
        response = sender(url, headers=headers, json=body, timeout=timeout)
    except httpx.TimeoutException:
        raise OvCallError(CODE_UNREACHABLE, timed_out=True) from None
    except httpx.HTTPError:
        raise OvCallError(CODE_UNREACHABLE) from None
    status = int(getattr(response, "status_code", 0) or 0)
    if status >= 400:
        raise refusal(status, response)
    if not status:
        # A stand-in response with no status code still says no this way.
        check = getattr(response, "raise_for_status", None)
        if callable(check):
            try:
                check()
            except httpx.HTTPStatusError as exc:
                raise refusal(exc.response.status_code, exc.response) from None
    try:
        return response.json()
    except ValueError:
        raise OvCallError(CODE_UNREADABLE, status=status) from None


def refusal(status: int, response: Any) -> OvCallError:
    """Type one non-2xx OpenVault answer. Reads only ``error`` fields and headers."""
    error_type, limited_by = _error_fields(response)
    retry = retry_after_seconds(response)
    common: dict[str, Any] = {
        "status": status,
        "error_type": error_type,
        "limited_by": limited_by,
        "retry_after_s": retry,
    }
    if status in (401, 403):
        return OvCallError(CODE_UNAUTHORIZED, **common)
    if status == 402 and error_type == BUDGET_ERROR_TYPE:
        return OvBudgetStop(**common)
    if status == 429:
        return OvBusy(**common)
    if status == 503 and (retry is not None or "busy" in error_type or "queue" in error_type):
        return OvBusy(**common)
    return OvCallError(f"ov_http_{status}", **common)


def _error_fields(response: Any) -> tuple[str, str]:
    try:
        data = response.json()
    except Exception:  # noqa: BLE001 - a refusal body may be anything
        return "", ""
    if not isinstance(data, dict):
        return "", ""
    err = data.get("error")
    if not isinstance(err, dict):
        err = data.get("detail")
    if not isinstance(err, dict):
        return "", ""
    error_type = err.get("type") or err.get("code") or ""
    limited_by = err.get("limited_by") or ""
    return str(error_type)[:64], str(limited_by)[:32]


def retry_after_seconds(response: Any) -> float | None:
    """Seconds from a Retry-After header: a delay or an HTTP date. None if absent."""
    headers = getattr(response, "headers", None)
    raw = ""
    if headers is not None:
        raw = str(headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if math.isfinite(value):
        return max(0.0, value)
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, when.timestamp() - time.time())


def reply_content(data: Any) -> Any:
    """``choices[0].message.content`` when the reply is a chat envelope, else ``data``."""
    if isinstance(data, dict) and isinstance(data.get("choices"), list) and data["choices"]:
        first = data["choices"][0]
        message = first.get("message") if isinstance(first, dict) else None
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, (str, dict)):
                return content
    return data


__all__ = [
    "ASK_BUDGET_HEADER",
    "ASK_ID_HEADER",
    "CHAT_PATH",
    "MODEL_PIN_TEXT",
    "OvModelPin",
    "CODE_BUDGET",
    "CODE_BUSY",
    "CODE_DIRECT_KEYS_PERMS",
    "CODE_EGRESS_DENIED",
    "DIRECT_FLAG",
    "DIRECT_HOPS_ENV",
    "DIRECT_KEYS_FILE_ENV",
    "DirectHop",
    "EGRESS_FLAG",
    "ESCALATE_HEADER",
    "Egress",
    "EgressDenied",
    "GATE_PATH",
    "MAX_RETRIES",
    "MAX_WAIT_HEADER",
    "OvBudgetStop",
    "Sends",
    "leave_check_enabled",
    "is_egress_denied",
    "require_leave",
    "retry_pause",
    "OvBusy",
    "OvCallError",
    "TenantBudgetDenied",
    "CallCountUnwritable",
    "ask_headers",
    "bind_deadline",
    "busy_reason",
    "busy_text",
    "current_deadline",
    "current_output_budget",
    "direct_enabled",
    "direct_hop_stats",
    "direct_hops",
    "direct_requested",
    "is_production_tenant",
    "output_budget",
    "is_busy_reason",
    "load_api_key",
    "load_direct_keys",
    "post_chat",
    "refusal",
    "reply_content",
    "reset_deadline",
    "reset_direct_pool",
    "retry_after_seconds",
    "retry_from_reason",
    "time_left_s",
    "warn_direct_startup",
]
