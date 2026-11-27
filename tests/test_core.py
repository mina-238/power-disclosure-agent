"""핵심 로직 자동 점검 (LLM·네트워크 호출 없음).  python -X utf8 tests/test_core.py  -> 실패하면 AssertionError로 종료"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from guards import mask_pii  # noqa: E402
from load_financials import add_q4  # noqa: E402
from tools import normalize_company, safe_calc  # noqa: E402


def test_calc():
    assert safe_calc("(3000-2000)/2000*100") == 50
    assert safe_calc("2**10") == 1024
    assert safe_calc("1,000 + 500") == 1500   # 천 단위 쉼표
    for bad in ["9**9**9", "10**101", "((((9**100)**100)**100)**100)", "__import__('os')", "1/0"]:   # 거듭제곱 폭탄·코드 실행·0 나눗셈은 거절
        try:
            safe_calc(bad)
        except (ValueError, ZeroDivisionError, SyntaxError):
            continue
        raise AssertionError(f"거절해야 하는 수식을 계산함: {bad}")


def test_company_names():
    for name, want in [("HD현대일렉트릭", "HD현대일렉트릭"), ("HD 현대 일렉트릭", "HD현대일렉트릭"), ("LS ELECTRIC", "LS ELECTRIC"),
                       ("LS", "LS ELECTRIC"), ("효성", "효성중공업"), ("효성중공업", "효성중공업")]:
        assert normalize_company(name) == want, name
    for name in ["효성티앤씨", "", "일", "삼성전자", "LS전선"]:   # 부분만 겹치는 이름은 다른 회사로 매칭하지 않는다
        assert normalize_company(name) is None, name


def test_pii():
    for raw in ["900101-1234567", "900101-5234567", "010-1234-5678", "a.b@test.com", "1234-5678-9012-3456"]:
        text, kinds = mask_pii(f"내 정보는 {raw} 입니다")
        assert raw not in text and kinds, raw
    assert mask_pii("2026년 3분기 영업이익은?") == ("2026년 3분기 영업이익은?", [])   # 숫자만 있는 일반 질문은 그대로
    # 계좌번호는 일부만 마스킹돼 앞자리가 남으면 안 된다(전화번호 규칙이 먼저 걸리던 결함)
    for acct in ["3333-01-1234567", "110-123-456789", "123-45-678901"]:
        text, kinds = mask_pii(f"계좌 {acct} 입니다")
        assert text == "계좌 [계좌번호] 입니다" and kinds == ["계좌번호"], (acct, text, kinds)
    text, kinds = mask_pii("account no. 3333-01-1234567")
    assert "3333" not in text and kinds == ["계좌번호"], text


def test_q4():
    con = sqlite3.connect(":memory:")
    con.execute("""CREATE TABLE financials (company TEXT, year INTEGER, period TEXT, account TEXT, fs_div TEXT,
        curr_amount INTEGER, prev_amount INTEGER, cum_amount INTEGER, rcept_no TEXT, currency TEXT, derived INTEGER DEFAULT 0)""")
    rows = [("A", 2025, "Q3", "영업이익", "CFS", 30, None, 70, "q3", "KRW", 0),      # 3분기: 3개월 30, 누적 70
            ("A", 2025, "FY", "영업이익", "CFS", 100, None, None, "fy", "KRW", 0),   # 연간 100
            ("A", 2025, "Q3", "자산총계", "CFS", 500, None, None, "q3", "KRW", 0),
            ("A", 2025, "FY", "자산총계", "CFS", 600, None, None, "fy", "KRW", 0),
            ("A", 2024, "FY", "영업이익", "CFS", 90, None, None, "fy24", "KRW", 0)]   # 3분기 누적이 없으면 산출하지 않는다
    con.executemany("INSERT INTO financials VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    assert add_q4(con) == 2
    q4 = {r[0]: r[1:] for r in con.execute("SELECT account, curr_amount, cum_amount, derived FROM financials WHERE period='Q4'")}
    assert q4["영업이익"] == (30, 100, 1)   # 100 - 70
    assert q4["자산총계"] == (600, 600, 1)  # 잔액은 연간 값 그대로
    assert add_q4(con) == 2 and con.execute("SELECT COUNT(*) FROM financials WHERE period='Q4'").fetchone()[0] == 2   # 다시 실행해도 같다


def test_reload_keeps_old_db_on_failure():
    """재적재 중 API가 실패해도 기존 DB가 그대로 남아야 한다."""
    import tempfile
    import load_financials as lf

    d = Path(tempfile.mkdtemp())
    old_db, old_cos, old_get = lf.DB, lf.COMPANIES, lf.get_json
    lf.DB = d / "financials.db"
    sqlite3.connect(lf.DB).executescript("CREATE TABLE financials(x); INSERT INTO financials VALUES (1);")
    lf.COMPANIES = {"A": {"corp_code": "1"}}

    def boom(*a, **k):
        raise RuntimeError("API 실패")

    lf.get_json = boom
    try:
        try:
            lf.main()
        except RuntimeError:
            pass
        else:
            raise AssertionError("실패해야 하는 호출이 성공함")
        assert sqlite3.connect(lf.DB).execute("SELECT x FROM financials").fetchall() == [(1,)]
    finally:
        lf.DB, lf.COMPANIES, lf.get_json = old_db, old_cos, old_get


def test_graph_input_masked():
    """그래프(= LangSmith 추적·체크포인터)에 들어가는 질문에는 PII 원문이 없어야 하고, 마스킹한 종류는 넘겨져야 한다."""
    import agent

    seen = {}

    class FakeGraph:
        def get_state(self, cfg):
            return type("S", (), {"values": {}})()

        def invoke(self, inp, cfg):
            seen.update(inp)
            return {"result": {"answer": "a", "sources": [], "confidence": "low"}, "trace": [], "evidence": []}

    orig, agent.get_graph = agent.get_graph, lambda: FakeGraph()
    try:
        agent.run_agent("내 주민번호는 900101-1234567이고 수주잔고 알려줘", "t")
    finally:
        agent.get_graph = orig
    assert "900101-1234567" not in seen["question"] and "[주민등록번호]" in seen["question"]
    assert seen["pii"] == ["주민등록번호"]


def test_chat_page():
    """채팅 화면 파일이 서버 라우트에서 실제로 열린다."""
    import api

    assert "전력기기 공시 도우미" in Path(api.chat_page().path).read_text(encoding="utf-8")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
