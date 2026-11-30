"""Validated engine-neutral records. These objects do not grant authority by themselves."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal, Protocol
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

JsonObject = dict[str, Any]
Identifier = Annotated[str, Field(min_length=1)]
PositiveInt = Annotated[StrictInt, Field(gt=0)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ClockProtocol(Protocol):
    def now(self) -> datetime: ...
    def monotonic(self) -> float: ...


class ActorContext(Record):
    kind: Literal["user", "main", "worker", "host"]
    actor_id: Identifier
    run_id: str | None = None


class RuntimeEvent(Record):
    event_id: Identifier
    source: Literal["user", "agent", "worker", "timer", "host"]
    source_key: Identifier
    kind: Identifier
    goal_id: str | None = None
    run_id: str | None = None
    sequence: Annotated[StrictInt, Field(ge=0)] | None = None
    payload: JsonObject = Field(default_factory=dict)
    created_at: AwareDatetime


class WeeklyWindow(Record):
    weekday: Annotated[StrictInt, Field(ge=0, le=6)]
    start: Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
    end: Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("Weekly window must end after it starts")
        return self


class AbsoluteWindow(Record):
    start_at: AwareDatetime
    end_at: AwareDatetime

    @model_validator(mode="after")
    def ordered(self):
        if self.end_at <= self.start_at:
            raise ValueError("Absolute window must end after it starts")
        return self


class RuntimeSettings(Record):
    worker_limit: PositiveInt = 2
    run_timeout_seconds: PositiveInt = 1800
    max_turns: PositiveInt = 20
    worker_max_turns: PositiveInt = 100
    transient_retries: Annotated[StrictInt, Field(ge=0)] = 1
    timezone: str | None = None
    availability: list[JsonObject] = Field(default_factory=list)
    protected: list[JsonObject] = Field(default_factory=list)

    @field_validator("availability", "protected")
    @classmethod
    def validate_windows(cls, windows):
        parsed = [AbsoluteWindow.model_validate(window) if "start_at" in window else WeeklyWindow.model_validate(window) for window in windows]
        for index, window in enumerate(parsed):
            for previous in parsed[:index]:
                if isinstance(window, WeeklyWindow) and isinstance(previous, WeeklyWindow):
                    overlaps = window.weekday == previous.weekday and window.start < previous.end and window.end > previous.start
                elif isinstance(window, AbsoluteWindow) and isinstance(previous, AbsoluteWindow):
                    overlaps = window.start_at < previous.end_at and window.end_at > previous.start_at
                else:
                    overlaps = False  # Mixed windows require timezone-aware planning checks.
                if overlaps:
                    raise ValueError("Time windows overlap")
        return [window.model_dump(mode="json") for window in parsed]


class CapabilityReport(Record):
    cli_path: str | None = None
    cli_version: str | None = None
    stream_json_supported: bool = False
    session_resume: bool = False
    tool_boundary_verified: bool = False
    isolated_commands: bool = False
    usage_reporting: bool = False
    blockers: list[str] = Field(default_factory=list)


class ConnectionProfile(Record):
    profile_id: Identifier
    cli_path: Path
    model: str | None = None
    host_env: dict[str, str] = Field(default_factory=dict, repr=False, exclude=True)


class ActionCheck(Record):
    verdict: Literal["allow", "deny", "decision_required"]
    reason: Identifier
    decision_id: str | None = None


class GoalContract(Record):
    goal_id: Identifier
    task_id: Identifier
    objective: Identifier
    criteria: Annotated[list[JsonObject], Field(min_length=1)]
    input_refs: list[str] = Field(default_factory=list)
    task_kind: Literal["research", "code"]
    read_roots: list[Path] = Field(default_factory=list)
    write_roots: list[Path] = Field(default_factory=list)
    source_hosts: list[str] = Field(default_factory=list)
    activation_state: Literal["inactive", "active", "paused", "closed"] = "inactive"


class RunContext(Record):
    goal_id: Identifier
    run_id: Identifier
    actor_id: Identifier
    role: Literal["main", "worker"]
    grant_id: Identifier
    fence: PositiveInt


class RunRequest(Record):
    run_id: Identifier
    goal_id: Identifier
    role: Literal["main", "worker"]
    worker_id: str | None = None
    parent_run_id: str | None = None
    session_id: str | None = None
    cwd: Path
    grant_id: Identifier
    fence: PositiveInt
    input_event_ids: list[str] = Field(default_factory=list)
    purpose: Identifier
    profile_id: Identifier
    # Where this run writes, when that is not its working directory (agents can share one working folder).
    write_root: Path | None = None
    # An executor working in the user's own project folder: it starts like the user's Terminal `claude` there
    # (the project's CLAUDE.md, Skills and MCP plus the user's global ones, the user's own permission settings).
    project: bool = False
    # Which CLI runs a terminal session: the user's Claude Code or Codex.
    tool: Literal["claude", "codex"] = "claude"
    # The secretary on Codex gets Attention's hooks once Codex trusts them; before the user has logged in to Codex
    # that can't be done yet, so it starts without them and is restarted with them after login.
    hooks: bool = True


class LaunchSpec(Record):
    argv: list[str]
    cwd: Path
    env: dict[str, str] = Field(repr=False, exclude=True)
    stdin_payload: bytes = Field(repr=False, exclude=True)


class ArtifactRecord(Record):
    artifact_id: Identifier
    goal_id: Identifier
    run_id: Identifier
    path: Path
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    kind: Identifier
    source_refs: list[str] = Field(default_factory=list)
    validation: JsonObject = Field(default_factory=dict)

