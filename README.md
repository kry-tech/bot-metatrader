# Bot MetaTrader + painel (Render)

Arquivos:
- `app.py`        servidor do site (FastAPI) e inicia o bot
- `bot_core.py`   motor do bot (MetaApi) e estratégia (função `sinal()`)
- `index.html`    página do painel
- `render.yaml`   configuração do deploy no Render
- `bot_mt.py`     versão só-terminal (Termux), opcional

## Publicar no Render
1. Crie um repositório PRIVADO no GitHub e suba todos estes arquivos.
2. Render -> New -> Blueprint -> escolha o repositório.
3. Preencha: METAAPI_TOKEN, METAAPI_ACCOUNT_ID, DASHBOARD_PASSWORD (10+ caracteres).
4. Abra o link .onrender.com e entre com usuário `admin` e sua senha.

O bot começa em SIMULAÇÃO (BOT_LIVE=false). Só mude para true depois de testar em conta demo.
Mantenha 1 única instância. Nunca coloque token ou senha dentro dos arquivos.
