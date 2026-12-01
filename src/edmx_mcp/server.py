"""MCP の窓口。AI からのツール呼び出しを受け、下の層を使って結果を dict で返す。"""

from __future__ import annotations

import logging

from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

mcp = MCPServer("edmx-spec")


@mcp.tool()
def ping() -> str:
    """サーバーが動いているかを確かめる。常に "pong" を返す。"""
    return "pong"


def main() -> None:
    """stdio でサーバーを起動する。標準出力は MCP の通信に使うため、ログは標準エラー出力へ。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    mcp.run()


if __name__ == "__main__":
    main()
