"""模型 1 模擬下單與出場規則。只管理模型自己開的單。"""
from datetime import date, datetime, time, timedelta, timezone

import model1
from slippage_test import send

# 利率決議日(Fed 2026-11-12 公布版本;2028 年起要更新)
FOMC = {"2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
        "2027-07-28", "2027-09-15", "2027-11-17"}
FMT = "%Y-%m-%dT%H:%M:%S"


def gold_positions(api):
    return [p["position"] for p in api.get("/positions")["positions"]
            if p["market"]["epic"] == "GOLD"]


def block_reason(api, state):
    """不可開新倉的原因;可以開回傳 None。"""
    if state["paused"]:
        return "已暫停(/resume 恢復)"
    today = datetime.now(model1.NY)
    if str(today.date()) in FOMC:
        return "FOMC 利率決議日"
    if not time(13, 0) <= today.time() < time(13, 5):
        return "超過進場時間,不追單"
    bal = api.checked_account()["balance"]["balance"]
    state["peak"] = max(state.get("peak") or bal, bal)
    if (state["peak"] - bal) / state["peak"] > 0.10:
        state["paused"] = True
        return "回撤超過 10%,已暫停"
    trades = state["trades"]
    if len(trades) >= 100 and sum(trades) <= 0:
        state["paused"] = True
        return "滿 100 筆且期望值不為正,已暫停"
    return None


def log_fill(kind, side_sign, expected, filled, ms):
    model1.write_log("FILL", {"kind": kind, "expected": expected,
                              "filled": filled, "latency_ms": round(ms),
                              "slippage": round((filled - expected) * side_sign, 4)})


def open_trade(api, state, s):
    sign = 1 if s["action"] == "BUY" else -1
    snap = api.get("/markets/GOLD")["snapshot"]
    expected = snap["offer"] if sign == 1 else snap["bid"]
    try:
        c, ms = send(api, "POST", "/positions", epic="GOLD",
                     direction=s["action"], size=s["size"],
                     stopDistance=round(expected * model1.STOP, 2),
                     profitDistance=round(expected * model1.TARGET, 2))
        pid = c["affectedDeals"][0]["dealId"]
        log_fill("OPEN", sign, expected, c["level"], ms)
    except Exception as e:
        # 結果不明時不重送,改查持倉(下單前已確認沒有持倉)
        found = gold_positions(api)
        model1.write_log("ERROR", {"error": f"下單:{e}"})
        if not found:
            raise
        pid = found[0]["dealId"]
    state["model_pos"] = {"id": pid, "side": sign,
                          "date": str(datetime.now(model1.NY).date())}
    pos = next((p for p in gold_positions(api) if p["dealId"] == pid), None)
    if pos and not (pos.get("stopLevel") and pos.get("profitLevel")):
        close_trade(api, state, pid, "NO_STOP")


def close_trade(api, state, pid, why):
    pos = next((p for p in api.get("/positions")["positions"]
                if p["position"]["dealId"] == pid), None)
    if pos is None:
        return
    buy = pos["position"]["direction"] == "BUY"
    expected = pos["market"]["bid" if buy else "offer"]
    c, ms = send(api, "DELETE", f"/positions/{pid}")
    state["exits"][pid] = why
    log_fill(why, -1 if buy else 1, expected, c["level"], ms)


def bars(api, start, end):
    """紐約時間區間內已收完的 5 分 K(中間價)。"""
    utc = lambda t: t.astimezone(timezone.utc).strftime(FMT)
    data = api.get("/prices/GOLD", resolution="MINUTE_5", max=50,
                   **{"from": utc(start), "to": utc(end - timedelta(seconds=1))})
    done = datetime.now(timezone.utc) - timedelta(minutes=5)
    return [{k: model1.mid(p[k]) for k in ("highPrice", "lowPrice", "closePrice")}
            for p in data["prices"] if p["snapshotTimeUTC"] <= done.strftime(FMT)]


def manage(api, state):
    """時間出場與提前失效;失敗下一輪再試。"""
    m = state.get("model_pos")
    if not m:
        return
    if not any(p["dealId"] == m["id"] for p in gold_positions(api)):
        return                          # 已平倉,由 monitor 收尾
    day, now = date.fromisoformat(m["date"]), datetime.now(model1.NY)
    at = lambda h, mm: datetime.combine(day, time(h, mm), model1.NY)
    if now >= at(13, 30):
        close_trade(api, state, m["id"], "TIME")
    elif now >= at(13, 5):
        rng, after = bars(api, at(12, 30), at(13, 0)), bars(api, at(13, 0), now)
        if rng and after:
            last = after[-1]["closePrice"]
            if (m["side"] == 1 and last < min(b["lowPrice"] for b in rng)) or \
               (m["side"] == -1 and last > max(b["highPrice"] for b in rng)):
                close_trade(api, state, m["id"], "EARLY")
