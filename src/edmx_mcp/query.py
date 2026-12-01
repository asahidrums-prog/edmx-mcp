"""検索と OData クエリ URL の組み立て。MCP には依存しない。

- search: 名前とラベルの一致度で点数を付けて並べる
- build_odata_query: 項目名・ナビゲーション名を EDMX と照合してから URL を作る
  $filter は完全な構文解析をせず、項目名らしい単語だけを抜き出して確かめる（簡易検証）
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, TypeVar
from urllib.parse import quote

from .models import ComplexType, EntitySet, EntityType, Service
from .repository import EdmxMcpError, close_matches

T = TypeVar("T")


# ============================================================ ページ分け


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


# ============================================================ 検索


@dataclass
class SearchHit:
    kind: str  # "entity" | "operation" | "complex_type" | "enum_type" | "property" | "navigation"
    name: str
    service: str
    score: int
    parent: str | None = None  # property / navigation の持ち主の型
    label: str | None = None
    entity_sets: list[str] | None = None  # entity のときだけ

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"kind": self.kind, "name": self.name, "service": self.service}
        if self.parent:
            d["parent"] = self.parent
        if self.label:
            d["label"] = self.label
        if self.entity_sets is not None:
            d["entity_sets"] = self.entity_sets
        return d


# 同じ点数のときの並び順（小さいほど上）
_KIND_ORDER = {"entity": 0, "operation": 1, "complex_type": 2, "enum_type": 3, "property": 4, "navigation": 5}


def _score(keyword: str, names: Iterable[str], label: str | None) -> int:
    """完全一致 100 > 前方一致 80 > 部分一致 60 > ラベルだけ一致 40。一致しなければ 0。"""
    best = 0
    for name in names:
        n = name.lower()
        if n == keyword:
            best = max(best, 100)
        elif n.startswith(keyword):
            best = max(best, 80)
        elif keyword in n:
            best = max(best, 60)
    if best == 0 and label and keyword in label.lower():
        best = 40
    return best


def search(services: Iterable[Service], keyword: str, limit: int = 20) -> tuple[list[SearchHit], int]:
    """名前とラベルを大文字小文字を無視して部分一致で探し、(上位 limit 件, ヒット総数) を返す。"""
    kw = keyword.strip().lower()
    if not kw:
        return [], 0
    hits: list[SearchHit] = []

    def add(kind: str, name: str, svc: Service, names: list[str], label: str | None, **extra: Any) -> None:
        score = _score(kw, names, label)
        if score:
            hits.append(SearchHit(kind=kind, name=name, service=svc.name, score=score, label=label, **extra))

    for svc in services:
        for et in svc.entity_types.values():
            sets = svc.entity_sets_for_type(et.name)
            add("entity", et.name, svc, [et.name, *sets], et.label, entity_sets=sets)
        for ct in svc.complex_types.values():
            add("complex_type", ct.name, svc, [ct.name], ct.label)
        for en in svc.enum_types.values():
            add("enum_type", en.name, svc, [en.name], None)
        for op_name in svc.operations:
            add("operation", op_name, svc, [op_name], None)
        owners: list[EntityType | ComplexType] = [*svc.entity_types.values(), *svc.complex_types.values()]
        for owner in owners:
            for p in owner.properties:
                add("property", p.name, svc, [p.name], p.label, parent=owner.name)
            for n in owner.navigation:
                add("navigation", n.name, svc, [n.name], None, parent=owner.name)

    hits.sort(key=lambda h: (-h.score, _KIND_ORDER[h.kind], h.service, h.parent or "", h.name))
    return hits[:limit], len(hits)


# ============================================================ URL 組み立て: 検証の部品


class QueryValidationError(EdmxMcpError):
    """クエリに存在しない項目名などがある。問題をまとめて持つ。"""

    def __init__(self, problems: list[dict[str, Any]]) -> None:
        super().__init__("unknown fields")
        self.problems = problems

    def to_dict(self) -> dict[str, Any]:
        return {"error": str(self), "problems": self.problems}


@dataclass
class _Walk:
    """パスを型に沿って辿った結果。"""

    ok: bool
    type_name: str | None = None  # 最後に着いた型（項目を持つ型でなければ None）
    last_is_navigation: bool = False
    candidates: list[str] = field(default_factory=list)


def _walk(svc: Service, type_name: str, path: str) -> _Walk:
    """"to_Item/Material" のようなパスを、項目とナビゲーションを辿って確かめる。"""
    current = svc.structured_type(type_name)
    walked: list[str] = []
    last_is_nav = False
    segments = path.split("/")
    for i, seg in enumerate(segments):
        if seg == "*" and i == len(segments) - 1:
            return _Walk(True, None)
        if "." in seg:  # 型キャスト "NS.Type" は、その型に切り替えるだけ
            current = svc.structured_type(seg.rsplit(".", 1)[-1]) or current
            walked.append(seg)
            continue
        if current is None:  # 基本型の先にはもう何もない
            return _Walk(False)
        prop = current.property(seg)
        nav = current.navigation_property(seg) if prop is None else None
        if prop is not None:
            current = svc.structured_type(prop.type)
            last_is_nav = False
        elif nav is not None:
            current = svc.structured_type(nav.target_type)
            last_is_nav = True
        else:
            names = [p.name for p in current.properties] + [n.name for n in current.navigation]
            prefix = "/".join(walked)
            return _Walk(False, candidates=[f"{prefix}/{c}" if prefix else c for c in close_matches(seg, names)])
        walked.append(seg)
    return _Walk(True, current.name if current is not None else None, last_is_nav)


def _split_top_level(text: str, sep: str) -> list[str]:
    """括弧と '...' の外側にある sep でだけ分ける。"""
    parts, depth, in_quote, start = [], 0, False, 0
    for i, ch in enumerate(text):
        if ch == "'":
            in_quote = not in_quote
        elif not in_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == sep and depth == 0:
                parts.append(text[start:i])
                start = i + 1
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def _flatten(items: str | list[str] | None) -> list[str]:
    """list でも "a,b" の文字列でも受け付け、トップレベルのカンマで分けた一覧にする。"""
    if items is None:
        return []
    if isinstance(items, str):
        items = [items]
    out: list[str] = []
    for item in items:
        out.extend(_split_top_level(item, ","))
    return out


# ============================================================ $filter の簡易検証

# 文字列リテラル（前置詞付きも）: 'abc'、'it''s'、datetime'...'、NS.EnumType'Open'
_LITERAL = re.compile(r"(?:[A-Za-z_][\w.]*)?'(?:[^']|'')*'")
# 項目名らしい単語やパス。数字の途中（10M、2024-01-01T00 など）からは始めない
_TOKEN = re.compile(r"(?<![\w.$])[A-Za-z_$][\w.$]*(?:/[A-Za-z_$*][\w.$]*)*")
_LAMBDA_VAR = re.compile(r"\s*\(\s*([A-Za-z_]\w*)\s*:")
_KEYWORDS = {
    "eq", "ne", "gt", "ge", "lt", "le", "and", "or", "not", "in", "has",
    "add", "sub", "mul", "div", "divby", "mod", "true", "false", "null",
    "asc", "desc",
}  # fmt: skip


@dataclass
class FilterField:
    path: str  # 項目のパス
    lambda_of: str | None = None  # any/all の中なら、そのナビゲーションのパス（ルートから）


def extract_filter_fields(expr: str) -> list[FilterField]:
    """$filter 式から、項目名として検証すべきパスを抜き出す。

    1. 文字列リテラルを消す  2. 単語とパスを拾う
    3. 演算子・関数名（直後が "("）・true/false/null・数値・型名を除く
    4. any/all のラムダ変数（i: i/Material）は、そのナビゲーションの先の項目として扱う
    """
    text = _LITERAL.sub(" ", expr)
    lambda_vars: dict[str, str] = {}  # 変数名 → ルートからのナビゲーションのパス
    fields: list[FilterField] = []

    for m in _TOKEN.finditer(text):
        token = m.group(0)
        rest = text[m.end() :].lstrip()
        next_char = rest[:1]
        segments = token.split("/")

        if next_char == "(":
            if len(segments) > 1 and segments[-1] in ("any", "all"):
                nav_path = "/".join(segments[:-1])
                field_ = _with_lambda(nav_path, lambda_vars)
                fields.append(field_)
                var = _LAMBDA_VAR.match(text, m.end())
                if var:
                    root_path = f"{field_.lambda_of}/{field_.path}" if field_.lambda_of else field_.path
                    lambda_vars[var.group(1)] = root_path
            continue  # それ以外は関数名
        if token.lower() in _KEYWORDS or token.startswith("$"):
            continue
        if "." in segments[0]:  # 型名・名前空間付きの名前
            continue
        if segments[0] in lambda_vars:
            if next_char == ":" or len(segments) == 1:
                continue  # 変数の宣言、または変数そのもの
        fields.append(_with_lambda(token, lambda_vars))
    return fields


def _with_lambda(path: str, lambda_vars: dict[str, str]) -> FilterField:
    head, _, rest = path.partition("/")
    if head in lambda_vars and rest:
        return FilterField(rest, lambda_vars[head])
    return FilterField(path)


# ============================================================ 検証本体


class _Validator:
    def __init__(self, svc: Service) -> None:
        self.svc = svc
        self.problems: list[dict[str, Any]] = []

    def problem(self, option: str, field_: str, candidates: list[str]) -> None:
        self.problems.append({"option": option, "field": field_, "did_you_mean": candidates})

    def path(self, option: str, type_name: str, path: str) -> _Walk:
        walk = _walk(self.svc, type_name, path)
        if not walk.ok:
            self.problem(option, path, walk.candidates)
        return walk

    def select(self, option: str, type_name: str, items: list[str]) -> None:
        for item in items:
            self.path(option, type_name, item)

    def orderby(self, option: str, type_name: str, items: list[str]) -> None:
        for item in items:
            parts = item.split()
            if parts:
                self.path(option, type_name, parts[0])

    def filter(self, option: str, type_name: str, expr: str) -> None:
        for f in extract_filter_fields(expr):
            base = type_name
            if f.lambda_of:
                walk = _walk(self.svc, type_name, f.lambda_of)
                if not walk.ok or walk.type_name is None:
                    continue  # ナビゲーション自体の誤りは別に報告済み
                base = walk.type_name
            self.path(option, base, f.path)

    def expand(self, option_prefix: str, type_name: str, items: list[str]) -> None:
        for item in items:
            path, opts = item, ""
            idx = _top_level_paren(item)
            if idx is not None:
                path, opts = item[:idx].strip(), item[idx + 1 : item.rindex(")")]
            if path == "*":
                continue
            option = f"{option_prefix}$expand"
            walk = _walk(self.svc, type_name, path)
            if not walk.ok:
                self.problem(option, path, walk.candidates)
                continue
            if not walk.last_is_navigation:
                self.problem(option, path, [])
                continue
            if opts and walk.type_name:
                self.nested(f"{option_prefix}$expand({path})/", walk.type_name, opts)

    def nested(self, prefix: str, type_name: str, opts: str) -> None:
        """展開先に付けたオプション（$select;$filter;...）を、展開先の型で検証する。"""
        for opt in _split_top_level(opts, ";"):
            name, _, value = opt.partition("=")
            name = name.strip().lower()
            if name == "$select":
                self.select(f"{prefix}$select", type_name, _flatten(value))
            elif name == "$filter":
                self.filter(f"{prefix}$filter", type_name, value)
            elif name == "$orderby":
                self.orderby(f"{prefix}$orderby", type_name, _flatten(value))
            elif name == "$expand":
                self.expand(prefix, type_name, _flatten(value))
            elif name in ("$top", "$skip") and not value.strip().isdigit():
                self.problem(f"{prefix}{name}", value, [])


def _top_level_paren(item: str) -> int | None:
    in_quote = False
    for i, ch in enumerate(item):
        if ch == "'":
            in_quote = not in_quote
        elif ch == "(" and not in_quote:
            return i
    return None


def _encode(value: str) -> str:
    """スペースなどは % エンコードし、OData で読みやすい記号はそのまま残す。"""
    return quote(value, safe="$,()/'=;:*@~")


def build_odata_query(
    svc: Service,
    entity_set: EntitySet,
    *,
    select: list[str] | None = None,
    filter: str | None = None,
    expand: list[str] | None = None,
    orderby: list[str] | None = None,
    top: int | None = None,
    skip: int | None = None,
    count: bool = False,
) -> str:
    """項目名を検証したうえで、サービスルートからの相対 URL を返す。問題があれば QueryValidationError。"""
    type_name = entity_set.entity_type
    select_items, expand_items, orderby_items = _flatten(select), _flatten(expand), _flatten(orderby)

    v = _Validator(svc)
    v.select("$select", type_name, select_items)
    if filter:
        v.filter("$filter", type_name, filter)
    v.expand("", type_name, expand_items)
    v.orderby("$orderby", type_name, orderby_items)
    if top is not None and top < 0:
        v.problem("$top", str(top), [])
    if skip is not None and skip < 0:
        v.problem("$skip", str(skip), [])
    if v.problems:
        raise QueryValidationError(v.problems)

    params: list[str] = []
    if select_items:
        params.append("$select=" + _encode(",".join(select_items)))
    if filter:
        params.append("$filter=" + _encode(filter))
    if expand_items:
        params.append("$expand=" + _encode(",".join(expand_items)))
    if orderby_items:
        params.append("$orderby=" + _encode(",".join(orderby_items)))
    if top is not None:
        params.append(f"$top={top}")
    if skip is not None:
        params.append(f"$skip={skip}")
    if count:
        params.append("$count=true" if svc.odata_version == "4.0" else "$inlinecount=allpages")

    url = f"/{entity_set.name}"
    return f"{url}?{'&'.join(params)}" if params else url
