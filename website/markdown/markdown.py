from datetime import UTC, datetime

from bson import ObjectId
from fastapi.encoders import jsonable_encoder
from pymongo.errors import DuplicateKeyError, WriteError
from pymongo.results import UpdateResult

from markdown import markdown

from ..account.user_model import User
from ..utils.html_sanitizer import sanitize_html
from ..utils.mermaid import MermaidExtension
from . import markdown_collection
from .models import (
    BlogId,
    BlogList,
    BlogResponse,
    MarkdownDataFromDb,
    MarkdownDataMessage,
    MarkdownDataToDb,
    MarkdownResponse,
)


async def convert_to_markdown(
    data_to_convert: MarkdownDataMessage, user: User | None
) -> MarkdownResponse:
    # Convert the markdown text to formatted text
    converted_text = markdown(
        data_to_convert.text,
        extensions=[
            "markdown.extensions.admonition",
            "pymdownx.extra",
            MermaidExtension(),
        ],
    )
    converted_text = sanitize_html(converted_text)

    # Indicates whether data has been saved to the DB
    data_saved = None

    # Check whether the data should be saved to the DB
    if data_to_convert.save_data and user is not None and markdown_collection is not None:
        # Create a database type
        db_input = MarkdownDataToDb(
            title=data_to_convert.title,
            text=data_to_convert.text,
            username=user.username,
            last_updated=datetime.now(tz=UTC),
        )

        try:
            # Add the data to the database
            result: UpdateResult = await markdown_collection.replace_one(
                {"title": data_to_convert.title, "username": user.username},
                jsonable_encoder(db_input),
                upsert=True,
            )

            # If the transaction was successful, set data_savedd to True
            data_saved = result.modified_count > 0 or result.upserted_id is not None
        except DuplicateKeyError:
            data_saved = False
        except WriteError:
            data_saved = False

    # Create a response message
    return MarkdownResponse(markdown_text=converted_text, data_saved=data_saved)


async def get_blog_list(user: User | None) -> BlogList:
    if markdown_collection is not None and user is not None:
        # Get all blogs
        blog_cursor = markdown_collection.find({})

        # Convert the list to a Markdown Data From DB type, so we can check the user
        blog_list = [
            MarkdownDataFromDb.model_validate(blog_id) async for blog_id in blog_cursor
        ]

        # Filter out posts which are not by this user
        blog_list = [
            BlogId(id=str(blog_id.id), title=blog_id.title)
            for blog_id in blog_list
            if blog_id.username == user.username
        ]

        # Return the blog list
        return BlogList(blog_ids=blog_list)

    # Return an empty list
    return BlogList(blog_ids=[])


async def get_blog_text(blog_id: str) -> BlogResponse:
    if markdown_collection is not None:
        # Get the blog entry
        item_db = await markdown_collection.find_one({"_id": ObjectId(blog_id)})

        # Convert it to a response
        return BlogResponse.model_validate(item_db) if item_db is not None else BlogResponse()

    # Return an empty repsonse
    return BlogResponse()
