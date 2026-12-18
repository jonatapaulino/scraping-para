"""Coleta generica: CSV, GeoJSON, paginacao por posicao ({offset}) e o "Descobrir" (cole o link e va).
Sem rede: as chamadas ao site sao trocadas por respostas de mentira."""
import json

from fastapi import HTTPException

from app import coleta, routers

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


# ------------------------------------------------------------------ GeoJSON
feicoes = {"type": "FeatureCollection", "totalFeatures": 2, "features": [
    {"type": "Feature", "id": "a.1", "geometry": {"type": "Point", "coordinates": [1, 2]}, "properties": {"state": "PA", "year": 2022, "area_km": 1.5}},
    {"type": "Feature", "id": "a.2", "geometry": None, "properties": {"state": "MT", "year": 2023, "area_km": 2.5}},
]}
l = coleta.linhas_json(feicoes)
check(len(l) == 2 and l[0] == {"state": "PA", "year": 2022, "area_km": 1.5, "feicao_id": "a.1"}, f"GeoJSON: cada feicao vira uma linha com as propriedades, sem o desenho ({l[0]})")
check("geometria" not in l[0] and "geometry.type" not in l[0], "...e a geometria nao entra por padrao")
g = coleta.linhas_json(feicoes, "", incluir_geometria=True)
check(json.loads(g[0]["geometria"]) == {"type": "Point", "coordinates": [1, 2]} and "geometria" not in g[1], "com 'incluir geometria', o desenho entra como texto; feicao sem desenho fica sem a coluna")
check(coleta.linhas_json(feicoes, "features")[1]["state"] == "MT", "caminho 'features' tambem funciona")
check(coleta.linhas_json({"dados": [{"a": 1, "b": {"c": 2}}]}) == [{"a": 1, "b.c": 2}], "JSON comum continua igual (achata os objetos)")

# ------------------------------------------------------------------ CSV
c1 = "﻿ALERTA,MES,ANO,AREAKM2\ndesmatamento,1,2008,1.15\n\ndesmatamento,2,2008,2.5\n".encode("utf-8")
r1 = coleta.linhas_csv(c1)
check(len(r1) == 2 and r1[0] == {"ALERTA": "desmatamento", "MES": "1", "ANO": "2008", "AREAKM2": "1.15"}, f"CSV com BOM e virgula; linha em branco ignorada ({r1[0]})")
c2 = "Município;Área\nSão Félix;12,5\nBelém;3,1\n".encode("latin-1")
r2 = coleta.linhas_csv(c2)
check(r2[0] == {"Município": "São Félix", "Área": "12,5"}, f"CSV em Latin-1 com ponto e virgula ({r2[0]})")
check(list(coleta.linhas_csv(b"a,a,\n1,2,3\n")[0]) == ["a", "a_2", "coluna_3"], "colunas repetidas ou sem nome ganham nomes unicos")
check(coleta.linhas_csv(b"") == [] and coleta.linhas_csv(b"\n\n") == [], "CSV vazio: nenhuma linha")
grande = "id,geom\n1," + "x" * 300_000 + "\n"
check(len(coleta.linhas_csv(grande.encode())[0]["geom"]) == 300_000, "uma coluna com mais de 128 mil caracteres (desenho) nao quebra")

# ------------------------------------------------------------------ configuracao e paginacao por posicao
try:
    coleta.ColetaConfig(url="https://x.pa.gov.br/a?startIndex={offset}")
    check(False, "{offset} sem 'passo' deveria ser recusado")
except ValueError:
    check(True, "{offset} sem 'passo' e recusado, com a explicacao")
cfg = coleta.ColetaConfig(url="https://x.pa.gov.br/a?startIndex={offset}", passo=1000, max_paginas=10)
check(cfg.modo == "json" and coleta.ColetaConfig(url="https://x.pa.gov.br/a.csv", modo="csv").modo == "csv", "modo csv aceito")

visitadas = []
paginas = {0: [{"k": 1}, {"k": 2}], 1000: [{"k": 3}], 2000: []}


def falsa(cfg_, url):
    visitadas.append(url)
    return paginas[int(url.rsplit("=", 1)[1])]


_orig = coleta._pagina
coleta._pagina = falsa
out = list(coleta.buscar_linhas(cfg))
check([r["k"] for r in out] == [1, 2, 3], f"anda de 1000 em 1000 e para na pagina vazia ({[r['k'] for r in out]})")
check([u.rsplit("=", 1)[1] for u in visitadas] == ["0", "1000", "2000"], f"{{offset}} vira 0, 1000, 2000 ({visitadas})")
visitadas.clear()
coleta._pagina = lambda cfg_, url: (visitadas.append(url), [{"k": len(visitadas)}])[1]
list(coleta.buscar_linhas(coleta.ColetaConfig(url="https://x.pa.gov.br/a?p={page}&i={offset}", passo=50, max_paginas=3, pagina_inicial=5)))
check(visitadas == ["https://x.pa.gov.br/a?p=5&i=0", "https://x.pa.gov.br/a?p=6&i=50", "https://x.pa.gov.br/a?p=7&i=100"],
      f"{{page}} e {{offset}} juntos nao se atrapalham ({visitadas})")
coleta._pagina = _orig

# ------------------------------------------------------------------ descobrir
CAPS = b"""<?xml version="1.0"?><wfs:WFS_Capabilities xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1">
<FeatureTypeList><FeatureType><Name>prodes:yearly_deforestation</Name><Title>Desmatamento anual</Title></FeatureType>
<FeatureType><Name>prodes:biome_border</Name><Title>biome_border</Title></FeatureType></FeatureTypeList></wfs:WFS_Capabilities>"""
_baixa_real, _json_real = coleta._baixa_amostra, coleta._json_de


def serve(conteudo, tipo, truncou=False):
    coleta._baixa_amostra = lambda url, cab=None: (conteudo, tipo, truncou)


serve(CAPS, "application/xml")
d = coleta.detectar("https://t.inpe.br/geoserver/ows?service=WFS&request=GetCapabilities")
check(d["tipo"] == "wfs" and [c["nome"] for c in d["camadas"]] == ["prodes:yearly_deforestation", "prodes:biome_border"] and d["sugestao"] is None,
      f"link de capacidades WFS: lista as camadas para escolher ({d['explicacao']})")

chamadas = []


def json_de(url):
    chamadas.append(url)
    if "DescribeFeatureType" in url:
        return {"featureTypes": [{"properties": [
            {"name": "state", "type": "xsd:string"}, {"name": "year", "type": "xsd:int"},
            {"name": "geom", "type": "gml:MultiPolygonPropertyType"}, {"name": "uuid", "type": "xsd:string"}]}]}
    return {"totalFeatures": 2500, "features": []}


coleta._json_de = json_de
d = coleta.detectar("https://t.inpe.br/geoserver/ows?service=WFS&request=GetCapabilities", "prodes:yearly_deforestation")
s = d["sugestao"]
check(s["modo"] == "json" and s["caminho"] == "features" and s["passo"] == 1000 and s["max_paginas"] == 3,
      f"camada WFS: JSON, 1000 por vez, 3 paginas para 2500 registros ({s['max_paginas']})")
check("propertyName=state,year,uuid" in s["url"] and "geom" not in s["url"], "pede so as colunas de dados: o desenho (geom) fica de fora")
check("sortBy=uuid" in s["url"] and "startIndex={offset}" in s["url"] and "count=1000" in s["url"], "ordena por um campo unico e pagina por startIndex")
check(coleta.ColetaConfig(**s).passo == 1000, "a sugestao e uma configuracao valida")
d = coleta.detectar("https://t.inpe.br/geoserver/ows?service=WFS&cql_filter=state%3D%27PA%27&request=GetCapabilities", "prodes:yearly_deforestation")
check("cql_filter=state%3D%27PA%27" in d["sugestao"]["url"], "o filtro (so o Para) que a pessoa pos no link continua valendo")

serve(json.dumps(feicoes).encode(), "application/geo+json")
d = coleta.detectar("https://x.pa.gov.br/dados.geojson")
check(d["tipo"] == "geojson" and d["sugestao"]["caminho"] == "features" and "desenho" in d["explicacao"], f"GeoJSON reconhecido ({d['explicacao']})")
serve(b'{"dados": {"itens": [{"a": 1}, {"a": 2}]}}', "application/json")
d = coleta.detectar("https://x.pa.gov.br/api")
check(d["tipo"] == "json" and "2 registro" in d["explicacao"], f"JSON de API reconhecido ({d['explicacao']})")
serve(b'{"vazio": 1}', "application/json")
check(coleta.detectar("https://x.pa.gov.br/api")["tipo"] == "json", "JSON de um registro so tambem")
serve(c1, "text/csv")
d = coleta.detectar("https://x.pa.gov.br/a")
check(d["tipo"] == "csv" and d["sugestao"] == {"modo": "csv", "url": "https://x.pa.gov.br/a"}, f"CSV reconhecido pelo tipo ({d['explicacao']})")
serve(c1, "application/octet-stream")
check(coleta.detectar("https://x.pa.gov.br/a/dados.csv")["tipo"] == "csv", "CSV reconhecido pelo nome do arquivo")
tabela = b"<html><body><table><tr><th>a</th></tr><tr><td>1</td></tr><tr><td>2</td></tr></table></body></html>"
serve(tabela, "text/html; charset=utf-8".split(";")[0])
d = coleta.detectar("https://x.pa.gov.br/p")
check(d["tipo"] == "tabela_html" and d["sugestao"]["modo"] == "tabela_html" and not d["sugestao"].get("renderizar"), "pagina com tabela: modo tabela")
painel = b"<html><head><script src=a.js></script><script src=b.js></script><script>x</script></head><body><div id=app></div></body></html>"
serve(painel, "text/html")
d = coleta.detectar("https://x.pa.gov.br/painel")
check(d["tipo"] == "javascript" and d["sugestao"] is None and d["investigar"] is True,
      "painel feito em JavaScript: manda o detetive investigar (em vez de chutar um modo)")
serve(b"<html><body>oi</body></html>", "text/html")
check(coleta.detectar("https://x.pa.gov.br/p")["sugestao"] is None, "pagina sem nada: nao inventa sugestao")
serve(b"%PDF-1.4", "application/pdf")
d = coleta.detectar("https://x.pa.gov.br/a.pdf")
check(d["tipo"] == "arquivo" and d["sugestao"]["modo"] == "pasta", "PDF: e um arquivo - sugere baixar como esta (modo pasta), nao ler como tabela")
serve(b'{"a": ', "application/json", truncou=True)
check(coleta.detectar("https://x.pa.gov.br/grande")["sugestao"]["modo"] == "json", "JSON grande demais para ler inteiro: sugere o modo JSON mesmo assim")

for ruim in ("gopher://x.pa.gov.br/a", "x.pa.gov.br/a", ""):
    try:
        coleta.detectar(ruim)
        check(False, f"endereco invalido deveria ser recusado: {ruim!r}")
    except ValueError:
        check(True, f"endereco invalido recusado: {ruim!r}")

# ------------------------------------------------------------------ o endpoint do painel
coleta._baixa_amostra, coleta._json_de = _baixa_real, _json_real  # volta as funcoes de verdade
try:
    routers.detectar_coleta(routers.DetectarIn(url="http://localhost:9000/x"))
    check(False, "endereco interno deveria ser bloqueado")
except HTTPException as e:
    check(e.status_code == 400 and "bloqueado" in e.detail, f"o endpoint nao deixa olhar a rede interna do sistema ({e.detail})")

raise SystemExit(1 if falhas else 0)
