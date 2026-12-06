#!/usr/bin/env python3
"""
Bot MetaTrader para Termux (via MetaApi cloud).

A biblioteca oficial MetaTrader5 só roda no Windows, então este bot conecta
à sua conta MT4/MT5 pela MetaApi (https://metaapi.cloud).

SETUP NO TERMUX
---------------
    pkg update && pkg upgrade
    pkg install python clang rust libffi openssl
    pip install metaapi-cloud-sdk

    # Credenciais (NUNCA coloque a senha no código)
    export METAAPI_TOKEN="seu_token_da_metaapi"
    export METAAPI_ACCOUNT_ID="id_da_conta_cadastrada_na_metaapi"

    python bot_mt.py            # modo simulação (não envia ordens)
    python bot_mt.py --live     # envia ordens de verdade

Cadastre sua conta (login, senha, servidor da corretora) no painel da
MetaApi; ela gera o ACCOUNT_ID. Teste SEMPRE em conta demo primeiro.

ESTRATÉGIA DE EXEMPLO
---------------------
Cruzamento de médias exponenciais (EMA rápida x EMA lenta) em candles
fechados. Substitua a função `sinal()` pela sua própria lógica.
"""

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime

from metaapi_cloud_sdk import MetaApi

# ---------------------------- CONFIGURAÇÃO ----------------------------
SIMBOLO = os.getenv("BOT_SYMBOL", "EURUSD")
TIMEFRAME = os.getenv("BOT_TIMEFRAME", "5m")   # 1m, 5m, 15m, 1h, 4h, 1d
LOTE = float(os.getenv("BOT_LOT", "0.01"))
EMA_RAPIDA = int(os.getenv("BOT_EMA_FAST", "9"))
EMA_LENTA = int(os.getenv("BOT_EMA_SLOW", "21"))
SL_PCT = float(os.getenv("BOT_SL_PCT", "0.20"))  # stop loss em % do preço
TP_PCT = float(os.getenv("BOT_TP_PCT", "0.40"))  # take profit em % do preço
INTERVALO_S = int(os.getenv("BOT_INTERVAL", "30"))  # checagem a cada N seg
MAX_PERDA_DIA_PCT = float(os.getenv("BOT_MAX_DAILY_LOSS", "3.0"))
# ----------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("bot")


def ema(valores, periodo):
    """EMA simples em Python puro (evita instalar pandas/numpy no Termux)."""
    k = 2 / (periodo + 1)
    resultado = [valores[0]]
    for v in valores[1:]:
        resultado.append(v * k + resultado[-1] * (1 - k))
    return resultado


def sinal(fechamentos):
    """Retorna 'buy', 'sell' ou None com base no cruzamento de EMAs."""
    if len(fechamentos) < EMA_LENTA + 2:
        return None
    rapida = ema(fechamentos, EMA_RAPIDA)
    lenta = ema(fechamentos, EMA_LENTA)
    if rapida[-2] <= lenta[-2] and rapida[-1] > lenta[-1]:
        return "buy"
    if rapida[-2] >= lenta[-2] and rapida[-1] < lenta[-1]:
        return "sell"
    return None


async def conectar(token, account_id):
    api = MetaApi(token)
    conta = await api.metatrader_account_api.get_account(account_id)

    if conta.state != "DEPLOYED":
        log.info("Implantando conta na MetaApi...")
        await conta.deploy()
    log.info("Aguardando conexão com o broker...")
    await conta.wait_connected()

    conexao = conta.get_rpc_connection()
    await conexao.connect()
    await conexao.wait_synchronized()
    return api, conta, conexao


async def posicoes_do_simbolo(conexao):
    todas = await conexao.get_positions()
    return [p for p in todas if p.get("symbol") == SIMBOLO]


async def executar(conexao, direcao, preco, live):
    if direcao == "buy":
        sl = round(preco * (1 - SL_PCT / 100), 5)
        tp = round(preco * (1 + TP_PCT / 100), 5)
    else:
        sl = round(preco * (1 + SL_PCT / 100), 5)
        tp = round(preco * (1 - TP_PCT / 100), 5)

    log.info("SINAL %s %s lote=%s preço=%s SL=%s TP=%s",
             direcao.upper(), SIMBOLO, LOTE, preco, sl, tp)

    if not live:
        log.info("[SIMULAÇÃO] ordem NÃO enviada (use --live para operar).")
        return

    opcoes = {"comment": "bot-termux"}
    if direcao == "buy":
        r = await conexao.create_market_buy_order(SIMBOLO, LOTE, sl, tp, opcoes)
    else:
        r = await conexao.create_market_sell_order(SIMBOLO, LOTE, sl, tp, opcoes)
    log.info("Resposta do broker: %s", r.get("stringCode", r))


async def loop_principal(conexao, conta, live):
    ultima_vela = None
    saldo_inicial = None

    while True:
        try:
            info = await conexao.get_account_information()
            if saldo_inicial is None:
                saldo_inicial = info["equity"]
                log.info("Conta: %s | saldo=%.2f equity=%.2f %s",
                         info.get("login"), info["balance"], info["equity"],
                         info.get("currency", ""))

            # Trava de segurança: perda máxima diária (desde que o bot iniciou)
            perda_pct = (saldo_inicial - info["equity"]) / saldo_inicial * 100
            if perda_pct >= MAX_PERDA_DIA_PCT:
                log.error("Perda de %.2f%% atingiu o limite. Bot parado.", perda_pct)
                return

            velas = await conta.get_historical_candles(SIMBOLO, TIMEFRAME, None, 200)
            if not velas or len(velas) < EMA_LENTA + 3:
                log.warning("Poucas velas retornadas, tentando de novo...")
                await asyncio.sleep(INTERVALO_S)
                continue

            velas = sorted(velas, key=lambda v: v["time"])
            fechadas = velas[:-1]  # descarta a vela ainda em formação
            tempo_ultima = fechadas[-1]["time"]

            if tempo_ultima != ultima_vela:
                ultima_vela = tempo_ultima
                direcao = sinal([v["close"] for v in fechadas])

                if direcao:
                    abertas = await posicoes_do_simbolo(conexao)
                    tipo_oposto = ("POSITION_TYPE_SELL" if direcao == "buy"
                                   else "POSITION_TYPE_BUY")
                    tipo_igual = ("POSITION_TYPE_BUY" if direcao == "buy"
                                  else "POSITION_TYPE_SELL")

                    if any(p["type"] == tipo_igual for p in abertas):
                        log.info("Já existe posição na mesma direção. Ignorando.")
                    else:
                        for p in abertas:
                            if p["type"] == tipo_oposto:
                                log.info("Fechando posição oposta %s", p["id"])
                                if live:
                                    await conexao.close_position(p["id"])
                        preco_info = await conexao.get_symbol_price(SIMBOLO)
                        preco = preco_info["ask"] if direcao == "buy" else preco_info["bid"]
                        await executar(conexao, direcao, preco, live)
                else:
                    log.info("Sem sinal (vela %s).", tempo_ultima)

        except asyncio.CancelledError:
            raise
        except Exception as e:  # mantém o bot vivo em falhas de rede
            log.error("Erro no ciclo: %s", e)

        await asyncio.sleep(INTERVALO_S)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true",
                        help="envia ordens reais (padrão: simulação)")
    args = parser.parse_args()

    token = os.getenv("METAAPI_TOKEN")
    account_id = os.getenv("METAAPI_ACCOUNT_ID")
    if not token or not account_id:
        sys.exit("Defina METAAPI_TOKEN e METAAPI_ACCOUNT_ID (veja o topo do arquivo).")

    log.info("Modo: %s | %s %s | lote %s",
             "REAL" if args.live else "SIMULAÇÃO", SIMBOLO, TIMEFRAME, LOTE)

    api, conta, conexao = await conectar(token, account_id)
    log.info("Conectado e sincronizado às %s", datetime.now().strftime("%H:%M:%S"))
    try:
        await loop_principal(conexao, conta, args.live)
    finally:
        await conexao.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Encerrado pelo usuário.")
