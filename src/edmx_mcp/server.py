"""MCP の窓口。AI からのツール呼び出しを受け、下の層を使って結果を dict で返す。

このファイルだけが MCP SDK を知っている。下の層（repository / query / parser / models）は
普通の Python なので、pytest から直接テストできる。
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
from collections.abc import Callable
from typing import Any, ParamSpec

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

# `mcp dev src/edmx_mcp/server.py` はこのファイルを単体で読み込むため、相対 import ではなく絶対 import にする
from edmx_mcp import query
from edmx_mcp.models import ComplexType, EntityType, Operation, Property, Service
from edmx_mcp.query import paginate
from edmx_mcp.repository import EdmxMcpError, Repository, close_matches, find_ci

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


def tool(fn: Callable[P, dict[str, Any]]) -> Callable[P, dict[str, Any]]:
    """関数を MCP のツールとして登録する。

    AI には字下げなしの JSON 文字列 1 つだけを返す（SDK 既定の字下げ付き JSON と
    structuredContent の二重送信をやめ、読む量を減らすため）。
    Python から呼んだときは dict のまま返すので、テストはそのまま書ける。
    """
    safe = tool_errors(fn)

    def as_json(*args: P.args, **kwargs: P.kwargs) -> str:
        return json.dumps(safe(*args, **kwargs), ensure_ascii=False, separators=(",", ":"))

    as_json.__name__ = fn.__name__
    as_json.__doc__ = fn.__doc__
    as_json.__signature__ = inspect.signature(fn, eval_str=True).replace(return_annotation=str)  # type: ignore[attr-defined]
    mcp.tool(annotations=READ_ONLY, structured_output=False)(as_json)
    return safe


# ============================================================ 出力の組み立て


def _entity_dict(
    svc: Service,
    et: EntityType,
    entity_sets: list[str],
    fields: list[str] | None,
    include_flags: bool,
    offset: int,
    limit: int,
    writable: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {"service": svc.name, "entity_type": et.name, "entity_sets": entity_sets}
    if et.label:
        result["label"] = et.label
    result["keys"] = et.keys
    if writable is not None:
        return _writable_dict(svc, et, entity_sets, writable, result)
    if include_flags and entity_sets:
        es = svc.entity_sets[entity_sets[0]]
        result["entity_set_flags"] = dict(es.flags)
        if es.required_on_create:
            result["required_on_create"] = list(es.required_on_create)
        if es.non_updatable:
            result["non_updatable"] = list(es.non_updatable)
        if es.navigation_insertable:
            result["navigation_insertable"] = dict(es.navigation_insertable)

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


def _writable_dict(
    svc: Service, et: EntityType, entity_sets: list[str], writable: str, result: dict[str, Any]
) -> dict[str, Any]:
    """POST（create）/ PATCH（update）で送ってよい項目だけを返す。自動で決まる項目や更新できない項目は除く。"""
    if writable not in ("create", "update"):
        return {"error": f"writable must be 'create' or 'update': {writable}"}
    es = svc.entity_sets[entity_sets[0]] if entity_sets else None
    if writable == "create":
        props = [p for p in et.properties if p.flags.get("creatable", True)]
    else:
        blocked = set(es.non_updatable if es else []) | set(et.keys)
        props = [p for p in et.properties if p.flags.get("updatable", True) and p.name not in blocked]
    result["writable"] = writable
    if es is not None:
        result["entity_set_flags"] = dict(es.flags)
        if writable == "create" and es.required_on_create:
            result["required_on_create"] = list(es.required_on_create)
        if writable == "create" and es.navigation_insertable:
            result["navigation_insertable"] = dict(es.navigation_insertable)
    result["properties"] = [p.to_dict() for p in props]
    result["omitted_properties"] = len(et.properties) - len(props)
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


def _literal(type_name: str, placeholder: str, v4: bool) -> str:
    """URL に書く値の形。文字列は引用符で囲む。V2 の Guid / DateTime は型名を前に付ける。"""
    if type_name == "Edm.String":
        return f"'{placeholder}'"
    if not v4 and type_name == "Edm.Guid":
        return f"guid'{placeholder}'"
    if not v4 and type_name in ("Edm.DateTime", "Edm.DateTimeOffset"):
        return f"datetime'{placeholder}'"
    return placeholder


def _requests(svc: Service, op: Operation) -> list[dict[str, Any]]:
    """操作の呼び出し方（HTTP メソッド・パス・本文）を、紐づく EntitySet ごとに作る。"""
    v4 = svc.odata_version.startswith("4")
    method = op.http_method or "GET"
    args = [(p.name, _literal(p.type, "{" + p.name + "}", v4)) for p in op.parameters]
    if not v4:  # V2 の FunctionImport はクエリ文字列で渡す
        query_string = "&".join(f"{n}={v}" for n, v in args)
        return [{"method": method, "path": f"/{op.name}" + (f"?{query_string}" if query_string else "")}]

    def segment(name: str) -> str:
        if op.kind == "function":
            return f"{name}(" + ",".join(f"{n}={v}" for n, v in args) + ")"
        return name

    def with_body(req: dict[str, Any]) -> dict[str, Any]:
        if op.kind == "action" and op.parameters:
            req["body"] = {p.name: f"<Collection({p.type})>" if p.is_collection else f"<{p.type}>" for p in op.parameters}
        return req

    if not op.is_bound:
        return [with_body({"method": method, "path": "/" + segment(op.name)})]

    qualified = segment(f"{op.namespace}.{op.name}" if op.namespace else op.name)
    binding = op.binding_type or ""
    target = svc.entity_types.get(binding)
    bases = []
    for es_name in svc.entity_sets_for_type(binding):
        with_keys = not op.binding_is_collection and target is not None
        bases.append(f"/{es_name}" + (_key_segment(target) if with_keys and target else ""))
    if not bases:
        # 紐づく型に EntitySet がない（ContainsTarget で中に入っている）ときは、親から 1 段辿るパスを示す
        for es in svc.entity_sets.values():
            parent = svc.entity_types.get(es.entity_type)
            for nav in parent.navigation if parent is not None else []:
                if nav.target_type != binding:
                    continue
                path = f"/{es.name}{_key_segment(parent)}/{nav.name}"
                if nav.multiplicity == "*" and not op.binding_is_collection and target is not None:
                    path += _key_segment(target)
                bases.append(path)
    return [with_body({"method": method, "path": f"{base}/{qualified}"}) for base in bases]


def _key_segment(et: EntityType) -> str:
    """V4 のキー指定 "(SalesOrder='{SalesOrder}',SalesOrderItem='{SalesOrderItem}')"。"""
    key_types = {p.name: p.type for p in et.properties}
    return "(" + ",".join(f"{k}={_literal(key_types.get(k, ''), '{' + k + '}', True)}" for k in et.keys) + ")"


# ============================================================ ツール


@mcp.tool(annotations=READ_ONLY)
def ping() -> str:
    """サーバーが動いているかを確かめる。常に "pong" を返す。"""
    return "pong"


@tool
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


@tool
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


@tool
def get_entity(
    service: str,
    entity: str,
    fields: list[str] | None = None,
    include_flags: bool = False,
    offset: int = 0,
    limit: int = 100,
    writable: str | None = None,
) -> dict[str, Any]:
    """エンティティのキー・項目・ナビゲーションを返す。OData のコードを書く前に、実在する項目名と型を確かめるために使う。

    entity には EntitySet 名（例 "A_BusinessPartner"）と EntityType 名（例 "A_BusinessPartnerType"）の
    どちらを渡してもよい。大文字小文字は区別しない。ComplexType や EnumType の名前を渡すと、その中身を返す。
    fields を指定するとその項目だけ返し、省いた数を omitted_properties で返す。
    include_flags=True で項目と EntitySet の可否（creatable / updatable など）も返す。
    POST / PATCH の中身を作るときは writable="create" / "update" にすると、送ってよい項目だけを返す。
    V4 では登録時に必須の項目（required_on_create）、更新できない項目（non_updatable）、
    ナビゲーション経由でまとめて登録（deep insert）できるか（navigation_insertable）も返す。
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
    return _entity_dict(svc, et, resolved.entity_sets, fields, include_flags, offset, limit, writable)


@tool
def get_navigation(service: str, entity: str, names: list[str] | None = None) -> dict[str, Any]:
    """エンティティから辿れるナビゲーション（関連）を返す。$expand や関連先の取得を書くときに使う。

    ナビゲーション名、遷移先の型、多重度（"1" / "0..1" / "*"）、遷移先のキー、遷移先の EntitySet を返す。
    names にナビゲーション名を渡すとそれだけ返す（数十個あるエンティティでは指定すると軽い）。
    名前は get_entity の navigation で分かる。見つからない名前は unknown_navigation に候補付きで返す。
    """
    repo = get_repo()
    svc = repo.get_service(service)
    resolved = repo.resolve_entity(svc, entity)
    owner = svc.structured_type(resolved.type_name)
    all_navs = list(owner.navigation) if owner is not None else []
    unknown: list[dict[str, Any]] = []
    if names is not None:
        by_name = {n.name: n for n in all_navs}
        picked = []
        for name in names:
            hit = find_ci(list(by_name), name)
            if hit is None:
                unknown.append({"navigation": name, "did_you_mean": close_matches(name, list(by_name))})
            elif by_name[hit] not in picked:
                picked.append(by_name[hit])
        all_navs = picked
    navs = []
    for n in all_navs:
        item: dict[str, Any] = n.to_dict()
        target = svc.entity_types.get(n.target_type)
        if target is not None:
            item["target_keys"] = target.keys
            item["target_entity_sets"] = svc.entity_sets_for_type(target.name)
        navs.append(item)
    result: dict[str, Any] = {"service": svc.name, "entity_type": resolved.type_name, "navigation": navs}
    if unknown:
        result["unknown_navigation"] = unknown
    return result


@tool
def search(keyword: str, service: str | None = None, limit: int = 20) -> dict[str, Any]:
    """キーワードでエンティティ・項目・ナビゲーション・操作を探す。正確な名前が分からないときに最初に使う。

    名前とラベル（人が読む説明）の両方を、大文字小文字を無視した部分一致で探す。
    SAP の項目名は略語が多い（Qty、Deliv など）ので、英語のラベルで探すと見つかりやすい。
    並びは 名前の完全一致 > 前方一致 > 部分一致 > ラベルだけ一致 の順。
    total はヒット総数。limit より多ければ service を指定するかキーワードを変えて絞り込む。
    """
    repo = get_repo()
    hits, total = query.search(repo.services(service), keyword, limit)
    result: dict[str, Any] = {"keyword": keyword, "total": total, "hits": [h.to_dict() for h in hits]}
    if service is not None:
        result["service"] = repo.get_service(service).name
    return result


@tool
def get_operation(service: str, name: str) -> dict[str, Any]:
    """操作（V4 の Action / Function、V2 の FunctionImport）の呼び方を返す。

    種別、HTTP メソッド、パラメータ、戻り値型を返す。同じ名前で引数違いの定義が複数あれば variants に全部入る。
    is_bound の操作はエンティティ経由で呼ぶ。その場合は紐づく型（binding_type）と、
    その型を使う EntitySet（binding_entity_sets）も返す。
    requests に、そのまま使える呼び出し方（method、path、Action なら body）を返す。
    path の {名前} はキーやパラメータの値に置き換える（文字列の引用符はすでに付いている）。
    """
    repo = get_repo()
    svc = repo.get_service(service)
    ops = repo.resolve_operation(svc, name)
    variants = []
    for op in ops:
        v: dict[str, Any] = {"kind": op.kind}
        if op.http_method:
            v["http_method"] = op.http_method
        if op.is_bound:
            v["is_bound"] = True
            v["binding_type"] = op.binding_type
            v["binding_entity_sets"] = svc.entity_sets_for_type(op.binding_type or "")
        v["parameters"] = [p.to_dict() for p in op.parameters]
        if op.return_type:
            v["return_type"] = op.return_type
        v["requests"] = _requests(svc, op)
        variants.append(v)
    return {"service": svc.name, "name": ops[0].name, "variants": variants}


@tool
def build_odata_query(
    service: str,
    entity_set: str,
    select: list[str] | None = None,
    filter: str | None = None,
    expand: list[str] | None = None,
    orderby: list[str] | None = None,
    top: int | None = None,
    skip: int | None = None,
    count: bool = False,
) -> dict[str, Any]:
    """項目名を EDMX と照合したうえで、OData クエリの相対 URL を組み立てる。URL やコードを書く最後の確認に使う。

    select: 項目名の一覧。"to_Item/Material" のようなパスも可。
    filter: $filter の式（例 "Customer eq '1000'"）。項目名らしい単語だけを簡易的に検証する。
    expand: ナビゲーション名の一覧。V4 では "_Item($select=Material;$filter=Plant eq '1010')" のように
        展開先のオプションも書け、展開先の項目名も検証する。
    orderby: "SalesOrder desc" の形の一覧。top / skip: 件数。count: 件数も取得（V2 は $inlinecount）。
    存在しない名前があれば URL は作らず、problems に場所（option）・名前・候補（did_you_mean）を返す。
    """
    repo = get_repo()
    svc = repo.get_service(service)
    es = repo.resolve_entity_set(svc, entity_set)
    url = query.build_odata_query(
        svc, es, select=select, filter=filter, expand=expand, orderby=orderby, top=top, skip=skip, count=count
    )
    return {"service": svc.name, "entity_set": es.name, "url": url}


def main() -> None:
    """stdio でサーバーを起動する。標準出力は MCP の通信に使うため、ログは標準エラー出力へ。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    mcp.run()


if __name__ == "__main__":
    main()
