"""本物の AI（Claude Code の `claude -p`）で、ツールあり／なしを比べる計測スクリプト。

measure.py は文字数からの概算だったが、こちらは実際に AI に質問を解かせ、
Claude Code が報告するトークン数・金額相当・時間と、答えが正しいかを記録する。

準備:
    1. Claude Code（`claude` コマンド）にログインしておく
    2. specs/ に CE_SALESORDER_0001.edmx、API_BUSINESS_PARTNER.edmx、API_SALES_ORDER_SRV.edmx を置く

使い方（リポジトリのフォルダで）:
    uv run python bench/real_ai.py specs                    # 全ケースを 1 回ずつ
    uv run python bench/real_ai.py specs --cases P1,U1      # ケースを絞る
    uv run python bench/real_ai.py specs --repeat 3         # 3 回ずつ流してばらつきを見る
    uv run python bench/real_ai.py specs --model sonnet     # モデルを指定

2 つのやり方:
    tool  : 使えるのは edmx-spec の MCP ツールだけ（ファイルは読めない）
    grep  : 使えるのは Read / Grep / Glob / grep コマンドだけ（MCP なし）。EDMX は作業フォルダの specs/ にある

結果は bench/results/<日時>/ に、生の JSON（runs.jsonl）と表（summary.md）で保存する。
total_cost_usd は「API で使ったら何ドル相当か」の目安。サブスクでログインしていれば請求はされない。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parent.parent
FILES = ["CE_SALESORDER_0001.edmx", "API_BUSINESS_PARTNER.edmx", "API_SALES_ORDER_SRV.edmx"]

ANSWER_RULE = "\n\n最後の行に、`ANSWER: ` で始まる 1 行で答えだけを書いてください（コードブロックにしない）。"


@dataclass
class Case:
    id: str
    title: str
    prompt: str
    must: list[str] = field(default_factory=list)  # 答えに含まれるべき文字列
    must_not: list[str] = field(default_factory=list)  # 答えに含まれてはいけない文字列
    check: Callable[[str], list[str]] | None = None  # 追加の判定。問題点の一覧を返す


def _post_body_problems(answer: str) -> list[str]:
    """U1: 登録してはいけない項目が入っていないか、必須項目と明細があるかを EDMX から判定する。"""
    from edmx_mcp.repository import Repository

    svc = Repository(SPECS).get_service("CE_SALESORDER_0001")
    blocked = {
        t: {p.name for p in svc.entity_types[t].properties if not p.flags.get("creatable", True)}
        for t in ("SalesOrder_Type", "SalesOrderItem_Type")
    }
    match = re.search(r"\{.*\}", answer)
    if not match:
        return ["JSON が見つからない"]
    try:
        body = json.loads(match.group(0))
    except json.JSONDecodeError:
        return ["JSON として読めない"]
    problems = []
    if "SalesOrderType" not in body:
        problems.append("必須の SalesOrderType がない")
    items = body.get("_Item")
    if not isinstance(items, list) or not items:
        problems.append("_Item（明細）がない")
        items = []
    problems += [f"ヘッダーに送れない項目 {k}" for k in body if k in blocked["SalesOrder_Type"]]
    for item in items:
        if isinstance(item, dict):
            problems += [f"明細に送れない項目 {k}" for k in item if k in blocked["SalesOrderItem_Type"]]
    return problems


def _flags_problems(answer: str) -> list[str]:
    expected = {"登録": "不可", "更新": "可", "削除": "可"}
    problems = []
    for key, value in expected.items():
        m = re.search(key + r"\s*=\s*(不可|可)", answer)
        if not m or m.group(1) != value:
            problems.append(f"{key} は {value} のはず")
    return problems


CASES = [
    Case("P1", "V4 受注＋明細の URL 作成",
         "CE_SALESORDER_0001 で、受注先（Sold-to Party）が 17100001 の受注を、受注番号の新しい順に 10 件、"
         "明細の品目（製品）も一緒に取る OData の相対 URL を作ってください。",
         must=["/SalesOrder", "SoldToParty", "_Item", "Product", "$top=10", "desc"],
         must_not=["Material", "to_Item"]),
    Case("P2", "V4 明細の登録・更新・削除の可否",
         "CE_SALESORDER_0001 の SalesOrderItem（受注明細）の EntitySet は、OData で単独で登録・更新・削除できますか。"
         "答えは `ANSWER: 登録=可, 更新=可, 削除=可` の形（可 か 不可）で書いてください。",
         check=_flags_problems),
    Case("P3", "V4 アクションのパラメータ",
         "CE_SALESORDER_0001 のアクション UpdatePrices に渡すパラメータ名を、binding パラメータを除いて答えてください。",
         must=["PricingType"]),
    Case("P4", "V2 取引先＋住所の URL 作成",
         "API_BUSINESS_PARTNER で、取引先の番号と氏名（フルネーム）と、住所の市区町村名を一緒に 10 件取る "
         "OData の相対 URL を作ってください。",
         must=["/A_BusinessPartner", "BusinessPartnerFullName", "to_BusinessPartnerAddress", "CityName", "$top=10"]),
    Case("P5", "V2 打ち間違いの修正",
         "API_BUSINESS_PARTNER で、取引先の BusinessPartnerName と、to_BusinessPartnerAddres 経由で住所の CityNam を取る "
         "OData の相対 URL を作ってください。名前が間違っていたら正しい名前に直してください。",
         must=["to_BusinessPartnerAddress", "CityName", "BusinessPartnerName"],
         must_not=["CityNam,", "CityNam&", "Addres,", "Addres&"]),
    Case("U1", "受注（ヘッダー＋明細）を登録する POST の中身",
         "CE_SALESORDER_0001 で、受注ヘッダーと明細 1 行を 1 回の POST でまとめて登録したいです。"
         "POST 先のパスと JSON 本文の例を作ってください。登録時に送ってはいけない項目（自動で決まる項目など）は含めず、"
         "必須の項目は必ず含めてください。答えの行には JSON 本文を 1 行で書いてください。",
         check=_post_body_problems),
    Case("U2", "V2 の受注取得 URL を V4 に書き換える",
         "次の API_SALES_ORDER_SRV（V2）の URL を、同じ内容を取る CE_SALESORDER_0001（V4）の URL に書き換えてください。\n"
         "/A_SalesOrder?$select=SalesOrder,SoldToParty,SalesOrderDate,TotalNetAmount,TransactionCurrency,LastChangeDate,"
         "to_Item/SalesOrderItem,to_Item/Material,to_Item/RequestedQuantity,to_Item/RequestedQuantityUnit"
         "&$filter=SoldToParty eq '17100001'&$expand=to_Item&$top=10&$inlinecount=allpages",
         must=["/SalesOrder?", "_Item(", "Product", "RequestedQuantitySAPUnit", "LastChangeDateTime", "$count=true"],
         must_not=["Material", "to_Item", "inlinecount", "A_SalesOrder", "RequestedQuantityUnit,", "LastChangeDate,"]),
    Case("U3", "明細の UpdatePrices を呼ぶ URL",
         "CE_SALESORDER_0001 で、受注 1 の明細 10 に対してアクション UpdatePrices を呼ぶときの HTTP メソッドとパスを答えてください。"
         "答えの行は `ANSWER: メソッド パス` の形にしてください。",
         must=["POST", "/SalesOrderItem(", "SalesOrderItem=", "UpdatePrices"],
         check=lambda a: [] if re.search(r"(com\.sap\.gateway\.srvd_a2x\.api_salesorder\.v0001|SAP__self)\.UpdatePrices", a)
         else ["UpdatePrices に名前空間が付いていない"]),
    Case("U4", "既存コードの項目名チェック",
         "次の CE_SALESORDER_0001 向けの URL で、存在しない項目名をすべて挙げてください。答えの行には存在しない名前だけをカンマ区切りで。\n"
         "/SalesOrder?$select=SalesOrder,SoldToParty,SalesOrderDate,TotalNetAmount,TransactionCurrency"
         "&$expand=_Item($select=Material,RequestedQuantity)",
         must=["Material"],
         must_not=["SoldToParty", "SalesOrderDate", "TotalNetAmount", "TransactionCurrency", "RequestedQuantity"]),
    Case("U5", "与信の情報はどの API・どのエンティティか",
         "与信（credit worthiness、信用格付け）の情報は、手元のどの API のどのエンティティ（EntitySet）にありますか。"
         "答えの行は `ANSWER: API名 / EntitySet名` の形にしてください。",
         must=["API_BUSINESS_PARTNER", "CreditWorthiness"]),
]


def mcp_config(specs: Path, out: Path) -> Path:
    config = {
        "mcpServers": {
            "edmx-spec": {
                "command": "uv",
                "args": ["--directory", str(REPO), "run", "python", "-m", "edmx_mcp.server"],
                "env": {"EDMX_DIR": str(specs)},
            }
        }
    }
    out.write_text(json.dumps(config))
    return out


def run_one(case: Case, mode: str, specs: Path, model: str | None, workdir: Path, config: Path) -> dict:
    prompt = case.prompt + ANSWER_RULE
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--no-session-persistence", "--strict-mcp-config"]
    if model:
        cmd += ["--model", model]
    if mode == "tool":
        prompt_hint = "\n\nSAP OData の EDMX は edmx-spec ツールで調べてください。"
        cmd[2] = prompt + prompt_hint
        cmd += ["--mcp-config", str(config), "--tools", "", "--allowedTools", "mcp__edmx-spec"]
    else:
        prompt_hint = "\n\nSAP OData の EDMX ファイルは作業フォルダの specs/ にあります（改行のない 1 行の XML です）。"
        cmd[2] = prompt + prompt_hint
        cmd += ["--tools", "Read,Grep,Glob,Bash", "--allowedTools", "Read", "Grep", "Glob", "Bash(grep:*)"]
    started = time.time()
    proc = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, timeout=900)
    elapsed = time.time() - started
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        data = {"result": proc.stdout, "is_error": True, "stderr": proc.stderr[-2000:]}
    result = data.get("result") or ""
    answer = next((line for line in reversed(result.splitlines()) if line.strip().startswith("ANSWER:")), "")
    answer = answer.replace("`", "").strip()
    problems = [] if answer else ["ANSWER の行がない"]
    if answer:
        problems += [f"「{m}」がない" for m in case.must if m not in answer]
        problems += [f"「{m}」が入っている" for m in case.must_not if m in answer]
        if case.check:
            problems += case.check(answer)
    usage = data.get("usage") or {}
    return {
        "case": case.id,
        "mode": mode,
        "correct": not problems and not data.get("is_error"),
        "problems": problems,
        "answer": answer,
        "cost_usd": data.get("total_cost_usd"),
        "input_tokens": usage.get("input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "turns": data.get("num_turns"),
        "seconds": round(elapsed, 1),
        "raw": data,
    }


def summarize(runs: list[dict]) -> str:
    lines = ["| ケース | やり方 | 正解 | 金額相当（USD） | 入力トークン | 出力トークン | 往復 | 秒 |", "|---|---|---|---|---|---|---|---|"]
    for r in runs:
        cost = f"{r['cost_usd']:.4f}" if isinstance(r["cost_usd"], (int, float)) else "-"
        mark = "○" if r["correct"] else "×（" + "、".join(r["problems"][:3]) + "）"
        lines.append(
            f"| {r['case']} | {r['mode']} | {mark} | {cost} | {r['input_tokens']:,} | {r['output_tokens']:,} | {r['turns']} | {r['seconds']} |"
        )
    lines += ["", "| やり方 | 正解数 | 金額相当の合計（USD） | 入力トークン合計 | 時間合計（秒） |", "|---|---|---|---|---|"]
    for mode in ("tool", "grep"):
        rs = [r for r in runs if r["mode"] == mode]
        if not rs:
            continue
        cost = sum(r["cost_usd"] or 0 for r in rs)
        lines.append(
            f"| {mode} | {sum(r['correct'] for r in rs)} / {len(rs)} | {cost:.4f} | "
            f"{sum(r['input_tokens'] for r in rs):,} | {sum(r['seconds'] for r in rs):.0f} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    global SPECS
    parser = argparse.ArgumentParser()
    parser.add_argument("specs", type=Path)
    parser.add_argument("--cases", help="例: P1,U1（省略で全部）")
    parser.add_argument("--modes", default="tool,grep")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--model")
    args = parser.parse_args()

    SPECS = args.specs.resolve()
    missing = [f for f in FILES if not (SPECS / f).exists()]
    if missing:
        sys.exit(f"specs に次のファイルがありません: {', '.join(missing)}")
    if shutil.which("claude") is None:
        sys.exit("claude コマンドが見つかりません。Claude Code を入れてログインしてください。")

    wanted = set(args.cases.split(",")) if args.cases else None
    cases = [c for c in CASES if wanted is None or c.id in wanted]
    out_dir = REPO / "bench" / "results" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True)

    runs = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        config = mcp_config(SPECS, tmp_path / "mcp.json")
        # grep のやり方用の作業フォルダ。リポジトリの CLAUDE.md などに影響されないよう、EDMX だけを置く
        grep_dir = tmp_path / "grep"
        (grep_dir / "specs").mkdir(parents=True)
        for f in FILES:
            shutil.copy(SPECS / f, grep_dir / "specs" / f)
        tool_dir = tmp_path / "tool"
        tool_dir.mkdir()
        with (out_dir / "runs.jsonl").open("w") as log:
            for case in cases:
                for _ in range(args.repeat):
                    for mode in args.modes.split(","):
                        print(f"{case.id} {mode} ...", end=" ", flush=True)
                        r = run_one(case, mode, SPECS, args.model, grep_dir if mode == "grep" else tool_dir, config)
                        print("○" if r["correct"] else "×", r["cost_usd"], f"{r['seconds']}s", flush=True)
                        log.write(json.dumps(r, ensure_ascii=False) + "\n")
                        runs.append(r)
    summary = summarize(runs)
    (out_dir / "summary.md").write_text(summary)
    print("\n" + summary)
    print(f"結果: {out_dir}")


SPECS = Path("specs")

if __name__ == "__main__":
    main()
