"""The contract file's schema: signals, actions, requirements and premises.

A contract is data, not code (DESIGN §4). The schema only checks shape; the
linter (lint.py) checks that the method was applied completely.
"""

from typing import Literal

from pydantic import BaseModel, Field

Level = Literal["L1", "L2", "L3"]
Tier = Literal["R", "A1", "A2", "A3"]


class Target(BaseModel):
    project: str
    region: str
    service: str
    jobs: list[str] = Field(default_factory=list)
    uptime_check: str | None = None
    probe_path: str = "/"
    probe_expect: str | None = None  # text the probed page must contain


class Grid(BaseModel):
    step_s: int = 60
    horizon_steps: int = 60


class Signal(BaseModel):
    source: str
    description: str


class Action(BaseModel):
    tier: Tier
    ceiling: Level
    description: str
    approval_required_at: int | None = None


class Requirement(BaseModel):
    reads: str
    kind: Literal["guard", "guarantee"] = "guard"
    applies_to: list[str] = Field(default_factory=list)
    when: str | None = None  # condition on the action's params, e.g. "pct >= 100"
    stl: str
    premises: list[str]
    note: str | None = None


class Adapt(BaseModel):
    """Adapt a constant while a diagnostic is out of bound, up to a limit."""

    constant: str
    add: str
    until: str


class OnAlarm(BaseModel):
    response: Literal["adapt", "stop"]
    adapt: Adapt | None = None


class Premise(BaseModel):
    premise: str
    diagnostic: str | None
    on_alarm: OnAlarm
    diagnostic_unavailable: Literal["stop", "L2"]
    card: str
    global_: bool = Field(default=False, alias="global")


class Autonomy(BaseModel):
    epsilon: float = 0.2


class Contract(BaseModel):
    pack: str
    version: str
    target: Target
    grid: Grid = Field(default_factory=Grid)
    constants: dict[str, float]
    autonomy: Autonomy = Field(default_factory=Autonomy)
    signals: dict[str, Signal]
    actions: dict[str, Action]
    requirements: dict[str, Requirement]
    premises: dict[str, Premise]
