"""Modo 'pasta': acha os arquivos que uma pagina oferece (zip, planilhas...) e os baixa como estao. E o detetive
que clica nas abas. Sem rede nem Chrome."""
import httpx

from app import coleta, http_client

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


PAGINAS = {
    "https://dados.gov.br/pub/": """<html><body>
        <a href="?C=N;O=D">Nome</a><a href="../">Parent</a><a href="#topo">topo</a>
        <a href="2025/">2025/</a><a href="2024/">2024/</a>
        <a href="leia-me.txt">leia-me</a><a href="base_geral.zip">base_geral.zip</a>
        <a href="https://outro.org/externo.csv">externo</a><a href="tabela.xlsx?v=2">tabela</a>
        <a href="http://localhost/segredo.zip">interno</a><a href="mailto:a@b.c">mail</a></body></html>""",
    "https://dados.gov.br/pub/2025/": '<a href="01.zip">01.zip</a><a href="02.zip">02.zip</a><a href="01.zip">de novo</a><a href="../">..</a>',
    "https://dados.gov.br/pub/2024/": '<a href="12.zip">12.zip</a><a href="base_geral.zip">dup</a>',
}
visitadas = []


def handler(req):
    visitadas.append(str(req.url))
    corpo = PAGINAS.get(str(req.url))
    return httpx.Response(200 if corpo else 404, text=corpo or "nao")


http_client.new_client = lambda *a, **k: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def cfg(**kw):
    return coleta.ColetaConfig(url="https://dados.gov.br/pub/", modo="pasta", **kw)


a = coleta.listar_arquivos(cfg())
nomes = sorted(x["nome"] for x in a)
check(nomes == ["base_geral.zip", "externo.csv", "tabela.xlsx"], f"1 pagina: zip, csv e xlsx; sem txt, sem mailto, sem link interno ({nomes})")
check(all(x["url"].startswith("http") and x["tipo"] for x in a), "cada arquivo tem nome, tipo e url")
check(len(visitadas) == 1, "com max_paginas=1 nao entra nas subpastas")

visitadas.clear()
b = coleta.listar_arquivos(cfg(max_paginas=10))
nomes = sorted(x["nome"] for x in b)
check(nomes == ["01.zip", "02.zip", "12.zip", "base_geral.zip", "base_geral.zip", "externo.csv", "tabela.xlsx"],
      f"com subpastas: acha os de dentro; link repetido conta uma vez; mesmo nome em pastas diferentes = 2 arquivos ({nomes})")
check(not any(u.endswith("/pub/../") or u == "https://dados.gov.br/" for u in visitadas), "nunca sobe para a pasta de cima")
check(len(visitadas) == 3, f"visita a pasta e as 2 subpastas ({len(visitadas)})")

visitadas.clear()
c = coleta.listar_arquivos(cfg(max_paginas=10, caminho=r"^0\d\.zip$"))
check(sorted(x["nome"] for x in c) == ["01.zip", "02.zip"], "o filtro (regex no nome) escolhe so alguns")
d = coleta.listar_arquivos(cfg(caminho=r"\.txt$"))
check([x["nome"] for x in d] == ["leia-me.txt"], "com filtro, vale qualquer extensao (ate .txt)")

# o proprio link e um arquivo
e = coleta.listar_arquivos(coleta.ColetaConfig(url="https://dados.gov.br/pub/base_geral.zip", modo="pasta"))
check(len(e) == 1 and e[0]["nome"] == "base_geral.zip" and e[0]["tipo"] == "zip", "link direto de arquivo: so ele")

# pre-visualizacao e leitura de linhas pela mesma porta
t = coleta.testar(cfg())
check(t["total_na_pagina"] == 3 and t["colunas"] == ["nome", "tipo", "url"], f"Testar mostra nome/tipo/url ({t['colunas']})")
check([l["url"] for l in coleta.buscar_linhas(cfg())] == [x["url"] for x in a], "buscar_linhas devolve os mesmos arquivos")

# detectar
coleta._baixa_amostra = lambda url, cab=None: (PAGINAS["https://dados.gov.br/pub/"].encode(), "text/html", False)
r = coleta.detectar("https://dados.gov.br/pub/")
check(r["tipo"] == "pasta" and r["sugestao"] == {"modo": "pasta", "url": "https://dados.gov.br/pub/"}, f"pagina com links de arquivos vira sugestao de pasta ({r['tipo']})")
coleta._baixa_amostra = lambda url, cab=None: (b"PK\x03\x04" + b"0" * 50, "application/zip", False)
r = coleta.detectar("https://dados.gov.br/pub/base_geral.zip")
check(r["tipo"] == "arquivo" and r["sugestao"]["modo"] == "pasta", "colar o link de um zip tambem funciona")
coleta._baixa_amostra = lambda url, cab=None: (b"<html><body>" + b"<table><tr><td>1</td></tr>" * 4 + b'<a href="x.zip">x</a></table></body></html>', "text/html", False)
check(coleta.detectar("https://dados.gov.br/t")["tipo"] == "tabela_html", "pagina com tabela continua sendo tabela (tem prioridade)")

# detetive: clica nas abas
js = coleta._JS_DETETIVE
check("e.click()" in js and "[role=tab]" in js and "cliques" in js, "o detetive clica em abas e botoes e conta os cliques")
check("RUIM" in js and "sair|logout" in js and "e.closest('form')" in js, "...mas nao clica em sair, excluir, enviar, formularios")
check("startsWith('#')" in js and "page.url().split('#')[0] !== inicial" in js, "...nem em links que saem da pagina (para se a pagina mudar)")
check("page.on('dialog'" in js, "...e fecha janelinhas de confirmacao sem aceitar")
coleta._navegador = lambda url: {"vistos": [], "sinais": {"titulo": "P", "cliques": 7, "links": ["https://x.gov.br/a.zip"]}, "urlFinal": url}
r = coleta.investigar("https://x.gov.br/painel")
check("7 aba" in r["explicacao"] and r["cliques"] == 7, f"avisa quantas abas foram clicadas ({r['explicacao']})")
check(r["pasta"] == {"modo": "pasta", "url": "https://x.gov.br/painel"}, "oferece usar a pagina inteira como pasta")

raise SystemExit(1 if falhas else 0)
