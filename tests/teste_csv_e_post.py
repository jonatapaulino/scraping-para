"""CSV com titulo antes do cabecalho e coleta por POST. Sem banco e sem internet."""
import httpx

from app import coleta, http_client

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


rel = "Consulta de áreas;\nData de emissão:11/12/2026;\n\nProcesso;Área;Ano;\n1;10;2025;\n".encode()
linhas = coleta.linhas_csv(rel)
check(len(linhas) == 1 and linhas[0]["Processo"] == "1" and linhas[0]["Ano"] == "2025", f"pula o titulo ({linhas})")
check(coleta.linhas_csv(b"a;b;c\n1;2;3\n\n4;5;6\n") == [{"a": "1", "b": "2", "c": "3"}, {"a": "4", "b": "5", "c": "6"}],
      "CSV normal com linha em branco nao perde o cabecalho")
check(coleta.linhas_csv(b"nome\nAna\n\nBia\n") == [{"nome": "Ana"}, {"nome": "Bia"}], "CSV de uma coluna continua igual")

pedidos = []


def responde(req: httpx.Request):
    pedidos.append((req.method, req.content, req.headers.get("content-type")))
    return httpx.Response(200, json={"data": {"list": [{"year": "2025", "v": "1"}]}})


http_client.new_client = lambda *a, **k: httpx.Client(transport=httpx.MockTransport(responde))
coleta.checa_destino = lambda url: None
cfg = coleta.ColetaConfig(url="https://api.x.gov.br/general", modo="json", caminho="data.list", corpo='{"flow": "export"}')
r = coleta.testar(cfg)
check(r["total_na_pagina"] == 1 and pedidos[-1] == ("POST", b'{"flow": "export"}', "application/json"),
      f"envia o corpo por POST ({pedidos[-1]})")
coleta.testar(coleta.ColetaConfig(url="https://api.x.gov.br/general", modo="json", caminho="data.list"))
check(pedidos[-1][0] == "GET", "sem corpo continua GET")
for ruim in ({"corpo": "{nao e json"}, {"corpo": "{}", "modo": "pasta"}):
    try:
        coleta.ColetaConfig(url="https://api.x.gov.br/", **{"modo": "json", **ruim})
        check(False, f"recusa {ruim}")
    except ValueError:
        check(True, f"recusa {ruim}")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
