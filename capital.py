"""Capital.com 模擬帳戶(只讀)+ 帳戶名稱檢查。"""
import os
import threading
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))
BASE = "https://demo-api-capital.backend-capital.com/api/v1"


class WrongAccount(RuntimeError):
    pass


class Capital:
    def __init__(self):
        self.s = None
        self.lock = threading.Lock()

    def _login(self):
        s = requests.Session()
        r = s.post(f"{BASE}/session",
                   headers={"X-CAP-API-KEY": os.environ["CAP_API_KEY"]},
                   json={"identifier": os.environ["CAP_EMAIL"],
                         "password": os.environ["CAP_API_PASSWORD"]},
                   timeout=10)
        r.raise_for_status()
        s.headers.update({k: r.headers[k] for k in ("CST", "X-SECURITY-TOKEN")})
        self.s = s
        try:
            self._switch()
            self.account()          # 切換後立刻確認帳戶
        except Exception:
            self.s = None
            raise

    def _switch(self):
        name = os.environ["CAP_ACCOUNT_NAME"].strip()
        ids = [a["accountId"] for a in self._get("/accounts")["accounts"]
               if a["accountName"] == name]
        if len(ids) != 1:
            raise WrongAccount(f"找不到唯一的帳戶:{name}")
        if ids[0] != self._get("/session")["accountId"]:
            r = self.s.put(f"{BASE}/session", json={"accountId": ids[0]}, timeout=10)
            r.raise_for_status()
            for k in ("CST", "X-SECURITY-TOKEN"):
                if k in r.headers:
                    self.s.headers[k] = r.headers[k]

    def _get(self, path, **params):
        r = self.s.get(BASE + path, params=params, timeout=15)
        r.raise_for_status()
        return r.json()

    def get(self, path, **params):
        with self.lock:
            if self.s is None:
                self._login()
            try:
                return self._get(path, **params)
            except requests.HTTPError as e:
                if e.response.status_code != 401:
                    raise
                self._login()       # session 過期,重新登入
                return self._get(path, **params)

    def account(self):
        """回傳目前帳戶;名稱和 .env 不同就拋出 WrongAccount。"""
        current = self._get("/session")["accountId"]
        acc = next(a for a in self._get("/accounts")["accounts"]
                   if a["accountId"] == current)
        expected = os.environ["CAP_ACCOUNT_NAME"].strip()
        if acc["accountName"] != expected:
            raise WrongAccount(
                f"帳戶名稱不符:目前是 {acc['accountName']},.env 指定 {expected}")
        return acc

    def checked_account(self):
        self.get("/time")           # 確保已登入
        with self.lock:
            return self.account()