"""Pure offline session scheduling and preview submission with a virtual clock."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from statistics import median
from typing import Literal

from app.conversation_analysis import TZ, distribution


class State(str, Enum):
    AI_IDLE = "AI_IDLE"
    AI_WAITING = "AI_WAITING"
    AI_ACTIVE = "AI_ACTIVE"
    AI_COOLDOWN = "AI_COOLDOWN"
    HUMAN_TYPING = "HUMAN_TYPING"
    HUMAN_ACTIVE = "HUMAN_ACTIVE"
    HUMAN_REQUIRED = "HUMAN_REQUIRED"
    DISABLED = "DISABLED"


Intent = Literal["chat", "continue", "close", "pause", "human_required", "emergency"]


@dataclass(frozen=True)
class Band:
    name: str
    min_sessions_per_week: float
    wait: tuple[int, int]
    duration: tuple[int, int]


@dataclass(frozen=True)
class Settings:
    bands: tuple[Band, ...] = (
        Band("frequent", 10, (300, 1800), (7200, 10800)),
        Band("regular", 5, (1800, 3600), (3600, 10800)),
        Band("occasional", 2, (3600, 7200), (3600, 7200)),
        Band("rare", 1.25, (7200, 14400), (3600, 7200)),
        Band("very_rare", 0, (7200, 14400), (3600, 3600)),
    )
    min_reply_gap: int = 30
    segment_gap: int = 12
    idle_timeout: int = 900
    batch_quiet: int = 8
    batch_limit: int = 25
    default_typing_cpm: float = 120
    typing_range: tuple[float, float] = (25, 360)
    reading_cpm: float = 360
    thinking_seconds: int = 12
    min_timing_samples: int = 5
    min_frequency_sessions: int = 4
    max_typing_outlier_fraction: float = .25
    active_min_share: float = .25
    fallback_band: str = "regular"
    quiet_hours: tuple[int, int] | None = None  # Asia/Taipei, start inclusive

    def __post_init__(self):
        if (not self.bands or self.bands[-1].min_sessions_per_week != 0
                or self.fallback_band not in {band.name for band in self.bands}
                or any(not (0 < b.wait[0] <= b.wait[1] <= 14400 and 3600 <= b.duration[0] <= b.duration[1] <= 10800)
                       for b in self.bands)):
            raise ValueError("invalid session bands")
        if self.quiet_hours and (self.quiet_hours[0] == self.quiet_hours[1]
                                 or any(not 0 <= hour < 24 for hour in self.quiet_hours)):
            raise ValueError("invalid quiet hours")


@dataclass(frozen=True)
class Behavior:
    reply_seconds: float | None = None
    typing_cpm: float | None = None
    session_duration: float | None = None
    sessions_per_week: float | None = None
    active_hours: tuple[int, ...] = ()
    confidence: dict[str, str] = field(default_factory=dict)
    typing_distribution: dict = field(default_factory=dict)
    reply_distribution: dict = field(default_factory=dict)
    independent_sessions: int = 0


def bounded(value, limits):
    return max(limits[0], min(limits[1], value))


def from_profile(profile, *, session_count, history_seconds, explicit_reply=None, typing_values=(),
                 timing_allowed=True, device_change_suspected=False, config=Settings()):
    """Use consented timing aggregates plus keyboard samples when provided."""
    family = profile.get("behavior_profile", {}).get("authenticated_submission", {}).get("family", {})

    def metric(values):
        value = values.get("median")
        if values.get("n", 0) >= config.min_timing_samples and value is not None and value > 0:
            return value
        return None

    reply_stats = explicit_reply if explicit_reply is not None else family.get("explicit_reply_seconds", {})
    reply = metric(reply_stats)
    duration = metric(family.get("session_duration_seconds", {}))
    frequency = ((session_count - 1) * 604800 / history_seconds
                 if session_count >= config.min_frequency_sessions and history_seconds >= 604800 else None)
    typing, typing_stats = None, {}
    if timing_allowed and not device_change_suspected:
        samples = [value for value in typing_values if config.typing_range[0] <= value <= config.typing_range[1]]
        if typing_values:
            if (len(samples) >= config.min_timing_samples and
                    1 - len(samples) / len(typing_values) <= config.max_typing_outlier_fraction):
                typing = median(samples)
                typing_stats = distribution(samples)
        else:
            candidate = metric(family.get("keyboard_chars_per_minute", {}))
            if candidate is not None and config.typing_range[0] <= candidate <= config.typing_range[1]:
                typing = candidate
                typing_stats = dict(family["keyboard_chars_per_minute"])
    counts = family.get("local_send_hours", {}).get("counts", {})
    active = tuple(sorted(int(hour) for hour, count in counts.items()
                          if sum(counts.values()) >= config.min_timing_samples
                          and count / sum(counts.values()) >= config.active_min_share))
    values = {"reply": reply, "typing": typing, "duration": duration, "frequency": frequency, "hours": active}
    return Behavior(reply, typing, duration, frequency, active,
                    {key: "supported" if value is not None and value != () else "low" for key, value in values.items()},
                    typing_stats, dict(reply_stats), session_count)


def keyboard_samples(messages, pair, *, timing_allowed):
    if not timing_allowed:
        return ()
    return tuple(len(row.content.strip()) * 60000 / row.input_duration_ms for row in messages
                 if (row.senior_id, row.family_member_id) == pair and row.sender_role == "family"
                 and row.source == "human" and row.input_method == "keyboard"
                 and row.input_duration_ms is not None and row.input_duration_ms >= 1000)


class SessionScheduler:
    def __init__(self, profile, config):
        self.profile = profile
        self.config = config
        frequency = profile.sessions_per_week
        self.band = (next(band for band in config.bands if frequency >= band.min_sessions_per_week)
                     if frequency is not None else next(band for band in config.bands if band.name == config.fallback_band))

    @property
    def duration(self):
        return bounded(self.profile.session_duration or sum(self.band.duration) / 2, self.band.duration)

    def quiet_end(self, when):
        if not self.config.quiet_hours:
            return None
        start, end = self.config.quiet_hours
        local = when.astimezone(TZ)
        active = start <= local.hour < end if start < end else local.hour >= start or local.hour < end
        if not active:
            return None
        boundary = local.replace(hour=end, minute=0, second=0, microsecond=0)
        return boundary if boundary > local else boundary + timedelta(days=1)

    def next_quiet_start(self, when):
        if not self.config.quiet_hours:
            return None
        local = when.astimezone(TZ)
        boundary = local.replace(hour=self.config.quiet_hours[0], minute=0, second=0, microsecond=0)
        return boundary if boundary >= local else boundary + timedelta(days=1)

    def due(self, anchor, now):
        earliest, latest = (anchor + timedelta(seconds=x) for x in self.band.wait)
        delay = bounded(self.profile.reply_seconds or sum(self.band.wait) / 2, self.band.wait)
        proposed = max(earliest, anchor + timedelta(seconds=delay), now)
        # A preferred hour can move the start later within the same hard bound.
        hours = self.profile.active_hours
        if hours and proposed < latest and proposed.astimezone(TZ).hour not in hours:
            boundary = proposed.astimezone(TZ).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            while boundary <= latest:
                if boundary.hour in hours:
                    return self.quiet_end(boundary) or boundary
                boundary += timedelta(hours=1)
        start = max(now, min(latest, proposed))
        return self.quiet_end(start) or start


@dataclass(frozen=True)
class Task:
    id: int
    generation: int
    message_ids: tuple[str, ...]
    bubble_lengths: tuple[int, ...]
    started_at: datetime
    theoretical_at: datetime


@dataclass
class SessionManager:
    now: datetime
    scheduler: SessionScheduler
    enabled: bool = True
    authorized: bool = True
    state: State = State.AI_IDLE
    log: list = field(default_factory=list)
    pending: dict = field(default_factory=dict)
    seen: set = field(default_factory=set)
    submitted: list = field(default_factory=list)
    due_at: datetime | None = None
    deadline: datetime | None = None
    last_end: datetime | None = None
    last_send: datetime | None = None
    last_interaction: datetime | None = None
    last_arrival: datetime | None = None
    paused: bool = False
    human_block: State | None = None
    task: Task | None = None
    task_due: datetime | None = None
    sequence: int = 0
    generation: int = 0
    next_bubble: int = 0

    def __post_init__(self):
        if not self.allowed:
            self.state = State.DISABLED

    @property
    def allowed(self):
        return self.enabled and self.authorized

    @property
    def config(self):
        return self.scheduler.config

    def record(self, event, **details):
        self.log.append({"time": self.now.isoformat(), "state": self.state.value, "event": event, **details})

    def transition(self, new, reason):
        if new != self.state:
            old, self.state = self.state, new
            self.record("transition", previous=old.value, reason=reason)

    def cancel(self, reason):
        self.generation += 1
        if self.task:
            self.record("cancel_task", task=self.task.id, reason=reason)
        self.task = self.task_due = None
        self.next_bubble = 0

    def end(self, reason, *, target=State.AI_COOLDOWN, discard=True):
        if self.deadline is not None:
            self.last_end = self.now
        self.deadline = self.due_at = self.last_interaction = None
        if discard:
            self.pending.clear()
        self.cancel(reason)
        self.transition(target, reason)

    def receive(self, message_id, length, intent: Intent = "chat"):
        if intent not in {"chat", "continue", "close", "pause", "human_required", "emergency"} or length < 0:
            raise ValueError("invalid annotated message")
        if message_id in self.seen:
            return
        self.seen.add(message_id)
        if not self.authorized:
            return
        if intent in {"emergency", "human_required"}:
            self.record("emergency_route" if intent == "emergency" else "notify_human", message=message_id)
            if self.human_block != State.HUMAN_ACTIVE:
                self.human_block = State.HUMAN_REQUIRED
            self.end(intent, target=self.human_block if self.enabled else State.DISABLED)
            return
        if not self.allowed:
            return
        if intent in {"close", "pause"}:
            self.paused = intent == "pause"
            if self.state in {State.HUMAN_ACTIVE, State.HUMAN_REQUIRED, State.HUMAN_TYPING}:
                self.end(intent, target=self.state)
            else:
                self.end(intent)
            return
        if self.state in {State.HUMAN_ACTIVE, State.HUMAN_REQUIRED}:
            return
        if intent == "continue":
            self.paused = False
        if self.paused:
            return
        self.pending[message_id] = (self.now, length)
        self.last_arrival = self.last_interaction = self.now
        self.record("message_queued", message=message_id)
        if self.state not in {State.AI_WAITING, State.AI_ACTIVE, State.HUMAN_TYPING}:
            self._plan()

    def _plan(self):
        if self.allowed and self.pending and not self.paused:
            anchor = self.last_end or next(iter(self.pending.values()))[0]
            self.due_at = self.scheduler.due(anchor, self.now)
            self.transition(State.AI_WAITING, "pending")
            self.record("scheduled", anchor=anchor.isoformat(), due=self.due_at.isoformat())

    def advance(self, target):
        if target < self.now:
            raise ValueError("virtual clock cannot move backward")
        while True:
            if self.state == State.AI_WAITING and self.due_at <= target:
                self.now = max(self.now, self.due_at)
                self.deadline = self.now + timedelta(seconds=self.scheduler.duration)
                self.last_interaction = self.now
                self.transition(State.AI_ACTIVE, "cycle_due")
                self.record("session_opened", deadline=self.deadline.isoformat())
            if self.state not in {State.AI_ACTIVE, State.HUMAN_TYPING} or self.deadline is None:
                break
            candidates = [(self.deadline, "session_limit")]
            if not self.pending and self.task is None and self.last_interaction:
                candidates.append((self.last_interaction + timedelta(seconds=self.config.idle_timeout), "idle"))
            if quiet_start := self.scheduler.next_quiet_start(self.now):
                candidates.append((quiet_start, "quiet_hours"))
            ending, reason = min(candidates)
            if ending > target:
                break
            self.now = ending
            typing = self.state == State.HUMAN_TYPING
            self.end(reason, target=State.HUMAN_TYPING if typing else State.AI_COOLDOWN,
                     discard=reason != "quiet_hours")
            if reason == "quiet_hours" and self.pending and not typing:
                self._plan()
            else:
                break
        self.now = target

    def human_typing(self):
        if self.allowed and self.state not in {State.HUMAN_ACTIVE, State.HUMAN_REQUIRED}:
            self.cancel("human_typing")
            self.transition(State.HUMAN_TYPING, "human_typing")

    def human_stopped_typing(self):
        if self.state != State.HUMAN_TYPING or not self.allowed:
            return
        if self.deadline is not None and not self.paused:
            self.transition(State.AI_ACTIVE, "typing_stopped")
        elif self.pending and not self.paused:
            self._plan()
        else:
            self.transition(State.AI_IDLE, "typing_stopped")

    def human_takeover(self):
        if self.authorized:
            self.human_block = State.HUMAN_ACTIVE
            self.end("human_takeover", target=self.human_block if self.enabled else State.DISABLED)

    def human_sent(self):
        self.human_takeover()

    def resume_by_human(self):
        if self.allowed and self.state in {State.HUMAN_ACTIVE, State.HUMAN_REQUIRED}:
            self.human_block = None
            self.transition(State.AI_IDLE, "explicit_human_resume")

    def permissions(self, *, enabled, authorized):
        self.enabled, self.authorized = enabled, authorized
        if not self.allowed:
            self.end("revoked_or_disabled", target=State.DISABLED)
        elif self.state == State.DISABLED:
            self.transition(self.human_block or State.AI_IDLE, "re_enabled")

    def start_reply(self, bubble_lengths):
        if not self.allowed or self.state != State.AI_ACTIVE or not self.pending or self.task:
            return None
        if not bubble_lengths or any(length <= 0 for length in bubble_lengths):
            raise ValueError("positive bubble lengths are required")
        first = next(iter(self.pending.values()))[0]
        quiet = min(first + timedelta(seconds=self.config.batch_limit),
                    self.last_arrival + timedelta(seconds=self.config.batch_quiet))
        if self.now < quiet:
            return None
        speed = self.scheduler.profile.typing_cpm or self.config.default_typing_cpm
        read = 60 * sum(length for _, length in self.pending.values()) / self.config.reading_cpm
        compose = 60 * sum(bubble_lengths) / speed
        delay = max(self.config.min_reply_gap, read + self.config.thinking_seconds + compose)
        due = self.now + timedelta(seconds=delay)
        if self.last_send is not None:
            due = max(due, self.last_send + timedelta(seconds=self.config.min_reply_gap))
        limit = self.scheduler.next_quiet_start(self.now) or self.deadline
        if due + timedelta(seconds=(len(bubble_lengths)-1)*self.config.segment_gap) >= min(limit, self.deadline):
            self.record("reply_rejected", reason="insufficient_session_budget")
            return None
        self.sequence += 1
        self.task = Task(self.sequence, self.generation, tuple(self.pending), tuple(bubble_lengths), self.now, due)
        self.record("generation_started", task=self.task.id, messages=list(self.task.message_ids),
                    planned_delay=delay, reading_seconds=read, typing_seconds=compose, typing_cpm=speed)
        return self.task

    def current(self, task):
        return self.allowed and self.state == State.AI_ACTIVE and self.task == task and task.generation == self.generation

    def generated(self, task):
        if not self.current(task) or self.task_due is not None:
            return False
        due = max(self.now, task.theoretical_at)
        limit = self.scheduler.next_quiet_start(self.now) or self.deadline
        if due + timedelta(seconds=(len(task.bubble_lengths)-1)*self.config.segment_gap) >= min(limit, self.deadline):
            self.cancel("generation_exceeded_budget")
            return False
        self.task_due = due
        self.record("generation_finished", task=task.id, due=due.isoformat())
        return True

    def submit(self, task, bubble_index):
        if (not self.current(task) or self.task_due is None or self.now < self.task_due
                or bubble_index != self.next_bubble or self.now >= self.deadline):
            return False
        self.submitted.append((task.id, bubble_index))
        self.last_send = self.last_interaction = self.now
        self.record("simulated_submit", task=task.id, bubble=bubble_index,
                    elapsed_seconds=(self.now-task.started_at).total_seconds())
        if bubble_index == 0:
            for message_id in task.message_ids:
                self.pending.pop(message_id, None)
        self.next_bubble += 1
        if self.next_bubble == len(task.bubble_lengths):
            self.task = self.task_due = None
            self.next_bubble = 0
        else:
            self.task_due = self.now + timedelta(seconds=self.config.segment_gap)
        return True
