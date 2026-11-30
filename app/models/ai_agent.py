# app/models/ai_agent.py
# Stores proposed and executed AI Lab Setup Agent action plans for human-in-the-loop confirmation.

from typing import Optional
from datetime import datetime
from sqlmodel import SQLModel, Field


class AIActionPlan(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    user_prompt: str
    assistant_message: str
    interaction_id: Optional[str] = Field(default=None)
    actions_json: str = Field(default="[]")
    preview_json: str = Field(default="[]")
    status: str = Field(default="pending", index=True)  # pending | confirmed | cancelled | failed
    execution_result_json: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=datetime.now)
    resolved_at: Optional[datetime] = Field(default=None)
