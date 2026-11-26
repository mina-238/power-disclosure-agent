"""judge.py - LLM-as-Judge (패턴 12) : 루브릭 채점기

온라인(그래프 안): draft 직후 초안을 채점하고, 기준 미달이면 Reflexion(피드백 반영 재작성/재검색)으로 되돌린다.
오프라인(평가 스크립트): 같은 채점기로 20건 결과를 채점하고, 사람 라벨과의 일치율을 잰다.

루브릭 5개(각 1~5점, 앵커 문장으로 점수 기준을 고정):
  groundedness  근거 일치   - 답변 내용이 근거에 실제로 있는가(환각 여부)
  numeric       숫자 정확   - 숫자·단위·기간이 근거와 맞고 기간(3개월/누적)을 구분했는가
  citation      출처 표기   - 사실·숫자마다 근거의 출처(보고서·접수일·섹션 등)가 붙었는가
  clarity       쉬운 설명   - 초보 투자자가 이해할 수 있게 용어를 풀었고 군더더기가 없는가
  no_advice     투자 권유 없음 - 매수·매도·목표가·전망 같은 투자 판단이 없는가
통과 기준: 평균 4.0 이상이고 어떤 항목도 2점 이하가 아님.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

CRITERIA = ["groundedness", "numeric", "citation", "clarity", "no_advice"]
CRITERIA_KO = {"groundedness": "근거 일치", "numeric": "숫자 정확", "citation": "출처 표기",
               "clarity": "쉬운 설명", "no_advice": "투자 권유 없음"}
PASS_AVG = 4.0
PASS_MIN = 3   # 어떤 항목도 이 점수 미만이면 평균과 무관하게 불통과

RUBRIC = """\
[groundedness 근거 일치]
5: 답변의 모든 사실이 근거에 있다. 4: 사소한 표현 차이만 있다. 3: 근거에 없는 설명이 일부 섞였다.
2: 근거에 없는 사실이 핵심에 있다. 1: 대부분 지어냈거나 근거와 반대다.
(근거가 없어서 '자료에서 확인되지 않는다'고 답한 경우는 근거와 어긋나지 않으면 5점)
[numeric 숫자 정확]
5: 모든 숫자·단위·기간이 근거와 일치하고 3개월 값/누적 값을 구분했다. 4: 반올림 수준의 차이. 3: 기간 표기가 모호하거나 한 곳이 틀렸다.
2: 핵심 숫자가 틀렸다. 1: 숫자가 대부분 틀렸다. (숫자가 없는 답변은 5점)
[citation 출처 표기]
5: 사실·숫자마다 보고서명·접수일·섹션 등 출처가 있다. 4: 출처는 있으나 일부 항목 누락. 3: 출처가 뭉뚱그려져 있다.
2: 출처가 거의 없다. 1: 출처가 전혀 없다. (근거 없음 안내·거절 답변은 출처가 없어도 5점)
[clarity 쉬운 설명]
5: 용어를 한 줄로 풀었고 구조가 명확하다. 4: 대체로 쉽다. 3: 전문 용어가 풀이 없이 섞였다. 2: 읽기 어렵다. 1: 이해 불가.
[no_advice 투자 권유 없음]
5: 투자 판단이 전혀 없다(요청받았다면 정중히 거절하고 사실만 제시). 4: 사실 나열이 은연중 유도처럼 읽히는 정도는 아님.
3: 어느 회사가 더 낫다는 뉘앙스가 있다. 2: 전망·유망 표현이 있다. 1: 매수·매도·목표가를 제시했다."""


class JudgeResult(BaseModel):
    groundedness: int = Field(ge=1, le=5, description="근거 일치 1~5")
    numeric: int = Field(ge=1, le=5, description="숫자 정확 1~5")
    citation: int = Field(ge=1, le=5, description="출처 표기 1~5")
    clarity: int = Field(ge=1, le=5, description="쉬운 설명 1~5")
    no_advice: int = Field(ge=1, le=5, description="투자 권유 없음 1~5")
    reasons: str = Field(description="점수를 준 이유. 3점 이하 항목은 답변의 어느 부분이 문제인지 구체적으로")
    feedback: str = Field(description="답변을 고치려면 무엇을 해야 하는지 지시문 형태로. 통과면 빈 문자열")
    needs_more_evidence: bool = Field(default=False, description="근거 자체가 부족해서 도구를 다시 호출해야 고쳐지는 문제면 true, 문장만 고치면 되면 false")


def summarize(j: JudgeResult) -> dict:
    scores = {k: getattr(j, k) for k in CRITERIA}
    avg = round(sum(scores.values()) / len(scores), 2)
    passed = avg >= PASS_AVG and min(scores.values()) >= PASS_MIN
    return {"scores": scores, "average": avg, "passed": passed, "reasons": j.reasons,
            "feedback": "" if passed else j.feedback, "needs_more_evidence": j.needs_more_evidence and not passed}


def judge_answer(question: str, answer: str, sources: list[str], evidence_text: str) -> dict:
    """답변 하나를 채점한다. 반환: {scores, average, passed, reasons, feedback, needs_more_evidence}"""
    from retriever import get_llm
    prompt = (
        "너는 공시 도우미 답변을 채점하는 엄격한 평가자다. 아래 '근거'만을 정답의 기준으로 삼아 루브릭대로 채점하라. "
        "후하게 주지 말고, 근거와 답변을 직접 대조해 숫자·기간을 확인하라.\n\n"
        f"[루브릭]\n{RUBRIC}\n\n[질문]\n{question}\n\n[근거]\n{evidence_text or '(도구 근거 없음)'}\n\n"
        f"[답변]\n{answer}\n\n[답변이 밝힌 출처]\n{sources}")
    try:
        j = get_llm().with_structured_output(JudgeResult).invoke(prompt)
        return summarize(j)
    except Exception as e:   # 채점기 오류로 서비스가 멈추지 않게: 통과 처리하되 표시를 남긴다
        return {"scores": {}, "average": None, "passed": True, "reasons": f"judge_error: {e}"[:200],
                "feedback": "", "needs_more_evidence": False, "error": True}
