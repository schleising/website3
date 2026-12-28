from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo import ASCENDING, DESCENDING

from ..database.database import Database
from .models import ChatDocument, ChatMessage, UserProfile

logger = logging.getLogger(__name__)

AI_DB_NAME = "ai_database"

chats_collection: AsyncIOMotorCollection[dict[str, Any]] | None = None
user_profiles_collection: AsyncIOMotorCollection[dict[str, Any]] | None = None


def init_ai_collections() -> None:
    """Bind module-level collections from the shared Motor client."""
    global chats_collection, user_profiles_collection
    try:
        db = Database().get_database(AI_DB_NAME)
    except Exception:
        logger.exception("AI database initialisation failed")
        return
    chats_collection = db["chats"]
    user_profiles_collection = db["user_profiles"]


async def ensure_ai_indexes() -> None:
    if chats_collection is None or user_profiles_collection is None:
        init_ai_collections()
    if chats_collection is None or user_profiles_collection is None:
        logger.error("AI indexes not created: no database connection")
        return
    try:
        await chats_collection.create_index(
            [("owner", ASCENDING), ("updated_at", DESCENDING)], name="ai_chats_owner_updated"
        )
        await chats_collection.create_index([("owner", ASCENDING), ("title", ASCENDING)], name="ai_chats_owner_title")
        await chats_collection.create_index([("owner", ASCENDING), ("created_at", ASCENDING)], name="ai_chats_owner_created")
        # No explicit index needed for user_profiles: _id (the username) is
        # implicitly unique, and MongoDB rejects `unique: true` on _id indexes.
    except Exception:
        logger.exception("Failed to create AI indexes")


def _now() -> datetime:
    return datetime.now(tz=UTC)


async def list_chats_for_user(owner: str) -> list[ChatDocument]:
    if chats_collection is None:
        return []
    cursor = (
        chats_collection.find({"owner": owner, "archived": {"$ne": True}})
        .sort("updated_at", DESCENDING)
        .limit(100)
    )
    chats: list[ChatDocument] = []
    async for document in cursor:
        try:
            chats.append(ChatDocument.model_validate(document))
        except Exception:
            logger.warning("Skipping invalid AI chat document", exc_info=True)
    return chats


async def get_owned_chat(chat_id: str, owner: str) -> ChatDocument | None:
    if chats_collection is None or not chat_id:
        return None
    document = await chats_collection.find_one({"_id": chat_id, "owner": owner})
    if document is None:
        return None
    try:
        return ChatDocument.model_validate(document)
    except Exception:
        logger.warning("Invalid AI chat document for %s", chat_id, exc_info=True)
        return None


async def create_chat(owner: str) -> ChatDocument:
    now = _now()
    chat = ChatDocument(_id=uuid4().hex, owner=owner, title="New chat", messages=[], created_at=now, updated_at=now)
    if chats_collection is not None:
        await chats_collection.insert_one(chat.model_dump(by_alias=True, exclude_none=False))
    return chat


async def append_message(chat_id: str, owner: str, message: ChatMessage) -> bool:
    if chats_collection is None:
        return False
    set_fields: dict[str, Any] = {"updated_at": _now()}
    if message.model:
        set_fields["last_model"] = message.model
    result = await chats_collection.update_one(
        {"_id": chat_id, "owner": owner},
        {"$push": {"messages": message.model_dump()}, "$set": set_fields},
    )
    return result.matched_count > 0


async def update_chat(chat_id: str, owner: str, fields: dict[str, Any]) -> bool:
    if chats_collection is None:
        return False
    fields = {**fields, "updated_at": _now()}
    result = await chats_collection.update_one({"_id": chat_id, "owner": owner}, {"$set": fields})
    return result.matched_count > 0


async def delete_chat(chat_id: str, owner: str) -> bool:
    if chats_collection is None:
        return False
    result = await chats_collection.delete_one({"_id": chat_id, "owner": owner})
    return result.deleted_count > 0


async def get_profile(owner: str) -> UserProfile | None:
    if user_profiles_collection is None:
        return None
    document = await user_profiles_collection.find_one({"_id": owner})
    if document is None:
        return None
    try:
        return UserProfile.model_validate(document)
    except Exception:
        return None


async def upsert_profile(owner: str, *, profile_text: str, message_count_seen: int) -> bool:
    if user_profiles_collection is None:
        return False
    result = await user_profiles_collection.update_one(
        {"_id": owner},
        {
            "$set": {"profile_text": profile_text, "message_count_seen": message_count_seen, "updated_at": _now()},
            "$setOnInsert": {"username": owner, "facts": []},
        },
        upsert=True,
    )
    return bool(result.acknowledged)
