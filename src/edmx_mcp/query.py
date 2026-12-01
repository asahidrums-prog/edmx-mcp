"""検索と OData クエリ URL の組み立て。MCP には依存しない。"""

from __future__ import annotations

from typing import Any, TypeVar

T = TypeVar("T")


def paginate(items: list[T], offset: int = 0, limit: int = 100) -> tuple[list[T], dict[str, Any]]:
    """リストを offset から limit 件で切る。

    戻り値は (切ったリスト, 付加情報)。付加情報は total と、続きがあれば truncated / next_offset。
    """
    offset = max(offset, 0)
    limit = max(limit, 1)
    page = items[offset : offset + limit]
    info: dict[str, Any] = {"total": len(items)}
    if offset + limit < len(items):
        info["truncated"] = True
        info["next_offset"] = offset + limit
    return page, info
