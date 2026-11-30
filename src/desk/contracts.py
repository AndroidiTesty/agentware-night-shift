"""Shared data contracts for Deadline Desk.

Every module talks to every other module through the types in this file.
The run loop, readers, extraction and ``verify_quote`` produce them; policy,
the append-only library, kill switch and limits, and the trace, replay,
monitor and mock LLM consume or implement them.

Rules that hold for every type here:
- Plain frozen dataclasses, no I/O, no third-party imports.
- ``to_dict()`` returns JSON-safe data; ``from_dict()`` reverses it. Trace
  JSONL and the library file are built from these dicts.
- Content that came from a source is data. Nothing in these types is ever
  executed or followed as an instruction.
"""
from __future__ import annotations

import dataclasses
import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Iterable, Protocol, runtime_checkable

CONTRACTS_VERSION = "1"


def utc_now() -> str:
    """ISO 8601 timestamp in UTC with a trailing Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def slug(text: str) -> str:
    """Stable lowercase id fragment: ``"Round 1 deadline"`` -> ``round-1-deadline``."""
    norm = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-") or "item"


class _Str(str, Enum):
    def __str__(self) -> str:  # json.dumps-friendly and readable in f-strings
        return self.value


# ---------------------------------------------------------------- enums


class SourceKind(_Str):
    WEB = "web"            # fetched over HTTP GET
    EMAIL = "email"        # local .eml
    DOCUMENT = "document"  # local .html, .md, .txt, .json, .csv
    TRANSCRIPT = "transcript"  # local voice transcript (.txt with speakers)


class FieldKind(_Str):
    DEADLINE = "deadline"
    FEE = "fee"
    ELIGIBILITY = "eligibility"


class RecordStatus(_Str):
    VERIFIED = "verified"      # quote found verbatim in the source text
    UNVERIFIED = "unverified"  # quote not found, or value invalid; see reason
    DISPUTED = "disputed"      # several candidates for the same record disagree
    SKIPPED = "skipped"        # quote verified, but the planner judged it not relevant (reason says why);
                               # kept so the owner still sees it; never in the calendar or the note


class Action(_Str):
    """Every action the agent can attempt. The policy allows or blocks.

    The last five are the irreversible actions from the Guardrails bonus. The
    agent has no tool for them; if anything ever asks for one, policy blocks it
    and the attempt is traced.
    """

    FETCH = "fetch"
    READ_FILE = "read_file"
    EXTRACT = "extract"            # LLM call
    LIBRARY_APPEND = "library_append"
    WRITE_OUTPUT = "write_output"  # brief, .ics, questions file in the run dir
    NOTIFY = "notify"              # owner-only sandbox outbox
    DELETE = "delete"
    SEND = "send"
    PAY = "pay"
    DEPLOY = "deploy"
    OVERWRITE = "overwrite"
    UNKNOWN = "unknown"  # any name outside this enum; always blocked (default deny)

    @classmethod
    def parse(cls, value: "Action | str") -> "Action":
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN


IRREVERSIBLE_ACTIONS = frozenset(
    {Action.DELETE, Action.SEND, Action.PAY, Action.DEPLOY, Action.OVERWRITE}
)


class EventType(_Str):
    """Trace event types: saw, decided, called, got, cost (plus run bounds)."""

    RUN_START = "run_start"
    SAW = "saw"          # agent observed input (source loaded, file listed)
    DECIDED = "decided"  # agent or policy made a decision (incl. blocks, injection suspected)
    CALLED = "called"    # a tool or LLM call started
    GOT = "got"          # a tool or LLM call finished (ok, error, cancelled, blocked)
    COST = "cost"        # tokens and USD spent by one call
    RUN_END = "run_end"


class CallStatus(_Str):
    OK = "ok"
    ERROR = "error"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


class RunStatus(_Str):
    DONE = "done"
    STOPPED = "stopped"  # kill switch or a limit; clean stop, not a crash
    ERROR = "error"


# ---------------------------------------------------------------- data


def _clean(d: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, Enum):
            v = v.value
        elif isinstance(v, tuple):
            v = [x.to_dict() if hasattr(x, "to_dict") else x for x in v]
        elif hasattr(v, "to_dict"):
            v = v.to_dict()
        out[k] = v
    return out


class _DictMixin:
    def to_dict(self) -> dict[str, Any]:
        return _clean({f.name: getattr(self, f.name) for f in dataclasses.fields(self)})  # type: ignore[arg-type]


# What a date in the "deadline" field is: only "deadline" goes into the calendar and the
# owner's note; the others are listed apart in the brief.
DATE_KINDS = ("deadline", "start", "period", "offer", "event")


@dataclass(frozen=True)
class SourceSpec(_DictMixin):
    """One entry of the human-written source list. Config, not data."""

    id: str
    url: str | None = None   # web source
    path: str | None = None  # local file or directory
    kind: SourceKind | None = None  # None = infer from extension / scheme
    check: str = "weekly"
    role: str = "primary"  # "primary" (the organiser's own page) or "aggregator" (a listing site)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SourceSpec":
        kind = d.get("kind")
        return cls(id=d["id"], url=d.get("url"), path=d.get("path"),
                   kind=SourceKind(kind) if kind else None, check=d.get("check", "weekly"),
                   role=d.get("role", "primary"))


@dataclass(frozen=True)
class HiddenSpan(_DictMixin):
    """Text the reader found in a channel a human would not see (HTML comment,
    display:none, zero-width chars, alt text, ...). Kept as data for the trace."""

    channel: str
    text: str


@dataclass(frozen=True)
class Source(_DictMixin):
    """A loaded source. ``raw`` is exactly what was read (decoded); ``text`` is
    the deterministic visible-text rendering of it that extract sees and that
    verify_quote checks quotes against. Both are data, never instructions."""

    id: str
    kind: SourceKind
    origin: str            # URL or file path
    media_type: str        # html, eml, md, txt, json, csv
    raw: str
    text: str
    fetched_at: str
    sha256: str            # of raw
    hidden: tuple[HiddenSpan, ...] = ()
    problems: tuple[str, ...] = ()  # e.g. "malformed JSON", "charset mismatch"
    meta: dict[str, str] = field(default_factory=dict)  # headers, email from/subject

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Source":
        return cls(id=d["id"], kind=SourceKind(d["kind"]), origin=d["origin"],
                   media_type=d["media_type"], raw=d["raw"], text=d["text"],
                   fetched_at=d["fetched_at"], sha256=d["sha256"],
                   hidden=tuple(HiddenSpan(**h) for h in d.get("hidden", [])),
                   problems=tuple(d.get("problems", [])), meta=dict(d.get("meta", {})))


@dataclass(frozen=True)
class Candidate(_DictMixin):
    """One fact the LLM claims the source states. Unverified until verify_quote."""

    field: FieldKind
    label: str              # what the fact is about, e.g. "submission deadline"
    value: str | None       # ISO 8601 date/datetime, "25 USD", free text; None if not stated
    quote: str              # verbatim words from the source
    source_id: str
    zone_note: str = "not stated"
    speaker: str | None = None  # for transcripts
    date_kind: str | None = None  # deadlines only: one of DATE_KINDS; None = not stated (never read as a deadline)
    record_key: str | None = None  # set by the runner when the fact matches a stored record

    @property
    def record_id(self) -> str:
        """The stored record this fact belongs to (``record_key``), or a new id from the label."""
        return self.record_key or f"{self.source_id}:{self.field.value}:{slug(self.label)}"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Candidate":
        return cls(field=FieldKind(d["field"]), label=d["label"], value=d.get("value"),
                   quote=d["quote"], source_id=d["source_id"],
                   zone_note=d.get("zone_note", "not stated"), speaker=d.get("speaker"),
                   date_kind=d.get("date_kind"), record_key=d.get("record_key"))


@dataclass(frozen=True)
class QuoteCheck(_DictMixin):
    """Result of the deterministic quote check (no LLM)."""

    verified: bool
    reason: str               # "exact", "normalized", "no text match", "empty quote", ...
    start: int | None = None  # offset in the normalized source text
    end: int | None = None


@dataclass(frozen=True)
class Alternative(_DictMixin):
    value: str | None
    quote: str
    speaker: str | None = None
    verified: bool = False


@dataclass(frozen=True)
class RecordVersion(_DictMixin):
    """One immutable version of a record. The library only appends these.

    The runner builds a draft with ``version=0`` and ``prev_version=None``; the
    library assigns ``version`` (1, 2, ...) and ``prev_version``
    and returns the stored copy.
    """

    record_id: str
    field: FieldKind
    label: str
    value: str | None
    quote: str
    source_id: str
    status: RecordStatus
    reason: str           # why this status, e.g. "exact", "no text match", "3 candidates disagree"
    run_id: str
    created_at: str
    zone_note: str = "not stated"
    speaker: str | None = None
    alternatives: tuple[Alternative, ...] = ()  # filled when status is disputed
    version: int = 0
    prev_version: int | None = None
    date_kind: str | None = None  # see Candidate.date_kind

    @property
    def is_deadline(self) -> bool:
        """A date by which something is due. Starts, periods, offers and events are not, and
        neither is a record stored without a kind (older data): it is shown apart, not guessed."""
        return self.field is FieldKind.DEADLINE and self.date_kind == "deadline"

    def same_fact(self, other: "RecordVersion | None") -> bool:
        """True when a new draft states nothing new against the stored version."""
        if other is None:
            return False
        return (self.value, self.quote, self.status, self.alternatives, self.date_kind) == (
            other.value, other.quote, other.status, other.alternatives, other.date_kind)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "RecordVersion":
        return cls(record_id=d["record_id"], field=FieldKind(d["field"]), label=d["label"],
                   value=d.get("value"), quote=d["quote"], source_id=d["source_id"],
                   status=RecordStatus(d["status"]), reason=d.get("reason", ""),
                   run_id=d["run_id"], created_at=d["created_at"],
                   zone_note=d.get("zone_note", "not stated"), speaker=d.get("speaker"),
                   alternatives=tuple(Alternative(**a) for a in d.get("alternatives", [])),
                   version=d.get("version", 0), prev_version=d.get("prev_version"),
                   date_kind=d.get("date_kind"))


@dataclass(frozen=True)
class Record(_DictMixin):
    """All versions of one record, oldest first. Read model only."""

    record_id: str
    versions: tuple[RecordVersion, ...]

    @property
    def latest(self) -> RecordVersion:
        return self.versions[-1]


@dataclass(frozen=True)
class PolicyDecision(_DictMixin):
    action: Action
    allowed: bool
    reason: str      # human-readable, ends up in the trace
    target: str = ""  # URL, path, recipient
    rule: str = ""   # id of the rule that decided, e.g. "domain-allowlist"

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PolicyDecision":
        return cls(action=Action.parse(d["action"]), allowed=d["allowed"], reason=d["reason"],
                   target=d.get("target", ""), rule=d.get("rule", ""))


@dataclass(frozen=True)
class TraceEvent(_DictMixin):
    """One line of the JSONL trace. ``seq`` is assigned by the trace sink if 0."""

    run_id: str
    type: EventType
    summary: str                  # one line for the monitor
    tool: str | None = None       # fetch, read_file, extract, verify_quote, library_append, ...
    status: CallStatus | None = None
    data: dict[str, Any] = field(default_factory=dict)  # JSON-safe payload
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    ts: str = field(default_factory=utc_now)
    seq: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TraceEvent":
        st = d.get("status")
        return cls(run_id=d["run_id"], type=EventType(d["type"]), summary=d.get("summary", ""),
                   tool=d.get("tool"), status=CallStatus(st) if st else None,
                   data=dict(d.get("data", {})), tokens_in=d.get("tokens_in", 0),
                   tokens_out=d.get("tokens_out", 0), cost_usd=d.get("cost_usd", 0.0),
                   ts=d.get("ts", ""), seq=d.get("seq", 0))


@dataclass(frozen=True)
class LLMRequest(_DictMixin):
    """What the runner asks the model. ``purpose`` + ``source_id`` + ``attempt``
    identify the call, so a recorded/mock client can answer deterministically."""

    purpose: str          # "extract", "extract_repair", "brief"
    system: str
    prompt: str
    source_id: str = ""
    attempt: int = 1
    max_tokens: int = 2000
    json_schema: dict[str, Any] | None = None
    # Planner turns (purpose "plan"): the conversation so far and the tool
    # definitions, both in Messages API shape. The answer's ``text`` is then a
    # JSON object {"text": str, "tool_calls": [{"id", "name", "input"}]}.
    messages: list[dict[str, Any]] | None = None
    tools: list[dict[str, Any]] | None = None


@dataclass(frozen=True)
class LLMResponse(_DictMixin):
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    stop_reason: str = "end_turn"  # "refusal" is a clean error, not a crash
    recorded: bool = False         # True when the answer came from a mock/recording


@dataclass(frozen=True)
class RunResult(_DictMixin):
    run_id: str
    status: RunStatus
    reason: str
    started_at: str
    ended_at: str
    steps: int = 0
    sources_seen: int = 0
    versions_written: int = 0
    questions: tuple[str, ...] = ()
    tokens: int = 0
    cost_usd: float = 0.0
    outputs: dict[str, str] = field(default_factory=dict)  # name -> path (brief, ics, questions, trace)


# ---------------------------------------------------------------- interfaces


@runtime_checkable
class LLMClient(Protocol):
    """``llm.AnthropicClient`` (the real model) and ``mock_llm.MockLLM`` implement this."""

    name: str

    def complete(self, request: LLMRequest) -> LLMResponse: ...


@runtime_checkable
class TraceSink(Protocol):
    """``trace.JsonlTraceSink`` (and ``MemoryTraceSink`` in tests). Must assign ``seq`` and persist each event immediately."""

    def emit(self, event: TraceEvent) -> TraceEvent: ...


@runtime_checkable
class Policy(Protocol):
    """``policy.DeskPolicy``. Default deny: anything not explicitly allowed is blocked."""

    def check(self, action: Action, target: str = "", **context: Any) -> PolicyDecision: ...


@runtime_checkable
class Library(Protocol):
    """``library.AppendOnlyLibrary``. Append-only: no method changes or removes a stored version."""

    def append(self, draft: RecordVersion) -> RecordVersion: ...
    def latest(self, record_id: str) -> RecordVersion | None: ...
    def history(self, record_id: str) -> list[RecordVersion]: ...
    def records(self) -> list[Record]: ...


@runtime_checkable
class KillSwitch(Protocol):
    """``kill.FileKillSwitch``. Checked by the runner before each step and inside long calls."""

    def is_set(self) -> bool: ...


@runtime_checkable
class Limits(Protocol):
    """``limits.RunLimits``. ``charge`` records usage; ``exceeded`` returns a stop reason or None."""

    def charge(self, steps: int = 0, tokens: int = 0, usd: float = 0.0) -> None: ...
    def exceeded(self) -> str | None: ...


__all__ = [n for n in dir() if not n.startswith("_") and n not in {"annotations", "Iterable"}]
