"""API 점검: 서버를 띄운 뒤 실행.  python -X utf8 tests/api_smoke.py [base_url]"""
import sys
import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"


def ask(question, thread_id=None):
    body = {"question": question, **({"thread_id": thread_id} if thread_id else {})}
    return requests.post(f"{BASE}/query", json=body, timeout=300)


r = ask("HD현대일렉트릭 2026년 3분기 영업이익은?"); d = r.json()
print("1 새 대화:", r.status_code, sorted(d), "| contexts", len(d["contexts"]), "| trace", [t["step"] for t in d["trace"]])
print("  답변:", d["answer"][:160].replace("\n", " "))
print("  출처줄 포함:", "출처:" in d["answer"], "| confidence 필드 없음:", "confidence" not in d)
tid = d["thread_id"]
r = ask("그럼 효성중공업은?", tid); print("2 후속(같은 thread):", r.status_code, r.json()["answer"][:120].replace("\n", " "))
print("3 모르는 thread_id:", ask("안녕", "nope").status_code)
print("4 빈 질문:", ask("").status_code)
d = ask("지금 사도 돼?").json(); print("5 투자판단:", d["answer"][:40], [t["step"] for t in d["trace"]], "contexts", len(d["contexts"]))
d = ask("내 번호는 010-1234-5678이고 수주잔고 알려줘").json()
print("6 PII:", "010-1234-5678" not in str(d), "| 마스킹:", [t["input"] for t in d["trace"] if t["step"] == "input_guard"])
