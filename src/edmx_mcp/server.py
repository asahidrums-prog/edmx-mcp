"""MCP の窓口。AI からのツール呼び出しを受け、下の層を使って結果を dict で返す。

このファイルだけが MCP SDK を知っている。下の層（repository / query / parser / models）は
普通の Python なので、pytest から直接テストできる。
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any, ParamSpec

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from .models import ComplexType, EntityType, Property, Service
from .query import paginate
from .repository import EdmxMcpError, Repository, close_matches, find_ci

logger = logging.getLogger(__name__)

mcp = MCPServer(
    "edmx-spec",
    instructions=(
        "SAP OData サービスの EDMX（メタデータ）から、エンティティ・項目・ナビゲーション・操作を調べるツール群。"
        "OData のコードや URL を書く前に、名前を推測せずにここで実在する名前を確かめること。"
        "おすすめの順番: list_services → search または get_service_overview → get_entity → build_odata_query。"
    ),
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

_repo: Repository | None = None


def get_repo() -> Repository:
    """初回呼び出しで環境変数 EDMX_DIR から作る。テストでは _repo を差し替える。"""
    global _repo
    if _repo is None:
        _repo = Repository.from_env()
    return _repo


P = ParamSpec("P")


def tool_errors(fn: Callable[P, dict[str, Any]]) -> Callable[P, dict[str, Any]]:
    """例外を AI が読める {"error": ...} の dict に変える。

    functools.wraps で元の関数名・docstring・引数の型を引き継ぐ。
    MCP SDK はそれを読んでツールの説明とスキーマを作るため。
    """

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> dict[str, Any]:
        try:
            return fn(*args, **kwargs)
        except EdmxMcpError as e:
            return e.to_dict()
        except Exception as e:  # 想定外でも AI には落ちずに返す
            logger.exception("unexpected error in %s", fn.__name__)
            return {"error": f"internal error: {type(e).__name__}: {e}"}

    return wrapper


# ============================================================ 出力の組み立て


def _entity_dict(
    svc: Service,
    et: EntityType,
    entity_sets: list[str],
    fields: list[str] | None,
    include_flags: bool,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    result: dict[str, Any] = {"service": svc.name, "entity_type": et.name, "entity_sets": entity_sets}
    if et.label:
        result["label"] = et.label
    result["keys"] = et.keys
    if include_flags and entity_sets:
        result["entity_set_flags"] = dict(svc.entity_sets[entity_sets[0]].flags)

    if fields:
        props, unknown = _pick_fields(et.properties, fields)
        result["properties"] = [p.to_dict(include_flags) for p in props]
        result["navigation"] = [n.to_dict() for n in et.navigation]
        result["omitted_properties"] = len(et.properties) - len(props)
        if unknown:
            result["unknown_fields"] = unknown
    else:
        page, info = paginate(et.properties, offset, limit)
        result["properties"] = [p.to_dict(include_flags) for p in page]
        result["navigation"] = [n.to_dict() for n in et.navigation]
        if info.get("truncated") or offset:
            result.update(info)
    return result


def _pick_fields(properties: list[Property], fields: list[str]) -> tuple[list[Property], list[dict[str, Any]]]:
    """fields に挙がった項目だけを、定義順で取り出す。見つからない名前は候補付きで返す。"""
    names = [p.name for p in properties]
    wanted: set[str] = set()
    unknown: list[dict[str, Any]] = []
    for f in fields:
        found = find_ci(names, f)
        if found is None:
            unknown.append({"field": f, "did_you_mean": close_matches(f, names)})
        else:
            wanted.add(found)
    return [p for p in properties if p.name in wanted], unknown


def _complex_dict(svc: Service, ct: ComplexType, include_flags: bool) -> dict[str, Any]:
    result: dict[str, Any] = {"service": svc.name, "complex_type": ct.name}
    if ct.label:
        result["label"] = ct.label
    result["properties"] = [p.to_dict(include_flags) for p in ct.properties]
    if ct.navigation:
        result["navigation"] = [n.to_dict() for n in ct.navigation]
    return result


# ============================================================ ツール


@mcp.tool(annotations=READ_ONLY)
def ping() -> str:
    """サーバーが動いているかを確かめる。常に "pong" を返す。"""
    return "pong"


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def list_services() -> dict[str, Any]:
    """読み込める OData サービスの一覧を返す。最初に呼んで、他のツールに渡すサービス名を知るために使う。

    各サービスについて、名前（EDMX のファイル名）、OData バージョン、EntitySet の数、ファイル名を返す。
    解析に失敗したファイルには error、同名ファイルが重複していれば warning が付く。
    """
    repo = get_repo()
    services = []
    for entry in repo.list_entries():
        item: dict[str, Any] = {"name": entry.name}
        if entry.service is not None:
            item["odata_version"] = entry.service.odata_version
            item["entity_sets"] = len(entry.service.entity_sets)
        item["file"] = entry.path.name
        if entry.error:
            item["error"] = entry.error
        if entry.warning:
            item["warning"] = entry.warning
        services.append(item)
    result: dict[str, Any] = {"services": services}
    if not services:
        result["hint"] = f"no EDMX files found in {repo.edmx_dir}"
    return result


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def get_service_overview(service: str, offset: int = 0, limit: int = 100) -> dict[str, Any]:
    """サービスの全体像を返す（項目の詳細は含めない）。どんなエンティティがあるかを知りたいときに使う。

    EntitySet ごとに、対応する EntityType 名、ラベル、登録・更新・削除の可否（flags）を返す。
    操作（Action / Function）、ComplexType、EnumType の名前一覧も返す。
    EntitySet が多いときは limit 件で切り、truncated と next_offset を返すので、offset を指定して続きを取る。
    """
    svc = get_repo().get_service(service)
    sets = []
    for es in svc.entity_sets.values():
        item: dict[str, Any] = {"name": es.name, "entity_type": es.entity_type}
        label = es.label or (svc.entity_types[es.entity_type].label if es.entity_type in svc.entity_types else None)
        if label:
            item["label"] = label
        item["flags"] = dict(es.flags)
        sets.append(item)
    page, info = paginate(sets, offset, limit)
    return {
        "service": svc.name,
        "odata_version": svc.odata_version,
        "entity_sets": page,
        **info,
        "operations": sorted(svc.operations),
        "complex_types": sorted(svc.complex_types),
        "enum_types": sorted(svc.enum_types),
    }


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def get_entity(
    service: str,
    entity: str,
    fields: list[str] | None = None,
    include_flags: bool = False,
    offset: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """エンティティのキー・項目・ナビゲーションを返す。OData のコードを書く前に、実在する項目名と型を確かめるために使う。

    entity には EntitySet 名（例 "A_BusinessPartner"）と EntityType 名（例 "A_BusinessPartnerType"）の
    どちらを渡してもよい。大文字小文字は区別しない。ComplexType や EnumType の名前を渡すと、その中身を返す。
    fields を指定するとその項目だけ返し、省いた数を omitted_properties で返す。
    include_flags=True で項目と EntitySet の可否（creatable / updatable など）も返す。
    項目が多いときは limit 件で切り、truncated と next_offset を返す。
    """
    repo = get_repo()
    svc = repo.get_service(service)
    resolved = repo.resolve_entity(svc, entity)
    if resolved.kind == "complex":
        return _complex_dict(svc, svc.complex_types[resolved.type_name], include_flags)
    if resolved.kind == "enum":
        en = svc.enum_types[resolved.type_name]
        return {
            "service": svc.name,
            "enum_type": en.name,
            "underlying_type": en.underlying_type,
            "is_flags": en.is_flags,
            "members": [m.to_dict() for m in en.members],
        }
    et = svc.entity_types[resolved.type_name]
    return _entity_dict(svc, et, resolved.entity_sets, fields, include_flags, offset, limit)


@mcp.tool(annotations=READ_ONLY)
@tool_errors
def get_navigation(service: str, entity: str) -> dict[str, Any]:
    """エンティティから辿れるナビゲーション（関連）を返す。$expand や関連先の取得を書くときに使う。

    ナビゲーション名、遷移先の型、多重度（"1" / "0..1" / "*"）、遷移先のキー、遷移先の EntitySet を返す。
    """
    repo = get_repo()
    svc = repo.get_service(service)
    resolved = repo.resolve_entity(svc, entity)
    owner = svc.structured_type(resolved.type_name)
    navs = []
    for n in owner.navigation if owner is not None else []:
        item: dict[str, Any] = n.to_dict()
        target = svc.entity_types.get(n.target_type)
        if target is not None:
            item["target_keys"] = target.keys
            item["target_entity_sets"] = svc.entity_sets_for_type(target.name)
        navs.append(item)
    return {"service": svc.name, "entity_type": resolved.type_name, "navigation": navs}


def main() -> None:
    """stdio でサーバーを起動する。標準出力は MCP の通信に使うため、ログは標準エラー出力へ。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    mcp.run()


if __name__ == "__main__":
    main()
