"""币安 U 本位合约 REST 客户端（只用标准库）。

只实现跟单需要的接口：交易规则、标记价格、持仓模式、账户权益、持仓、杠杆、保证金模式、市价单。
没有任何提现、划转接口。
"""
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

BASES = {"live": "https://fapi.binance.com", "testnet": "https://demo-fapi.binance.com"}


class BinanceError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code}: {msg}")
        self.code = code


class Client:
    def __init__(self, mode="live", key=None, secret=None, proxy=None):
        self.base = BASES["testnet" if mode == "testnet" else "live"]
        self.key, self.secret = key, secret
        handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
        self.opener = urllib.request.build_opener(*handlers)

    def _call(self, method, path, params=None, signed=False):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {}
        if signed:
            if not self.key or not self.secret:
                raise BinanceError(-1, "缺少 BINANCE_API_KEY / BINANCE_API_SECRET")
            params.update(timestamp=int(time.time() * 1000), recvWindow=5000)
            query = urllib.parse.urlencode(params)
            sig = hmac.new(self.secret.encode(), query.encode(), hashlib.sha256).hexdigest()
            query += f"&signature={sig}"
            headers["X-MBX-APIKEY"] = self.key
        else:
            query = urllib.parse.urlencode(params)
        url = f"{self.base}{path}" + (f"?{query}" if query else "")
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=15) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read())
                raise BinanceError(body.get("code"), body.get("msg")) from None
            except (ValueError, AttributeError):
                raise BinanceError(e.code, e.reason) from None

    # ---------- 公开接口（干跑也用） ----------
    def filters(self):
        """{symbol: {step, min_qty, min_notional}}，只含状态为 TRADING 的永续合约。"""
        out = {}
        for s in self._call("GET", "/fapi/v1/exchangeInfo")["symbols"]:
            # TRADIFI_PERPETUAL 是美股/韩股等永续（NVDA、MU、SKHYNIX…），需在币安签署相应协议后才能交易
            if s["status"] != "TRADING" or s["contractType"] not in ("PERPETUAL", "TRADIFI_PERPETUAL"):
                continue
            f = {x["filterType"]: x for x in s["filters"]}
            lot = f.get("MARKET_LOT_SIZE") or f["LOT_SIZE"]
            out[s["symbol"]] = {"step": float(lot["stepSize"]), "min_qty": float(lot["minQty"]),
                                "min_notional": float(f.get("MIN_NOTIONAL", {}).get("notional", 0))}
        return out

    def marks(self):
        return {p["symbol"]: float(p["markPrice"]) for p in self._call("GET", "/fapi/v1/premiumIndex")}

    # ---------- 需要签名（测试网 / 实盘） ----------
    def hedge_mode(self):
        return self._call("GET", "/fapi/v1/positionSide/dual", signed=True)["dualSidePosition"]

    def equity(self):
        return float(self._call("GET", "/fapi/v2/account", signed=True)["totalMarginBalance"])

    def positions(self):
        """{symbol: 带符号数量}；双向模式下 LONG 为正、SHORT 为负并相加。"""
        out = {}
        for p in self._call("GET", "/fapi/v2/positionRisk", signed=True):
            q = float(p["positionAmt"])
            if q:
                if p.get("positionSide") == "SHORT":
                    q = -abs(q)
                out[p["symbol"]] = out.get(p["symbol"], 0.0) + q
        return out

    def prepare(self, symbol, leverage):
        """开仓前设置逐仓和杠杆；已是该设置时币安返回 -4046，忽略。"""
        try:
            self._call("POST", "/fapi/v1/marginType", {"symbol": symbol, "marginType": "ISOLATED"}, True)
        except BinanceError as e:
            if e.code != -4046:
                raise
        self._call("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": leverage}, True)

    def market_order(self, symbol, side, qty, reduce_only, hedge):
        params = {"symbol": symbol, "side": side, "type": "MARKET", "quantity": f"{qty:.12g}",
                  "newOrderRespType": "RESULT"}
        if hedge:  # 双向模式不能用 reduceOnly，用 positionSide 表示开/平哪一边
            long_side = (side == "BUY") != reduce_only
            params["positionSide"] = "LONG" if long_side else "SHORT"
        elif reduce_only:
            params["reduceOnly"] = "true"
        return self._call("POST", "/fapi/v1/order", params, True)


def from_env(mode):
    return Client(mode, os.getenv("BINANCE_API_KEY"), os.getenv("BINANCE_API_SECRET"),
                  os.getenv("PROXY") or None)
