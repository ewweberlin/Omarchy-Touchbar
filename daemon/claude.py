"""What Claude Code is doing, read from the files our Claude Code hooks write.

Port of the status model in nokzon/touchbar-claude (MIT). Claude Code runs
`claude/touchbar-claude-hook` on its lifecycle events; the hook keeps one small
file per session under $XDG_STATE_HOME/omarchy-touchbar/claude:

    sessions/<id>  "state since workStart updated tool"   (epoch seconds)
    meta/<id>      transcript, cwd, -, ancestor pids, project, branch
    status/<id>.json  the last status-line payload (plan limits, context size)

The daemon only reads these. Nothing here runs a command except the Hyprland
lookup when the user taps to jump to the session.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config

DONE_HOLD = 60.0  # celebrate this long after a reply, then back to idle
STALE_WORKING = 20 * 60.0
ABANDONED = 12 * 3600.0
POLL_SECONDS = 0.4
LIMITS_FRESH = 5 * 60.0

SPINNER_VERBS = (
    "Forging", "Herding", "Stewing", "Brewing", "Ideating", "Crafting", "Honking",
    "Hustling", "Whirring", "Thinking", "Clauding", "Doodling", "Noodling", "Hatching",
    "Finagling", "Churning", "Shucking", "Puttering", "Tinkering", "Moseying", "Conjuring",
    "Mustering", "Wrangling", "Pondering", "Crunching", "Cogitating", "Marinating", "Simmering",
)

_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def data_dir() -> Path:
    return config.STATE_DIR / "claude"


def tool_label(tool: str) -> str:
    if not tool:
        return "Thinking"
    if tool in ("Bash", "BashOutput", "KillShell", "Monitor"):
        return "Running a command"
    if tool in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
        return "Editing files"
    if tool == "Read":
        return "Reading files"
    if tool in ("Grep", "Glob", "LS"):
        return "Searching the code"
    if tool in ("WebFetch", "WebSearch"):
        return "Browsing the web"
    if tool in ("Task", "Agent"):
        return "Running a subagent"
    if tool in ("TodoWrite", "TaskCreate", "TaskUpdate"):
        return "Planning"
    if tool.startswith("mcp__"):
        return "Using a tool"
    return tool


def duration(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60}s"
    return f"{s // 3600}h {s % 3600 // 60}m"


def base_model(model_id: str) -> str:
    return re.sub(r"[-@][0-9]{8}$", "", model_id.replace("[1m]", ""))


def pretty_model(model_id: str) -> str:
    """claude-opus-5-5 -> Opus 5.5, claude-3-5-sonnet-20241022 -> Sonnet 3.5."""
    if not model_id.startswith("claude-"):
        return model_id
    parts = base_model(model_id)[7:].split("-")

    def is_number(part: str) -> bool:
        return bool(part) and all(ch.isdigit() or ch == "." for ch in part)

    family = next((p for p in parts if not is_number(p)), None)
    if not family:
        return model_id
    version = ".".join(p for p in parts if is_number(p) and len(p) <= 3)
    return family[:1].upper() + family[1:] + (f" {version}" if version else "")


def compact_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.0f}M" if n % 1_000_000 == 0 else f"{n / 1_000_000:.1f}M"
    if n >= 1000:
        return f"{round(n / 1000)}k"
    return str(n)


def reset_in(epoch: float, now: float | None = None) -> str:
    now = time.time() if now is None else now
    m = int(max(0.0, epoch - now) / 60)
    if m >= 24 * 60:
        return f"{m // 1440}d{m % 1440 // 60}h"
    return f"{m // 60}h{m % 60}m" if m >= 60 else f"{m}m"


@dataclass
class Session:
    id: str
    state: str
    since: float
    work_start: float
    updated: float
    tool: str


@dataclass
class Details:
    model: str = ""
    effort: str = ""
    context_tokens: int = 0
    last_reply: float | None = None
    project: str = ""
    branch: str = ""
    context_limit: int | None = None
    five_hour: float | None = None
    five_reset: float | None = None
    week: float | None = None
    week_reset: float | None = None

    @property
    def empty(self) -> bool:
        return not (self.model or self.context_tokens or self.project)

    def as_dict(self) -> dict:
        return {
            "model": pretty_model(self.model) if self.model else "",
            "effort": self.effort,
            "context_tokens": self.context_tokens,
            "context_limit": self.context_limit,
            "five_hour": self.five_hour,
            "five_reset": self.five_reset,
            "week": self.week,
            "week_reset": self.week_reset,
            "project": self.project,
            "branch": self.branch,
        }


@dataclass
class _Transcript:
    offset: int = 0
    tail: bytes = b""
    details: Details = field(default_factory=Details)


class TranscriptReader:
    """Reads Claude Code transcripts incrementally (only appended bytes)."""

    def __init__(self) -> None:
        self._cache: dict[str, _Transcript] = {}

    def details(self, path: str) -> Details | None:
        try:
            size = os.path.getsize(path)
        except OSError:
            return None
        cache = self._cache.get(path) or _Transcript()
        if size < cache.offset:
            cache = _Transcript()
        if size > cache.offset:
            try:
                with open(path, "rb") as handle:
                    handle.seek(cache.offset)
                    # A resumed session can have a huge transcript; only the
                    # latest replies matter, so start near the end first time.
                    if cache.offset == 0 and size > 4 * 1024 * 1024:
                        handle.seek(size - 4 * 1024 * 1024)
                    new = handle.read()
                    cache.offset = handle.tell()
            except OSError:
                return cache.details
            lines = (cache.tail + new).split(b"\n")
            cache.tail = lines.pop()
            for line in lines:
                if line:
                    self._apply(line, cache.details)
        self._cache[path] = cache
        return cache.details

    @staticmethod
    def _apply(line: bytes, d: Details) -> None:
        try:
            obj = json.loads(line)
        except ValueError:
            return
        if not isinstance(obj, dict) or obj.get("isSidechain") is True:
            return
        if obj.get("subtype") == "compact_boundary":
            d.context_tokens = 0
        if obj.get("type") != "assistant":
            return
        msg = obj.get("message")
        if not isinstance(msg, dict):
            return
        model = msg.get("model")
        if not isinstance(model, str) or model == "<synthetic>":
            return
        usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}

        def n(key: str) -> int:
            value = usage.get(key)
            return value if isinstance(value, int) else 0

        d.model = model
        effort = obj.get("effort")
        d.effort = effort if isinstance(effort, str) else ""
        d.last_reply = _iso_epoch(obj.get("timestamp"))
        ctx = n("input_tokens") + n("cache_read_input_tokens") + n("cache_creation_input_tokens")
        if ctx > 0:
            d.context_tokens = ctx


def _iso_epoch(value) -> float | None:
    if not isinstance(value, str):
        return None
    from datetime import datetime

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _read_limits(path: Path, d: Details, now: float) -> None:
    """Fill context limit and plan usage from the status-line capture.

    Only Claude Code sessions that run a status line write this. Plan usage is
    account-wide, so it is shown only while it is recent (see the original's
    "Why can't I see my usage limits?").
    """
    if d.last_reply is None:
        return
    try:
        saved = path.stat().st_mtime
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(obj, dict) or saved <= d.last_reply - 10:
        return
    window = obj.get("context_window")
    model = obj.get("model")
    if (
        isinstance(window, dict)
        and window.get("current_usage") is not None
        and isinstance(model, dict)
        and isinstance(model.get("id"), str)
        and base_model(model["id"]) == base_model(d.model)
    ):
        size = window.get("context_window_size")
        if isinstance(size, int) and size > 0:
            d.context_limit = size
    limits = obj.get("rate_limits")
    if saved >= d.last_reply and now - d.last_reply <= LIMITS_FRESH and isinstance(limits, dict):
        for key, used_attr, reset_attr in (
            ("five_hour", "five_hour", "five_reset"),
            ("seven_day", "week", "week_reset"),
        ):
            w = limits.get(key)
            if not isinstance(w, dict):
                continue
            used, reset = w.get("used_percentage"), w.get("resets_at")
            if isinstance(used, (int, float)) and isinstance(reset, (int, float)) and reset > now:
                setattr(d, used_attr, float(used))
                setattr(d, reset_attr, float(reset))


class ClaudeStatus:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or data_dir()
        self.mood = "idle"
        self.anim_start = time.monotonic()
        self.sessions: list[Session] = []
        self._last_poll = 0.0
        self._reader = TranscriptReader()
        self._detail_cache: tuple[float, str | None, dict] | None = None
        self._preview: tuple[str, float] | None = None
        self._preview_sig: tuple[int, int] = (0, 0)

    # -- polling -------------------------------------------------------------

    def tick(self, now: float | None = None) -> bool:
        """Re-read the session files at most every POLL_SECONDS.

        Returns True when the mood changed (which restarts the animation).
        """
        now = time.monotonic() if now is None else now
        if now - self._last_poll < POLL_SECONDS:
            return False
        self._last_poll = now
        self.sessions = self._read_sessions()
        mood = self._compute_mood()
        self._check_preview_request(now)
        if self._preview:
            if now < self._preview[1]:
                mood = self._preview[0]
            else:
                self._preview = None
        if mood == self.mood:
            return False
        self.mood = mood
        self.anim_start = now
        return True

    def start_preview(self, mood: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if mood not in ("idle", "working", "waiting", "done"):
            return
        self._preview = (mood, now + (20.0 if mood == "done" else 12.0))
        self.mood = ""  # force a change so the animation restarts
        self._last_poll = 0.0

    def _check_preview_request(self, now: float) -> None:
        """`echo working > $XDG_RUNTIME_DIR/omarchy-touchbar/claude-preview`
        plays that animation, like the original's "Preview animation" menu."""
        path = config.RUNTIME_DIR / "claude-preview"
        try:
            stat = path.stat()
        except OSError:
            return
        sig = (stat.st_mtime_ns, stat.st_size)
        if sig == self._preview_sig:
            return
        self._preview_sig = sig
        try:
            mood = path.read_text(encoding="utf-8").strip()
        except OSError:
            return
        if mood in ("idle", "working", "waiting", "done"):
            self._preview = (mood, now + (20.0 if mood == "done" else 12.0))
            self.mood = ""  # restart the animation even for the current mood

    def _read_sessions(self) -> list[Session]:
        directory = self.root / "sessions"
        try:
            names = os.listdir(directory)
        except OSError:
            return []
        wall = time.time()
        out = []
        for name in names:
            if name.startswith(".") or name.endswith(".tmp"):
                continue
            path = directory / name
            try:
                raw = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            parts = raw.split(" ", 4)
            if len(parts) < 4:
                continue
            try:
                since, work, updated = float(parts[1]), float(parts[2]), float(parts[3])
            except ValueError:
                continue
            if wall - updated > ABANDONED:
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            out.append(
                Session(name, parts[0], since, work, updated, parts[4] if len(parts) > 4 else "")
            )
        return out

    # -- groups --------------------------------------------------------------

    def working(self) -> list[Session]:
        wall = time.time()
        return [s for s in self.sessions if s.state == "working" and wall - s.updated < STALE_WORKING]

    def waiting(self) -> list[Session]:
        return [s for s in self.sessions if s.state == "waiting"]

    def done(self) -> list[Session]:
        wall = time.time()
        return [s for s in self.sessions if s.state == "done" and wall - s.since < DONE_HOLD]

    def _compute_mood(self) -> str:
        if self.waiting():
            return "waiting"
        if self.working():
            return "working"
        if self.done():
            return "done"
        return "idle"

    def focus_session(self) -> Session | None:
        group = {
            "waiting": self.waiting,
            "working": self.working,
            "done": self.done,
        }.get(self.mood, lambda: self.sessions)()
        group = group or self.sessions
        return max(group, key=lambda s: s.updated) if group else None

    # -- text ----------------------------------------------------------------

    def elapsed(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        return max(0.0, now - self.anim_start)

    def scene(self, now: float | None = None) -> dict:
        t = self.elapsed(now)
        wall = time.time()
        preview = self._preview is not None
        mood = self.mood or "idle"
        if mood == "waiting":
            n = len(self.waiting())
            sub = f"{n} sessions are asking for permission" if n > 1 else "Claude is asking for permission"
            return {"mood": mood, "t": t, "title": "Needs you", "subtitle": sub}
        if mood == "working":
            dots = "." * (int(t * 2.5) % 4)
            work = sorted(self.working(), key=lambda s: s.updated, reverse=True)
            if work and not preview:
                s = work[0]
                sub = f"{tool_label(s.tool)} · {duration(wall - s.work_start)}"
                if len(work) > 1:
                    sub += f" · {len(work)} sessions"
            else:
                sub = f"Editing files · {duration(t)}"
            seed = int(work[0].work_start if work else 0) % len(SPINNER_VERBS)
            verb = SPINNER_VERBS[(seed + int(t / 3.2) * 11) % len(SPINNER_VERBS)]
            return {"mood": mood, "t": t, "title": verb + dots, "subtitle": sub}
        if mood == "done":
            sub = "All finished"
            done = self.done()
            if done and not preview:
                s = max(done, key=lambda s: s.since)
                if s.work_start > 0 and s.since > s.work_start:
                    sub = f"Finished in {duration(s.since - s.work_start)}"
            return {"mood": mood, "t": t, "title": "Done!", "subtitle": sub}
        return {"mood": "idle", "t": t, "title": "Ready", "subtitle": "Waiting for your prompt"}

    # -- details -------------------------------------------------------------

    def _meta(self, sid: str) -> list[str]:
        if not _SAFE_ID.match(sid):
            return []
        try:
            return (self.root / "meta" / sid).read_text(encoding="utf-8").split("\n")
        except OSError:
            return []

    def details(self, now: float | None = None) -> dict | None:
        """Model, context and plan usage for the focus session (cached 1s)."""
        now = time.monotonic() if now is None else now
        session = self.focus_session()
        sid = session.id if session else None
        cache = self._detail_cache
        if cache and now - cache[0] < 1.0 and cache[1] == sid:
            return cache[2]
        result: dict | None = None
        if sid:
            lines = self._meta(sid)
            if len(lines) > 1:
                base = self._reader.details(lines[0]) or Details()
                d = Details(
                    model=base.model,
                    effort=base.effort,
                    context_tokens=base.context_tokens,
                    last_reply=base.last_reply,
                    project=lines[4] if len(lines) > 5 else os.path.basename(lines[1]),
                    branch=lines[5] if len(lines) > 5 else "",
                )
                _read_limits(self.root / "status" / f"{sid}.json", d, time.time())
                result = None if d.empty else d.as_dict()
        self._detail_cache = (now, sid, result)
        return result

    # -- jump to the session -------------------------------------------------

    def session_pids(self) -> list[int]:
        session = self.focus_session()
        if not session:
            return []
        lines = self._meta(session.id)
        chain = lines[3] if len(lines) > 3 else ""
        pids = []
        for token in chain.split():
            try:
                pids.append(int(token))
            except ValueError:
                continue
        return pids


def window_for_pids(pids: list[int], clients: list) -> str | None:
    """The Hyprland window owning the nearest live ancestor of the session.

    The hook records the Claude process's ancestors (claude, shell, terminal,
    ...). The first one that owns a window is the terminal hosting the session.
    """
    by_pid: dict[int, str] = {}
    for client in clients if isinstance(clients, list) else []:
        if not isinstance(client, dict):
            continue
        try:
            pid = int(client.get("pid"))
        except (TypeError, ValueError):
            continue
        address = client.get("address") or ""
        if pid > 0 and address and pid not in by_pid:
            by_pid[pid] = address
    for pid in pids:
        if pid in by_pid:
            return by_pid[pid]
    return None


__all__ = [
    "ClaudeStatus",
    "SPINNER_VERBS",
    "compact_tokens",
    "data_dir",
    "duration",
    "pretty_model",
    "reset_in",
    "tool_label",
    "window_for_pids",
]
