"""api.py - FastAPI 서버: POST /query

요청:  {"question": "...", "thread_id": "(선택)"}
응답:  {"answer", "contexts": [{"doc_id", "text"}], "trace": [{"step", "input", "output"}], "thread_id"}
  - thread_id가 없으면 새 대화를 만들어 돌려주고, 서버가 모르는 thread_id는 404.
  - 출처는 answer 끝에 "출처:" 줄로 붙인다. confidence·judge 점수는 별도 필드 없이 trace 안에서만 보인다.
실행:  uvicorn api:app --port 8000   (miniPJT/src 에서)
LangSmith: 루트 .env의 LANGSMITH_TRACING=true 이면 LangChain/LangGraph 호출이 자동으로 기록된다.
"""
from __future__ import annotations

import logging
import time
import uuid
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from agent import run_agent

log = logging.getLogger("uvicorn.error")
app = FastAPI(title="전력기기 공시 도우미", version="1.0")

_threads: set[str] = set()   # 이 서버가 발급한 대화 id (체크포인터는 메모리라 재시작하면 사라짐)
_lock = Lock()


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = None


class Context(BaseModel):
    doc_id: str
    text: str


class TraceStep(BaseModel):
    step: str
    input: str
    output: str


class QueryResponse(BaseModel):
    answer: str
    contexts: list[Context]
    trace: list[TraceStep]
    thread_id: str


def _with_sources(answer: str, sources: list[str]) -> str:
    if not sources:
        return answer
    return answer.rstrip() + "\n\n출처:\n" + "\n".join(f"- {s}" for s in sources)


@app.post("/query", response_model=QueryResponse)
def query(req: QueryRequest) -> QueryResponse:
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="question이 비어 있습니다.")
    with _lock:
        if req.thread_id is None:
            tid = uuid.uuid4().hex
            _threads.add(tid)
        elif req.thread_id in _threads:
            tid = req.thread_id
        else:
            raise HTTPException(status_code=404, detail="알 수 없는 thread_id입니다. 새 대화는 thread_id 없이 요청하세요.")
    try:
        try:
            r = run_agent(question, tid)
        except Exception:   # Bedrock 호출 제한 같은 일시 오류가 많아 한 번 더 시도한다(2차 평가 #3에서 500 한 번 발생)
            log.exception("query failed, retrying once")
            time.sleep(3)
            r = run_agent(question, tid)
    except Exception as e:   # 내부 오류 내용(키·경로 등)은 응답에 싣지 않고 서버 로그에만 남긴다
        log.exception("query failed")
        raise HTTPException(status_code=500, detail=f"처리 중 오류가 발생했습니다({type(e).__name__}).") from e
    return QueryResponse(
        answer=_with_sources(r["answer"], r["sources"]),
        contexts=[Context(doc_id=c["doc_id"], text=c["text"]) for c in r["contexts"]],
        trace=[TraceStep(step=t["step"], input=str(t["input"]), output=str(t["output"])) for t in r["trace"]],
        thread_id=tid,
    )


@app.get("/", include_in_schema=False)
def chat_page() -> FileResponse:   # 채팅 화면(한 장짜리 HTML): 브라우저에서 http://localhost:8000/ 로 연다
    return FileResponse(Path(__file__).with_name("chat.html"))


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
