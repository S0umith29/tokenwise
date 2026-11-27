from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from .parser import Session
from .pricing import compute_cost


def local_date(ts: datetime) -> date:
    """Calendar day of ``ts`` in the user's local timezone (matches date.today())."""
    return ts.astimezone().date()


@dataclass
class DayUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    turns: int = 0


@dataclass
class SessionStats:
    session_id: str
    project_slug: str
    project_name: str
    model: str
    start_time: datetime | None
    input_tokens: int
    output_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int
    cost_usd: float
    turns: int
    # Usage split by the local calendar day each turn happened on. A session
    # that runs past midnight counts toward both days.
    daily: dict[date, DayUsage] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_write_tokens
            + self.cache_read_tokens
        )

    @property
    def waste_ratio(self) -> float:
        """High ratio = lots of context for little output (potentially wasteful)."""
        context = self.input_tokens + self.cache_read_tokens
        if context == 0:
            return 0.0
        return context / max(self.output_tokens, 1)


@dataclass
class ProjectStats:
    project_name: str
    project_slug: str
    sessions: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_write_tokens
            + self.cache_read_tokens
        )


@dataclass
class DailySummary:
    date: date
    sessions: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_write_tokens
            + self.cache_read_tokens
        )


@dataclass
class AnalysisResult:
    all_sessions: list[SessionStats]
    by_project: dict[str, ProjectStats]
    by_day: dict[date, DailySummary]
    total_cost_usd: float
    total_tokens: int


def _session_to_stats(session: Session) -> SessionStats:
    daily: dict[date, DayUsage] = {}
    for t in session.turns:
        u = t.usage
        d = daily.setdefault(local_date(t.timestamp), DayUsage())
        d.input_tokens += u.input_tokens
        d.output_tokens += u.output_tokens
        d.cache_write_tokens += u.cache_creation_input_tokens
        d.cache_read_tokens += u.cache_read_input_tokens
        d.turns += 1
        # Price each turn at its own model: sessions can switch models.
        d.cost_usd += compute_cost(
            t.model,
            u.input_tokens,
            u.output_tokens,
            u.cache_creation_input_tokens,
            u.cache_read_input_tokens,
            cache_write_1h_tokens=u.cache_write_1h_tokens,
        )

    return SessionStats(
        session_id=session.session_id,
        project_slug=session.project_slug,
        project_name=session.project_name,
        model=session.primary_model,
        start_time=session.start_time,
        input_tokens=session.total_input,
        output_tokens=session.total_output,
        cache_write_tokens=session.total_cache_write,
        cache_read_tokens=session.total_cache_read,
        cost_usd=sum(d.cost_usd for d in daily.values()),
        turns=len(session.turns),
        daily=daily,
    )


def _session_days(stats: SessionStats) -> dict[date, DayUsage]:
    """Per-day usage, falling back to the start day for stats built without it."""
    if stats.daily:
        return stats.daily
    if stats.start_time is None:
        return {}
    return {
        local_date(stats.start_time): DayUsage(
            input_tokens=stats.input_tokens,
            output_tokens=stats.output_tokens,
            cache_write_tokens=stats.cache_write_tokens,
            cache_read_tokens=stats.cache_read_tokens,
            cost_usd=stats.cost_usd,
            turns=stats.turns,
        )
    }


def _aggregate(all_stats: list[SessionStats]) -> AnalysisResult:
    by_project: dict[str, ProjectStats] = {}
    by_day: dict[date, DailySummary] = {}

    for stats in all_stats:
        key = stats.project_slug
        if key not in by_project:
            by_project[key] = ProjectStats(
                project_name=stats.project_name,
                project_slug=stats.project_slug,
            )
        p = by_project[key]
        p.sessions += 1
        p.input_tokens += stats.input_tokens
        p.output_tokens += stats.output_tokens
        p.cache_write_tokens += stats.cache_write_tokens
        p.cache_read_tokens += stats.cache_read_tokens
        p.cost_usd += stats.cost_usd

        for day, u in _session_days(stats).items():
            if day not in by_day:
                by_day[day] = DailySummary(date=day)
            d = by_day[day]
            d.sessions += 1
            d.input_tokens += u.input_tokens
            d.output_tokens += u.output_tokens
            d.cache_write_tokens += u.cache_write_tokens
            d.cache_read_tokens += u.cache_read_tokens
            d.cost_usd += u.cost_usd

    return AnalysisResult(
        all_sessions=all_stats,
        by_project=by_project,
        by_day=by_day,
        total_cost_usd=sum(s.cost_usd for s in all_stats),
        total_tokens=sum(s.total_tokens for s in all_stats),
    )


def analyze(sessions: list[Session]) -> AnalysisResult:
    return _aggregate([_session_to_stats(s) for s in sessions])


def _clip_session(stats: SessionStats, start: date, end: date) -> SessionStats | None:
    """Return ``stats`` restricted to the days in [start, end], or None if none."""
    days = {d: u for d, u in _session_days(stats).items() if start <= d <= end}
    if not days:
        return None
    if days == stats.daily:
        return stats
    return SessionStats(
        session_id=stats.session_id,
        project_slug=stats.project_slug,
        project_name=stats.project_name,
        model=stats.model,
        start_time=stats.start_time,
        input_tokens=sum(u.input_tokens for u in days.values()),
        output_tokens=sum(u.output_tokens for u in days.values()),
        cache_write_tokens=sum(u.cache_write_tokens for u in days.values()),
        cache_read_tokens=sum(u.cache_read_tokens for u in days.values()),
        cost_usd=sum(u.cost_usd for u in days.values()),
        turns=sum(u.turns for u in days.values()),
        daily=days,
    )


def filter_by_date_range(
    result: AnalysisResult,
    start: date,
    end: date,
) -> AnalysisResult:
    """Keep only usage that happened between ``start`` and ``end`` (local days, inclusive)."""
    clipped = [_clip_session(s, start, end) for s in result.all_sessions]
    return _aggregate([s for s in clipped if s is not None])


def top_wasteful_sessions(result: AnalysisResult, n: int = 10) -> list[SessionStats]:
    return sorted(result.all_sessions, key=lambda s: s.waste_ratio, reverse=True)[:n]
