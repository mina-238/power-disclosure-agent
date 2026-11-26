"""load_financials.py - 3사 주요 재무계정(연결) -> SQLite (data/financials.db)

테이블 financials: company, year, period, account, fs_div, curr_amount, prev_amount, cum_amount,
                   rcept_no, currency, derived
  period: Q1(1분기), H1(반기 보고서=2분기), Q3(3분기), Q4(4분기, 산출값), FY(사업보고서)
  fs_div: CFS(연결) 우선, 연결이 없으면 OFS(별도). 행마다 어느 쪽인지 남긴다.
  분기 보고서의 curr_amount는 해당 3개월, cum_amount는 누적 금액이다.
  4분기는 별도 보고서가 없으므로 손익 계정은 (사업보고서 연간 - 3분기 누적)으로 산출해
  period='Q4', derived=1로 적재한다. 재무상태표 계정은 기말 잔액이라 연간 값을 그대로 쓴다.
"""
import os
import sqlite3

from dart_client import COMPANIES, ROOT, get_json

DB = ROOT / "data" / "financials.db"
REPORTS = {"11013": "Q1", "11012": "H1", "11014": "Q3", "11011": "FY"}
YEARS = [2024, 2025, 2026]
FLOW = {"매출액", "영업이익", "법인세차감전 순이익", "당기순이익"}   # 기간 손익 계정
KEEP = {"매출액", "영업이익", "법인세차감전 순이익", "당기순이익", "자산총계", "부채총계", "자본총계"}


def to_num(s):
    try:
        return int(str(s).replace(",", ""))
    except ValueError:
        return None


def add_q4(con) -> int:
    """사업보고서(FY)와 3분기(Q3) 행으로 4분기(Q4) 행을 만든다. 여러 번 실행해도 결과가 같다."""
    cols = [r[1] for r in con.execute("PRAGMA table_info(financials)")]
    if "derived" not in cols:   # 이미 적재된 DB를 다시 받지 않고 고치기 위한 마이그레이션
        con.execute("ALTER TABLE financials ADD COLUMN derived INTEGER DEFAULT 0")
    con.execute("DELETE FROM financials WHERE period='Q4'")
    n = 0
    for company, year, account, fs_div, fy, rcept, cur in con.execute(
            "SELECT company, year, account, fs_div, curr_amount, rcept_no, currency "
            "FROM financials WHERE period='FY'").fetchall():
        if fy is None:
            continue
        if account in FLOW:
            q3 = con.execute(
                "SELECT cum_amount FROM financials WHERE company=? AND year=? AND period='Q3' "
                "AND account=? AND fs_div=?", (company, year, account, fs_div)).fetchone()
            if not q3 or q3[0] is None:
                continue   # 3분기 누적이 없으면 산출하지 않는다
            q4_val = fy - q3[0]
        else:
            q4_val = fy
        con.execute("INSERT INTO financials VALUES (?,?,?,?,?,?,?,?,?,?,1)",
                    (company, year, "Q4", account, fs_div, q4_val, None, fy, rcept, cur))
        n += 1
    con.commit()
    return n


def main():
    DB.parent.mkdir(exist_ok=True)
    tmp = DB.with_suffix(".db.tmp")   # 임시 파일에 다 채운 뒤 교체한다: 중간에 API가 실패해도 기존 DB가 남는다
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    con.execute("""CREATE TABLE financials (
        company TEXT, year INTEGER, period TEXT, account TEXT, fs_div TEXT,
        curr_amount INTEGER, prev_amount INTEGER, cum_amount INTEGER,
        rcept_no TEXT, currency TEXT, derived INTEGER DEFAULT 0)""")
    n = 0
    for name, c in COMPANIES.items():
        for year in YEARS:
            for code, period in REPORTS.items():
                d = get_json("fnlttSinglAcnt.json", corp_code=c["corp_code"],
                             bsns_year=str(year), reprt_code=code)
                if d.get("status") != "000":
                    print(name, year, period, "없음:", d.get("status"), d.get("message"))
                    continue
                rows = [x for x in d["list"] if x["fs_div"] == "CFS" and x["account_nm"] in KEEP]
                if not rows:  # 연결재무제표가 없으면 별도(OFS) 사용
                    rows = [x for x in d["list"] if x["fs_div"] == "OFS" and x["account_nm"] in KEEP]
                for x in rows:
                    con.execute("INSERT INTO financials VALUES (?,?,?,?,?,?,?,?,?,?,0)", (
                        name, year, period, x["account_nm"], x["fs_div"],
                        to_num(x.get("thstrm_amount")), to_num(x.get("frmtrm_amount")),
                        to_num(x.get("thstrm_add_amount")), x["rcept_no"], x.get("currency", "KRW")))
                    n += 1
                print(name, year, period, len(rows), "행")
    con.commit()
    q4 = add_q4(con)
    con.close()
    os.replace(tmp, DB)
    print("총", n, "행 저장 + 4분기 산출", q4, "행 ->", DB)


if __name__ == "__main__":
    import sys
    if "--q4-only" in sys.argv:   # API 호출 없이 기존 DB에 4분기만 추가
        c = sqlite3.connect(DB)
        print("4분기 산출", add_q4(c), "행")
        c.close()
    else:
        main()
