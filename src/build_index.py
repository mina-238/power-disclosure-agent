"""build_index.py - 보고서·수주 공시를 청크로 나눠 chroma에 저장 (임베딩: Bedrock Titan v2)

청크 앞에 "[보고서명 | 섹션경로]"를 붙여 검색 정확도를 높이고, metadata에 출처를 남긴다.
실행: python src/build_index.py            (chroma_db가 있으면 재생성)
      python src/build_index.py --dry-run  (청크 수만 확인, 임베딩 호출 없음)
"""
import json
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv

from dart_client import ROOT

load_dotenv(ROOT.parent / ".env")   # AWS 키는 루트 .env에 있음
load_dotenv(ROOT / ".env")

PROCESSED = ROOT / "data" / "processed"
CHROMA_DIR = ROOT / "chroma_db"
COLLECTION = "hd_hyundai_electric"
CHUNK = 900          # 글자 수 기준
SKIP_PATH_WORDS = ("주석",)   # 재무제표 주석은 너무 방대해서 제외 (재무 숫자는 SQLite로 조회)


def split_text(text: str, size: int = CHUNK) -> list[str]:
    """줄 단위로 모아 size를 넘으면 자른다(표 행이 중간에 잘리지 않게)."""
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size * 1.5:       # 아주 긴 한 줄은 강제 분할
            out.append((cur + "\n" + line[:size]).strip())
            cur, line = "", line[size:]
        if len(cur) + len(line) + 1 > size and cur:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur.strip():
        out.append(cur)
    return out


def make_chunks() -> list[dict]:
    chunks = []
    for f in sorted(PROCESSED.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        meta = d["meta"]
        # 같은 섹션의 블록을 이어 붙인 뒤 분할
        grouped: dict[str, list[str]] = {}
        for b in d["blocks"]:
            section = " > ".join(b["path"]) if b["path"] else "본문"
            if any(w in section for w in SKIP_PATH_WORDS):
                continue
            grouped.setdefault(section, []).append(b["text"])
        for section, texts in grouped.items():
            for i, piece in enumerate(split_text("\n".join(texts))):
                if len(piece.strip()) < 30:
                    continue
                header = f"[{meta['title']} {meta['date']} | {section}]"
                chunks.append({
                    "id": f"{meta['doc_id']}-{len(chunks)}",
                    "text": f"{header}\n{piece}",
                    "metadata": {
                        "doc_id": meta["doc_id"], "title": meta["title"], "date": meta["date"],
                        "kind": meta["kind"], "section": section, "url": meta["url"],
                        "company": meta["company"],
                    },
                })
    return chunks


def main():
    chunks = make_chunks()
    by_doc: dict[str, int] = {}
    for c in chunks:
        by_doc[c["metadata"]["title"] + " " + c["metadata"]["date"]] = by_doc.get(
            c["metadata"]["title"] + " " + c["metadata"]["date"], 0) + 1
    print("총 청크:", len(chunks))
    for k, v in by_doc.items():
        print(" ", k, v)
    if "--dry-run" in sys.argv:
        return

    from langchain_aws import BedrockEmbeddings
    from langchain_chroma import Chroma

    emb = BedrockEmbeddings(model_id="amazon.titan-embed-text-v2:0", region_name="us-east-1")
    if CHROMA_DIR.exists():
        shutil.rmtree(CHROMA_DIR)
    texts = [c["text"][:8000] for c in chunks]
    with ThreadPoolExecutor(max_workers=8) as ex:
        vectors = list(ex.map(emb.embed_query, texts))
    db = Chroma(collection_name=COLLECTION, embedding_function=emb, persist_directory=str(CHROMA_DIR))
    for i in range(0, len(chunks), 200):
        part = chunks[i:i + 200]
        db._collection.add(
            ids=[c["id"] for c in part], documents=[c["text"] for c in part],
            embeddings=vectors[i:i + 200], metadatas=[c["metadata"] for c in part])
    print("저장 완료:", db._collection.count(), "청크 ->", CHROMA_DIR)


if __name__ == "__main__":
    main()
