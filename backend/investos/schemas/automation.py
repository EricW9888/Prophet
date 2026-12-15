from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class AutomationJobStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    enabled: bool
    is_running: bool = False
    provider_deferred: bool = False
    watching: bool = False
    interval_seconds: Optional[int] = None
    last_run_at: Optional[datetime] = None
    last_status: str = "idle"
    detail: Optional[str] = None
    summary: Optional[str] = None
    last_trigger: Optional[str] = None


class AutomationStatusResponse(BaseModel):
    automation_enabled: bool
    jobs: list[AutomationJobStatus]
    provider_health: dict = Field(default_factory=dict)
