"""tools.py - 도메인 도구 5종 (패턴 2 ReAct, 4 도구 다중: 문서 검색·DB·계산기·외부 API)

모든 도구는 JSON 문자열을 돌려준다. 숫자 답에는 항상 source(출처)를 함께 준다.
  retrieve_research_docs : 보고서·수주 공시 검색 (RAG)
  get_fundamentals       : 3사 재무 숫자 조회 (SQLite)
  compare_stocks         : 여러 회사를 같은 기준으로 비교 (get_fundamentals 호출)
  get_price              : 현재가 조회 (FinanceDataReader)
  calculate              : 사칙연산·비율 계산
"""
from __future__ import annotations

import ast
import json
import operator
import sqlite3
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

from langchain_core.tools import tool

from dart_client import COMPANIES, ROOT
from load_financials import FLOW   # 기간 손익 계정(분기 보고서는 3개월 값). 적재와 조회가 같은 목록을 쓴다

DB_PATH = ROOT / "data" / "financials.db"
KST = ZoneInfo("Asia/Seoul")

ALIASES = {
    "HD현대일렉트릭": ["hd현대일렉트릭", "현대일렉트릭", "hd현대일렉", "hd현대", "hdhyundaielectric"],
    "LS ELECTRIC": ["lselectric", "ls", "ls일렉트릭", "엘에스일렉트릭", "ls엘렉트릭"],
    "효성중공업": ["효성중공업", "효성"],
}
PERIOD_ORDER = {"Q1": 1, "H1": 2, "Q3": 3, "Q4": 4, "FY": 5}
PERIOD_LABEL = {"Q1": "1분기", "H1": "2분기(반기 보고서)", "Q3": "3분기", "Q4": "4분기(연간−3분기 누적 산출)", "FY": "연간(사업보고서)"}
BASE_ACCOUNTS = ["매출액", "영업이익", "법인세차감전 순이익", "자산총계", "부채총계", "자본총계"]
RATIO_ACCOUNTS = ["영업이익률", "부채비율"]


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def normalize_company(name: str) -> str | None:
    key = name.replace(" ", "").lower()
    for official, aliases in ALIASES.items():
        if key == official.replace(" ", "").lower() or key in aliases:
            return official
    return None   # 부분 일치는 쓰지 않는다: "효성티앤씨"가 효성중공업으로, 빈 문자열이 첫 회사로 매칭되던 문제


def won_text(v: float | None) -> str:
    if v is None:
        return "-"
    a = abs(v)
    sign = "-" if v < 0 else ""
    if a >= 1e12:
        return f"{sign}{a / 1e12:,.2f}조 원"
    return f"{sign}{a / 1e8:,.0f}억 원"


# ---------- 재무 조회 ----------
def _con():
    return sqlite3.connect(DB_PATH)


def _latest_period(company: str) -> tuple[int, str] | None:
    rows = _con().execute(
        "SELECT DISTINCT year, period FROM financials WHERE company=?", (company,)).fetchall()
    rows = [(y, p) for y, p in rows]
    return max(rows, key=lambda r: (r[0], PERIOD_ORDER[r[1]])) if rows else None


def _value(company: str, account: str, year: int, period: str):
    row = _con().execute(
        "SELECT curr_amount, cum_amount, rcept_no, fs_div, derived FROM financials "
        "WHERE company=? AND account=? AND year=? AND period=?", (company, account, year, period)).fetchone()
    return row


def fundamentals(company: str, account: str, year: int | None = None, period: str | None = None) -> dict:
    """도구 본체. 다른 도구에서도 재사용한다."""
    official = normalize_company(company)
    if not official:
        return {"error": f"지원하지 않는 기업입니다: {company}. 지원 기업은 HD현대일렉트릭, LS ELECTRIC, 효성중공업입니다."}
    if (year is None) != (period is None):
        return {"error": "year와 period는 함께 지정하거나 둘 다 생략(최신)해야 합니다."}
    if year is None:
        latest = _latest_period(official)
        year, period = latest
    if period not in PERIOD_ORDER:
        return {"error": f"period는 Q1, H1, Q3, Q4, FY 중 하나여야 합니다: {period}"}

    if account in BASE_ACCOUNTS:
        r = _value(official, account, year, period)
        if not r or r[0] is None:
            return {"error": f"{official} {year} {PERIOD_LABEL[period]} '{account}' 자료가 없습니다(수집 범위: 2024~2026.09)."}
        value, cum, rcept, fs, derived = r
        out = {"company": official, "account": account, "year": year, "period": period,
               "period_label": PERIOD_LABEL[period], "value_won": value, "value_text": won_text(value),
               "basis": "연결재무제표" if fs == "CFS" else "별도재무제표",
               "note": "분기 보고서의 손익 값은 해당 3개월 값" if (account in FLOW and period != "FY") else ""}
        if cum is not None:
            out["cumulative_won"] = cum
            out["cumulative_text"] = won_text(cum)
        out["source"] = f"OpenDART 주요계정 {year} {PERIOD_LABEL[period]} (접수번호 {rcept})"
        if derived:
            out["note"] = "4분기는 별도 보고서가 없어 사업보고서 연간 값에서 3분기 누적을 뺀 산출값" if account in FLOW else "4분기 말 잔액은 사업보고서 값"
        return out
    if account in RATIO_ACCOUNTS:
        num_acc, den_acc = ("영업이익", "매출액") if account == "영업이익률" else ("부채총계", "자본총계")
        n, d = _value(official, num_acc, year, period), _value(official, den_acc, year, period)
        if not n or not d or n[0] is None or not d[0]:
            return {"error": f"{official} {year} {PERIOD_LABEL[period]} '{account}' 계산에 필요한 자료가 없습니다."}
        pct = n[0] / d[0] * 100
        return {"company": official, "account": account, "year": year, "period": period,
                "period_label": PERIOD_LABEL[period], "value_pct": round(pct, 2), "value_text": f"{pct:.1f}%",
                "formula": f"{num_acc} {n[0]:,} ÷ {den_acc} {d[0]:,} (원)",
                "note": "분기 값은 해당 3개월 기준" if (account == "영업이익률" and period != "FY") else "",
                "source": f"OpenDART 주요계정 {year} {PERIOD_LABEL[period]} (접수번호 {n[2]})"}
    return {"error": f"지원하지 않는 항목입니다: {account}. 가능한 항목: {BASE_ACCOUNTS + RATIO_ACCOUNTS}"}


@tool
def get_fundamentals(company: str, account: str, year: int | None = None,
                     period: Literal["Q1", "H1", "Q3", "Q4", "FY"] | None = None) -> str:
    """HD현대일렉트릭·LS ELECTRIC·효성중공업의 재무 숫자를 조회한다(연결 기준, OpenDART).
    account: 매출액, 영업이익, 영업이익률, 법인세차감전 순이익, 자산총계, 부채총계, 자본총계, 부채비율 중 하나.
    year와 period(Q1=1분기, H1=2분기, Q3=3분기, Q4=4분기(산출), FY=연간)를 생략하면 가장 최근 보고서 값을 준다.
    분기 손익 값은 해당 3개월 값이다. 수집 범위는 2024년~2026년 3분기이며 순이익(당기순이익)은 제공하지 않는다."""
    return _j(fundamentals(company, account, year, period))


@tool
def compare_stocks(companies: list[str], metrics: list[str], year: int | None = None,
                   period: Literal["Q1", "H1", "Q3", "Q4", "FY"] | None = None) -> str:
    """여러 기업을 같은 기간·같은 기준으로 비교표로 만든다. metrics는 get_fundamentals의 account 이름 목록
    (예: ["영업이익률", "부채비율"]). year/period를 생략하면 모든 기업의 가장 최근 공통 기간을 쓴다.
    비교만 제공하며 어느 회사가 더 좋은 투자인지는 판단하지 않는다."""
    officials = []
    for c in companies:
        o = normalize_company(c)
        if not o:
            return _j({"error": f"지원하지 않는 기업입니다: {c}"})
        if o not in officials:
            officials.append(o)
    if year is None:   # 모든 기업에 존재하는 가장 최근 기간
        common = None
        for o in officials:
            rows = set(_con().execute("SELECT DISTINCT year, period FROM financials WHERE company=?", (o,)).fetchall())
            common = rows if common is None else common & rows
        if not common:
            return _j({"error": "공통 기간이 없습니다."})
        year, period = max(common, key=lambda r: (r[0], PERIOD_ORDER[r[1]]))
    rows, sources = [], []
    for o in officials:
        row = {"company": o}
        for m in metrics:
            r = fundamentals(o, m, year, period)
            row[m] = r.get("value_text", r.get("error"))
            if "source" in r:
                sources.append(r["source"])
        rows.append(row)
    return _j({"year": year, "period": period, "period_label": PERIOD_LABEL[period], "metrics": metrics,
               "table": rows, "sources": sorted(set(sources)),
               "note": "같은 기간·연결 기준으로 비교한 사실이며 투자 판단이 아닙니다."})


# ---------- 시세 ----------
@tool
def get_price(company: str) -> str:
    """현재가(가장 최근 확정 종가)와 기준 일자를 조회한다. 장중에는 직전 거래일 종가를 준다.
    주가 방향 예측은 하지 않는다."""
    official = normalize_company(company)
    if not official:
        return _j({"error": f"지원하지 않는 기업입니다: {company}"})
    try:
        import FinanceDataReader as fdr
        code = COMPANIES[official]["stock_code"]
        now = datetime.now(KST)
        df = fdr.DataReader(code, now.strftime("%Y-%m-01"))
        if len(df) and df.index[-1].date() == now.date() and (now.hour, now.minute) < (15, 40):
            df = df.iloc[:-1]   # 장중 미완성 봉 제외
        if df.empty:
            df = fdr.DataReader(code, "2026-01-01")
        last = df.iloc[-1]
        return _j({"company": official, "stock_code": code, "date": df.index[-1].strftime("%Y-%m-%d"),
                   "close_krw": int(last["Close"]), "volume": int(last["Volume"]),
                   "source": "FinanceDataReader 일봉 종가", "note": "시가총액은 제공하지 않습니다."})
    except Exception as e:
        return _j({"error": f"시세 조회 실패: {type(e).__name__}"})


# ---------- 계산기 ----------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Mod: operator.mod}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _eval(node.left), _eval(node.right)
        # 9**9**9, ((9**100)**100)**100... 같은 수식이 서버를 멈추지 않게 지수와 결과 크기(대략 3천 자리)를 제한한다
        if isinstance(node.op, ast.Pow) and (abs(b) > 100 or (isinstance(a, int) and a.bit_length() * abs(b) > 10000)):
            raise ValueError("거듭제곱의 지수는 100 이하, 결과는 너무 크지 않아야 합니다.")
        return _OPS[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ValueError("허용되지 않는 수식입니다. 숫자와 + - * / ** % ( )만 쓸 수 있습니다.")


def safe_calc(expression: str) -> float:
    expr = expression.replace(",", "").replace("^", "**").replace("×", "*").replace("÷", "/")
    return _eval(ast.parse(expr.strip(), mode="eval"))


@tool
def calculate(expression: str) -> str:
    """사칙연산 수식을 계산한다(예: "(2000-1500)/1500*100"). 증감률·비율·배수 계산에 사용한다.
    숫자와 + - * / ** % 괄호만 허용한다. 직접 암산하지 말고 이 도구를 쓴다."""
    try:
        v = safe_calc(expression)
        return _j({"expression": expression, "result": round(v, 4)})
    except ZeroDivisionError:
        return _j({"error": "0으로 나눌 수 없습니다."})
    except Exception as e:
        return _j({"error": str(e)})


# ---------- 문서 검색 ----------
@tool
def retrieve_research_docs(question: str, kind: Literal["all", "periodic", "order"] = "all") -> str:
    """HD현대일렉트릭의 사업보고서·분기보고서·반기보고서와 단일판매ㆍ공급계약(수주) 공시에서 질문과 관련된
    문단을 검색한다. kind: all(전체), periodic(정기 보고서만), order(수주 공시만).
    사업 내용, 수주잔고, 수주 계약, 경영진단 설명 같은 서술·표 질문에 쓴다. 각 결과에는 보고서명·접수일·섹션 출처가 있다.
    재무 숫자 비교는 get_fundamentals를 쓴다. HD현대일렉트릭 문서만 들어 있다."""
    from retriever import retrieve
    res = retrieve(question, kind=kind, k=4)
    items = []
    for c in res["contexts"]:
        body = c["text"][c["text"].find("\n") + 1:]
        items.append({"doc_id": c["doc_id"], "title": c["title"], "date": c["date"], "section": c["section"],
                      "url": c["url"], "text": body[:1100]})
    return _j({"searched_queries": res["queries"], "passages": items})


@tool
def explain_term(term: str) -> str:
    """공시·재무 용어(수주잔고, 영업이익, 영업이익률, 부채비율 등)의 쉬운 풀이를 용어집에서 찾는다.
    답변에서 용어를 풀어 설명해야 할 때 이 도구의 결과만 인용한다(모델이 아는 대로 풀이하지 않는다)."""
    from glossary import lookup
    return _j(lookup(term))


TOOLS = [retrieve_research_docs, get_fundamentals, compare_stocks, get_price, calculate, explain_term]


if __name__ == "__main__":
    print(get_fundamentals.invoke({"company": "HD현대일렉트릭", "account": "영업이익률"}))
    print(compare_stocks.invoke({"companies": ["HD현대일렉트릭", "LS ELECTRIC", "효성중공업"], "metrics": ["영업이익률", "부채비율"]}))
    print(get_price.invoke({"company": "HD현대일렉트릭"}))
    print(calculate.invoke({"expression": "(3000-2000)/2000*100"}))
