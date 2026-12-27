"""探索 Capital.com 模擬帳戶 API(只讀取,不下單)。

金鑰放在同資料夾的 .env:CAP_API_KEY、CAP_EMAIL、CAP_API_PASSWORD
執行:pip install requests python-dotenv && python capital_explore.py
"""
import json
import os
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

BASE = "https://demo-api-capital.backend-capital.com/api/v1"
OUT = Path("capital_api.json")  # 所有資料合併存這裡

# (JSON 欄位名稱, 路徑, 查詢參數)
ENDPOINTS = [
    ("server_time", "/time", None),
    ("session", "/session", None),
    ("accounts", "/accounts", None),
    ("preferences", "/accounts/preferences", None),          # 槓桿、避險模式
    ("market_categories", "/marketnavigation", None),
    ("search_gold", "/markets", {"searchTerm": "gold"}),
    ("search_silver", "/markets", {"searchTerm": "silver"}),
    ("gold_detail", "/markets/GOLD", None),                  # 交易規則、報價
    ("gold_5m", "/prices/GOLD", {"resolution": "MINUTE_5", "max": 20}),
    ("gold_1h", "/prices/GOLD", {"resolution": "HOUR", "max": 20}),
    ("gold_1d", "/prices/GOLD", {"resolution": "DAY", "max": 60}),
    ("gold_sentiment", "/clientsentiment/GOLD", None),
    ("positions", "/positions", None),
    ("working_orders", "/workingorders", None),
    ("activity", "/history/activity", None),
    ("transactions", "/history/transactions", None),
]


def login() -> requests.Session:
    missing = [k for k in ("CAP_API_KEY", "CAP_EMAIL", "CAP_API_PASSWORD")
               if not os.environ.get(k)]
    if missing:
        sys.exit(f".env 缺少欄位:{', '.join(missing)}")

    s = requests.Session()
    r = s.post(
        f"{BASE}/session",
        headers={"X-CAP-API-KEY": os.environ["CAP_API_KEY"]},
        json={
            "identifier": os.environ["CAP_EMAIL"],
            "password": os.environ["CAP_API_PASSWORD"],
        },
        timeout=10,
    )
    if not r.ok:
        sys.exit(f"登入失敗 {r.status_code}: {r.text}")
    s.headers.update({k: r.headers[k] for k in ("CST", "X-SECURITY-TOKEN")})
    return s


def describe(data, indent: int = 1, depth: int = 3) -> None:
    """印出 JSON 的欄位結構,不印出實際數值。"""
    pad = "  " * indent
    if isinstance(data, dict):
        for key, value in data.items():
            print(f"{pad}{key}: {type(value).__name__}")
            if depth > 1:
                describe(value, indent + 1, depth - 1)
    elif isinstance(data, list) and data:
        print(f"{pad}(共 {len(data)} 筆,顯示第 1 筆欄位)")
        describe(data[0], indent + 1, depth)


def main() -> None:
    s = login()
    result = {}

    for name, path, params in ENDPOINTS:
        print(f"\n=== {name}  GET {path} ===")
        try:
            r = s.get(BASE + path, params=params, timeout=15)
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            body = getattr(getattr(e, "response", None), "text", "")
            print(f"  失敗:{e} {body}")
            result[name] = {"error": str(e), "body": body}
            continue

        result[name] = data
        describe(data)
        time.sleep(0.2)  # 避免超過速率限制

    OUT.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n完整資料已存到 {OUT.resolve()}")


if __name__ == "__main__":
    main()