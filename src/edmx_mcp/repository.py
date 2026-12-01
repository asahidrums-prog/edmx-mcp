"""EDMX フォルダの管理（一覧・キャッシュ・更新検知）と、名前の引き当て。

- 一覧は呼び出しのたびに作り直す（フォルダ走査と mtime の取得は軽い）
- XML の解析は重いので、初めて使うときと、ファイルの更新日時が変わったときだけ行う
- 名前は大文字小文字を区別せずに引き、見つからなければ候補付きの例外を投げる
"""

from __future__ import annotations

import difflib
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import EntitySet, Operation, Service
from .parser import EdmxParseError, parse_edmx

logger = logging.getLogger(__name__)

EXTENSIONS = (".edmx", ".xml")  # 先にあるほど優先


# ============================================================ 例外


class EdmxMcpError(Exception):
    """AI に返すエラーの基底クラス。server.py が to_dict() で JSON にする。"""

    def to_dict(self) -> dict[str, Any]:
        return {"error": str(self)}


class NotFoundError(EdmxMcpError):
    """名前が見つからない。似た名前の候補を持つ。"""

    def __init__(self, kind: str, name: str, candidates: list[str]) -> None:
        super().__init__(f"{kind} not found: {name}")
        self.kind = kind
        self.name = name
        self.candidates = candidates

    def to_dict(self) -> dict[str, Any]:
        return {"error": str(self), "did_you_mean": self.candidates}


class ServiceLoadError(EdmxMcpError):
    """ファイルはあるが解析できない。"""


# ============================================================ 名前探しの部品


def find_ci(names: Iterable[str], name: str) -> str | None:
    """大文字小文字を区別せずに探し、本当の名前を返す（完全一致を優先）。"""
    names = list(names)
    if name in names:
        return name
    lowered = name.lower()
    return next((n for n in names if n.lower() == lowered), None)


def close_matches(name: str, names: Iterable[str], n: int = 5) -> list[str]:
    """似た名前の候補。大文字小文字は無視して比べる。"""
    by_lower: dict[str, str] = {}
    for candidate in names:
        by_lower.setdefault(candidate.lower(), candidate)
    matches = difflib.get_close_matches(name.lower(), list(by_lower), n=n, cutoff=0.6)
    return [by_lower[m] for m in matches]


# ============================================================ データ


@dataclass
class ServiceEntry:
    """フォルダ内のファイル 1 つ分の状態。"""

    name: str
    path: Path
    mtime_ns: int
    service: Service | None = None  # 未解析なら None
    error: str | None = None
    warning: str | None = None


@dataclass
class ResolvedEntity:
    """名前解決の結果。"""

    kind: str  # "entity" | "complex" | "enum"
    type_name: str
    entity_sets: list[str] = field(default_factory=list)  # entity のときだけ


# ============================================================ 本体


class Repository:
    def __init__(self, edmx_dir: Path | str) -> None:
        self.edmx_dir = Path(edmx_dir)
        self._entries: dict[str, ServiceEntry] = {}
        self._warned_missing = False

    @classmethod
    def from_env(cls) -> Repository:
        """環境変数 EDMX_DIR（既定 ./specs）から作る。"""
        return cls(Path(os.environ.get("EDMX_DIR", "./specs")))

    # ---------------------------------------------------------- 一覧とキャッシュ

    def refresh(self) -> None:
        """フォルダを走査して一覧を最新にする。変わったファイルはキャッシュを捨てる。"""
        if not self.edmx_dir.is_dir():
            if not self._warned_missing:
                logger.warning("EDMX_DIR does not exist: %s", self.edmx_dir)
                self._warned_missing = True
            self._entries.clear()
            return

        by_stem: dict[str, list[Path]] = {}
        for path in self.edmx_dir.iterdir():
            if path.is_file() and path.suffix.lower() in EXTENSIONS:
                by_stem.setdefault(path.stem, []).append(path)

        fresh: dict[str, ServiceEntry] = {}
        for stem, paths in sorted(by_stem.items()):
            paths.sort(key=lambda p: EXTENSIONS.index(p.suffix.lower()))
            chosen, ignored = paths[0], paths[1:]
            warning = None
            if ignored:
                warning = f"also found {', '.join(p.name for p in ignored)}; using {chosen.name}"
                old_entry = self._entries.get(stem)
                if old_entry is None or old_entry.warning != warning:
                    logger.warning("%s: %s", stem, warning)

            mtime_ns = chosen.stat().st_mtime_ns
            old = self._entries.get(stem)
            if old is not None and old.path == chosen and old.mtime_ns == mtime_ns:
                old.warning = warning
                fresh[stem] = old  # 変わっていないのでキャッシュをそのまま使う
            else:
                fresh[stem] = ServiceEntry(name=stem, path=chosen, mtime_ns=mtime_ns, warning=warning)
        self._entries = fresh

    def _load(self, entry: ServiceEntry) -> None:
        if entry.service is not None or entry.error is not None:
            return
        try:
            entry.service = parse_edmx(entry.path)
            logger.info("parsed %s (OData %s)", entry.path.name, entry.service.odata_version)
        except EdmxParseError as e:
            entry.error = str(e)
            logger.warning("failed to parse %s: %s", entry.path.name, e)

    def list_entries(self) -> list[ServiceEntry]:
        """全サービスの状態。バージョンや件数を返すために、ここでは全部を解析する。"""
        self.refresh()
        for entry in self._entries.values():
            self._load(entry)
        return list(self._entries.values())

    def get_service(self, name: str) -> Service:
        self.refresh()
        key = find_ci(self._entries, name)
        if key is None:
            raise NotFoundError("service", name, close_matches(name, self._entries))
        entry = self._entries[key]
        self._load(entry)
        if entry.service is None:
            raise ServiceLoadError(f"service {key} could not be loaded: {entry.error}")
        return entry.service

    def services(self, name: str | None = None) -> list[Service]:
        """name 指定ならそのサービスだけ、なければ読めた全サービス。"""
        if name is not None:
            return [self.get_service(name)]
        return [e.service for e in self.list_entries() if e.service is not None]

    # ---------------------------------------------------------- 名前解決

    def resolve_entity(self, svc: Service, name: str) -> ResolvedEntity:
        """EntitySet 名 → EntityType 名 → ComplexType 名 → EnumType 名の順に探す。"""
        set_name = find_ci(svc.entity_sets, name)
        if set_name is not None:
            type_name = svc.entity_sets[set_name].entity_type
            others = [s for s in svc.entity_sets_for_type(type_name) if s != set_name]
            return ResolvedEntity("entity", type_name, [set_name, *others])

        type_name = find_ci(svc.entity_types, name)
        if type_name is not None:
            return ResolvedEntity("entity", type_name, svc.entity_sets_for_type(type_name))

        complex_name = find_ci(svc.complex_types, name)
        if complex_name is not None:
            return ResolvedEntity("complex", complex_name)

        enum_name = find_ci(svc.enum_types, name)
        if enum_name is not None:
            return ResolvedEntity("enum", enum_name)

        all_names = [*svc.entity_sets, *svc.entity_types, *svc.complex_types, *svc.enum_types]
        raise NotFoundError("entity", name, close_matches(name, all_names))

    def resolve_entity_set(self, svc: Service, name: str) -> EntitySet:
        """URL 用に EntitySet を引く。型名でも、EntitySet が 1 つに決まれば受け付ける。"""
        set_name = find_ci(svc.entity_sets, name)
        if set_name is not None:
            return svc.entity_sets[set_name]
        type_name = find_ci(svc.entity_types, name)
        if type_name is not None:
            sets = svc.entity_sets_for_type(type_name)
            if len(sets) == 1:
                return svc.entity_sets[sets[0]]
            raise NotFoundError("entity set", name, sets)
        raise NotFoundError("entity set", name, close_matches(name, svc.entity_sets))

    def resolve_operation(self, svc: Service, name: str) -> list[Operation]:
        op_name = find_ci(svc.operations, name)
        if op_name is None:
            raise NotFoundError("operation", name, close_matches(name, svc.operations))
        return svc.operations[op_name]
