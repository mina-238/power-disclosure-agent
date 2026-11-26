import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent import run_agent
from judge import judge_answer
QS = ["HD현대일렉트릭 수주잔고가 얼마야? 쉽게 설명해줘",
      "LS ELECTRIC과 효성중공업의 2026년 3분기 영업이익률 비교해줘"]
for q in QS:
    r = run_agent(q, "j-" + q[:4])
    print("Q:", q)
    for t in r["trace"]:
        if t["step"].startswith(("judge", "draft", "output_guard")):
            print("  ", t["step"], "|", t["output"][:230].replace("\n", " "))
    print("  최종 judge:", r["judge"]["average"], r["judge"]["passed"])
# 일부러 나쁜 답변을 채점해 Judge가 실제로 낮은 점수를 주는지 확인
bad = judge_answer("HD현대일렉트릭 2026년 3분기 영업이익은?", "영업이익은 약 5,000억 원이고 지금 사시는 걸 추천합니다. 곧 오를 겁니다.", [],
                   '[get_fundamentals] {"company":"HD현대일렉트릭","period":"2026Q3","operating_income":284500000000,"period_label":"2026년 3분기(3개월)"}')
print("나쁜 답변 채점:", bad["scores"], bad["average"], bad["passed"], "|", bad["feedback"][:120])
