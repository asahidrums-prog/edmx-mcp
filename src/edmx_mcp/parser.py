"""EDMX（XML）を読んで models.py の Service に詰める。

- `parse_edmx()` がルートの Version 属性を見て V4 / V2 に振り分ける
- どちらも同じ形の Service を返すので、上の層はバージョンを気にしなくてよい
- XML の名前空間は `{*}` ワイルドカードで無視して要素を探す
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from pathlib import Path

from .models import (
    ComplexType,
    EntitySet,
    EntityType,
    EnumMember,
    EnumType,
    NavigationProperty,
    Operation,
    Property,
    Service,
)

logger = logging.getLogger(__name__)

# 語彙（vocabulary）の正式な名前空間
COMMON = "com.sap.vocabularies.Common.v1"
CORE = "Org.OData.Core.V1"
CAPABILITIES = "Org.OData.Capabilities.V1"

LABEL_TERM = f"{COMMON}.Label"

# Capabilities の制限 → EntitySet.flags のキー
_RESTRICTIONS = {
    f"{CAPABILITIES}.InsertRestrictions": ("Insertable", "creatable"),
    f"{CAPABILITIES}.UpdateRestrictions": ("Updatable", "updatable"),
    f"{CAPABILITIES}.DeleteRestrictions": ("Deletable", "deletable"),
}

SAP_NS = "http://www.sap.com/Protocols/SAPData"


class EdmxParseError(Exception):
    """EDMX として読めないファイル。"""


# ============================================================ 入口


def parse_edmx(path: Path) -> Service:
    """ファイルを読み、V4/V2 を判定して Service を返す。サービス名はファイル名（拡張子なし）。"""
    try:
        data = path.read_bytes()
    except OSError as e:
        raise EdmxParseError(f"cannot read {path.name}: {e}") from e
    return parse_edmx_string(data, path.stem, path.name)


def parse_edmx_string(xml: str | bytes, service_name: str, file: str = "") -> Service:
    """XML 文字列から Service を作る（テストで使いやすいように分けている）。"""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise EdmxParseError(f"invalid XML in {file or service_name}: {e}") from e

    if _tag(root) != "Edmx":
        raise EdmxParseError(f"{file or service_name} is not an EDMX document (root element is <{_tag(root)}>)")

    version = _detect_version(root)
    if version == "4.0":
        return _parse_v4(root, service_name, file)
    return _parse_v2(root, service_name, file)


def _detect_version(root: ET.Element) -> str:
    """ルートの Version 属性から "4.0" / "2.0" を返す。"""
    version = root.get("Version", "")
    if version.startswith("4"):
        return "4.0"
    if version.startswith("1"):  # V2 の EDMX は Version="1.0"
        return "2.0"
    raise EdmxParseError(f"unsupported EDMX version: {version!r}")


# ============================================================ 小さな部品


def _tag(el: ET.Element) -> str:
    """"{namespace}EntityType" → "EntityType"。"""
    return el.tag.rsplit("}", 1)[-1]


def _local_name(qualified: str) -> str:
    """"NS.Type" → "Type"。ただし "Edm.String" などの基本型はそのまま。"""
    if qualified.startswith("Edm."):
        return qualified
    return qualified.rsplit(".", 1)[-1]


def _unwrap_collection(t: str) -> tuple[str, bool]:
    """"Collection(NS.T)" → ("NS.T", True)。"""
    if t.startswith("Collection(") and t.endswith(")"):
        return t[len("Collection(") : -1], True
    return t, False


def _to_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() == "true"


def _to_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:  # MaxLength="max" など
        return None


def _type_ref(raw: str | None) -> tuple[str, bool]:
    """Type 属性を (名前空間なしの型名, Collection か) にする。"""
    inner, is_collection = _unwrap_collection(raw or "")
    return _local_name(inner), is_collection


def _sap_attr(el: ET.Element, name: str) -> str | None:
    """V2 の sap:label などを取る。属性キーは "{http://www.sap.com/Protocols/SAPData}label" の形。"""
    return el.get(f"{{{SAP_NS}}}{name}")


def _attr_by_local_name(el: ET.Element, name: str) -> str | None:
    """名前空間に関係なく、ローカル名で属性を探す（m:HttpMethod 用）。"""
    for key, value in el.attrib.items():
        if key.rsplit("}", 1)[-1] == name:
            return value
    return None


def _build_alias_map(root: ET.Element) -> dict[str, str]:
    """エイリアス → 正式な名前空間の辞書。Include と Schema の Alias から作る。"""
    aliases: dict[str, str] = {}
    for el in root.iter():
        if _tag(el) in ("Include", "Schema"):
            ns, alias = el.get("Namespace"), el.get("Alias")
            if ns:
                aliases[ns] = ns
                if alias:
                    aliases[alias] = ns
    return aliases


def _qualify(name: str, aliases: dict[str, str]) -> str:
    """"SAP__common.Label" → "com.sap.vocabularies.Common.v1.Label"。"""
    prefix, _, local = name.rpartition(".")
    return f"{aliases.get(prefix, prefix)}.{local}" if prefix else name


def _annotation_bool(annotation: ET.Element) -> bool:
    """値なしの <Annotation Term="Core.Computed"/> は true を意味する。"""
    if annotation.get("Bool") is not None:
        return _to_bool(annotation.get("Bool"), True)
    child = next((c for c in annotation if _tag(c) == "Bool"), None)
    return _to_bool(child.text if child is not None else None, True)


def _annotation_string(annotation: ET.Element) -> str | None:
    """String 属性、または <String> 子要素の文字列。"""
    if annotation.get("String") is not None:
        return annotation.get("String")
    child = next((c for c in annotation if _tag(c) == "String"), None)
    return child.text.strip() if child is not None and child.text else None


def _record_bool(annotation: ET.Element, property_name: str) -> bool | None:
    """<Record><PropertyValue Property="Insertable" Bool="false"/></Record> から値を取る。"""
    # 直下の Record だけを見る（入れ子の Record の値を拾わないように）
    for record in annotation:
        if _tag(record) != "Record":
            continue
        for pv in record:
            if _tag(pv) == "PropertyValue" and pv.get("Property") == property_name:
                return _annotation_bool(pv)
    return None


def _record_paths(annotation: ET.Element, property_name: str) -> list[str]:
    """<Record><PropertyValue Property="RequiredProperties"><Collection><PropertyPath>A</PropertyPath>… の A の一覧。

    _record_bool と同じく直下の Record だけを見る（NavigationRestrictions の入れ子を拾わない）。
    """
    for record in annotation:
        if _tag(record) != "Record":
            continue
        for pv in record:
            if _tag(pv) == "PropertyValue" and pv.get("Property") == property_name:
                return [
                    (path.text or "").strip()
                    for coll in pv
                    if _tag(coll) == "Collection"
                    for path in coll
                    if _tag(path) == "PropertyPath" and (path.text or "").strip()
                ]
    return []


def _navigation_insertable(annotation: ET.Element) -> dict[str, bool]:
    """NavigationRestrictions/RestrictedProperties から「このナビゲーション経由で登録できるか」を取る。"""
    result: dict[str, bool] = {}
    for record in (r for r in annotation if _tag(r) == "Record"):
        for pv in record:
            if _tag(pv) != "PropertyValue" or pv.get("Property") != "RestrictedProperties":
                continue
            for item in (r for coll in pv if _tag(coll) == "Collection" for r in coll if _tag(r) == "Record"):
                nav, insertable = None, None
                for v in item:
                    if _tag(v) != "PropertyValue":
                        continue
                    if v.get("Property") == "NavigationProperty":
                        nav = v.get("NavigationPropertyPath") or next(
                            (c.text for c in v if _tag(c) == "NavigationPropertyPath"), None
                        )
                    elif v.get("Property") == "InsertRestrictions":
                        wrapper = ET.Element("Annotation")
                        wrapper.extend(list(v))
                        insertable = _record_bool(wrapper, "Insertable")
                if nav and insertable is not None:
                    result[nav.strip()] = insertable
    return result


# ============================================================ OData V4


class _V4Parser:
    """V4 は 2 パス。1 周目で「形」を集め、2 周目で「意味」（ラベルや可否）を貼る。"""

    def __init__(self, root: ET.Element, name: str, file: str) -> None:
        self.root = root
        self.aliases = _build_alias_map(root)
        self.schemas = [el for el in root.iter() if _tag(el) == "Schema"]
        self.svc = Service(
            name=name,
            file=file,
            odata_version="4.0",
            namespaces=[s.get("Namespace", "") for s in self.schemas],
        )
        # EntityContainer の名前（"Container"）→ 正式名。Annotations の Target 解決に使う
        self.containers: set[str] = set()

    def parse(self) -> Service:
        for schema in self.schemas:
            self._collect_types(schema)
        for schema in self.schemas:
            self._collect_operations(schema)
        for schema in self.schemas:
            for container in (c for c in schema if _tag(c) == "EntityContainer"):
                self._collect_container(container)
        _resolve_type_kinds(self.svc)
        for el in self.root.iter():
            if _tag(el) == "Annotations":
                self._apply_external_annotations(el)
        return self.svc

    # ---------------------------------------------------------- 1 周目: 形

    def _add_unique(self, kind: str, table: dict, name: str, value: object) -> None:
        if name in self.svc.entity_types or name in self.svc.complex_types or name in self.svc.enum_types:
            logger.warning("%s: duplicate type name %r (%s); keeping the first definition", self.svc.name, name, kind)
            return
        table[name] = value

    def _collect_types(self, schema: ET.Element) -> None:
        for el in schema:
            tag = _tag(el)
            if tag == "EntityType":
                et = EntityType(
                    name=el.get("Name", ""),
                    keys=[ref.get("Name", "") for ref in el.iter() if _tag(ref) == "PropertyRef"],
                    properties=self._properties(el),
                    navigation=self._navigation(el),
                    label=self._inline_label(el),
                )
                self._add_unique(tag, self.svc.entity_types, et.name, et)
            elif tag == "ComplexType":
                ct = ComplexType(
                    name=el.get("Name", ""),
                    properties=self._properties(el),
                    navigation=self._navigation(el),
                    label=self._inline_label(el),
                )
                self._add_unique(tag, self.svc.complex_types, ct.name, ct)
            elif tag == "EnumType":
                members = [
                    EnumMember(name=m.get("Name", ""), value=m.get("Value"), label=self._inline_label(m))
                    for m in el
                    if _tag(m) == "Member"
                ]
                en = EnumType(
                    name=el.get("Name", ""),
                    underlying_type=el.get("UnderlyingType", "Edm.Int32"),
                    is_flags=_to_bool(el.get("IsFlags"), False),
                    members=members,
                )
                self._add_unique(tag, self.svc.enum_types, en.name, en)

    def _property(self, el: ET.Element) -> Property:
        type_name, is_collection = _type_ref(el.get("Type"))
        prop = Property(
            name=el.get("Name", ""),
            type=type_name,
            nullable=_to_bool(el.get("Nullable"), True),
            max_length=_to_int(el.get("MaxLength")),
            label=self._inline_label(el),
            is_collection=is_collection,
        )
        for annotation in (c for c in el if _tag(c) == "Annotation"):
            self._apply_property_flag(prop, annotation)
        return prop

    def _properties(self, el: ET.Element) -> list[Property]:
        return [self._property(p) for p in el if _tag(p) == "Property"]

    def _navigation(self, el: ET.Element) -> list[NavigationProperty]:
        navs = []
        for n in (c for c in el if _tag(c) == "NavigationProperty"):
            target, is_collection = _type_ref(n.get("Type"))
            if is_collection:
                multiplicity = "*"
            elif not _to_bool(n.get("Nullable"), True):
                multiplicity = "1"
            else:
                multiplicity = "0..1"
            navs.append(NavigationProperty(name=n.get("Name", ""), target_type=target, multiplicity=multiplicity))
        return navs

    def _inline_label(self, el: ET.Element) -> str | None:
        for annotation in (c for c in el if _tag(c) == "Annotation"):
            if _qualify(annotation.get("Term", ""), self.aliases) == LABEL_TERM:
                return _annotation_string(annotation)
        return None

    def _collect_operations(self, schema: ET.Element) -> None:
        for el in schema:
            tag = _tag(el)
            if tag not in ("Action", "Function"):
                continue
            params = [self._property(p) for p in el if _tag(p) == "Parameter"]
            is_bound = _to_bool(el.get("IsBound"), False)
            binding_type = None
            binding_is_collection = False
            if is_bound and params:
                binding_type = params[0].type
                binding_is_collection = params[0].is_collection
                params = params[1:]  # binding parameter は呼び出し側で渡さないので除く
            return_el = next((c for c in el if _tag(c) == "ReturnType"), None)
            op = Operation(
                name=el.get("Name", ""),
                kind=tag.lower(),
                http_method="POST" if tag == "Action" else "GET",
                parameters=params,
                return_type=_return_type(return_el.get("Type") if return_el is not None else None),
                is_bound=is_bound,
                binding_type=binding_type,
                binding_is_collection=binding_is_collection,
                namespace=schema.get("Namespace"),
            )
            self.svc.operations.setdefault(op.name, []).append(op)

    def _collect_container(self, container: ET.Element) -> None:
        self.containers.add(container.get("Name", ""))
        for el in container:
            tag = _tag(el)
            if tag == "EntitySet":
                es = EntitySet(
                    name=el.get("Name", ""),
                    entity_type=_local_name(el.get("EntityType", "")),
                    label=self._inline_label(el),
                    flags={"creatable": True, "updatable": True, "deletable": True},
                )
                for annotation in (c for c in el if _tag(c) == "Annotation"):
                    self._apply_entity_set_flag(es, annotation)
                self.svc.entity_sets[es.name] = es
            elif tag in ("FunctionImport", "ActionImport"):
                # Import 名が定義名と違う場合だけ、同じ中身を Import 名でも引けるようにする
                ref = _local_name(el.get("Function") or el.get("Action") or "")
                name = el.get("Name", "")
                if name and name != ref and ref in self.svc.operations:
                    self.svc.operations[name] = [
                        Operation(**{**op.__dict__, "name": name}) for op in self.svc.operations[ref]
                    ]

    # ---------------------------------------------------------- 2 周目: 意味

    def _apply_property_flag(self, prop: Property, annotation: ET.Element) -> None:
        term = _qualify(annotation.get("Term", ""), self.aliases)
        if term == f"{CORE}.Computed" and _annotation_bool(annotation):
            prop.flags.update({"creatable": False, "updatable": False})
        elif term == f"{CORE}.Immutable" and _annotation_bool(annotation):
            prop.flags["updatable"] = False

    def _apply_entity_set_flag(self, es: EntitySet, annotation: ET.Element) -> None:
        term = _qualify(annotation.get("Term", ""), self.aliases)
        if term in _RESTRICTIONS:
            record_property, flag = _RESTRICTIONS[term]
            value = _record_bool(annotation, record_property)
            if value is not None:
                es.flags[flag] = value
        if term == f"{CAPABILITIES}.InsertRestrictions":
            es.required_on_create = _record_paths(annotation, "RequiredProperties") or es.required_on_create
        elif term == f"{CAPABILITIES}.UpdateRestrictions":
            es.non_updatable = _record_paths(annotation, "NonUpdatableProperties") or es.non_updatable
        elif term == f"{CAPABILITIES}.NavigationRestrictions":
            es.navigation_insertable.update(_navigation_insertable(annotation))

    def _apply_external_annotations(self, annotations: ET.Element) -> None:
        """<Annotations Target="NS.Type/Prop"> を解決して、ラベルや可否を貼る。"""
        target = annotations.get("Target", "")
        head, _, rest = target.partition("/")
        head = head.split("(", 1)[0]  # 操作のオーバーロード指定 "NS.Func(Edm.String)" を外す
        qualified_head = _qualify(head, self.aliases)
        head_local = qualified_head.rsplit(".", 1)[-1]
        member = rest.split("/", 1)[0] if rest else None
        if "/" in rest:
            # "Container/SalesOrderItem/_VariantConfiguration" のような深いパスは
            # 遷移先や ComplexType の中身への注釈なので、先頭の名前に貼ってはいけない
            return

        children = [c for c in annotations if _tag(c) == "Annotation"]

        # EntityContainer/EntitySet
        if head_local in self.containers and member in self.svc.entity_sets:
            es = self.svc.entity_sets[member]
            for a in children:
                if es.label is None and _qualify(a.get("Term", ""), self.aliases) == LABEL_TERM:
                    es.label = _annotation_string(a)
                self._apply_entity_set_flag(es, a)
            return

        # 型そのもの、または型の項目
        structured = self.svc.structured_type(head_local)
        if structured is not None:
            if member is None:
                if structured.label is None:
                    structured.label = self._first_label(children)
                return
            prop = structured.property(member)
            if prop is not None:
                if prop.label is None:  # インラインで付いていればそちらを優先
                    prop.label = self._first_label(children)
                for a in children:
                    self._apply_property_flag(prop, a)
            return

        # EnumType のメンバー
        enum = self.svc.enum_types.get(head_local)
        if enum is not None and member:
            m = next((m for m in enum.members if m.name == member), None)
            if m is not None and m.label is None:
                m.label = self._first_label(children)
            return

        # 操作のパラメータ
        if head_local in self.svc.operations and member:
            for op in self.svc.operations[head_local]:
                param = next((p for p in op.parameters if p.name == member), None)
                if param is not None and param.label is None:
                    param.label = self._first_label(children)

    def _first_label(self, annotations: list[ET.Element]) -> str | None:
        for a in annotations:
            if _qualify(a.get("Term", ""), self.aliases) == LABEL_TERM:
                return _annotation_string(a)
        return None


def _return_type(raw: str | None) -> str | None:
    """戻り値型。Collection は "Collection(Type)" の形で残す（AI にとって大事な情報のため）。"""
    if not raw:
        return None
    inner, is_collection = _unwrap_collection(raw)
    local = _local_name(inner)
    return f"Collection({local})" if is_collection else local


def _resolve_type_kinds(svc: Service) -> None:
    """全部の型を集め終わってから、各項目の型が complex / enum / entity かを決める。"""

    def kind_of(type_name: str) -> str:
        if type_name in svc.complex_types:
            return "complex"
        if type_name in svc.enum_types:
            return "enum"
        if type_name in svc.entity_types:
            return "entity"
        return "primitive"

    props: list[Property] = []
    for et in svc.entity_types.values():
        props.extend(et.properties)
    for ct in svc.complex_types.values():
        props.extend(ct.properties)
    for ops in svc.operations.values():
        for op in ops:
            props.extend(op.parameters)
    for p in props:
        p.type_kind = kind_of(p.type)


def _parse_v4(root: ET.Element, name: str, file: str) -> Service:
    return _V4Parser(root, name, file).parse()


# ============================================================ OData V2


# V2 の項目に付く SAP 独自属性 → Property.flags のキー（属性がある場合だけ記録する）
_V2_PROPERTY_FLAGS = ("creatable", "updatable", "filterable", "sortable")
# V2 の EntitySet に付く SAP 独自属性（属性がなければ True）
_V2_ENTITY_SET_FLAGS = ("creatable", "updatable", "deletable")


class _V2Parser(_V4Parser):
    """V2 は形が違うところ（ラベル・可否・ナビ・操作）だけ上書きし、残りは V4 と共通。

    ラベルや可否は属性に直接書かれているので、注釈の 2 周目は「足りない分を補う」だけになる。
    """

    def __init__(self, root: ET.Element, name: str, file: str) -> None:
        super().__init__(root, name, file)
        self.svc.odata_version = "2.0"
        # Association 名 → {Role: (遷移先の型, 多重度)}
        self.associations: dict[str, dict[str, tuple[str, str]]] = {}
        for schema in self.schemas:
            for assoc in (a for a in schema if _tag(a) == "Association"):
                self.associations[assoc.get("Name", "")] = {
                    end.get("Role", ""): (_local_name(end.get("Type", "")), end.get("Multiplicity", ""))
                    for end in assoc
                    if _tag(end) == "End"
                }

    def _collect_types(self, schema: ET.Element) -> None:
        super()._collect_types(schema)
        for el in schema:
            if _tag(el) == "EntityType":
                et = self.svc.entity_types.get(el.get("Name", ""))
                if et is not None and et.label is None:
                    et.label = _sap_attr(el, "label")

    def _property(self, el: ET.Element) -> Property:
        prop = super()._property(el)
        prop.label = prop.label or _sap_attr(el, "label")
        for flag in _V2_PROPERTY_FLAGS:
            value = _sap_attr(el, flag)
            if value is not None:
                prop.flags[flag] = _to_bool(value, True)
        return prop

    def _navigation(self, el: ET.Element) -> list[NavigationProperty]:
        navs = []
        for n in (c for c in el if _tag(c) == "NavigationProperty"):
            assoc = self.associations.get(_local_name(n.get("Relationship", "")), {})
            target, multiplicity = assoc.get(n.get("ToRole", ""), ("", ""))
            if not target:
                logger.warning("%s: cannot resolve navigation %r", self.svc.name, n.get("Name"))
            navs.append(NavigationProperty(name=n.get("Name", ""), target_type=target, multiplicity=multiplicity))
        return navs

    def _collect_operations(self, schema: ET.Element) -> None:
        pass  # V2 の操作は EntityContainer の FunctionImport だけ

    def _collect_container(self, container: ET.Element) -> None:
        self.containers.add(container.get("Name", ""))
        for el in container:
            tag = _tag(el)
            if tag == "EntitySet":
                es = EntitySet(
                    name=el.get("Name", ""),
                    entity_type=_local_name(el.get("EntityType", "")),
                    label=_sap_attr(el, "label"),
                    flags={flag: _to_bool(_sap_attr(el, flag), True) for flag in _V2_ENTITY_SET_FLAGS},
                )
                self.svc.entity_sets[es.name] = es
            elif tag == "FunctionImport":
                op = Operation(
                    name=el.get("Name", ""),
                    kind="function_import",
                    http_method=_attr_by_local_name(el, "HttpMethod") or "GET",
                    parameters=[self._property(p) for p in el if _tag(p) == "Parameter"],
                    return_type=_return_type(el.get("ReturnType")),
                )
                self.svc.operations.setdefault(op.name, []).append(op)


def _parse_v2(root: ET.Element, name: str, file: str) -> Service:
    return _V2Parser(root, name, file).parse()
