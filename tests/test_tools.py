from edmx_mcp import server


def test_ping_returns_pong() -> None:
    assert server.ping() == "pong"
