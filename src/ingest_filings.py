"""ingest_filings.py - HD현대일렉트릭 보고서·수주 공시 원문 수집 (DART document.xml)

산출물: data/raw/filings/<rcept_no>.zip, data/filings_index.json (목록·메타데이터)
"""
import io
import json
import zipfile
from pathlib import Path

from dart_client import COMPANIES, ROOT, get_bytes, get_json

CORP = COMPANIES["HD현대일렉트릭"]["corp_code"]
RAW = ROOT / "data" / "raw" / "filings"
RAW.mkdir(parents=True, exist_ok=True)

# 지식베이스에 넣을 정기보고서 (기준 기간 -> 접수번호는 목록에서 찾는다)
WANT_PERIODS = ["2024.12", "2025.12", "2026.03", "2026.06", "2026.09"]


def list_all(pblntf_ty: str, bgn="20240101", end="20261125"):
    out, page = [], 1
    while True:
        d = get_json("list.json", corp_code=CORP, bgn_de=bgn, end_de=end,
                     pblntf_ty=pblntf_ty, page_count=100, page_no=page)
        out += d.get("list", [])
        if page >= int(d.get("total_page", 1)):
            return out
        page += 1


def pick_periodic(items):
    picked = {}
    for x in items:
        nm = x["report_nm"]
        for p in WANT_PERIODS:
            if f"({p})" in nm and "정정" not in nm:   # 정정 공시는 제외하고 원본 사용
                picked.setdefault(p, x)
    return list(picked.values())


def pick_orders(items):
    return [x for x in items if "단일판매" in x["report_nm"] and x["rcept_dt"] >= "20250101"]


def download(rcept_no: str) -> Path:
    path = RAW / f"{rcept_no}.zip"
    if not path.exists():
        data = get_bytes("document.xml", rcept_no=rcept_no)
        if data[:2] != b"PK":
            raise RuntimeError(f"{rcept_no}: {data[:200]!r}")
        path.write_bytes(data)
    return path


def main():
    periodic = pick_periodic(list_all("A"))
    orders = pick_orders(list_all("I"))
    index = []
    for kind, items in (("periodic", periodic), ("order", orders)):
        for x in items:
            download(x["rcept_no"])
            index.append({
                "doc_id": x["rcept_no"], "kind": kind, "title": x["report_nm"].strip(),
                "date": x["rcept_dt"], "company": "HD현대일렉트릭",
                "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={x['rcept_no']}",
            })
            print(kind, x["rcept_dt"], x["rcept_no"], x["report_nm"].strip())
    (ROOT / "data" / "filings_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print("총", len(index), "건 저장")


if __name__ == "__main__":
    main()
