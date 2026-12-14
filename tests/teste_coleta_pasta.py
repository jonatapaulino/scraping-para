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

# ------------------------------------------------------------------ FTP
import ftplib
import hashlib
import io


class FtpFalso:
    ARQ = {"/pub/dados/BASE01.dbc": b"DBC" * 700, "/pub/dados/BASE02.dbc": b"X" * 50, "/pub/dados/leia.txt": b"oi",
           "/pub/dados/ant/VELHO.zip": b"PK\x03\x04" + b"0" * 20}
    PASTAS = {
        "/pub/dados/": ["-rw-r--r--   1 ftp  ftp      2100 Jan 10  2024 BASE01.dbc",
                        "-rw-r--r--   1 ftp  ftp        50 Jan 10  2024 BASE02.dbc",
                        "-rw-r--r--   1 ftp  ftp         2 Jan 10  2024 leia.txt",
                        "drwxr-xr-x   2 ftp  ftp      4096 Jan 10  2024 ant",
                        "drwxr-xr-x   2 ftp  ftp      4096 Jan 10  2024 .",
                        "lrwxrwxrwx   1 ftp  ftp         3 Jan 10  2024 atalho -> ant"],
        "/pub/dados/ant/": ["12-13-24  10:11AM       <DIR>          sub",
                            "12-13-24  10:11AM               24 VELHO.zip"],
        "/pub/dados/ant/sub/": ["12-13-24  10:11AM                5 fundo.csv"],
    }
    truncar = False

    def __enter__(self): return self
    def __exit__(self, *a): return False

    def cwd(self, p):
        if p.rstrip("/") + "/" not in self.PASTAS:
            raise ftplib.error_perm("550 nao e pasta")

    def retrlines(self, cmd, cb):
        for ln in self.PASTAS[cmd.split(" ", 1)[1]]:
            cb(ln)

    def voidcmd(self, c): return "200"

    def size(self, p):
        if p not in self.ARQ:
            raise ftplib.error_perm("550 sem arquivo")
        return len(self.ARQ[p]) + (7 if self.truncar else 0)

    def retrbinary(self, cmd, cb, blocksize=8192):
        p = cmd.split(" ", 1)[1]
        if p not in self.ARQ:
            raise ftplib.error_perm("550 sem arquivo")
        dados = self.ARQ[p]
        for i in range(0, len(dados), 500):
            cb(dados[i:i + 500])


conexoes = []
coleta._conectar_ftp = lambda host, porta: (conexoes.append((host, porta)), FtpFalso())[1]


def fcfg(**kw):
    return coleta.ColetaConfig(url="ftp://ftp.exemplo.gov.br/pub/dados/", modo="pasta", **kw)


check(fcfg().url.startswith("ftp://"), "ftp:// aceito no modo pasta")
try:
    coleta.ColetaConfig(url="ftp://ftp.exemplo.gov.br/x/", modo="csv")
    check(False, "ftp fora do modo pasta deveria ser recusado")
except ValueError:
    check(True, "ftp:// fora do modo pasta e recusado")
f1 = coleta.listar_ftp(fcfg())
check(sorted(x["nome"] for x in f1) == ["BASE01.dbc", "BASE02.dbc", "leia.txt"], f"FTP, 1 pasta: so os arquivos (sem '.', sem atalho, sem entrar em subpasta) ({[x['nome'] for x in f1]})")
check(f1[0]["url"] == "ftp://ftp.exemplo.gov.br/pub/dados/BASE01.dbc" and f1[0]["tamanho"] == 2100 and f1[0]["tipo"] == "dbc", f"url, tipo e tamanho ({f1[0]})")
f2 = coleta.listar_ftp(fcfg(max_paginas=5))
check(sorted(x["nome"] for x in f2) == ["BASE01.dbc", "BASE02.dbc", "VELHO.zip", "fundo.csv", "leia.txt"], f"com subpastas (listagem estilo Windows tambem) ({[x['nome'] for x in f2]})")
check([x["tamanho"] for x in f2 if x["nome"] == "fundo.csv"] == [5], "tamanho lido no formato Windows")
f3 = coleta.listar_ftp(fcfg(max_paginas=5, caminho=r"\.dbc$"))
check(sorted(x["nome"] for x in f3) == ["BASE01.dbc", "BASE02.dbc"], "filtro por nome no FTP")
f4 = coleta.listar_ftp(coleta.ColetaConfig(url="ftp://ftp.exemplo.gov.br/pub/dados/BASE01.dbc", modo="pasta"))
check(len(f4) == 1 and f4[0]["nome"] == "BASE01.dbc" and f4[0]["tamanho"] == 2100, "link direto de arquivo FTP")
check(coleta.testar(fcfg())["colunas"] == ["nome", "tipo", "url", "tamanho"], "Testar mostra nome, tipo, url e tamanho")
check(conexoes and conexoes[0] == ("ftp.exemplo.gov.br", 21), f"conecta no host e porta certos ({conexoes[:1]})")
# coleta paginada: a pagina que falha e tentada de novo, sem recomecar as anteriores
pedidas, quedas = [], [1]
_original, coleta.ESPERAS_PAGINA = coleta._pagina, (0, 0)


def _instavel(cfg, url):
    pedidas.append(url)
    if url.endswith("p=2") and quedas:
        quedas.pop()
        raise httpx.ReadTimeout("lento")
    n = int(url.rsplit("=", 1)[1])
    return [{"n": n}] if n <= 3 else []


coleta._pagina = _instavel
pag = coleta.ColetaConfig(url="https://x.gov.br/a?p={page}", modo="json", max_paginas=10)
check([x["n"] for x in coleta.buscar_linhas(pag)] == [1, 2, 3] and pedidas.count("https://x.gov.br/a?p=1") == 1
      and pedidas.count("https://x.gov.br/a?p=2") == 2, f"so a pagina 2 e repetida ({pedidas})")
coleta._pagina = _original
check(coleta._nome_legivel("Norte\xf4.7z") == "Norte\xf4.7z" and coleta._nome_legivel("Ma\xc3\xa7a.csv") == "Ma\xe7a.csv",
      "nome de FTP: latin-1 fica como esta, UTF-8 e recomposto")
d = coleta.detectar("ftp://ftp.exemplo.gov.br/pub/dados/")
check(d["tipo"] == "ftp" and d["sugestao"] == {"modo": "pasta", "url": "ftp://ftp.exemplo.gov.br/pub/dados/"}, "Descobrir reconhece ftp://")

# baixar
tmp, sha = io.BytesIO(), hashlib.sha256()
n, ini = coleta.baixar_ftp("ftp://ftp.exemplo.gov.br/pub/dados/BASE01.dbc", tmp, sha)
check(n == 2100 and tmp.getvalue() == b"DBC" * 700 and ini[:3] == b"DBC" and sha.hexdigest() == hashlib.sha256(b"DBC" * 700).hexdigest(),
      "download FTP: bytes, tamanho, primeiros bytes e hash conferem")
try:
    coleta.baixar_ftp("ftp://ftp.exemplo.gov.br/pub/dados/nao-existe.dbc", io.BytesIO(), hashlib.sha256())
    check(False, "arquivo inexistente deveria falhar")
except ftplib.error_perm:
    check(True, "arquivo inexistente: erro permanente (vira 'link quebrado')")
FtpFalso.truncar = True
try:
    coleta.baixar_ftp("ftp://ftp.exemplo.gov.br/pub/dados/BASE01.dbc", io.BytesIO(), hashlib.sha256())
    check(False, "arquivo truncado deveria falhar")
except ConnectionError:
    check(True, "arquivo menor que o servidor anuncia: erro transitorio (tenta de novo)")
FtpFalso.truncar = False

# rede interna e barrada
coleta._conectar_ftp = _orig = coleta.__dict__["_conectar_ftp"]
import importlib
importlib.reload(coleta)
try:
    coleta.listar_ftp(coleta.ColetaConfig(url="ftp://localhost/pub/", modo="pasta"))
    check(False, "ftp interno deveria ser bloqueado")
except ValueError as e:
    check("bloqueado" in str(e), "ftp para a rede interna e bloqueado")

raise SystemExit(1 if falhas else 0)
