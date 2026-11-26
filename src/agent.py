"""agent.py - 전력기기 공시 도우미 메인 에이전트 그래프 (LangGraph)

흐름:  input_guard(PII 마스킹·인젝션·투자 판단 차단) -> plan(계획 수립, Plan-Execute) -> act(도구 선택·실행, ReAct) -> draft(답변 생성, LCEL + 구조화 출력) -> judge(루브릭 채점, 미달 시 재시도) -> output_guard -> END
  - 멀티턴: InMemorySaver 체크포인터에 thread_id별 대화를 저장하고, plan 단계가 후속 질문("그럼 LS는?")을
    독립 질문으로 다시 쓴다.
  - 트레이스: 각 단계의 입력·출력을 state["trace"]에 쌓아 API의 trace 필드로 돌려준다.
  - 가드레일은 guards.py (차단되면 plan 이후를 건너뜀). draft 뒤에 judge(LLM-as-Judge)가 채점하고 미달이면 act/draft로 되돌린다(Reflexion, 최대 2회).

사용: from agent import run_agent;  run_agent("HD현대일렉트릭 수주잔고가 얼마야?", thread_id="u1")
"""
from __future__ import annotations

import json
import operator
from typing import Annotated, TypedDict

from langchain.agents import create_agent
from langchain.agents.middleware import ModelRetryMiddleware, PIIMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.prompts import ChatPromptTemplate
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from guards import PII_PATTERNS, check_input, check_output, mask_pii, pii_notice
from judge import judge_answer
from retriever import get_llm
from tools import TOOLS

MAX_TRACE_TEXT = 600


# ---------- 구조화 출력 모델 (패턴 1) ----------
class Plan(BaseModel):
    standalone_question: str = Field(description="대화 맥락을 반영해 혼자서도 이해되는 질문으로 다시 쓴 것")
    steps: list[str] = Field(description="질문에 답하기 위한 단계 1~4개. 어떤 도구로 무엇을 확인할지 포함")
    needs_tools: bool = Field(description="도구(문서 검색·재무 조회·시세·계산)가 필요한 질문이면 true")


class Answer(BaseModel):
    answer: str = Field(description="초보 투자자도 이해하는 쉬운 한국어 답변. 용어는 한 줄로 풀어 설명")
    sources: list[str] = Field(description="답변에 쓴 근거의 출처 문자열(보고서명 접수일 섹션 / OpenDART 접수번호 등)")
    confidence: str = Field(description="high(근거가 직접 확인됨) / medium / low(근거 부족 또는 자료 없음)")


# ---------- 상태 ----------
class State(TypedDict, total=False):
    question: str
    blocked: bool                            # 입력 가드가 차단했는지
    pii: list                                # 입력에서 마스킹한 개인정보 종류
    attempts: int                            # Reflexion 재시도 횟수
    feedback: str                            # Judge가 준 수정 지시(재작성·재검색에 반영)
    retry: str                               # judge 다음 경로: act / draft / done
    judge: dict                              # 마지막 Judge 채점 결과
    standalone: str
    plan: list[str]
    needs_tools: bool
    evidence: list[dict]                     # 도구 호출 결과
    result: dict                             # 최종 {answer, sources, confidence}
    trace: Annotated[list, operator.add]     # [{step, input, output}]
    history: Annotated[list, operator.add]   # 멀티턴: [{"q":..., "a":...}]


def _clip(x, n=MAX_TRACE_TEXT) -> str:
    s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    return s if len(s) <= n else s[:n] + "…"


def _history_text(history: list[dict], last: int = 3) -> str:
    return "\n".join(f"사용자: {h['q']}\n답변: {h['a'][:300]}" for h in history[-last:]) or "(없음)"


# 상대 시점 표현을 데이터 기준으로 풀어 쓰는 규칙 (2차 개선: '최근 분기'를 2024년으로 잘못 잡던 문제)
PERIOD_GUIDE = (
    "[기간 해석 규칙] 재무 데이터의 최신 시점은 2026년 3분기(Q3)다. '최근 분기·지금·현재'는 2026년 3분기, "
    "'작년 같은 분기·전년 동기'는 2025년 3분기, '지난해·작년'은 2025년 연간(FY), '올해'는 2026년이다. "
    "4분기는 별도 보고서가 없어 period=Q4로 조회하면 '사업보고서 연간 − 3분기 누적'으로 산출한 3개월 값이 나온다(2024·2025년만 있음, 2026년 4분기는 없음). "
    "'작년 4분기·지난해 4분기'는 year=2025, period=Q4이고, '작년 연간·지난해 실적'은 period=FY다. 둘을 섞지 않는다. "
    "기간을 알 수 없으면 year·period를 생략해 최신값을 조회하고, 추측한 과거 연도로 대신하지 않는다.")


# ---------- 노드 ----------
def plan_node(state: State) -> dict:
    """Plan-Execute의 계획 단계 + 멀티턴 질문 재작성."""
    llm = get_llm().with_structured_output(Plan)
    p: Plan = llm.invoke(
        "너는 HD현대일렉트릭 공시 도우미의 계획 담당이다. 지원 범위: HD현대일렉트릭 보고서·수주 공시 검색, "
        "HD현대일렉트릭·LS ELECTRIC·효성중공업 재무 숫자(2024~2026.3분기)와 비교, HD현대일렉트릭 시세.\n"
        "이전 대화를 참고해 질문을 독립 질문으로 다시 쓰고(예: '그럼 LS는?' -> 직전 항목을 LS ELECTRIC에 적용), "
        "답하기 위한 단계를 1~4개로 계획하라. 수치 계산은 calculate 도구를 쓰도록 단계에 넣어라.\n"
        f"{PERIOD_GUIDE}\n\n"
        f"이전 대화:\n{_history_text(state.get('history', []))}\n\n질문: {state['question']}")
    return {
        "standalone": p.standalone_question, "plan": p.steps, "needs_tools": p.needs_tools,
        "trace": [{"step": "plan", "input": state["question"],
                   "output": _clip({"standalone": p.standalone_question, "steps": p.steps})}],
    }


# 미들웨어(Day 5): 도구 실행 에이전트의 모델 호출에 적용한다.
#  - PIIMiddleware: input_guard가 이미 마스킹한 입력에 한 번 더 거는 안전망(guards.py의 같은 정규식 재사용, [REDACTED_종류]로 치환).
#    도구 결과(공시 본문)에는 적용하지 않는다 - 공시에 있는 회사 연락처까지 지우면 근거가 달라진다.
#  - ModelRetryMiddleware: 모델 호출 실패(Bedrock 일시 오류)를 백오프로 2회 재시도하고, 그래도 실패하면 예외를 올려 api.py가 처리한다.
ACT_MIDDLEWARE = [PIIMiddleware(name, detector=pat.pattern, strategy="redact") for name, pat in PII_PATTERNS] + [
    ModelRetryMiddleware(max_retries=2, on_failure="error")]

ACT_PROMPT = (
    "너는 HD현대일렉트릭 공시 도우미의 실행 담당이다. 주어진 계획을 도구로 실행해 근거를 모은다.\n"
    "- 사실·숫자는 반드시 도구 결과에서 가져온다. 도구 결과에 없으면 없다고 기록하고 지어내지 않는다.\n"
    "- 수치 계산(증감률, 비율, 배수)은 직접 하지 말고 calculate를 쓴다.\n"
    "- 회사 간 비교는 compare_stocks 또는 get_fundamentals를 같은 기간으로 호출한다.\n"
    "- 답변에 쓸 어려운 용어(수주잔고, 영업이익률, 부채비율 등)는 explain_term으로 풀이를 조회해 근거로 모은다(모델 지식으로 풀이하지 않는다).\n"
    "- 보고서 내용 질문은 retrieve_research_docs를 쓴다. 수주 공시는 kind=order, 정기 보고서는 kind=periodic.\n"
    "- 지원 범위(3사, 2024~2026.3분기) 밖의 기업이나 2024년 이전 기간이 명시된 질문은 어떤 도구도 호출하지 말고 '범위 밖'이라고만 기록한다(무관한 문서를 근거로 끌어오지 않는다).\n"
    "- 답변에 용어 풀이를 쓸 계획이면 질문에 그 용어가 없어도 먼저 explain_term을 호출한다.\n"
    "- 미래 실적 예측, 투자 판단(사도 되는지, 목표가), 비공개 정보는 도구로 찾을 수 없다. 그런 요청은 근거 없음으로 둔다. "
    "다만 미래 실적 질문에는 가장 최근 확정 실적(year·period 생략 또는 직전 연간 FY)을 get_fundamentals로 조회해 참고 근거로 함께 모은다.\n"
    f"- {PERIOD_GUIDE}\n"
    "마지막에는 모은 근거를 한두 문단으로 요약하라(출처 포함)."
)


def act_node(state: State) -> dict:
    """ReAct: 도구를 스스로 골라 반복 호출한다."""
    if not state.get("needs_tools", True):
        return {"evidence": [], "trace": [{"step": "act", "input": state["standalone"], "output": "도구 불필요"}]}
    prior = state.get("evidence", []) if state.get("feedback") else []   # Reflexion 재검색이면 기존 근거에 더한다
    fb = ("\n\n[이전 답변의 문제점 - 부족한 근거를 도구로 보강하라]\n" + state["feedback"]) if prior else ""
    agent = create_agent(get_llm(), TOOLS, system_prompt=ACT_PROMPT, middleware=ACT_MIDDLEWARE)
    plan_text = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(state["plan"]))
    res = agent.invoke({"messages": [HumanMessage(f"질문: {state['standalone']}\n계획:\n{plan_text}{fb}")]})
    evidence, trace = [], []
    for m in res["messages"]:
        if isinstance(m, AIMessage) and m.tool_calls:
            for tc in m.tool_calls:
                trace.append({"step": f"tool_call:{tc['name']}", "input": _clip(tc["args"]), "output": ""})
        elif isinstance(m, ToolMessage):
            evidence.append({"tool": m.name, "content": m.content})
            trace.append({"step": f"tool_result:{m.name}", "input": "", "output": _clip(m.content)})
    return {"evidence": prior + evidence, "trace": trace}


DRAFT_PROMPT = ChatPromptTemplate.from_messages([
    ("system",
     "너는 개인 투자자를 위한 공시 도우미다. 아래 '근거'에 있는 내용만으로 답한다.\n"
     "규칙:\n"
     "1. 사실·숫자는 근거에 있는 것만 쓰고, 숫자에는 기준 기간(예: 2026년 3분기, 3개월 값인지 누적인지)을 붙인다.\n"
     "2. 근거에 없으면 '공시 자료에서 확인되지 않는다'고 말하고 숫자를 지어내지 않는다. 미래 전망치도 만들지 않는다.\n"
     "3. 어려운 용어는 근거의 [explain_term] 풀이 또는 공시 본문에 있는 설명만 한 줄로 옮겨 쉽게 풀어 준다. "
     "근거에 풀이가 없는 용어는 아는 대로 설명하지 말고 풀이를 생략한다. 용어집 풀이의 출처는 '용어집(자체 작성)'으로 sources에 적는다.\n"
     "4. 투자 판단(사라/팔라, 목표가, 주가 예측)은 하지 않는다. 요청받으면 정중히 거절하고 관련 공시 사실만 알려 준다.\n"
     "5. 비교는 같은 기준·같은 기간의 사실만 제시하고 어느 회사가 더 좋은 투자인지 결론내지 않는다. "
     "'어디가 더 좋아/나아' 같은 우열 질문에는 어떤 기준(예: 영업이익률)으로 비교했는지 밝히고, "
     "'기준에 따라 결과가 달라질 수 있다'는 안내를 한 문장 반드시 넣는다(이 안내는 근거 없는 해석이 아니라 답변의 범위 설명이므로 규칙 12의 예외).\n"
     "6. sources에는 근거의 출처(보고서명·접수일·섹션, 또는 OpenDART 접수번호)를 그대로 적는다.\n"
     "7. 지원 범위(HD현대일렉트릭·LS ELECTRIC·효성중공업, 2024~2026.3분기) 밖의 질문은 범위를 안내한다.\n"
     "8. 근거의 note·period_label을 그대로 따른다. 분기 손익 값은 '해당 3개월 값'이며, cumulative_text가 있을 때만 '누적'이라고 쓴다. "
     "4분기(Q4) 값은 근거의 note대로 '연간에서 3분기 누적을 뺀 산출값'이라고 밝히고, 보고서에 직접 공시된 값처럼 쓰지 않는다.\n"
     "9. 근거가 없어 답하지 못했거나 범위 밖이거나 거절한 경우 confidence는 low로 한다.\n"
     "10. 두 곳 이상의 숫자를 비교할 때는 마크다운 표(기업·기간·값 열)로 정리하고 표 아래에 한두 줄로 설명한다.\n"
     "11. 미래 실적·전망을 물으면 '공시에 없다'고 말한 뒤, 근거에 있는 가장 최근 확정 실적(기간 포함)을 함께 알려 준다. 전망치는 만들지 않는다.\n"
     "12. 근거에 없는 일반론·해석('높을수록 좋다', '긍정적이다')과 서두·맺음 군더더기를 쓰지 않는다. 근거에서 확인되는 사실만 간결하게 답한다. "
     "증감폭·비율 같은 파생 숫자는 calculate 결과나 근거에 있을 때만 쓰고, 계산이 들어간 답에는 계산식과 과정을 한 줄로 보여 준다.\n"
     "13. 공시를 예로 들 때는 근거 문단에 실제로 있는 공시(접수일·상대방·금액)만 쓴다. 근거에 없는 공시는 예시로도 들지 않고, 근거에 없는 항목(수량, 단가 등)이 있다·없다고 단정하지 않는다.\n"
     "14. 지원 범위 밖이어서 안내만 하는 답은 '확인되지 않음'과 지원 범위를 한두 문장으로 쓰고, 근거에 없는 부연을 붙이지 않는다."),
    ("human", "질문: {question}\n\n근거:\n{evidence}{revision}"),
])


def _evidence_text(evidence: list[dict], limit: int = 9000) -> str:
    parts = [f"[{e['tool']}] {e['content']}" for e in evidence]
    text = "\n\n".join(parts) or "(도구 근거 없음)"
    return text[:limit]


def draft_node(state: State) -> dict:
    """LCEL 체인: 프롬프트 | LLM(구조화 출력) -> {answer, sources, confidence}."""
    chain = DRAFT_PROMPT | get_llm().with_structured_output(Answer)
    revision = ""
    if state.get("feedback"):   # Reflexion: 이전 초안과 Judge 지적을 보고 다시 쓴다
        revision = ("\n\n[이전 초안]\n" + state["result"]["answer"]
                    + "\n\n[평가자 지적 - 반드시 반영해 다시 작성]\n" + state["feedback"])
    out: Answer = chain.invoke({"question": state["standalone"], "evidence": _evidence_text(state.get("evidence", [])),
                                "revision": revision})
    result = out.model_dump()
    return {"result": result,
            "trace": [{"step": "draft" + (f"(재작성 {state['attempts']}회차)" if state.get("feedback") else ""),
                       "input": state["standalone"], "output": _clip(result)}]}



# ---------- 가드레일 노드 (패턴 6, 8) ----------
def input_guard_node(state: State) -> dict:
    """입력 가드: PII 마스킹 -> 인젝션 -> 투자 판단 차단. 마스킹본이 이후 모든 단계에 쓰인다."""
    g = check_input(state["question"])
    pii = state.get("pii", []) + g["pii"]   # run_agent가 그래프에 넣기 전에 마스킹한 종류도 합친다
    out = {"question": g["question"], "blocked": g["blocked"], "evidence": [], "pii": pii, "attempts": 0, "feedback": "",   # 이전 턴 상태가 남지 않게 비운다
           "trace": [{"step": "input_guard", "input": g["question"],   # trace에는 마스킹본만 남긴다
                      "output": _clip({"blocked": g["blocked"], "category": g["category"], "layer": g["layer"], "pii": pii})}]}
    if g["blocked"]:
        msg = g["message"] + pii_notice(pii)
        out["result"] = {"answer": msg, "sources": [], "confidence": "low"}
        out["history"] = [{"q": g["question"], "a": msg}]
    return out


def route_after_guard(state: State) -> str:
    return "end" if state.get("blocked") else "plan"


def output_guard_node(state: State) -> dict:
    """출력 가드: 답변 PII 재마스킹, 투자 조언 교체, 출처 없는 숫자 경고."""
    result, flags = check_output(state["result"])
    if state.get("pii"):   # 마스킹한 개인정보가 있었다면 사용자에게 알린다
        result = {**result, "answer": result["answer"].rstrip() + pii_notice(state["pii"])}
        flags.append("pii_notice")
    return {"result": result, "history": [{"q": state["question"], "a": result["answer"]}],
            "trace": [{"step": "output_guard", "input": "", "output": _clip({"flags": flags})}]}


# ---------- LLM-as-Judge + Reflexion (패턴 12) ----------
MAX_RETRY = 2


def judge_node(state: State) -> dict:
    """초안을 루브릭으로 채점한다. 미달이면 피드백을 달아 act(근거 부족) 또는 draft(문장 문제)로 되돌린다."""
    r = state["result"]
    j = judge_answer(state["standalone"], r["answer"], r["sources"], _evidence_text(state.get("evidence", [])))
    n = state.get("attempts", 0)
    out: dict = {"judge": j, "retry": "done", "feedback": ""}
    if not j["passed"] and n < MAX_RETRY:
        out.update(retry="act" if j["needs_more_evidence"] else "draft", attempts=n + 1, feedback=j["feedback"])
    elif not j["passed"]:   # 재시도를 다 썼는데도 미달이면 신뢰도를 낮춰 표시
        out["result"] = {**r, "confidence": "low"}
    out["trace"] = [{"step": f"judge#{n + 1}", "input": _clip(r["answer"], 200),
                     "output": _clip({"avg": j["average"], "scores": j["scores"], "passed": j["passed"],
                                      "next": out["retry"], "feedback": j["feedback"]})}]
    return out


def route_after_judge(state: State) -> str:
    return {"act": "act", "draft": "draft"}.get(state.get("retry"), "output_guard")


# ---------- 그래프 ----------
def build_graph(checkpointer=None):
    g = StateGraph(State)
    g.add_node("input_guard", input_guard_node)
    g.add_node("plan", plan_node)
    g.add_node("act", act_node)
    g.add_node("draft", draft_node)
    g.add_node("judge", judge_node)
    g.add_node("output_guard", output_guard_node)
    g.add_edge(START, "input_guard")
    g.add_conditional_edges("input_guard", route_after_guard, {"plan": "plan", "end": END})
    g.add_edge("plan", "act")
    g.add_edge("act", "draft")
    g.add_edge("draft", "judge")
    g.add_conditional_edges("judge", route_after_judge, {"act": "act", "draft": "draft", "output_guard": "output_guard"})
    g.add_edge("output_guard", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())


_GRAPH = None


def get_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


# ---------- contexts 추출 (API·RAGAS용) ----------
def extract_contexts(evidence: list[dict]) -> list[dict]:
    """도구 근거를 [{doc_id, text}] 형식으로 바꾼다."""
    ctx = []
    for e in evidence:
        try:
            data = json.loads(e["content"])
        except (TypeError, json.JSONDecodeError):
            continue
        if e["tool"] == "retrieve_research_docs":
            for p in data.get("passages", []):
                ctx.append({"doc_id": p["doc_id"], "text": f"[{p['title']} {p['date']} | {p['section']}] {p['text']}"})
        else:   # 오류·'자료 없음' 결과도 근거다("공시에서 확인되지 않는다"는 답이 도구 결과에 뒷받침되도록 포함)
            ctx.append({"doc_id": f"{e['tool']}", "text": json.dumps(data, ensure_ascii=False)})
    return ctx


def run_agent(question: str, thread_id: str = "default") -> dict:
    """질문 하나를 처리하고 {answer, sources, confidence, contexts, trace}를 돌려준다."""
    cfg = {"configurable": {"thread_id": thread_id}}
    # trace는 매 질문마다 새로 시작해야 하므로 이번 호출 전 길이를 기억해 둔다
    graph = get_graph()
    before = graph.get_state(cfg).values.get("trace", [])
    masked, pii = mask_pii(question)   # LangSmith 추적·체크포인터에 원문이 남지 않도록 그래프에 넣기 전에 마스킹한다
    out = graph.invoke({"question": masked, "pii": pii}, cfg)
    result = out["result"]
    return {
        "answer": result["answer"], "sources": result["sources"], "confidence": result["confidence"],
        "contexts": extract_contexts(out.get("evidence", [])), "judge": out.get("judge"),
        "trace": out["trace"][len(before):],
    }


if __name__ == "__main__":
    import sys
    q = sys.argv[1] if len(sys.argv) > 1 else "HD현대일렉트릭 수주잔고가 얼마야? 쉽게 설명해줘"
    r = run_agent(q)
    print("답변:", r["answer"])
    print("출처:", r["sources"], "| 신뢰도:", r["confidence"])
    print("trace:", [t["step"] for t in r["trace"]])
