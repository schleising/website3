from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo import ASCENDING, DESCENDING

from ..database.database import Database
from .models import ChatDocument, ChatMessage, UserProfile

logger = logging.getLogger(__name__)

AI_DB_NAME = "ai_database"

# Chats moved to the bin are permanently deleted after this many days.
TRASH_RETENTION_DAYS = 30

# MongoDB matches {"deleted_at": None} for both a null value and a missing
# field, so pre-bin documents (no deleted_at at all) count as live.
_LIVE_FILTER = {"deleted_at": None}
_DELETED_FILTER = {"deleted_at": {"$ne": None}}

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
        await chats_collection.create_index(
            [("owner", ASCENDING), ("title", ASCENDING)], name="ai_chats_owner_title"
        )
        await chats_collection.create_index(
            [("owner", ASCENDING), ("created_at", ASCENDING)], name="ai_chats_owner_created"
        )
        await chats_collection.create_index(
            [("owner", ASCENDING), ("deleted_at", ASCENDING)], name="ai_chats_owner_deleted"
        )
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
        chats_collection.find({"owner": owner, **_LIVE_FILTER})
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
    document = await chats_collection.find_one({"_id": chat_id, "owner": owner, **_LIVE_FILTER})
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
        {"_id": chat_id, "owner": owner, **_LIVE_FILTER},
        {"$push": {"messages": message.model_dump()}, "$set": set_fields},
    )
    return result.matched_count > 0


async def update_chat(chat_id: str, owner: str, fields: dict[str, Any]) -> bool:
    if chats_collection is None:
        return False
    fields = {**fields, "updated_at": _now()}
    result = await chats_collection.update_one({"_id": chat_id, "owner": owner, **_LIVE_FILTER}, {"$set": fields})
    return result.matched_count > 0


async def trash_chat(chat_id: str, owner: str) -> bool:
    """Soft-delete: move a live chat into the bin. Returns False if not live."""
    if chats_collection is None:
        return False
    result = await chats_collection.update_one(
        {"_id": chat_id, "owner": owner, **_LIVE_FILTER},
        {"$set": {"deleted_at": _now()}},
    )
    return result.matched_count > 0


async def list_deleted_chats_for_user(owner: str) -> list[ChatDocument]:
    """Chats in the bin, most recently deleted first; expired ones purged first."""
    if chats_collection is None:
        return []
    await purge_expired_deleted_chats(owner)
    cursor = (
        chats_collection.find({"owner": owner, **_DELETED_FILTER})
        .sort("deleted_at", DESCENDING)
        .limit(100)
    )
    chats: list[ChatDocument] = []
    async for document in cursor:
        try:
            chats.append(ChatDocument.model_validate(document))
        except Exception:
            logger.warning("Skipping invalid deleted AI chat document", exc_info=True)
    return chats


def days_until_auto_purge(deleted_at: datetime | None, *, now: datetime | None = None) -> int:
    """Whole days remaining before a binned chat is auto-deleted (at least 0)."""
    if deleted_at is None:
        return TRASH_RETENTION_DAYS
    if deleted_at.tzinfo is None:
        deleted_at = deleted_at.replace(tzinfo=UTC)
    remaining = deleted_at + timedelta(days=TRASH_RETENTION_DAYS) - (now or _now())
    # Ceil, not floor: a chat binned seconds ago still has the full 30 days.
    return max(0, math.ceil(remaining.total_seconds() / 86400))


async def restore_chat(chat_id: str, owner: str) -> bool:
    """Bring a binned chat back. Returns False if it is not in the bin."""
    if chats_collection is None:
        return False
    result = await chats_collection.update_one(
        {"_id": chat_id, "owner": owner, **_DELETED_FILTER},
        {"$unset": {"deleted_at": ""}},
    )
    return result.matched_count > 0


async def delete_chat(chat_id: str, owner: str) -> bool:
    """Permanently delete a chat. Only chats already in the bin qualify."""
    if chats_collection is None:
        return False
    result = await chats_collection.delete_one({"_id": chat_id, "owner": owner, **_DELETED_FILTER})
    return result.deleted_count > 0


async def purge_expired_deleted_chats(owner: str) -> int:
    """Hard-delete this owner's binned chats past the retention window."""
    if chats_collection is None:
        return 0
    cutoff = _now() - timedelta(days=TRASH_RETENTION_DAYS)
    # $and, not a plain dict merge: {"deleted_at": {"$lt": cutoff}} on its
    # own also matches null/missing deleted_at (null sorts below dates).
    result = await chats_collection.delete_many(
        {"owner": owner, "$and": [dict(_DELETED_FILTER), {"deleted_at": {"$lt": cutoff}}]}
    )
    return result.deleted_count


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


async def upsert_profile(
    owner: str, *, profile_text: str, chat_message_counts: dict[str, int]
) -> bool:
    if user_profiles_collection is None:
        return False
    result = await user_profiles_collection.update_one(
        {"_id": owner},
        {
            "$set": {
                "profile_text": profile_text,
                "chat_message_counts": chat_message_counts,
                "updated_at": _now(),
            },
            "$setOnInsert": {"username": owner, "facts": []},
        },
        upsert=True,
    )
    return bool(result.acknowledged)
