from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ai_manager.adapters import get_spec
from ai_manager.plan import TASK_ID_PATTERN


class CreateRunRequest(BaseModel):
    title: str
    spec: str
    parent_dir: str | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not (1 <= len(cleaned) <= 100):
            raise ValueError("title must be 1 to 100 characters after strip")
        return value

    @field_validator("spec")
    @classmethod
    def validate_spec(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("spec must not be empty")
        if len(value) > 20000:
            raise ValueError("spec must be at most 20000 characters")
        return value


class StopRequest(BaseModel):
    reason: str = Field(default="Stop button", max_length=200)


class ExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    worker: str
    auto_approve: bool = False
    review: bool = False
    fallback_workers: list[str] = Field(default_factory=list)
    workers: dict[str, str] | None = None
    max_parallel: int | None = Field(default=None, ge=1, le=4)
    auto_assign: bool = False

    @field_validator("worker")
    @classmethod
    def validate_worker(cls, value: str) -> str:
        if value != "mock" and get_spec(value) is None:
            raise ValueError(f"Unknown worker: {value!r}")
        return value

    @field_validator("workers")
    @classmethod
    def validate_workers_map(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        for _tid, agent_name in value.items():
            if agent_name != "mock" and get_spec(agent_name) is None:
                raise ValueError(f"Unknown worker in workers map: {agent_name!r}")
        return value

    @field_validator("fallback_workers")
    @classmethod
    def validate_fallbacks(cls, values: list[str]) -> list[str]:
        seen: set[str] = set()
        for name in values:
            if name != "mock" and get_spec(name) is None:
                raise ValueError(f"Unknown fallback worker: {name!r}")
            if name in seen:
                raise ValueError(f"Duplicate fallback worker: {name!r}")
            seen.add(name)
        return values


class AssignAgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str | None = None

    @field_validator("agent")
    @classmethod
    def validate_agent_field(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip().lower()
        if cleaned != "mock" and get_spec(cleaned) is None:
            raise ValueError(f"Unknown agent: {value!r}")
        return cleaned


class AssignmentPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workers: list[str] | None = None
    default_worker: str | None = None


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate: Literal["plan", "release"]


class AddKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    key: str
    label: str = ""
    model: str = ""


class ChatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str


class GeneratePlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


class ExtendPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request: str


class AskBrainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    run_id: str | None = None


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str


class ValidateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_dir: str


class SetRunWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_dir: str | None = None
    title: str | None = None


class TestAgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_profile: bool = False
    brain: bool = True
    background: bool = True
    timeout: float = Field(default=180.0, gt=0.0, le=600.0)


class ClientErrorRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = ""
    source: str = ""
    line: int | None = None
    stack: str = ""

