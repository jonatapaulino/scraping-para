"""Erro do navegador do servidor nao pode mostrar o token do Browserless. Sem banco e sem internet."""
import logging

import httpx

from app import coleta, config, http_client, routers

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


config.BROWSERLESS_TOKEN = "segredo-xyz"
http_client.new_client = lambda *a, **k: httpx.Client(
    transport=httpx.MockTransport(lambda r: httpx.Response(408, text="timeout")))

registros = []
coletor = logging.Handler()
coletor.emit = lambda r: registros.append(r.getMessage())
logging.getLogger("httpx").addHandler(coletor)
logging.getLogger("httpx").setLevel(logging.INFO)

for nome, chama in (("render", http_client.render), ("detetive", coleta._navegador)):
    try:
        chama("https://x.gov.br/")
        check(False, f"{nome}: deveria dar erro")
    except httpx.HTTPStatusError as exc:
        textos = f"{exc} | {exc.request.url} | {routers._erro_legivel(exc)}"
        check("segredo-xyz" not in textos, f"{nome}: sem o token ({textos})")
        check(exc.response.status_code == 408, f"{nome}: mantem o codigo HTTP")

check(len(registros) == 2 and not any("segredo-xyz" in x for x in registros), f"registros sem o token ({registros})")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
