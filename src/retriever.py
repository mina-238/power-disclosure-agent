"""retriever.py - RAG 검색 파이프라인 (패턴 3: 하이브리드 검색 + 쿼리 확장 + 리랭킹)

흐름: 질문 -> [쿼리 확장] 공시 용어로 바꾼 변형 질문 생성
      -> [하이브리드] 변형마다 BM25(형태소) + 벡터 검색 -> RRF로 결합
      -> [리랭킹] LLM이 후보를 질문과의 관련도로 다시 채점 -> 상위 k개
반환: contexts = [{doc_id, text, title, date, section, url, score}]  (API의 contexts 형식과 동일)

리랭킹은 2GB급 cross-encoder 모델 내려받기를 피하려고 Bedrock Claude로 채점한다.
"""
from __future__ import annotations

import json
import logging
import threading
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from dart_client import ROOT

log = logging.getLogger("uvicorn.error")   # 서버 로그와 같은 곳에 남는다

load_dotenv(ROOT.parent / ".env")
load_dotenv(ROOT / ".env")

COLLECTION = "hd_hyundai_electric"
CHROMA_DIR = ROOT / "chroma_db"
import os
# 기본은 us 추론 프로필. 같은 모델의 다른 프로필(global.…)이나 다른 모델로 바꿀 때는 환경변수 LLM_MODEL로 덮어쓴다
# (Bedrock의 일일 토큰 한도는 모델·프로필별이라, 한도에 걸리면 같은 모델의 global 프로필로 우회할 수 있다)
MODEL = os.getenv("LLM_MODEL", "us.anthropic.claude-sonnet-4-5-20250929-v1:0")
RRF_K = 60
_INIT = threading.RLock()   # 서버의 첫 동시 요청이 Chroma를 동시에 초기화하면 KeyError가 나서(15차 로그) 초기화를 직렬화한다


# ---------- 공용 리소스 ----------
@lru_cache(maxsize=1)
def get_llm():
    from langchain_aws import ChatBedrockConverse
    return ChatBedrockConverse(model=MODEL, region_name="us-east-1", temperature=0)


@lru_cache(maxsize=1)
def _db():
    from langchain_aws import BedrockEmbeddings
    from langchain_chroma import Chroma
    with _INIT:
        emb = BedrockEmbeddings(model_id="amazon.titan-embed-text-v2:0", region_name="us-east-1")
        return Chroma(collection_name=COLLECTION, embedding_function=emb, persist_directory=str(CHROMA_DIR))


@lru_cache(maxsize=1)
def _kiwi():
    from kiwipiepy import Kiwi
    return Kiwi()


def tokenize(text: str) -> list[str]:
    keep = {"NNG", "NNP", "NNB", "NR", "NP", "VV", "VA", "SL", "SN"}
    return [t.form for t in _kiwi().tokenize(text) if t.tag in keep]


@lru_cache(maxsize=1)
def _corpus():
    """BM25용 전체 청크. (ids, texts, metadatas, BM25 객체)"""
    from rank_bm25 import BM25Okapi
    with _INIT:
        got = _db()._collection.get(include=["documents", "metadatas"])
        ids, texts, metas = got["ids"], got["documents"], got["metadatas"]
        bm25 = BM25Okapi([tokenize(t) for t in texts])
        return ids, texts, metas, bm25


# ---------- 1) 쿼리 확장 ----------
class Expansion(BaseModel):
    queries: list[str] = Field(description="공시 보고서 용어로 바꾼 검색 질의 2개")


def expand_query(question: str) -> list[str]:
    """초보자 말투를 공시 용어로 바꾼 변형 질의를 만든다. 실패하면 원 질문만 쓴다."""
    try:
        llm = get_llm().with_structured_output(Expansion)
        out = llm.invoke(
            "다음은 개인 투자자가 한 질문입니다. HD현대일렉트릭의 사업보고서·분기보고서·단일판매공급계약 공시에서 "
            "답을 찾기 위한 검색 질의를 공시에서 쓰는 용어(예: 수주잔고, 매출 및 수주상황, 영업이익, "
            "단일판매ㆍ공급계약체결, 경영진단 및 분석의견)로 바꿔 서로 다른 관점으로 2개 만드세요. "
            "기업 이름은 포함하지 마세요.\n질문: " + question)
        return [q for q in out.queries if q.strip()][:2]
    except Exception as e:   # 검색은 원 질문으로 계속하되, 한도 초과 같은 원인을 로그로 남긴다
        log.warning("쿼리 확장 실패, 원 질문만 사용: %s", type(e).__name__)
        return []


# ---------- 2) 하이브리드 검색 ----------
def _passes(meta: dict, kind: str) -> bool:
    return kind == "all" or meta.get("kind") == kind


def hybrid_search(queries: list[str], kind: str = "all", per_query: int = 10) -> list[dict]:
    """BM25 + 벡터 결과를 Reciprocal Rank Fusion으로 합친다."""
    ids, texts, metas, bm25 = _corpus()
    index = {i: n for n, i in enumerate(ids)}
    fused: dict[str, float] = {}
    for q in queries:
        scores = bm25.get_scores(tokenize(q))
        order = [n for n in sorted(range(len(ids)), key=lambda n: -scores[n]) if _passes(metas[n], kind)]
        for rank, n in enumerate(order[:per_query]):
            fused[ids[n]] = fused.get(ids[n], 0.0) + 1.0 / (RRF_K + rank + 1)
        flt = None if kind == "all" else {"kind": kind}
        for rank, doc in enumerate(_db().similarity_search(q, k=per_query, filter=flt)):
            cid = doc.id if getattr(doc, "id", None) else None
            if cid is None:
                continue
            fused[cid] = fused.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
    top = sorted(fused.items(), key=lambda kv: -kv[1])
    out = []
    for cid, s in top:
        n = index[cid]
        out.append({"id": cid, "text": texts[n], "metadata": metas[n], "rrf": s})
    return out


# ---------- 3) 리랭킹 ----------
class RerankItem(BaseModel):
    index: int = Field(description="후보 번호([번호] 그대로)")
    score: int = Field(ge=0, le=10, description="0~10 관련도 점수")


class Rerank(BaseModel):
    items: list[RerankItem] = Field(description="모든 후보에 대해 번호와 점수")


def rerank(question: str, cands: list[dict], k: int) -> list[dict]:
    if not cands:
        return []
    body = "\n\n".join(f"[{i}] {c['text'][:600]}" for i, c in enumerate(cands))
    try:
        res = get_llm().with_structured_output(Rerank).invoke(
            "질문에 답하는 데 각 후보 문단이 얼마나 직접적인 근거가 되는지 0~10점으로 채점하세요. "
            "질문의 핵심 항목의 수치나 설명이 실제로 들어 있으면 높은 점수, 주제만 비슷하면 낮은 점수.\n"
            f"질문: {question}\n\n후보:\n{body}")
        by_index = {it.index: it.score for it in res.items}
        scores = [by_index.get(i, 0) for i in range(len(cands))]   # 번호로 매핑해 개수 불일치를 막는다
    except Exception as e:
        log.warning("리랭킹 실패, RRF 순서를 그대로 사용: %s", type(e).__name__)
        scores = [0] * len(cands)
    for c, s in zip(cands, scores):
        c["rerank"] = s
    return sorted(cands, key=lambda c: (-c["rerank"], -c["rrf"]))[:k]


# ---------- 공개 함수 ----------
def retrieve(question: str, kind: str = "all", k: int = 4, expand: bool = True,
             use_rerank: bool = True, pool: int = 12) -> dict:
    """검색 전체 파이프라인. trace에 쓸 중간 결과도 함께 돌려준다."""
    variants = expand_query(question) if expand else []
    queries = [question] + variants
    cands = hybrid_search(queries, kind=kind)[:pool]
    top = rerank(question, cands, k) if use_rerank else cands[:k]
    contexts = []
    for c in top:
        m = c["metadata"]
        contexts.append({
            "doc_id": m["doc_id"], "text": c["text"], "title": m["title"], "date": m["date"],
            "section": m["section"], "url": m["url"], "kind": m["kind"],
            "score": c.get("rerank", None),
        })
    return {"queries": queries, "contexts": contexts}


if __name__ == "__main__":
    import sys
    q = sys.argv[1] if len(sys.argv) > 1 else "HD현대일렉트릭 수주잔고가 얼마야?"
    r = retrieve(q)
    print("질의:", r["queries"])
    for c in r["contexts"]:
        print(f"  [{c['score']}] {c['title']} {c['date']} | {c['section'][:45]} | {c['text'][c['text'].find(chr(10)) + 1:][:70]!r}")
