"""EDMX を解析した結果を入れておく「データの形」。

ここは XML のことも MCP のことも知らない、ただの入れ物（dataclass）だけを置く。
`to_dict()` は AI に返す JSON 用で、既定値と同じ欄は書かずにコンパクトにする。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Property:
    """エンティティの項目 1 つ。Operation のパラメータにも使う。"""

    name: str
    type: str  # 例: "Edm.String"、"AddressType"（名前空間なし）
    nullable: bool = True
    max_length: int | None = None
    label: str | None = None  # V2: sap:label / V4: Common.Label
    flags: dict[str, bool] = field(default_factory=dict)  # creatable, updatable, filterable など
    type_kind: str = "primitive"  # "primitive" | "complex" | "enum" | "entity"
    is_collection: bool = False  # Collection(...) だったか

    def to_dict(self, include_flags: bool = False) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name, "type": self.type}
        if self.is_collection:
            d["collection"] = True
        if self.type_kind != "primitive":
            d["type_kind"] = self.type_kind
        if self.max_length is not None:
            d["max_length"] = self.max_length
        if not self.nullable:
            d["nullable"] = False
        if self.label:
            d["label"] = self.label
        if include_flags and self.flags:
            d["flags"] = dict(self.flags)
        return d


@dataclass
class NavigationProperty:
    """別のエンティティへのつながり。"""

    name: str
    target_type: str  # 遷移先 EntityType 名（名前空間なし）
    multiplicity: str  # "1" | "0..1" | "*"

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "target": self.target_type, "multiplicity": self.multiplicity}


@dataclass
class EntityType:
    """データの形（キーを持ち、EntitySet から取得できる）。"""

    name: str
    keys: list[str]
    properties: list[Property]
    navigation: list[NavigationProperty]
    label: str | None = None

    def property(self, name: str) -> Property | None:
        return next((p for p in self.properties if p.name == name), None)

    def navigation_property(self, name: str) -> NavigationProperty | None:
        return next((n for n in self.navigation if n.name == name), None)


@dataclass
class ComplexType:
    """キーを持たない項目のまとまり（例: 住所）。"""

    name: str
    properties: list[Property]
    navigation: list[NavigationProperty] = field(default_factory=list)
    label: str | None = None

    def property(self, name: str) -> Property | None:
        return next((p for p in self.properties if p.name == name), None)

    def navigation_property(self, name: str) -> NavigationProperty | None:
        return next((n for n in self.navigation if n.name == name), None)


@dataclass
class EnumMember:
    name: str
    value: str | None
    label: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name}
        if self.value is not None:
            d["value"] = self.value
        if self.label:
            d["label"] = self.label
        return d


@dataclass
class EnumType:
    """取りうる値の一覧（V4 のみ）。"""

    name: str
    underlying_type: str  # 既定 "Edm.Int32"
    is_flags: bool
    members: list[EnumMember]


@dataclass
class EntitySet:
    """取得の窓口。URL に使う名前。"""

    name: str
    entity_type: str
    label: str | None = None
    flags: dict[str, bool] = field(default_factory=dict)  # creatable, updatable, deletable など
    required_on_create: list[str] = field(default_factory=list)  # V4: InsertRestrictions/RequiredProperties
    non_updatable: list[str] = field(default_factory=list)  # V4: UpdateRestrictions/NonUpdatableProperties
    navigation_insertable: dict[str, bool] = field(default_factory=dict)  # V4: NavigationRestrictions（深い登録の可否）


@dataclass
class Operation:
    """V2: FunctionImport / V4: Action・Function。"""

    name: str
    kind: str  # "function_import" | "action" | "function"
    http_method: str | None
    parameters: list[Property]
    return_type: str | None
    is_bound: bool = False
    binding_type: str | None = None  # Bound の場合の紐づき先の型名（名前空間なし）
    binding_is_collection: bool = False  # Collection(型) に紐づく（キーなしで呼ぶ）
    namespace: str | None = None  # V4 の呼び出しパスに使う定義元の名前空間


@dataclass
class Service:
    """EDMX ファイル 1 つ分。"""

    name: str
    file: str
    odata_version: str  # "2.0" | "4.0"
    namespaces: list[str]
    entity_types: dict[str, EntityType] = field(default_factory=dict)
    complex_types: dict[str, ComplexType] = field(default_factory=dict)
    enum_types: dict[str, EnumType] = field(default_factory=dict)
    entity_sets: dict[str, EntitySet] = field(default_factory=dict)
    operations: dict[str, list[Operation]] = field(default_factory=dict)

    def entity_sets_for_type(self, type_name: str) -> list[str]:
        """その EntityType を使っている EntitySet 名の一覧（定義順）。"""
        return [s.name for s in self.entity_sets.values() if s.entity_type == type_name]

    def structured_type(self, name: str) -> EntityType | ComplexType | None:
        """項目を持つ型（EntityType または ComplexType）を名前で引く。"""
        return self.entity_types.get(name) or self.complex_types.get(name)
