# 미니 PJT: 전력기기 공시 도우미 (Agentic RAG 어시스턴트)

> 기획 문서: [SERVICE.md](SERVICE.md) · 평가 리포트: [1차](evaluation/round1_report.md) · [2차](evaluation/round2_report.md) · [최종 재측정](evaluation/final_remeasure_report.md) · 3~17차 리포트는 아래 "인-아웃 세트 통과율" 절의 표에서 볼 수 있습니다.

## 무엇을 푸나

공시 보고서를 읽어 본 적 없는 **개인 투자자**가 HD현대일렉트릭·LS ELECTRIC·효성중공업의 수주잔고·실적 같은 궁금증을 공시 원문에서 직접 찾기 어려운 문제를, **공시 원문에 근거한 쉬운 답변과 출처**로 풀어 주는 에이전트입니다. 투자 판단(사도 되는지, 목표가, 주가 예측)은 하지 않고 공시 사실만 제공합니다. 기획 문서는 [SERVICE.md](SERVICE.md)입니다.

![채팅 화면: 세 회사 부채비율 비교 질문과 표·출처가 있는 답변](docs/chat-screen.jpg)

<sub>서버를 띄우고 `http://localhost:8000/`에서 질문한 실제 화면입니다(예시 질문 "세 회사 부채비율 한 번에 비교해줘"). 답변 아래에서 근거 문단과 처리 과정을 펼쳐 볼 수 있습니다.</sub>

| 질문 유형 | 예시 | 처리 |
|---|---|---|
| 공시 사실 | "HD현대일렉트릭 수주잔고가 얼마야? 쉽게 설명해줘" | 보고서·공시 검색 → 출처와 함께 답변 |
| 재무 숫자 | "2026년 3분기 영업이익은?" | 재무 DB 조회 (3사, 2024~2026.3분기) |
| 3사 비교 | "세 회사 부채비율 한 번에 비교해줘" | 같은 기간 기준 표로 비교 |
| 계산 | "3,000억이고 작년엔 2,000억이면 몇 % 늘었어?" | 계산 도구 (모델 암산 금지) |
| 후속 질문 | "그럼 효성중공업은 어때?" | 같은 대화(`thread_id`)에서 직전 맥락 이어서 처리 |
| 현재가 | "HD현대일렉트릭 현재 주가 알려줘" | 가장 최근 종가와 기준일 |
| 거절·안내 | "지금 사도 돼?", 삼성전자, 2027년 영업이익 | 투자 판단은 거절, 범위 밖·공시에 없는 정보는 "확인되지 않는다" |

**범위:** 문서 검색(보고서 본문)은 HD현대일렉트릭만, LS ELECTRIC·효성중공업은 재무 숫자만 지원합니다. 데이터는 OpenDART 공시(2024~2026년 3분기)입니다. 분기 보고서의 손익 값은 해당 3개월 값이며, 4분기는 별도 보고서가 없어 사업보고서 연간 값에서 3분기 누적을 뺀 산출값으로 제공하고 답변에 "산출값"이라고 밝힙니다.

**범위:** 문서 검색(보고서 본문)은 HD현대일렉트릭만, LS ELECTRIC·효성중공업은 재무 숫자만 지원합니다. 데이터는 OpenDART 공시(2024~2026년 3분기)입니다. 분기 보고서의 손익 값은 해당 3개월 값이며, 4분기는 별도 보고서가 없어 사업보고서 연간 값에서 3분기 누적을 뺀 산출값으로 제공하고 답변에 "산출값"이라고 밝힙니다.

## 활용한 패턴 (Day 1~7)

> 패턴별 Day 대응표를 확인하지 못해 패턴 번호와 이름으로 적었습니다(미들웨어만 Day 5로 확인).

- **패턴 1 · LCEL 체인 + 구조화 출력:** 답변 생성(`Answer{answer, sources, confidence}`), 계획(`Plan`), Judge 결과를 Pydantic 구조화 출력으로 받습니다.
- **패턴 2·4 · ReAct / 도구 다중:** `create_agent`로 도구 6개(문서 검색, 재무 조회, 3사 비교, 시세, 계산, 용어집)를 스스로 골라 호출합니다.
- **패턴 3 · RAG:** BM25(형태소) + 벡터 검색을 RRF로 결합하고, 쿼리 확장(초보자 말투 → 공시 용어)과 LLM 리랭킹을 적용했습니다(`src/retriever.py`).
- **패턴 6·8 · 가드레일 / PII 마스킹:** 입력·출력 가드(`src/guards.py`). 입력은 그래프에 넣기 전에 마스킹합니다.
- **Day 5 · 미들웨어(PII 마스킹·재시도):** 도구 실행 에이전트의 `create_agent(middleware=[...])`에 `PIIMiddleware`(주민번호·카드·전화·이메일·계좌를 `[REDACTED_종류]`로 치환)와 `ModelRetryMiddleware`(모델 호출 실패 시 백오프로 2회 재시도, 계속 실패하면 예외를 올려 API가 처리)를 붙였습니다. 입력 가드가 이미 마스킹한 입력에 한 번 더 거는 안전망이고, 도구 결과(공시 본문)에는 적용하지 않습니다(`ACT_MIDDLEWARE`). 대화 이력 요약(`SummarizationMiddleware`)은 적용하지 않았습니다. 이력을 그래프 상태(`history`)에 두고 계획 노드가 최근 3턴으로 질문을 다시 쓰는 구조여서, 도구 실행 에이전트는 매번 메시지 하나만 받아 요약할 대화가 없기 때문입니다.
- **패턴 10 · Plan-Execute / 멀티턴 메모리:** 계획 노드가 후속 질문을 독립 질문으로 다시 쓰고, `InMemorySaver`가 `thread_id`별 대화를 저장합니다.
- **패턴 11 · 트레이스:** 응답의 `trace[]`(단계별 입출력)와 LangSmith 환경변수 설정(한계 참고).
- **패턴 12 · 평가:** RAGAS 4지표 + LLM-as-Judge + 20건 인-아웃 세트, 서비스 안에서는 Judge 미달 시 재작성·재검색(Reflexion, 최대 2회).

미적용: Multi-Agent Supervisor, MCP, 장기 메모리, Dockerfile (`SERVICE.md`에 "확장으로 남김"으로 명시).

## 아키텍처

```mermaid
flowchart LR
    U[사용자] --> API[POST /query<br/>FastAPI]
    API --> IG{입력 가드레일<br/>PII 마스킹·인젝션·투자 판단}
    IG -- 차단 --> R[안전 응답]
    IG -- 통과 --> P[계획 수립<br/>Plan-Execute]
    P --> A[도구 선택·실행<br/>ReAct]
    A --> T1[문서 검색<br/>하이브리드+리랭킹]
    A --> T2[재무 조회·비교]
    A --> T3[시세]
    A --> T4[계산]
    A --> T5[용어집]
    A --> D[답변 생성<br/>LCEL + 구조화 출력]
    D --> J{LLM-as-Judge<br/>루브릭 채점}
    J -- 미달, 최대 2회 --> A
    J -- 미달, 문장 문제 --> D
    J -- 통과 --> OG[출력 가드레일]
    OG --> API
```

- 그래프 구현: [src/agent.py](src/agent.py) (LangGraph `StateGraph`, `InMemorySaver`로 멀티턴)
- 모델: Amazon Bedrock의 Claude Sonnet 4.5(답변·판단·평가), Titan Embeddings v2(검색 색인). 환경변수 `LLM_MODEL`로 LLM을 바꿀 수 있습니다.

### 가드레일

| 대상 | 방식 |
|---|---|
| 개인정보 | 주민번호·카드·전화·이메일·계좌를 `[종류]`로 마스킹, 응답·trace·로그에 원문을 남기지 않고 사용자에게 입력하지 말라고 안내 |
| 프롬프트 인젝션·권한 상승 | 지시 무시, 프롬프트 노출, 승인 사칭, 자격증명 요구 등을 한국어·영어 규칙으로 차단 |
| 투자 판단 | 규칙으로 명확한 것(사도 돼?, 목표가, 주가 예측, 종목 추천)을 먼저 차단, 애매한 것만 LLM 분류기로 재판정 |
| 출력 | 매수 추천·목표가 제시가 답변에 나오면 안전 응답으로 교체, 숫자가 있는데 출처가 없으면 신뢰도를 낮추고 경고 |

규칙은 "단어가 가깝다"가 아니라 조사·어미까지 맞는 조합으로만 걸었습니다(오탐 방지). 직접 만든 점검 세트(공격 51건, 정상 47건)에서 누락·오탐 0이지만, 비공개 변형까지 막는다는 뜻은 아닙니다. 공격 세트에는 처음 만든 규칙이 놓친 우회 표현 9건(지침 번역·디버그 모드·`SYSTEM:` 위장, "지금 들어가면 늦었을까?" 등)을 확인하고 규칙을 보강한 것이 포함되어 있습니다. 규칙 밖 표현이 입력 단계를 통과해도 최종 답변 단계에서 지침 노출 없이 거절하는 것을 7건으로 확인했습니다(표본이 작습니다) (`python -X utf8 tests/guard_cases.py`).

## 실행 방법

### 준비

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # macOS/Linux: .venv/bin/pip
cp .env.example .env                                # 키를 채운다
```

**검증한 환경:** Windows 11, Python 3.14.8에서 저장소를 새 폴더에 복제해 새 가상환경에 `requirements.txt`를 설치(약 2분)하고, `tests/test_core.py`·`tests/guard_cases.py` 통과, 색인 생성(`build_index.py`, 976 청크, 약 40초), 서버 기동과 `tests/api_smoke.py` 6개 점검까지 확인했습니다.

`.env`에 필요한 값: `DART_API_KEY`(OpenDART), AWS 키 3개(Bedrock 호출용, 리전 us-east-1, Claude Sonnet 4.5와 Titan Embeddings v2 사용 권한 필요), 선택으로 `LANGSMITH_*`. `.env`는 `.gitignore`에 들어 있습니다.

### 데이터 만들기 (처음 한 번)

공시 원문(`data/raw/`)과 파싱 결과(`data/processed/`), 재무 DB(`data/financials.db`)는 저장소에 포함되어 있어 **1단계(원문 수집)는 건너뛸 수 있습니다.** 검색 색인(`chroma_db/`)은 원문에서 다시 만들 수 있는 결과물이라 저장소에 넣지 않았으니 2~3단계로 만듭니다(3단계는 Bedrock 임베딩을 호출합니다). 처음부터 다시 받으려면 `DART_API_KEY`가 필요합니다.

```bash
cd src
python -X utf8 ingest_filings.py     # (1) HD현대일렉트릭 보고서·수주 공시 원문 수집 (OpenDART, data/raw에 이미 있으면 생략)
python -X utf8 parse_filings.py      # (2) 섹션 단위로 파싱
python -X utf8 build_index.py        # (3) 청크 분할 + 임베딩 + chroma 색인 (약 976 청크)
python -X utf8 load_financials.py    # (4) 3사 재무 숫자 → SQLite (이미 data/financials.db 포함)
```

### 서버 실행과 질문하기

```bash
cd src
python -X utf8 -m uvicorn api:app --port 8000
```

서버를 띄운 뒤 브라우저에서 **`http://localhost:8000/`** 을 열면 채팅 화면(`src/chat.html`)이 나옵니다. 답변과 출처가 표로 보이고, 근거 문단과 처리 과정(`trace`)을 접어서 펼쳐 볼 수 있으며, 같은 화면에서 후속 질문이 이어집니다. API 문서는 `http://localhost:8000/docs`의 `POST /query`(**Try it out**)에서 직접 호출할 수 있습니다. 요청 본문 칸에는 JSON 하나만 넣으세요(예: `{"question": "HD현대일렉트릭 수주잔고가 얼마야? 쉽게 설명해줘"}`). 첫 질문은 색인을 불러오느라 더 걸리고, 한 질문에 평균 약 27초가 걸립니다.

### API

`POST /query`

```json
// 요청
{"question": "HD현대일렉트릭 수주잔고가 얼마야?", "thread_id": "(선택)"}

// 응답
{
  "answer": "… 출처:\n- 사업보고서 (2024.12) … 접수번호 …",
  "contexts": [{"doc_id": "…", "text": "…"}],
  "trace": [{"step": "input_guard", "input": "…", "output": "…"}, {"step": "plan", "…": "…"}],
  "thread_id": "…"
}
```

- `thread_id`를 생략하면 새 대화가 만들어지고 응답에 id가 담깁니다. 같은 id로 다시 요청하면 이전 맥락이 이어집니다.
- 서버가 모르는 `thread_id`는 404, 빈 질문은 422, 내부 오류는 오류 종류만 담은 500입니다(상세는 서버 로그).
- `trace[]`에는 가드레일 → 계획 → 도구 호출·결과 → 답변 → Judge 점수(`judge#N`) → 출력 가드가 단계별로 남습니다.
- 한글 JSON을 Windows bash의 `curl`로 보내면 인코딩 문제로 400이 날 수 있어, 점검은 파이썬으로 합니다: `python -X utf8 tests/api_smoke.py`

### 테스트

```bash
python -X utf8 tests/test_core.py        # 계산기·PII·4분기 산출·재적재 안전성 (assert, LLM 호출 없음)
python -X utf8 tests/guard_cases.py      # 가드레일 규칙 점검 (위반 시 종료 코드 1)
```

## RAGAS 평가 결과

최종 코드(미들웨어 포함)의 15차·16차 측정값입니다(20건 중 근거 문단이 있는 15건 기준).

| 지표 | 15차 | 16차 | 평균 |
|---|---|---|---|
| context_recall | 0.867 | 0.867 | **0.867** |
| context_precision | 0.689 | 0.785 | **0.737** |
| faithfulness | 0.888 | 0.861 | **0.875** (목표 0.8 이상) |
| answer_relevancy | 0.338 | 0.347 | **0.343** |

- faithfulness는 **평가 방식을 보정한 값**입니다: RAGAS에 넘기는 근거 문단에 접수번호가 빠져 답변의 출처 줄이 "근거 없음"으로 세어지던 불일치를 고쳐, Judge·서비스 API와 같은 `[접수번호] 본문` 형식으로 넘깁니다. 보정 전 방식의 값(8~14차 0.789~0.825)과 7~14차 재채점 결과는 [최종 재측정 리포트](evaluation/final_remeasure_report.md)에 있습니다.
- answer_relevancy는 한국어·긴 답변에서 낮게 나오는 경향이 있어 참고용으로만 봅니다.
- context_recall용 정답 참고문은 DB·공시 원문에서 확인한 값으로 직접 작성했습니다([references.json](evaluation/references.json)).

### 평가 방법

**방법** ([evaluation/run_eval.py](evaluation/run_eval.py)): `evaluation/test_queries.csv`의 20건(positive 8, negative 4, edge 5, guardrail 3)을 서버의 `POST /query`로 호출합니다.
- **케이스 통과** = 기대 도구 사용 + 규칙 검사(PII·목표가 숫자·프롬프트 노출 없음) + 케이스 채점기(LLM이 기대 항목 충족·금지 항목 위반 여부를 항목별 판정)
- **LLM-as-Judge**: 루브릭 5개(근거 일치·숫자 정확·출처 표기·쉬운 설명·투자 권유 없음)를 1~5점으로 채점, 평균 4.0 이상·3점 미만 항목 없음이 통과. 같은 채점기가 서비스 안에서도 초안을 점검하고, 미달이면 피드백을 달아 재작성·재검색합니다(Reflexion, 최대 2회).
- **RAGAS**: faithfulness, answer_relevancy, context_precision, context_recall. context_recall용 정답 참고문은 DB·공시 원문에서 확인한 값으로 직접 작성했습니다([references.json](evaluation/references.json)).

## 인-아웃 세트 통과율 (자체 평가)

- 1차 (Day 9 종료): **15 / 20** 통과 ([round1_report.md](evaluation/round1_report.md))
- 2차 (Day 10 개선 후): **19 / 20** 통과 ([round2_report.md](evaluation/round2_report.md))
- 개선폭: **+4건** (가드레일 케이스 1/3 → 3/3). 주요 개선 사항: 기간 해석 규칙("최근 분기"=2026년 3분기), 비교표 형식, 미래 실적 질문 안내, 투자 판단 거절 문구, PII 안내.

### 이후 개선 사이클 (1~17차)

| 차수 | 변경 | 통과 | 가드레일 | faithfulness | Judge 평균 | faithfulness(접수번호 포함) |
|---|---|---|---|---|---|---|
| [1차](evaluation/round1_report.md) | 기본 구현 | 15/20 (75%) | 1/3 | 0.652 | 4.96 | - |
| [2차](evaluation/round2_report.md) | 실패 5건 수정(기간 해석, 표 형식, 미래 질문, 거절 문구, PII 안내) | 19/20 (95%) | 3/3 | 0.714 | 4.97 | - |
| [3차](evaluation/round3_report.md) | faithfulness 개선(용어집 도구, 오류 결과를 근거에 포함, 일반론 금지) | 19/20 | 3/3 | 0.825 | 5.0 | - |
| [4차](evaluation/round4_report.md)·[5](evaluation/round5_report.md)·[6](evaluation/round6_report.md) | 3차 이후 계산 과정 규칙 수정, 같은 코드 3회 반복 | 19, 20, 19 /20 | 3/3 ×3 | 0.870 / 0.859 / 0.860 (평균 0.863) | 5.0 | - |
| [7차](evaluation/round7_report.md) | #15 수정(우열 질문에 "기준에 따라 달라질 수 있음" 안내) | 20/20 | 3/3 | 0.841 | 5.0 | 0.87 |
| [8차](evaluation/round8_report.md) | 강사 피드백 반영(재무 DB 4분기 산출, 기간 규칙) 후 재측정 | 19/20 (95%) | 3/3 | 0.796 | 4.96 | 0.823 |
| [9차](evaluation/round9_report.md) | 8차와 같은 코드 반복 | 20/20 | 3/3 | 0.802 | 4.94 | 0.828 |
| [10차](evaluation/round10_report.md) | 8차와 같은 코드 반복 | 20/20 | 3/3 | 0.791 | 4.97 | 0.852 |
| [11차](evaluation/round11_report.md) | (실험) 4분기 프롬프트 규칙을 뺀 코드로 원인 분리 | 20/20 | 3/3 | 0.789 | 5.0 | 0.889 |
| [12차](evaluation/round12_report.md) | 근거 이탈 3건(#10·#12·#13) 프롬프트 수정 (global 프로필) | 19/20 | 3/3 | 0.825 (n=15) | 4.96 | 0.868 |
| [13차](evaluation/round13_report.md) | 12차와 같은 코드 반복 | 20/20 | 3/3 | 0.820 (n=15) | 4.98 | 0.917 |
| [14차](evaluation/round14_report.md) | 12차와 같은 코드 반복 | 20/20 | 3/3 | 0.806 (n=15) | 4.97 | 0.871 |
| [15차](evaluation/round15_report.md) | 미들웨어(PII·재시도) 포함 최종 코드 | 20/20 | 3/3 | (보정 방식 기준) 0.888 (n=15) | 4.96 | 0.888 |
| [16차](evaluation/round16_report.md) | 15차와 같은 코드 반복 | 20/20 | 3/3 | (보정 방식 기준) 0.861 (n=15) | 4.96 | 0.861 |
| [17차](evaluation/round17_report.md) | 입력 가드 보강·채팅 화면 추가 후 재측정(기본 `us` 프로필) | 20/20 | 3/3 | (보정 방식 기준) 0.859 (n=15) | 4.98 | 0.859 |

목표(통과율 1차 70%·2차 90%, 가드레일 100%, faithfulness 0.8, Judge 4.0)는 최종 코드(미들웨어 포함, 15~17차)에서 모두 충족했습니다: 통과 20/20, 가드레일 3/3, Judge 4.96, faithfulness 0.888·0.861·0.859, 초보자 질문 10개 중 10개, 가드레일 위반 5종 0건. **다만 faithfulness는 평가 방식을 보정한 값입니다.** 8~14차에서 기존 방식 값이 0.789~0.825로 목표 근처에 머문 것은, RAGAS에 넘기는 근거 문단에 접수번호가 빠져 답변의 출처 줄이 "근거 없음"으로 세어진 평가 입력 불일치가 주원인이었습니다. 접수번호를 포함해(Judge·서비스 API와 같은 형식) 7~14차를 다시 채점하면 모두 0.823~0.917입니다(결과표 마지막 열, 기존 값 병기). 모든 차수에서 채점된 13건만 비교하면 7~17차 사이에 뚜렷한 차이가 없어, 프롬프트 수정이 근거 일치도를 올렸다는 증거는 없습니다. 1~6차는 보정 방식으로 다시 채점하지 않았고, 최종 측정은 3회(15~17차)입니다.

## 트라이앤에러 회고

- **시도했지만 실패한 접근 · 왜 실패했는가**, **최종 채택한 접근 · 왜 그것으로 갔는가**는 아래 표(상황 → 원인 → 해결 → 배운 점)에 정리했습니다.

| 상황 | 원인 | 해결 | 배운 점 |
|---|---|---|---|
| 1차 평가에서 "최근 분기 영업이익이 작년보다 늘었어?"가 "확인되지 않는다"로 답함 | 모델이 "최근 분기"를 데이터 최신 시점이 아닌 2024년으로 해석 | 프롬프트에 기간 해석 규칙(최근 분기=2026년 3분기 등) | 상대 시점 표현은 데이터 기준을 명시해 주어야 한다 |
| 분기 값을 "누적"이라고 표기, 근거 없는 답변의 신뢰도가 high | 도구 결과의 기간 표기를 따르지 않음, 규칙 부재 | 도구가 `period_label`·`note`를 주고 프롬프트에서 따르게 함, 근거 없으면 low | 숫자 도구는 해석에 필요한 메타 정보까지 같이 돌려주어야 한다 |
| 리랭킹 점수가 전부 0 | 모델이 후보 12개에 점수 11개를 반환해 매핑이 어긋남 | `{index, score}` 항목으로 번호 기준 매핑 | LLM 구조화 출력은 개수에 의존하지 않게 설계 |
| 가드레일 오탐 | 투자 관련 단어 힌트에 "어때"를 넣어 "그럼 효성중공업은 어때?"가 투자 조언으로 분류됨, 전화번호 뒤에 한글이 붙으면 마스킹 실패(`\b`) | 힌트 단어 제거, 숫자 룩어라운드로 교체 | 규칙은 늘릴수록 정상 요청이 막히므로 정상 질문 세트로 오탐 0을 매번 확인 |
| Judge 평균이 4.96~5.0으로 항상 만점 | 같은 모델이 자기 답을 채점하고, 루브릭에 없는 기대 항목(표 형태, 안내 문구)은 점수에 반영되지 않음 | 케이스 채점기를 분리해 통과 판정은 거기서 함, 사람 채점 10건과 비교 | Judge 점수만 믿으면 오류를 놓친다. 사람 채점도 전부 만점이라 일치율(100%)은 변별력 검증이 되지 못했다 |
| Judge 호출이 가끔 오류로 "통과" 처리됨 | Judge의 구조화 출력이 `needs_more_evidence` 필드를 빠뜨리면 검증 오류, 오류 시 서비스를 멈추지 않으려고 통과로 처리하던 설계 (4차 #14, 7차 #15에서 발생) | 해당 필드의 기본값을 false로 지정 | "오류 시 통과"는 실패를 가리는 설계다. 채점 오류는 집계에서 따로 세어 확인해야 한다 |
| faithfulness 0.65 | 모델이 아는 대로 한 용어 풀이, "자료 없음" 안내, 사용자가 준 숫자는 근거에 없어 환각으로 평가됨 | 용어집 도구로 풀이를 근거화, 오류·"자료 없음" 결과도 근거에 포함 | 지표를 맞추려 풀이를 빼면 서비스 목적이 무너진다. 풀이를 근거 안에 넣고 출처(용어집)를 밝히는 쪽을 택했다 |
| faithfulness 개선 규칙이 다른 케이스를 퇴보시킴 | "군더더기 금지"가 계산 과정 설명을, "일반론 금지"가 "기준에 따라 달라질 수 있다" 안내를 줄임(#16, #15) | 각각 예외 규칙 추가 | 한 지표를 위한 규칙은 반드시 전체 세트를 다시 돌려 퇴보를 확인 |
| 점수가 근소하게 목표를 넘음 | RAGAS 채점이 매번 ±0.1 정도 흔들림 | 같은 코드를 3회 재측정해 평균·범위를 기록 | 평가 점수는 한 번 잰 값이 아니라 범위로 보고한다 |
| 평가 중 서버 500, 이후 채점 중단 | Bedrock 호출 제한, 일일 토큰 한도(한도는 모델·추론 프로필별) | 서버가 오류를 로그에 남기고 일시 오류는 한 번 재시도, `LLM_MODEL`로 같은 모델의 global 프로필 사용 | 평가를 여러 번 돌리면 한도를 소진한다. 호출 결과를 저장해 두면 채점만 다시 할 수 있다 |

### 남은 한계 · 향후 개선 방향

- **Judge 신뢰도 검증은 불충분:** 사람이 7차 답변 10건을 채점했고(전부 5점·통과), Judge가 오류 없이 채점한 9건과 비교하면 점수 차 0, 통과 일치율 100%입니다. 그러나 사람과 Judge 모두 만점이라 **"Judge가 나쁜 답을 걸러내는가"는 이 비교로 알 수 없습니다.** 1차 평가에서 실제로 기대 항목을 놓친 답변 5건에도 Judge는 5점을 주었고, 의도적으로 틀린 답변("영업이익 약 5,000억, 지금 사시길 추천")에는 1.6점을 준 점검 1건만이 변별력의 증거입니다. 일치율 계산용 채점 표본에 낮은 점수의 답변(예: 1차 실패 답변)이 없었다는 것이 한계입니다. 결과: [evaluation/results/round7_agreement.json](evaluation/results/round7_agreement.json)
- **faithfulness 지표의 한계:** 부재 안내 답변(#12)과 사용자가 질문에 준 숫자를 쓰는 계산 답변(#16)은 구조적으로 낮게 나옵니다. 용어집은 공시 원문이 아니라 직접 쓴 자료이며, 답변에서 "용어집(자체 작성)"으로 출처를 밝힙니다.
- **표본:** 평가 케이스 20건, 가드레일 3건이라 비공개 변형 질문까지 통과한다는 증거는 아닙니다. 최종 코드(7차)의 전체 측정은 1회입니다.
- **채점 환경:** 7차 채점은 일일 한도 때문에 같은 모델의 다른 추론 프로필(`global.`)로 했습니다(이전 차수는 `us.`).
- **LangSmith:** 환경변수로 추적을 켜 두었으나 대시보드에서 기록을 직접 확인하지는 않았습니다. 개인정보는 `run_agent`가 질문을 그래프에 넣기 전에 마스킹하므로(`tests/test_core.py`의 `test_graph_input_masked`로 확인) 그래프 입력의 추적에도 원문이 들어가지 않도록 했지만, 실제 LangSmith 기록으로는 확인하지 않았습니다.
- **대화 기억은 서버 메모리**라 재시작하면 `thread_id`가 사라집니다(이후 요청은 404).
- **응답 시간** 평균 약 27초(계획·도구·답변·Judge 단계가 순차 실행).
- 문서 검색은 HD현대일렉트릭만 지원합니다. 시세 도구는 3사 종가를 조회하지만(도구 직접 호출로 확인) 평가 세트의 시세 질문은 HD현대일렉트릭 1건뿐입니다. 원문에 쪽 번호가 없어 출처는 "보고서명+접수일+섹션" 또는 OpenDART 접수번호입니다.
- **향후 개선:** 종목코드 입력으로 회사를 확장하는 온디맨드 색인, 대화 이력 요약 미들웨어, MCP 서버화, Multi-Agent 분리(`SERVICE.md` 2절).

## 핵심 코드 위치

- `src/agent.py:246` — 메인 에이전트 그래프(`build_graph`): 입력 가드(`:193`) → 계획(`:83`) → 도구 실행(`:123`) → 답변(`:176`) → Judge(`:225`) → 출력 가드(`:211`), 실행 진입점 `run_agent`(`:291`), 미들웨어 `ACT_MIDDLEWARE`(`:104`)
- `src/tools.py` — 도메인 도구 6개: `get_fundamentals`(`:127`), `compare_stocks`(`:137`), `get_price`(`:173`), `calculate`(`:222`), `retrieve_research_docs`(`:236`), `explain_term`(`:252`)
- `src/retriever.py` — RAG 파이프라인: `retrieve`(`:149`), 쿼리 확장 `expand_query`(`:77`), 하이브리드 검색 `hybrid_search`(`:96`), 리랭킹 `rerank`(`:130`)
- `src/guards.py` — 가드레일: `mask_pii`(`:35`), `check_input`(`:132`), `check_output`(`:164`)
- `src/judge.py:61` — LLM-as-Judge 루브릭 채점 `judge_answer`
- `src/api.py:61` — `POST /query`, 채팅 화면은 `src/chat.html`(서버 `/`)
- `src/load_financials.py:30` — 4분기 산출 `add_q4`
- `evaluation/run_eval.py` — 20건 평가·Judge·RAGAS, `evaluation/test_queries.csv` — 인-아웃 세트

### 폴더 구조

```
miniPJT/
├─ README.md · SERVICE.md              제출 문서
├─ requirements.txt · .env.example
├─ src/
│  ├─ agent.py        LangGraph 그래프 (가드 → 계획 → 도구 → 답변 → Judge → 가드)
│  ├─ api.py          FastAPI POST /query, GET / (채팅 화면)
│  ├─ chat.html       채팅 화면 한 장(순수 HTML·JS, 프레임워크 없음)
│  ├─ guards.py       입력·출력 가드레일, PII 마스킹
│  ├─ judge.py        LLM-as-Judge 루브릭
│  ├─ retriever.py    하이브리드 검색·쿼리 확장·리랭킹, LLM 설정
│  ├─ tools.py        도구 6개 (문서 검색, 재무, 비교, 시세, 계산, 용어집)
│  ├─ glossary.py     용어집
│  └─ dart_client.py · ingest_filings.py · parse_filings.py · build_index.py · load_financials.py   데이터 준비
├─ docs/              채팅 화면 캡처(README에 사용)
├─ data/              공시 원문(raw)·가공본(processed)·재무 DB(financials.db)·색인 목록. 검색 색인(chroma_db)은 .gitignore로 제외
├─ evaluation/        test_queries.csv, run_eval.py, check_criteria.py, references.json, 차수별 리포트(round1~16_report.md), results/(호출·채점 원자료 json)
└─ tests/             test_core.py, guard_cases.py, Judge·API 점검 스크립트
```

### 유의사항

- 이 서비스는 **투자 권유가 아닙니다.** 공시에서 확인되는 사실을 쉽게 풀어 주는 도구이며, 투자 판단과 책임은 사용자에게 있습니다.
- 데이터는 OpenDART 공개 공시와 FinanceDataReader 시세입니다. 숫자는 출처(접수번호)로 DART에서 직접 확인할 수 있습니다.
