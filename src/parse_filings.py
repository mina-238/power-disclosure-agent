"""parse_filings.py - DART 원문(zip) -> 섹션 구조를 가진 텍스트 (data/processed/<doc_id>.json)

정기보고서(XML)는 SECTION-n/TITLE 구조를 살려 '섹션 경로'를 만들고,
수주 공시(HTML)는 표 행 단위 텍스트로 변환한다. 쪽 번호는 원문에 없으므로 섹션 경로를 출처 위치로 쓴다.
"""
import json
import re
import warnings
import zipfile

from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

from dart_client import ROOT

RAW = ROOT / "data" / "raw" / "filings"
OUT = ROOT / "data" / "processed"
OUT.mkdir(parents=True, exist_ok=True)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def table_lines(table: Tag) -> list[str]:
    lines = []
    for tr in table.find_all("tr"):
        cells = [clean(c.get_text(" ")) for c in tr.find_all(["td", "th", "te", "tu"])]
        cells = [c for c in cells if c]
        if cells:
            lines.append(" | ".join(cells))
    return lines


def walk_xml(node: Tag, path: list[str], blocks: list[dict]):
    for child in node.children:
        if not isinstance(child, Tag):
            continue
        name = child.name
        m = re.match(r"section-(\d)", name)
        if m:
            level = int(m.group(1))
            title = child.find("title", recursive=False)
            t = clean(title.get_text(" ")) if title else ""
            new_path = path[: level - 1] + [t]
            walk_xml(child, new_path, blocks)
        elif name == "title":
            continue
        elif name == "table":
            lines = table_lines(child)
            if lines:
                blocks.append({"path": path, "type": "table", "text": "\n".join(lines)})
        elif name == "p":
            if child.find("table"):
                walk_xml(child, path, blocks)
            else:
                t = clean(child.get_text(" "))
                if t:
                    blocks.append({"path": path, "type": "text", "text": t})
        else:
            walk_xml(child, path, blocks)


def parse_one(zip_path) -> list[dict]:
    z = zipfile.ZipFile(zip_path)
    main = [n for n in z.namelist() if n.count("_") == 0]  # 본문(<접수번호>.xml). 첨부(_00760 등)는 제외
    raw = z.read(main[0] if main else z.namelist()[0])
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("euc-kr", errors="replace")
    soup = BeautifulSoup(text, "html.parser")
    blocks: list[dict] = []
    if soup.find("document"):
        walk_xml(soup.find("body") or soup, [], blocks)
    else:  # HTML 공시(수주)
        for t in soup.find_all("table"):
            if t.find("table"):
                continue
            lines = table_lines(t)
            if lines:
                blocks.append({"path": ["공시 본문"], "type": "table", "text": "\n".join(lines)})
    return blocks


def main():
    index = json.loads((ROOT / "data" / "filings_index.json").read_text(encoding="utf-8"))
    for meta in index:
        blocks = parse_one(RAW / f"{meta['doc_id']}.zip")
        (OUT / f"{meta['doc_id']}.json").write_text(
            json.dumps({"meta": meta, "blocks": blocks}, ensure_ascii=False), encoding="utf-8")
        chars = sum(len(b["text"]) for b in blocks)
        print(meta["doc_id"], meta["title"][:20], "블록", len(blocks), "글자", chars)


if __name__ == "__main__":
    main()
