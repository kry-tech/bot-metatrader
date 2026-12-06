"""
Site (painel) + bot rodando juntos. Feito para o Render.

Rotas:
  /          painel (pede usuário e senha)
  /api/status, /api/pause, /api/resume   (pedem usuário e senha)
  /healthz   health check do Render (sem dados sensíveis)

Variáveis obrigatórias: METAAPI_TOKEN, METAAPI_ACCOUNT_ID, DASHBOARD_PASSWORD
"""

import asyncio
import logging
import os
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from bot_core import BotEngine, Config

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

cfg = Config()
DASH_USER = os.getenv("DASHBOARD_USER", "admin")
DASH_PASS = os.getenv("DASHBOARD_PASSWORD", "")

faltando = cfg.faltando() + ([] if DASH_PASS else ["DASHBOARD_PASSWORD"])
if faltando:
    sys.exit("Defina as variáveis de ambiente: " + ", ".join(faltando))
if len(DASH_PASS) < 10:
    sys.exit("DASHBOARD_PASSWORD precisa ter pelo menos 10 caracteres.")

engine = BotEngine(cfg)
security = HTTPBasic()


@asynccontextmanager
async def lifespan(app):
    tarefa = asyncio.create_task(engine.run())
    yield
    tarefa.cancel()
    try:
        await tarefa
    except asyncio.CancelledError:
        pass


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def auth(cred: HTTPBasicCredentials = Depends(security)):
    ok_u = secrets.compare_digest(cred.username.encode(), DASH_USER.encode())
    ok_p = secrets.compare_digest(cred.password.encode(), DASH_PASS.encode())
    if not (ok_u and ok_p):
        raise HTTPException(401, "Não autorizado", headers={"WWW-Authenticate": "Basic"})


def anti_csrf(request: Request):
    if request.headers.get("x-requested-with") != "fetch":
        raise HTTPException(403, "Requisição inválida")


@app.get("/healthz", response_class=PlainTextResponse)
async def healthz():
    return "ok"


@app.get("/api/status", dependencies=[Depends(auth)])
async def status():
    return engine.snapshot()


@app.post("/api/pause", dependencies=[Depends(auth), Depends(anti_csrf)])
async def pausar():
    engine.pause()
    return {"ok": True}


@app.post("/api/resume", dependencies=[Depends(auth), Depends(anti_csrf)])
async def retomar():
    engine.resume()
    return {"ok": True}


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
async def painel():
    return PAGINA


PAGINA = (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
