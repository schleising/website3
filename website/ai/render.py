from __future__ import annotations

from markdown import markdown

from ..utils.html_sanitizer import sanitize_html
from ..utils.mermaid import MermaidExtension


def render_assistant_markdown(text: str) -> str:
    converted = markdown(
        text or "",
        extensions=["markdown.extensions.admonition", "pymdownx.extra", MermaidExtension()],
    )
    return sanitize_html(converted)
