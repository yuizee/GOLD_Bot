"""模擬帳戶滑價測試:用最小數量開倉後立即平倉。
用法:python slippage_test.py BTCUSD 5
執行前先停掉 bot.py,且帳戶不能有持倉。
"""
import csv
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from capital import BASE, Capital

OUT = Path(__file__).with_name("logs") / "slippage.csv"


def quote(api, epic):
    m = api.get(f"/markets/{epic}")
    return m["snapshot"], m["dealingRules"]


def send(api, method, path, **body):
    """送出下單/平倉。失敗不重送,避免重複下單。回傳 (成交確認, 毫秒)。"""
    api.checked_account()                       # 每次送單前確認帳戶
    start = time.perf_counter()
    r = api.s.request(method, BASE + path, json=body or None, timeout=15)
    if not r.ok:
        raise RuntimeError(f"{method} {path} {r.status_code}: {r.text}")
    ref = r.json()["dealReference"]
    for _ in range(10):
        try:
            c = api.get(f"/confirms/{ref}")
            break
        except Exception:
            time.sleep(0.5)
    else:
        raise RuntimeError("拿不到成交確認")
    ms = (time.perf_counter() - start) * 1000
    if c.get("dealStatus") != "ACCEPTED":
        raise RuntimeError(f"被拒絕:{c.get('reason') or c.get('rejectReason')}")
    return c, ms


def record(row):
    OUT.parent.mkdir(exist_ok=True)
    new = not OUT.exists()
    with OUT.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def main(epic, rounds):
    api = Capital()
    api.checked_account()
    if api.get("/positions")["positions"]:
        sys.exit("帳戶有持倉,請先平掉")
    results = []
    for i in range(1, rounds + 1):
        snap, rules = quote(api, epic)
        if snap["marketStatus"] != "TRADEABLE":
            sys.exit(f"市場狀態 {snap['marketStatus']}")
        size = rules["minDealSize"]["value"]
        side, sign = ("BUY", 1) if i % 2 else ("SELL", -1)   # 多空輪流
        expected = snap["offer"] if sign == 1 else snap["bid"]
        spread = snap["offer"] - snap["bid"]
        pos_id = None
        try:
            c, ms = send(api, "POST", "/positions", epic=epic, direction=side,
                         size=size, stopDistance=round(expected * 0.01, 2))
            pos_id = c["affectedDeals"][0]["dealId"]
            log(epic, "OPEN", side, expected, c["level"], sign, spread, ms, results)

            snap, _ = quote(api, epic)
            expected = snap["bid"] if sign == 1 else snap["offer"]
            c, ms = send(api, "DELETE", f"/positions/{pos_id}")
            pos_id = None
            # 平倉方向相反,所以正負號反過來
            log(epic, "CLOSE", side, expected, c["level"], -sign,
                snap["offer"] - snap["bid"], ms, results)
        finally:
            left = api.get("/positions")["positions"]
            if pos_id or left:
                print("⚠️ 有持倉沒平掉,嘗試平倉")
                for p in left:
                    send(api, "DELETE", f"/positions/{p['position']['dealId']}")
        time.sleep(3)

    slips = [s for s, _ in results]
    print(f"\n平均滑價 {sum(slips)/len(slips):.4f},最差 {max(slips):.4f}(正值=對你不利)")
    print(f"平均回應時間 {sum(m for _, m in results)/len(results):.0f} ms")


def log(epic, action, side, expected, filled, sign, spread, ms, results):
    slip = (filled - expected) * sign
    results.append((slip, ms))
    record({"time": datetime.now(timezone.utc).isoformat(), "epic": epic,
            "action": action, "position_side": side, "expected": expected,
            "filled": filled, "slippage": round(slip, 5),
            "slippage_pct": round(slip / expected * 100, 5),
            "spread": round(spread, 5), "latency_ms": round(ms)})
    print(f"{action:5} {side:4} 預期 {expected} 成交 {filled} 滑價 {slip:+.4f} {ms:.0f}ms")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "BTCUSD",
         int(sys.argv[2]) if len(sys.argv) > 2 else 5)