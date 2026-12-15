"""Botao de download sem extensao que redireciona para o arquivo (SIOPS). Sem banco e sem internet."""
import httpx

from app import coleta, http_client

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


PAGINA = (
    '<a href="https://x.gov.br/idg_download/despesas-municipais-2025-6o-bimestre/">Despesas 2025</a>'
    '<a href="https://x.gov.br/idg_download/despesas-municipais-2024-6o-bimestre/">Despesas 2024</a>'
    '<a href="https://x.gov.br/idg_download/despesas-estaduais-2025-6o-bimestre/">Estaduais</a>'
    '<a href="https://x.gov.br/idg_download/pagina-comum-2025/">Pagina comum</a>'
    '<a href="https://x.gov.br/wp-content/receitas_2025.zip">Receitas</a>'
)
visitas = []


def servidor(req: httpx.Request) -> httpx.Response:
    u = str(req.url)
    visitas.append(u)
    if u == "https://x.gov.br/lista/":
        return httpx.Response(200, text=PAGINA)
    if u == "https://x.gov.br/idg_download/despesas-municipais-2025-6o-bimestre/":
        return httpx.Response(302, headers={"Location": "https://x.gov.br/wp-content/uploads/Despesas-Municipais-2025_1532.zip"})
    if u == "https://x.gov.br/idg_download/despesas-municipais-2024-6o-bimestre/":
        return httpx.Response(302, headers={"Location": "https://x.gov.br/wp-content/uploads/Despesas-Municipais-2024_1525.zip"})
    if u.endswith(".zip"):
        return httpx.Response(200, content=b"PK")
    return httpx.Response(200, text="<html>uma pagina, nao um arquivo</html>")


http_client.new_client = lambda *a, **k: httpx.Client(transport=httpx.MockTransport(servidor), follow_redirects=True)
coleta.checa_destino = lambda url: None


def lista(filtro):
    return coleta.listar_arquivos(coleta.ColetaConfig(url="https://x.gov.br/lista/", modo="pasta", caminho=filtro))


r = lista(r"despesas-municipais-\d{4}")
check([x["nome"] for x in r] == ["Despesas-Municipais-2025_1532.zip", "Despesas-Municipais-2024_1525.zip"],
      f"segue o redirecionamento e pega so os municipais ({[x['nome'] for x in r]})")
check(all(x["tipo"] == "zip" and x["url"].endswith(".zip") for x in r), "usa o endereco final do arquivo")
check(not any("estaduais" in v for v in visitas), "nao visita o que o filtro recusou")

r2 = lista(r"pagina-comum")
check(r2 == [], f"link que abre pagina (nao arquivo) e ignorado ({r2})")

r3 = lista(r"\.zip$")
check([x["nome"] for x in r3] == ["receitas_2025.zip"], f"filtro por .zip continua como antes ({[x['nome'] for x in r3]})")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
