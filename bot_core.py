"""
Motor do bot MetaTrader (via MetaApi cloud).

Usado pelo site (app.py). Estratégia de exemplo: cruzamento de EMAs em
candles fechados. Troque a função `sinal()` pela sua lógica.
"""

import asyncio
import logging
import os
from collections import deque
from datetime import datetime, timedelta, timezone

from metaapi_cloud_sdk import MetaApi

log = logging.getLogger("bot")
BRT = timezone(timedelta(hours=-3))  # Brasília (sem horário de verão)


class Config:
    """Lê tudo das variáveis de ambiente (no Render: aba Environment)."""

    def __init__(self):
        self.token = os.getenv("METAAPI_TOKEN", "")
        self.account_id = os.getenv("METAAPI_ACCOUNT_ID", "")
        self.live = os.getenv("BOT_LIVE", "false").strip().lower() in ("1", "true", "sim", "yes")
        self.simbolo = os.getenv("BOT_SYMBOL", "EURUSD")
        self.timeframe = os.getenv("BOT_TIMEFRAME", "5m")
        self.lote = float(os.getenv("BOT_LOT", "0.01"))
        self.ema_rapida = int(os.getenv("BOT_EMA_FAST", "9"))
        self.ema_lenta = int(os.getenv("BOT_EMA_SLOW", "21"))
        self.sl_pct = float(os.getenv("BOT_SL_PCT", "0.20"))
        self.tp_pct = float(os.getenv("BOT_TP_PCT", "0.40"))
        self.intervalo = int(os.getenv("BOT_INTERVAL", "30"))
        self.max_perda_pct = float(os.getenv("BOT_MAX_DAILY_LOSS", "3.0"))

    def faltando(self):
        pares = (("METAAPI_TOKEN", self.token), ("METAAPI_ACCOUNT_ID", self.account_id))
        return [nome for nome, valor in pares if not valor]


def ema(valores, periodo):
    k = 2 / (periodo + 1)
    saida = [valores[0]]
    for v in valores[1:]:
        saida.append(v * k + saida[-1] * (1 - k))
    return saida


def sinal(fechamentos, rapida_n, lenta_n):
    """'buy', 'sell' ou None conforme o cruzamento das EMAs."""
    if len(fechamentos) < lenta_n + 2:
        return None
    r = ema(fechamentos, rapida_n)
    l = ema(fechamentos, lenta_n)
    if r[-2] <= l[-2] and r[-1] > l[-1]:
        return "buy"
    if r[-2] >= l[-2] and r[-1] < l[-1]:
        return "sell"
    return None


class BotEngine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.paused = False
        self.status = "iniciando"
        self.account = {}
        self.positions = []
        self.last_signal = None
        self.last_check = None
        self.logs = deque(maxlen=80)
        self.conta = None
        self.conexao = None
        self._baseline = None

    # ------------------------------------------------------------ util
    def say(self, msg, level=logging.INFO):
        log.log(level, msg)
        hora = datetime.now(BRT).strftime("%d/%m %H:%M:%S")
        self.logs.appendleft(f"{hora}  {msg}")

    def snapshot(self):
        c = self.cfg
        lucro = sum(p["profit"] or 0 for p in self.positions)
        return {
            "status": self.status,
            "paused": self.paused,
            "live": c.live,
            "symbol": c.simbolo,
            "timeframe": c.timeframe,
            "lot": c.lote,
            "account": self.account,
            "open_profit": round(lucro, 2),
            "positions": self.positions,
            "last_signal": self.last_signal,
            "last_check": self.last_check,
            "logs": list(self.logs),
        }

    def pause(self):
        self.paused = True
        self.say("Bot pausado pelo painel (não abre novas ordens).")

    def resume(self):
        self.paused = False
        self.say("Bot retomado pelo painel.")

    # ------------------------------------------------------- ciclo de vida
    async def run(self):
        espera = 5
        try:
            while True:
                try:
                    await self._conectar()
                    espera = 5
                    await self._loop()
                    return  # parou por trava de segurança
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.status = "reconectando"
                    self.say(f"Erro: {e}. Nova tentativa em {espera}s.", logging.ERROR)
                    await self._fechar()
                    await asyncio.sleep(espera)
                    espera = min(espera * 2, 120)
        finally:
            await self._fechar()

    async def _conectar(self):
        self.status = "conectando"
        self.say("Conectando à MetaApi...")
        api = MetaApi(self.cfg.token)
        self.conta = await api.metatrader_account_api.get_account(self.cfg.account_id)
        if self.conta.state != "DEPLOYED":
            self.say("Implantando conta na MetaApi...")
            await self.conta.deploy()
        await self.conta.wait_connected()
        self.conexao = self.conta.get_rpc_connection()
        await self.conexao.connect()
        await self.conexao.wait_synchronized()
        self.say("Conectado e sincronizado com o broker.")

    async def _fechar(self):
        try:
            if self.conexao:
                await self.conexao.close()
        except Exception:
            pass
        self.conexao = None

    # --------------------------------------------------------------- loop
    async def _loop(self):
        ultima_vela = None
        while True:
            try:
                continuar, ultima_vela = await self._ciclo(ultima_vela)
                if not continuar:
                    return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # falhas pontuais não derrubam o bot; erro persistente cai no run()
                self.say(f"Erro no ciclo: {e}", logging.ERROR)
                self.erros_seguidos = getattr(self, "erros_seguidos", 0) + 1
                if self.erros_seguidos >= 5:
                    self.erros_seguidos = 0
                    raise
            else:
                self.erros_seguidos = 0
            await asyncio.sleep(self.cfg.intervalo)

    async def _ciclo(self, ultima_vela):
        c = self.cfg
        info = await self.conexao.get_account_information()
        if self._baseline is None:
            self._baseline = info["equity"]
            self.say(f"Conta {info.get('login')} | saldo {info['balance']:.2f} "
                     f"{info.get('currency', '')}")

        self.account = {
            "login": info.get("login"),
            "balance": info["balance"],
            "equity": info["equity"],
            "currency": info.get("currency", ""),
        }
        todas = await self.conexao.get_positions()
        self.positions = [{
            "id": p.get("id"),
            "symbol": p.get("symbol"),
            "type": str(p.get("type", "")).replace("POSITION_TYPE_", ""),
            "volume": p.get("volume"),
            "openPrice": p.get("openPrice"),
            "profit": p.get("profit"),
        } for p in todas]
        self.last_check = datetime.now(BRT).strftime("%d/%m %H:%M:%S")

        # Trava de segurança: perda máxima desde que o bot iniciou
        if self._baseline:
            perda = (self._baseline - info["equity"]) / self._baseline * 100
            if perda >= c.max_perda_pct:
                self.status = "PARADO: limite de perda atingido"
                self.say(f"Perda de {perda:.2f}% atingiu o limite. Bot parado.", logging.ERROR)
                return False, ultima_vela

        if self.paused:
            self.status = "pausado"
            return True, ultima_vela
        self.status = "operando" if c.live else "simulação"

        velas = await self.conta.get_historical_candles(c.simbolo, c.timeframe, None, 200)
        if not velas or len(velas) < c.ema_lenta + 3:
            self.say("Poucas velas retornadas; aguardando.", logging.WARNING)
            return True, ultima_vela

        velas = sorted(velas, key=lambda v: v["time"])
        fechadas = velas[:-1]  # descarta a vela em formação
        tempo = fechadas[-1]["time"]
        if tempo == ultima_vela:
            return True, ultima_vela

        direcao = sinal([v["close"] for v in fechadas], c.ema_rapida, c.ema_lenta)
        if not direcao:
            return True, tempo

        self.last_signal = f"{direcao.upper()} em {self.last_check}"
        mesmo_simbolo = [p for p in todas if p.get("symbol") == c.simbolo]
        igual = "POSITION_TYPE_BUY" if direcao == "buy" else "POSITION_TYPE_SELL"
        oposto = "POSITION_TYPE_SELL" if direcao == "buy" else "POSITION_TYPE_BUY"

        if any(p["type"] == igual for p in mesmo_simbolo):
            self.say(f"Sinal {direcao.upper()}, mas já há posição nessa direção. Ignorado.")
            return True, tempo

        for p in mesmo_simbolo:
            if p["type"] == oposto:
                self.say(f"Fechando posição oposta {p['id']}")
                if c.live:
                    await self.conexao.close_position(p["id"])

        preco_info = await self.conexao.get_symbol_price(c.simbolo)
        preco = preco_info["ask"] if direcao == "buy" else preco_info["bid"]
        if direcao == "buy":
            sl = round(preco * (1 - c.sl_pct / 100), 5)
            tp = round(preco * (1 + c.tp_pct / 100), 5)
        else:
            sl = round(preco * (1 + c.sl_pct / 100), 5)
            tp = round(preco * (1 - c.tp_pct / 100), 5)

        self.say(f"SINAL {direcao.upper()} {c.simbolo} lote={c.lote} "
                 f"preço={preco} SL={sl} TP={tp}")
        if not c.live:
            self.say("[SIMULAÇÃO] ordem NÃO enviada (BOT_LIVE=false).")
            return True, tempo

        opcoes = {"comment": "bot-render"}
        if direcao == "buy":
            r = await self.conexao.create_market_buy_order(c.simbolo, c.lote, sl, tp, opcoes)
        else:
            r = await self.conexao.create_market_sell_order(c.simbolo, c.lote, sl, tp, opcoes)
        self.say(f"Resposta do broker: {r.get('stringCode', r)}")
        return True, tempo
