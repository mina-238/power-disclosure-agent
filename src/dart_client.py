"""dart_client.py - OpenDART 호출 공통 모듈 (키는 .env의 DART_API_KEY)"""
import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
BASE = "https://opendart.fss.or.kr/api"

# 대상 기업 (corp_code, 종목코드)
COMPANIES = {
    "HD현대일렉트릭": {"corp_code": "01205851", "stock_code": "267260"},
    "LS ELECTRIC": {"corp_code": "00105855", "stock_code": "010120"},
    "효성중공업": {"corp_code": "01316245", "stock_code": "298040"},
}


def _key() -> str:
    key = os.getenv("DART_API_KEY")
    if not key:
        raise RuntimeError("DART_API_KEY가 .env에 없습니다.")
    return key


def get_json(path: str, **params) -> dict:
    params["crtfc_key"] = _key()
    r = requests.get(f"{BASE}/{path}", params=params, timeout=60)
    r.raise_for_status()
    time.sleep(0.2)  # 호출 간격
    return r.json()


def get_bytes(path: str, **params) -> bytes:
    params["crtfc_key"] = _key()
    r = requests.get(f"{BASE}/{path}", params=params, timeout=120)
    r.raise_for_status()
    time.sleep(0.2)
    return r.content
