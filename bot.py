"""Discord bot:定時訊號、開倉/平倉通知、/position。不下單。"""
import asyncio
import json
import os
import time as time_module
from datetime import datetime, time
from pathlib import Path

import discord
from discord.ext import tasks

import model1
import trader
from capital import Capital, WrongAccount

STATE = model1.DATA / "state.json"
CHANNEL = int(os.environ["DISCORD_CHANNEL_ID"])
GUILD = discord.Object(id=int(os.environ["DISCORD_GUILD_ID"]))
OWNER = int(os.environ["DISCORD_USER_ID"])
api = Capital()
state = json.loads(STATE.read_text()) if STATE.exists() else {
    "positions": {}, "signal_date": ""}
# 第一次啟動預設暫停,用 /resume 開啟下單
for key, value in {"paused": True, "model_pos": None, "exits": {},
                   "trades": [], "peak": None}.items():
    state.setdefault(key, value)
orders = asyncio.Lock()


def save():
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2))


def card(title, color, fields):
    e = discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())
    for name, value in fields:
        e.add_field(name=name, value=str(value), inline=True)
    return e


def side_text(d):
    return "做多" if d == "BUY" else "做空"


def signal_card(s):
    if s["action"] == "SKIP":
        return card("⚪ 模型1|本日不進場", 0x95A5A6,
                    [("日期", s["date"]), ("原因", s["reason"])])
    return card(f"🔵 模型1 訊號|GOLD {side_text(s['action'])}(未下單)", 0x3498DB,
                [("進場參考", s["entry"]), ("停損", s["stop"]), ("止盈", s["target"]),
                 ("數量", s["size"]), ("保證金", f"{s['margin']} USD"),
                 ("風險", f"{s['risk_usd']} USD"),
                 ("動能", f"{s['momentum_pct']}%"), ("MA50", s["ma50"])])


def open_card(p, title="🟡 開倉通知"):
    return card(f"{title}|{p['epic']} {side_text(p['direction'])}", 0xF1C40F,
                [("進場價", p["level"]), ("數量", p["size"]),
                 ("槓桿", f"{p['leverage']}x"),
                 ("停損", p["stop"] or "⚠️ 未設定"),
                 ("止盈", p["target"] or "⚠️ 未設定"),
                 ("浮動損益", f"{p['upl']:.2f} {p['currency']}")])


def close_card(p, reason):
    title, color = {"TP": ("✅ 止盈出場", 0x2ECC71),
                    "SL": ("🛑 停損出場", 0xE74C3C),
                    "CLOSE_OUT": ("💥 強制平倉", 0x992D22),
                    "TIME": ("⏱ 時間出場", 0x9B59B6),
                    "EARLY": ("↩️ 提前失效出場", 0xE67E22),
                    "NO_STOP": ("⚠️ 停損未掛上,已平倉", 0xE67E22)}.get(
                        reason, ("⬛ 手動/其他平倉", 0x607D8B))
    return card(f"{title}|{p['epic']} {side_text(p['direction'])}", color,
                [("進場價", p["level"]), ("數量", p["size"]),
                 ("平倉前浮動損益(估)", f"{p['upl']:.2f} {p['currency']}")])


def read_positions():
    out = {}
    for item in api.get("/positions")["positions"]:
        p = item["position"]
        out[p["dealId"]] = {
            "epic": item["market"]["epic"], "direction": p["direction"],
            "level": p["level"], "size": p["size"], "leverage": p["leverage"],
            "stop": p.get("stopLevel"), "target": p.get("profitLevel"),
            "upl": p["upl"], "currency": p["currency"]}
    return out


def close_reason(deal_id):
    rows = api.get("/history/activity", lastPeriod=86400, detailed="true")
    for a in rows["activities"]:
        ids = [a.get("dealId")] + [
            x.get("affectedDealId")
            for x in (a.get("details") or {}).get("actions", [])]
        if deal_id in ids and a.get("source") in ("TP", "SL", "CLOSE_OUT"):
            return a["source"], (a.get("details") or {}).get("level")
    return None, None


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = discord.app_commands.CommandTree(self)
        self.missing = {}
        self.last_balance, self.last_logged = None, 0.0

    async def setup_hook(self):
        await asyncio.to_thread(api.checked_account)   # 帳戶錯誤就不啟動
        await self.tree.sync(guild=GUILD)
        self.monitor.start()
        self.signal.start()

    def log_balance(self, value):
        """資金有變動時最多每分鐘記一次;沒變動每小時記一次。"""
        log, initial = model1.LOG, os.environ.get("INITIAL_BALANCE")
        if initial and not (log.exists() and '"event": "INIT"' in log.read_text(encoding="utf-8")):
            model1.write_log("INIT", {"initial": float(initial)})
        age = time_module.monotonic() - self.last_logged
        if (self.last_balance is None or age >= 3600
                or (value != self.last_balance and age >= 60)):
            model1.write_log("BALANCE", {"balance": value})
            self.last_balance, self.last_logged = value, time_module.monotonic()

    async def send(self, embed):
        ch = self.get_channel(CHANNEL) or await self.fetch_channel(CHANNEL)
        await ch.send(embed=embed)

    @tasks.loop(seconds=15)
    async def monitor(self):
        try:
            acc = await asyncio.to_thread(api.checked_account)
            money = acc["balance"]
            self.log_balance(money["balance"])
            now, old = await asyncio.to_thread(read_positions), state["positions"]
            for pid, p in now.items():
                if pid not in old:
                    p["deposit_open"] = money["deposit"]
                    await self.send(open_card(p))
                    model1.write_log("OPEN", {"deal_id": pid, **p,
                                              "balance": money["balance"]})
                else:
                    p["deposit_open"] = old[pid].get("deposit_open")
                old[pid] = p
                self.missing.pop(pid, None)
                save()
            for pid in [i for i in old if i not in now]:
                reason, level = state["exits"].get(pid), None
                if reason is None:
                    reason, level = await asyncio.to_thread(close_reason, pid)
                self.missing[pid] = self.missing.get(pid, 0) + 1
                if reason is None and self.missing[pid] < 4:
                    continue                            # 等平倉紀錄出現
                await self.send(close_card(old[pid], reason))
                money = (await asyncio.to_thread(api.checked_account))["balance"]
                start = old[pid].get("deposit_open")
                pnl = None if start is None else round(money["deposit"] - start, 2)
                target = old[pid]["stop" if reason == "SL" else "target"]
                if reason in ("SL", "TP") and level and target:
                    sign = 1 if old[pid]["direction"] == "BUY" else -1
                    model1.write_log("FILL", {"kind": reason, "expected": target,
                                              "filled": level,
                                              "slippage": round((target - level) * sign, 4)})
                if (state["model_pos"] or {}).get("id") == pid:
                    if pnl is not None:
                        state["trades"].append(pnl)
                    state["model_pos"] = None
                state["exits"].pop(pid, None)
                model1.write_log("CLOSE", {"deal_id": pid, "reason": reason,
                                           "pnl": pnl, "balance": money["balance"],
                                           **old.pop(pid)})
                save()
            async with orders:
                await asyncio.to_thread(trader.manage, api, state)
                save()
        except WrongAccount as e:
            print(e)
            await self.close()
        except Exception as e:                          # 暫時性錯誤,下輪重試
            print(f"monitor: {type(e).__name__}: {e}")

    @tasks.loop(seconds=30)
    async def signal(self):
        now = datetime.now(model1.NY)
        today = str(now.date())
        if (now.weekday() >= 5 or state["signal_date"] == today
                or not time(13, 0) <= now.time() < time(13, 5)):
            return
        try:
            s = await asyncio.to_thread(model1.compute, api, now.date())
            model1.write_log("SIGNAL", s)
            state["signal_date"] = today
            save()
            await self.send(signal_card(s))
            if s["action"] != "SKIP":
                async with orders:
                    why = await asyncio.to_thread(trader.block_reason, api, state)
                    if why:
                        model1.write_log("BLOCKED", {"reason": why})
                        await self.send(card("⚪ 未下單", 0x95A5A6, [("原因", why)]))
                    else:
                        await asyncio.to_thread(trader.open_trade, api, state, s)
                    save()
        except Exception as e:
            model1.write_log("ERROR", {"error": f"{type(e).__name__}: {e}"})
            print(e)
            await self.send(card("⚠️ 訊號或下單錯誤,請檢查持倉", 0xE74C3C,
                                 [("類型", type(e).__name__)]))

    @monitor.before_loop
    @signal.before_loop
    async def ready(self):
        await self.wait_until_ready()


bot = Bot()


@bot.tree.command(name="position", description="查看目前持倉", guild=GUILD)
async def position(interaction: discord.Interaction):
    if interaction.user.id != OWNER:
        await interaction.response.send_message("沒有權限", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        await asyncio.to_thread(api.checked_account)
        rows = await asyncio.to_thread(read_positions)
    except Exception as e:
        await interaction.followup.send(f"查詢失敗:{type(e).__name__}", ephemeral=True)
        return
    if not rows:
        await interaction.followup.send("目前沒有持倉", ephemeral=True)
        return
    await interaction.followup.send(
        embeds=[open_card(p, "📋 目前持倉") for p in list(rows.values())[:10]],
        ephemeral=True)


async def set_paused(interaction, paused):
    if interaction.user.id != OWNER:
        await interaction.response.send_message("沒有權限", ephemeral=True)
        return
    state["paused"] = paused
    save()
    await interaction.response.send_message(
        "已暫停開新倉(出場規則照常執行)" if paused else "已開啟模擬下單", ephemeral=True)


@bot.tree.command(name="pause", description="暫停開新倉", guild=GUILD)
async def pause(interaction: discord.Interaction):
    await set_paused(interaction, True)


@bot.tree.command(name="resume", description="開啟模擬下單", guild=GUILD)
async def resume(interaction: discord.Interaction):
    await set_paused(interaction, False)


@bot.tree.command(name="close", description="暫停並平掉所有持倉", guild=GUILD)
async def close(interaction: discord.Interaction):
    if interaction.user.id != OWNER:
        await interaction.response.send_message("沒有權限", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    state["paused"] = True
    try:
        async with orders:
            rows = await asyncio.to_thread(read_positions)
            for pid in rows:
                await asyncio.to_thread(trader.close_trade, api, state, pid, "CMD")
            save()
        msg = f"已送出 {len(rows)} 筆平倉,並暫停開新倉"
    except Exception as e:
        msg = f"平倉失敗({type(e).__name__}),請到 Capital.com 確認"
    await interaction.followup.send(msg, ephemeral=True)


@bot.tree.command(name="log", description="下載交易 log", guild=GUILD)
async def log_file(interaction: discord.Interaction):
    if interaction.user.id != OWNER:
        await interaction.response.send_message("沒有權限", ephemeral=True)
    elif not model1.LOG.exists():
        await interaction.response.send_message("還沒有 log", ephemeral=True)
    else:
        await interaction.response.send_message(
            file=discord.File(model1.LOG), ephemeral=True)


bot.run(os.environ["DISCORD_BOT_TOKEN"])