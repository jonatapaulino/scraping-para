"""Pagina sem <a href>, com os enderecos dos arquivos dentro do JSON dela. Sem banco e sem internet."""
import httpx

from app import coleta, http_client

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


JSON = ('<script>{"r":[{"url":"https:\\/\\/s3.x.gov.br\\/PNI\\/vacinacao_jan_2025_csv.zip"},'
        '{"url":"https://s3.x.gov.br/PNI/vacinacao_fev_2025_csv.zip"},{"url":"https://s3.x.gov.br/PNI/dic.pdf"}]}</script>')
paginas = {"https://x.gov.br/json": JSON,
           "https://x.gov.br/comum": '<a href="/a.zip">a</a><p>https://x.gov.br/solto.zip</p>'}
http_client.new_client = lambda *a, **k: httpx.Client(
    transport=httpx.MockTransport(lambda r: httpx.Response(200, text=paginas[str(r.url)])))
coleta.checa_destino = lambda url: None


def lista(url, filtro=""):
    return [x["nome"] for x in coleta.listar_arquivos(coleta.ColetaConfig(url=url, modo="pasta", caminho=filtro))]


r = lista("https://x.gov.br/json", r"\.zip$")
check(r == ["vacinacao_jan_2025_csv.zip", "vacinacao_fev_2025_csv.zip"], f"acha os enderecos soltos ({r})")
check(lista("https://x.gov.br/comum") == ["a.zip"], "com link comum, o solto e ignorado")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
