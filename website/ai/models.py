from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ChatMessage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    role: str = Field(default="user")
    content: str = ""
    created_at: datetime | None = None
    model: str = ""
    status: str = "complete"


class ChatDocument(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    chat_id: str = Field(default="", alias="_id")
    owner: str = ""
    title: str = "New chat"
    messages: list[ChatMessage] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_model: str = ""
    summary: str = ""
    summarized_until_message_count: int = 0
    pinned: bool = False
    archived: bool = False
    # Set when the chat is moved to the bin (soft delete). None/missing = live.
    deleted_at: datetime | None = None

    def message_dicts(self) -> list[dict[str, str]]:
        return [{"role": m.role, "content": m.content} for m in self.messages if m.content]


class UserProfile(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    username: str = Field(default="", alias="_id")
    profile_text: str = ""
    facts: list[str] = Field(default_factory=list)
    message_count_seen: int = 0
    updated_at: datetime | None = None
