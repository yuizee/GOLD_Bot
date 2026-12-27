"""模型 1:黃金日內動能。只算訊號,不下單。
測試某一天(不寫 log):python model1.py 2026-12-23
"""
import json
import math
import os
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from capital import Capital

NY = ZoneInfo("America/New_York")      # 自動處理夏令/冬令時間
# Railway 上把 DATA_DIR 指到 Volume;本機不設就用專案資料夾
DATA = Path(os.environ.get("DATA_DIR") or Path(__file__).parent)
LOG = DATA / "logs" / "model1.jsonl"
VERSION = "m1-v1"
RISK, STOP, TARGET, ALLOC, MA = 0.01, 0.005, 0.01, 0.10, 50


def mid(p):
    return (p["bid"] + p["ask"]) / 2


def bar_close(api, day: date, start: time):
    """紐約時間 start 開始的那根 5 分 K 收盤價;沒有資料回傳 None。"""
    t = datetime.combine(day, start, NY).astimezone(timezone.utc)
    f = "%Y-%m-%dT%H:%M:%S"
    try:
        data = api.get("/prices/GOLD", resolution="MINUTE_5", max=2,
                       **{"from": t.strftime(f),
                          "to": (t + timedelta(minutes=4)).strftime(f)})
    except requests.HTTPError as e:
        if e.response.status_code == 404:
            return None
        raise
    for p in data["prices"]:
        if p["snapshotTimeUTC"] == t.strftime(f):
            return mid(p["closePrice"])
    return None


def trend(api, day: date):
    """回傳 (前一根日 K 收盤, 50 日均線);排除週末短 K 和當天。"""
    bars = api.get("/prices/GOLD", resolution="DAY", max=100)["prices"]
    closes = []
    for b in bars:
        d = date.fromisoformat(b["snapshotTimeUTC"][:10])
        if d < day and d.weekday() < 5:
            closes.append(mid(b["closePrice"]))
    if len(closes) < MA:
        raise ValueError(f"日 K 不足 {MA} 根")
    return closes[-1], sum(closes[-MA:]) / MA


def compute(api, day: date) -> dict:
    out = {"model": VERSION, "date": str(day), "action": "SKIP", "reason": ""}
    now_px = bar_close(api, day, time(8, 45))          # 08:50 收盤
    prev_px = None
    for back in range(1, 6):                           # 往前找上一個交易日
        d = day - timedelta(days=back)
        if d.weekday() < 5:
            prev_px = bar_close(api, d, time(13, 25))  # 13:30 收盤
            if prev_px:
                break
    if now_px is None or prev_px is None:
        out["reason"] = "缺少訊號 K 線(休市或提早收盤)"
        return out

    last, ma = trend(api, day)
    momentum = now_px / prev_px - 1
    out.update(prev_close=round(prev_px, 2), signal_price=round(now_px, 2),
               momentum_pct=round(momentum * 100, 3),
               daily_close=round(last, 2), ma50=round(ma, 2))
    if momentum > 0 and last > ma:
        side = 1
    elif momentum < 0 and last < ma:
        side = -1
    else:
        out["reason"] = "動能與日線趨勢不一致"
        return out

    acc = api.checked_account()
    market = api.get("/markets/GOLD")
    snap, rules = market["snapshot"], market["dealingRules"]
    if snap["marketStatus"] != "TRADEABLE":
        out["reason"] = f"市場狀態 {snap['marketStatus']}"
        return out
    if api.get("/positions")["positions"]:
        out["reason"] = "已有持倉(一次只做一單)"
        return out

    entry = snap["offer"] if side == 1 else snap["bid"]
    leverage = api.get("/accounts/preferences")["leverages"]["COMMODITIES"]["current"]
    bal = acc["balance"]
    by_risk = bal["balance"] * RISK / (entry * STOP)
    by_margin = bal["available"] * ALLOC * leverage / entry
    step = rules["minSizeIncrement"]["value"]
    size = round(math.floor(min(by_risk, by_margin) / step) * step, 4)
    if size < rules["minDealSize"]["value"]:
        out["reason"] = "計算數量低於最小下單量"
        return out

    out.update(action="BUY" if side == 1 else "SELL", reason="訊號成立",
               entry=entry, spread=round(snap["offer"] - snap["bid"], 2),
               stop=round(entry * (1 - side * STOP), 2),
               target=round(entry * (1 + side * TARGET), 2),
               size=size, leverage=leverage,
               margin=round(size * entry / leverage, 2),
               risk_usd=round(size * entry * STOP, 2))
    return out


def write_log(event: str, data: dict):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    row = {"logged_at": datetime.now(timezone.utc).isoformat(),
           "event": event, **data}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    print(json.dumps(compute(Capital(), date.fromisoformat(sys.argv[1])),
                     ensure_ascii=False, indent=2))