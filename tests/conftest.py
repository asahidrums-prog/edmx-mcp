"""テスト全体で使う fixture。"""

from __future__ import annotations

from pathlib import Path

import pytest

from edmx_mcp.models import Service
from edmx_mcp.parser import parse_edmx

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture(scope="session")
def v4_service() -> Service:
    return parse_edmx(FIXTURES / "v4_sales.edmx")


@pytest.fixture(scope="session")
def v2_service() -> Service:
    return parse_edmx(FIXTURES / "v2_partner.edmx")
