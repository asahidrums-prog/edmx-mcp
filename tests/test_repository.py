"""repository.py のテスト：ファイル管理、キャッシュ、名前解決。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from edmx_mcp.repository import NotFoundError, Repository, ServiceLoadError


@pytest.fixture
def repo_dir(tmp_path: Path, fixtures_dir: Path) -> Path:
    shutil.copy(fixtures_dir / "v4_sales.edmx", tmp_path / "SALES.edmx")
    return tmp_path


@pytest.fixture
def repo(repo_dir: Path) -> Repository:
    return Repository(repo_dir)


# ---------------------------------------------------------------- サービス


def test_service_name_is_file_stem(repo: Repository) -> None:
    assert [e.name for e in repo.list_entries()] == ["SALES"]
    assert repo.get_service("SALES").odata_version == "4.0"


def test_service_lookup_is_case_insensitive(repo: Repository) -> None:
    assert repo.get_service("sales").name == "SALES"


def test_unknown_service_suggests_candidates(repo: Repository) -> None:
    with pytest.raises(NotFoundError) as exc:
        repo.get_service("SALE")
    assert exc.value.candidates == ["SALES"]


def test_service_is_parsed_lazily_and_cached(repo: Repository) -> None:
    first = repo.get_service("SALES")
    assert repo.get_service("SALES") is first


def test_changed_file_is_reparsed(repo: Repository, repo_dir: Path) -> None:
    first = repo.get_service("SALES")
    path = repo_dir / "SALES.edmx"
    path.write_text(path.read_text().replace('Name="Plant"', 'Name="ShippingPoint"'))
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    second = repo.get_service("SALES")
    assert second is not first
    assert second.entity_types["SalesOrderItemType"].property("ShippingPoint") is not None


def test_new_and_removed_files_are_noticed(repo: Repository, repo_dir: Path) -> None:
    shutil.copy(repo_dir / "SALES.edmx", repo_dir / "OTHER.xml")
    assert {e.name for e in repo.list_entries()} == {"SALES", "OTHER"}
    (repo_dir / "OTHER.xml").unlink()
    assert {e.name for e in repo.list_entries()} == {"SALES"}


def test_broken_file_is_listed_with_error_and_others_still_work(repo: Repository, repo_dir: Path) -> None:
    (repo_dir / "BROKEN.edmx").write_text("<html>download failed</html>")
    entries = {e.name: e for e in repo.list_entries()}
    assert entries["BROKEN"].error is not None
    assert entries["SALES"].error is None
    with pytest.raises(ServiceLoadError):
        repo.get_service("BROKEN")
    assert repo.get_service("SALES").name == "SALES"


def test_edmx_wins_over_xml_with_same_name(repo: Repository, repo_dir: Path) -> None:
    (repo_dir / "SALES.xml").write_text("<html>old copy</html>")
    (entry,) = repo.list_entries()
    assert entry.path.name == "SALES.edmx"
    assert entry.warning is not None and "SALES.xml" in entry.warning


def test_missing_directory_gives_empty_list(tmp_path: Path) -> None:
    assert Repository(tmp_path / "nope").list_entries() == []


def test_from_env(monkeypatch: pytest.MonkeyPatch, repo_dir: Path) -> None:
    monkeypatch.setenv("EDMX_DIR", str(repo_dir))
    assert Repository.from_env().edmx_dir == repo_dir


# ---------------------------------------------------------------- 名前解決


def test_resolve_by_entity_set_name(repo: Repository) -> None:
    svc = repo.get_service("SALES")
    r = repo.resolve_entity(svc, "SalesOrderArchive")
    assert (r.kind, r.type_name) == ("entity", "SalesOrderType")
    # EntitySet 名で引いたらそれが先頭
    assert r.entity_sets == ["SalesOrderArchive", "SalesOrder"]


def test_resolve_by_entity_type_name_case_insensitive(repo: Repository) -> None:
    svc = repo.get_service("SALES")
    r = repo.resolve_entity(svc, "salesordertype")
    assert (r.kind, r.type_name) == ("entity", "SalesOrderType")
    assert r.entity_sets == ["SalesOrder", "SalesOrderArchive"]


def test_resolve_complex_and_enum(repo: Repository) -> None:
    svc = repo.get_service("SALES")
    assert repo.resolve_entity(svc, "AddressType").kind == "complex"
    assert repo.resolve_entity(svc, "StatusType").kind == "enum"


def test_resolve_entity_not_found_suggests(repo: Repository) -> None:
    svc = repo.get_service("SALES")
    with pytest.raises(NotFoundError) as exc:
        repo.resolve_entity(svc, "SalesOder")
    assert "SalesOrder" in exc.value.candidates
    assert exc.value.to_dict()["error"] == "entity not found: SalesOder"


def test_resolve_entity_set_accepts_type_with_single_set(repo: Repository) -> None:
    svc = repo.get_service("SALES")
    assert repo.resolve_entity_set(svc, "SalesOrderItemType").name == "SalesOrderItem"


def test_resolve_entity_set_rejects_type_with_several_sets(repo: Repository) -> None:
    svc = repo.get_service("SALES")
    with pytest.raises(NotFoundError) as exc:
        repo.resolve_entity_set(svc, "SalesOrderType")
    assert exc.value.candidates == ["SalesOrder", "SalesOrderArchive"]


def test_resolve_operation(repo: Repository) -> None:
    svc = repo.get_service("SALES")
    assert len(repo.resolve_operation(svc, "getprice")) == 2
    with pytest.raises(NotFoundError) as exc:
        repo.resolve_operation(svc, "Aprove")
    assert exc.value.candidates == ["Approve"]
