"""Common contract for every agent.

Agents are deterministic Python modules: given the same input model and the
same data snapshot they produce the same output. They never call other agents;
the orchestrator passes stored outputs by ID. Every run is persisted to
``agent_runs`` by the service layer (see ``app.services.agent_runs``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.timeutil import ensure_utc


class AgentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentInput(AgentModel):
    schema_version: str
    symbol: str
    as_of: datetime = Field(description="Decision/run time (UTC). No data after this is used.")

    @field_validator("as_of")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class AgentOutput(AgentModel):
    schema_version: str
    symbol: str
    as_of: datetime
    data_sources: list[str]
    warnings: list[str]

    @field_validator("as_of")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return ensure_utc(v)


class Agent[InT: AgentInput, SnapT, OutT: AgentOutput](ABC):
    """Base class.

    ``run`` is a pure function of (input, snapshot): the snapshot holds every
    piece of data the agent reads, fetched beforehand by the service layer.
    That is what makes runs reproducible from the audit record.
    """

    name: ClassVar[str]
    version: ClassVar[str]
    schema_version: ClassVar[str]

    @abstractmethod
    def run(self, inp: InT, snapshot: SnapT) -> OutT:
        """Compute the agent output. Must not perform I/O."""
