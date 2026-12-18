"""Modo detetive: o Chrome (de mentira aqui) anota o que a pagina baixa por tras e o sistema escolhe o que a coleta
consegue repetir sozinha. Tambem: ArcGIS e dicas de paginacao nas URLs. Sem rede nem Chrome."""
import json

from fastapi import HTTPException

from app import coleta, routers

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


# ------------------------------------------------------------------ paginacao na URL
p = coleta._paginar("https://x.gov.br/api/dados?ano=2024&page=3&limit=50")
check(p == {"url": "https://x.gov.br/api/dados?ano=2024&page={page}&limit=50", "pagina_inicial": 3, "max_paginas": 1000}, f"page=3 vira {{page}} ({p})")
p = coleta._paginar("https://x.gov.br/api?offset=0&limit=200&q=a")
check(p == {"url": "https://x.gov.br/api?offset={offset}&limit=200&q=a", "passo": 200, "max_paginas": 5000}, f"offset + limit viram {{offset}} e passo 200 ({p})")
check(coleta._paginar("https://x.gov.br/api?ano=2024") == {"url": "https://x.gov.br/api?ano=2024"}, "sem parametro de pagina: URL intacta")
check(coleta._paginar("https://x.gov.br/api?offset=0") == {"url": "https://x.gov.br/api?offset=0"}, "offset sem limite conhecido: nao inventa o passo")
check("{page}" in coleta._paginar("https://x.gov.br/a?pagina=1")["url"], "'pagina' (portugues) tambem")

# ------------------------------------------------------------------ ArcGIS
a = coleta._arcgis("https://services.arcgis.com/abc/arcgis/rest/services/Obras/FeatureServer/0")
check(a and a["passo"] == 1000 and "returnGeometry=false" in a["url"] and "resultOffset={offset}" in a["url"] and a["caminho"] == "features",
      "camada ArcGIS: sem desenho, paginada por resultOffset")
check(coleta._arcgis("https://services.arcgis.com/abc/FeatureServer/0/query?where=1%3D1&f=json")["url"].startswith("https://services.arcgis.com/abc/FeatureServer/0/query"),
      "o link de consulta de uma camada tambem e reconhecido")
check(coleta._arcgis("https://x.gov.br/api/dados") is None, "link comum nao e ArcGIS")
arc = {"features": [{"attributes": {"OBJECTID": 1, "nome": "A"}, "geometry": {"x": 1, "y": 2}},
                    {"attributes": {"OBJECTID": 2, "nome": "B"}, "geometry": {"x": 3, "y": 4}}]}
l = coleta.linhas_json(arc)
check(l == [{"OBJECTID": 1, "nome": "A"}, {"OBJECTID": 2, "nome": "B"}], f"linhas ArcGIS: so os atributos, sem o desenho ({l})")
check("geometria" in coleta.linhas_json(arc, "", incluir_geometria=True)[0], "...e com 'incluir geometria' o desenho entra")
check(coleta.linhas_json({"attributes": {"a": 1}}) == [{"attributes.a": 1}], "JSON comum com a palavra 'attributes' nao e confundido com ArcGIS")
d = coleta.detectar("https://services.arcgis.com/abc/arcgis/rest/services/Obras/FeatureServer/0")
check(d["tipo"] == "arcgis" and d["sugestao"]["passo"] == 1000, "colar o link de uma camada ArcGIS ja monta a coleta")

# ------------------------------------------------------------------ detetive
dados = json.dumps([{"municipio": "Belem", "area": 1.5}, {"municipio": "Moju", "area": 2.5}, {"municipio": "Portel", "area": 3.5}])
muitos = json.dumps({"itens": [{"id": i, "v": i * 2} for i in range(40)]})
csv_ = "ano,valor\n2020,1\n2021,2\n2022,3\n"
pequeno = json.dumps({"versao": "1.0", "tema": "escuro"})
vistos = [
    {"url": "https://x.gov.br/api/pequeno?page=1&limit=3", "status": 200, "ct": "application/json", "metodo": "GET", "tipo": "xhr", "tamanho": len(dados), "corpo": dados},
    {"url": "https://x.gov.br/api/grande", "status": 200, "ct": "application/json", "metodo": "GET", "tipo": "fetch", "tamanho": len(muitos), "corpo": muitos},
    {"url": "https://x.gov.br/dados/serie.csv", "status": 200, "ct": "text/csv", "metodo": "GET", "tipo": "xhr", "tamanho": len(csv_), "corpo": csv_},
    {"url": "https://x.gov.br/api/restrito", "status": 200, "ct": "application/json", "metodo": "GET", "tipo": "xhr", "tamanho": len(muitos), "corpo": muitos},
    {"url": "https://x.gov.br/config.json", "status": 200, "ct": "application/json", "metodo": "GET", "tipo": "fetch", "tamanho": len(pequeno), "corpo": pequeno},
    {"url": "https://www.google-analytics.com/collect?x=1", "status": 200, "ct": "application/json", "metodo": "GET", "tipo": "xhr", "tamanho": len(dados), "corpo": dados},
    {"url": "https://x.gov.br/api/graphql", "status": 200, "ct": "application/json", "metodo": "POST", "tipo": "fetch", "tamanho": len(dados), "corpo": dados},
    {"url": "https://x.gov.br/api/sumiu", "status": 404, "ct": "application/json", "metodo": "GET", "tipo": "xhr", "tamanho": None, "corpo": None},
    {"url": "https://x.gov.br/", "status": 200, "ct": "text/html", "metodo": "GET", "tipo": "document", "tamanho": 100, "corpo": None},
    {"url": "https://servicos.arcgis.com/a/arcgis/rest/services/Obras/FeatureServer/0/query?f=json", "status": 200, "ct": "application/json", "metodo": "GET", "tipo": "xhr",
     "tamanho": len(json.dumps(arc)), "corpo": json.dumps(arc)},
]
sinais = {"titulo": "Painel", "senha": False, "captcha": False, "tabelas": 0, "links": ["https://x.gov.br/baixar/base.csv", "https://x.gov.br/baixar/leia.pdf", "https://x.gov.br/x/y.zip"]}
coleta._navegador = lambda url: {"vistos": vistos, "sinais": sinais, "urlFinal": url}


def replay(url):
    if "restrito" in url:
        raise ValueError("HTTP 401")
    for v in vistos:
        if v["url"] == url and v["corpo"]:
            return v["corpo"].encode(), v["ct"], False
    raise ValueError("nao veio")


coleta._baixa_amostra = replay
r = coleta.investigar("https://painel.gov.br/")
urls = [c["url"] for c in r["candidatas"]]
check(r["tipo"] == "investigacao" and urls[0] == "https://x.gov.br/api/grande", f"a fonte com mais registros vem primeiro ({urls[:2]})")
check(not any("analytics" in u or "config.json" in u or "graphql" in u or "sumiu" in u for u in urls), "ruido, configuracao pequena, POST e erro 404 ficam de fora")
por = {c["url"]: c for c in r["candidatas"]}
check(por["https://x.gov.br/api/grande"]["replicavel"] and por["https://x.gov.br/api/grande"]["registros"] == 40, "fonte que a coleta repete sozinha: marcada, com a contagem")
res = por["https://x.gov.br/api/restrito"]
check(res["replicavel"] is False and "401" in res["motivo"] and res["sugestao"] is None, f"a que so funciona com o navegador e marcada como nao repetivel ({res['motivo']})")
check(por["https://x.gov.br/api/pequeno?page=1&limit=3"]["sugestao"]["url"].endswith("page={page}&limit=3"), "a que ja tem 'page=' vira paginada")
check(por["https://x.gov.br/dados/serie.csv"]["sugestao"] == {"modo": "csv", "url": "https://x.gov.br/dados/serie.csv"}, "CSV: modo csv")
arcc = por["https://servicos.arcgis.com/a/arcgis/rest/services/Obras/FeatureServer/0/query?f=json"]
check(arcc["sugestao"]["passo"] == 1000 and "resultOffset={offset}" in arcc["sugestao"]["url"], "ArcGIS achado por tras do painel: coleta paginada pronta")
check(all(coleta.ColetaConfig(url=c["url"], **{k: v for k, v in c["sugestao"].items() if k != "url"}) for c in r["candidatas"] if c["sugestao"]),
      "toda sugestao e uma configuracao valida")
check([a["nome"] for a in r["arquivos"]] == ["base.csv", "leia.pdf", "y.zip"] and r["arquivos"][0]["sugestao"]["modo"] == "csv" and r["arquivos"][1]["sugestao"]["modo"] == "pasta"
      and r["arquivos"][2]["sugestao"]["modo"] == "pasta" and r["pasta"] == {"modo": "pasta", "url": "https://painel.gov.br/"},
      "arquivos oferecidos na pagina: o CSV vira CSV; zip e pdf viram 'pasta' (baixados como estao)")
check("repetir sozinha" in r["explicacao"] and "3 arquivo" in r["explicacao"], f"a explicacao resume: {r['explicacao']}")
check(r["bloqueios"] == [], "pagina sem CAPTCHA nem login: sem avisos")

sinais.update({"captcha": True, "senha": True})
r = coleta.investigar("https://painel.gov.br/")
check(any("CAPTCHA" in b and "contornar" in b for b in r["bloqueios"]) and any("login" in b for b in r["bloqueios"]), "CAPTCHA e login sao avisados, com a recusa de contornar")
sinais.update({"captcha": False, "senha": False})
vistos_original = list(vistos)
vistos[:] = [{"url": "https://wabi-brazil-south-api.analysis.windows.net/public/reports/querydata", "status": 200, "ct": "application/json", "metodo": "POST", "tipo": "fetch", "tamanho": 5, "corpo": "{}"}]
r = coleta.investigar("https://app.powerbi.com/view?r=abc")
check(any("Power BI" in b for b in r["bloqueios"]) and r["candidatas"] == [], "Power BI: avisa que e fechado, sem inventar fonte")
vistos[:] = [{"url": "https://x.gov.br/a", "status": 401, "ct": "application/json", "metodo": "GET", "tipo": "xhr", "tamanho": None, "corpo": None},
             {"url": "https://x.gov.br/b", "status": 403, "ct": "application/json", "metodo": "GET", "tipo": "xhr", "tamanho": None, "corpo": None}]
sinais.update({"links": [], "tabelas": 2})
r = coleta.investigar("https://painel.gov.br/")
check(any("401/403" in b for b in r["bloqueios"]) and "2 tabela" in r["explicacao"], "chamadas recusadas: avisa; sem API mas com tabela na tela: indica o modo tabela com JavaScript")
vistos[:] = vistos_original

# ------------------------------------------------------------------ o que o Descobrir faz com paginas de JavaScript
coleta._baixa_amostra = lambda url, cab=None: (b"<html><head><script src=a.js></script><script src=b.js></script><script>x</script></head><body></body></html>", "text/html", False)
d = coleta.detectar("https://painel.gov.br/")
check(d["tipo"] == "javascript" and d["investigar"] is True and d["sugestao"] is None, "pagina em JavaScript: o Descobrir manda investigar (nao chuta modo)")

# ------------------------------------------------------------------ seguranca
for ruim in ("ftp://x.gov.br/a", "x.gov.br"):
    try:
        coleta.investigar(ruim)
        check(False, f"endereco invalido recusado: {ruim}")
    except ValueError:
        check(True, f"endereco invalido recusado: {ruim}")
try:
    routers.investigar_coleta(routers.DetectarIn(url="http://localhost:3000/x"))
    check(False, "endereco interno deveria ser bloqueado")
except HTTPException as e:
    check(e.status_code == 400 and "bloqueado" in e.detail, f"o detetive nao abre a rede interna do sistema ({e.detail})")
check("setRequestInterception" in coleta._JS_DETETIVE and "bloqueado(" in coleta._JS_DETETIVE,
      "dentro do Chrome tambem: enderecos internos sao barrados (redirecionamentos e chamadas da propria pagina)")

raise SystemExit(1 if falhas else 0)
