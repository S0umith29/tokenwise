from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from .security import open_readonly, safe_read_path

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0  # all cache writes (5-minute + 1-hour)
    cache_read_input_tokens: int = 0
    # Portion of cache_creation_input_tokens written with the 1-hour TTL, which
    # is billed at a higher rate than the default 5-minute TTL.
    cache_write_1h_tokens: int = 0


class AssistantTurn(BaseModel):
    uuid: str
    message_id: str = ""  # Anthropic message id; the same message is often logged many times
    session_id: str
    project_slug: str
    timestamp: datetime
    model: str
    usage: TokenUsage


class Session(BaseModel):
    session_id: str
    project_slug: str
    project_path: str = ""  # real path from cwd field on user messages
    turns: list[AssistantTurn] = Field(default_factory=list)

    @property
    def project_name(self) -> str:
        if self.project_path:
            return Path(self.project_path).name
        # Fallback: last dash-separated token of slug
        return self.project_slug.rstrip("-").rsplit("-", 1)[-1] or self.project_slug

    @property
    def start_time(self) -> datetime | None:
        return self.turns[0].timestamp if self.turns else None

    @property
    def end_time(self) -> datetime | None:
        return self.turns[-1].timestamp if self.turns else None

    @property
    def total_input(self) -> int:
        return sum(t.usage.input_tokens for t in self.turns)

    @property
    def total_output(self) -> int:
        return sum(t.usage.output_tokens for t in self.turns)

    @property
    def total_cache_write(self) -> int:
        return sum(t.usage.cache_creation_input_tokens for t in self.turns)

    @property
    def total_cache_read(self) -> int:
        return sum(t.usage.cache_read_input_tokens for t in self.turns)

    @property
    def total_tokens(self) -> int:
        return self.total_input + self.total_output + self.total_cache_write + self.total_cache_read

    @property
    def primary_model(self) -> str:
        if not self.turns:
            return "unknown"
        counts: dict[str, int] = {}
        for t in self.turns:
            if t.model and t.model != "<synthetic>":
                counts[t.model] = counts.get(t.model, 0) + 1
        return max(counts, key=lambda m: counts[m]) if counts else "unknown"


def _parse_jsonl(path: Path) -> Iterator[dict]:
    safe_read_path(path)  # path-safety guard — raises if path escapes allowed roots
    with open_readonly(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def parse_session(jsonl_path: Path, project_slug: str) -> Session:
    session_id = jsonl_path.stem
    session = Session(session_id=session_id, project_slug=project_slug)

    for record in _parse_jsonl(jsonl_path):
        rtype = record.get("type")

        # Pick up real working directory from any user message
        if rtype == "user" and not session.project_path:
            cwd = record.get("cwd", "")
            if cwd:
                session.project_path = cwd

        elif rtype == "assistant":
            msg = record.get("message", {})
            raw_usage = msg.get("usage")
            model = msg.get("model", "")

            # Skip synthetic/empty turns
            if not raw_usage or model == "<synthetic>":
                continue

            # Skip if all counts are zero
            input_tok = max(0, raw_usage.get("input_tokens", 0) or 0)
            output_tok = max(0, raw_usage.get("output_tokens", 0) or 0)
            cache_create = max(0, raw_usage.get("cache_creation_input_tokens", 0) or 0)
            cache_read = max(0, raw_usage.get("cache_read_input_tokens", 0) or 0)

            if input_tok == output_tok == cache_create == cache_read == 0:
                continue

            breakdown = raw_usage.get("cache_creation")
            write_1h = 0
            if isinstance(breakdown, dict):
                write_1h = breakdown.get("ephemeral_1h_input_tokens", 0) or 0
                if not isinstance(write_1h, int):
                    write_1h = 0
            write_1h = min(max(0, write_1h), cache_create)

            ts_str = record.get("timestamp", "")
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                # Without a timestamp we can't place the turn on a day; skip it
                # rather than silently counting it as "now".
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)

            turn = AssistantTurn(
                uuid=record.get("uuid", ""),
                message_id=str(msg.get("id") or ""),
                session_id=session_id,
                project_slug=project_slug,
                timestamp=ts,
                model=model,
                usage=TokenUsage(
                    input_tokens=input_tok,
                    output_tokens=output_tok,
                    cache_creation_input_tokens=cache_create,
                    cache_read_input_tokens=cache_read,
                    cache_write_1h_tokens=write_1h,
                ),
            )
            session.turns.append(turn)

    session.turns = _dedupe_turns(session.turns)
    return session


def _turn_size(turn: AssistantTurn) -> tuple[int, int]:
    u = turn.usage
    return (
        u.output_tokens,
        u.input_tokens + u.cache_creation_input_tokens + u.cache_read_input_tokens,
    )


def _dedupe_turns(turns: list[AssistantTurn]) -> list[AssistantTurn]:
    """Collapse repeated log entries for the same API message.

    Claude Code writes one log line per content block of a response, each
    carrying the same ``usage``. Counting every line inflates totals many times
    over. Keep one turn per message id (the one with the most complete usage);
    turns without an id are kept as-is.
    """
    best: dict[str, AssistantTurn] = {}
    out: list[AssistantTurn] = []
    for t in turns:
        if not t.message_id:
            out.append(t)
            continue
        prev = best.get(t.message_id)
        if prev is None:
            best[t.message_id] = t
            out.append(t)
        elif _turn_size(t) > _turn_size(prev):
            best[t.message_id] = t
            out[out.index(prev)] = t
    return out


def parse_all_sessions(projects_dir: Path | None = None) -> list[Session]:
    root = projects_dir or CLAUDE_PROJECTS_DIR
    if not root.exists():
        return []

    sessions: dict[tuple[str, str], Session] = {}
    for project_dir in sorted(root.iterdir()):
        if not project_dir.is_dir():
            continue
        slug = project_dir.name
        # Top-level files are sessions; nested files (e.g.
        # <session-id>/subagents/agent-*.jsonl) are subagent runs that belong
        # to the parent session and are billed just the same.
        for jsonl_file in sorted(project_dir.rglob("*.jsonl")):
            rel = jsonl_file.relative_to(project_dir)
            session_id = rel.parts[0] if len(rel.parts) > 1 else jsonl_file.stem
            part = parse_session(jsonl_file, slug)
            key = (slug, session_id)
            session = sessions.get(key)
            if session is None:
                session = Session(session_id=session_id, project_slug=slug)
                sessions[key] = session
            if part.project_path and not session.project_path:
                session.project_path = part.project_path
            for t in part.turns:
                t.session_id = session_id
            session.turns.extend(part.turns)

    return _dedupe_across_sessions([s for s in sessions.values() if s.turns])


def _dedupe_across_sessions(sessions: list[Session]) -> list[Session]:
    """Count each API message once across all sessions.

    Resumed or forked sessions copy earlier history into a new log file, so the
    same message id can appear in several files. The copy with the earliest
    timestamp owns the message (ties go to the session that started earlier,
    i.e. the original); usage is taken from the most complete copy.
    """
    started = {id(s): min(t.timestamp for t in s.turns) for s in sessions}
    owner: dict[str, tuple[Session, AssistantTurn]] = {}
    for session in sessions:
        for t in session.turns:
            if not t.message_id:
                continue
            cur = owner.get(t.message_id)
            if cur is None:
                owner[t.message_id] = (session, t)
                continue
            cur_session, cur_turn = cur
            newer_is_original = (t.timestamp, started[id(session)]) < (
                cur_turn.timestamp,
                started[id(cur_session)],
            )
            keep_session = session if newer_is_original else cur_session
            keep_turn = t if _turn_size(t) > _turn_size(cur_turn) else cur_turn
            if keep_turn.session_id != keep_session.session_id:
                keep_turn = keep_turn.model_copy(
                    update={
                        "session_id": keep_session.session_id,
                        "project_slug": keep_session.project_slug,
                        "timestamp": min(t.timestamp, cur_turn.timestamp),
                    }
                )
            owner[t.message_id] = (keep_session, keep_turn)

    kept: dict[int, list[AssistantTurn]] = {id(s): [] for s in sessions}
    for s in sessions:
        for t in s.turns:
            if not t.message_id:
                kept[id(s)].append(t)
    for s, t in owner.values():
        kept[id(s)].append(t)

    result: list[Session] = []
    for s in sessions:
        turns = sorted(kept[id(s)], key=lambda t: t.timestamp)
        if turns:
            result.append(s.model_copy(update={"turns": turns}))
    return result
