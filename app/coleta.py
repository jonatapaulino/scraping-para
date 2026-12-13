"""Coleta generica de dados de qualquer site, configurada pelo painel (sem codigo).

Modos:
- ``json``: a URL devolve JSON (API) — a lista de registros e achada sozinha
  ou apontada por ``caminho`` (ex.: ``dados.itens``). GeoJSON (``FeatureCollection``) tambem:
  cada feicao vira uma linha com as suas propriedades; a geometria so entra se pedida.
- ``csv``: a URL devolve um CSV (separador e codificacao sao detectados).
- ``tabela_html``: a pagina tem uma <table> — vira linhas/colunas (a tabela
  com mais linhas, ou a escolhida por ``caminho`` = seletor CSS).

- ``arquivos``: como ``json``, mas em vez de gerar CSV baixa os arquivos citados
  em cada registro: link do Google Drive / planilha do Google, ou, quando o
  registro nao traz link, o arquivo guardado pelo proprio portal
  (``/files/DOC-<id>``). Ver ``urls_de_arquivos``.

Paginacao: ponha ``{page}`` na URL (ex.: ``https://x/api?pagina={page}``);
a coleta anda pagina a pagina ate vir vazia/repetida ou chegar em ``max_paginas``.
Para APIs que paginam por posicao (WFS: ``startIndex``), ponha ``{offset}`` e o ``passo`` (registros por
pagina): ``{offset}`` vira 0, passo, 2*passo...

``detectar(url)`` olha um link e sugere a configuracao (modo, caminho, paginacao): e o "cole o link e va".
"""
import csv
import hashlib
import io
import ipaddress
import json
import math
import re
import socket
import time
from functools import lru_cache
from typing import Iterator, Literal
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, field_validator, model_validator

from app import http_client


class ColetaConfig(BaseModel):
    url: str = Field(max_length=2000)
    modo: Literal["json", "csv", "tabela_html", "arquivos"] = "json"
    # json: caminho ate a lista ("dados.itens"; vazio = autodetecta)
    # tabela_html: seletor CSS da tabela (vazio = a tabela com mais linhas)
    caminho: str = Field(default="", max_length=255)
    max_paginas: int = Field(default=1, ge=1, le=5000)
    pagina_inicial: int = Field(default=1, ge=0, le=1_000_000)
    renderizar: bool = False  # tabela_html: carrega via Chrome headless (paginas com JS)
    cabecalhos: str = Field(default="", max_length=2000)  # "Nome: valor" por linha
    passo: int = Field(default=0, ge=0, le=100_000)  # registros por pagina, para {offset} na URL
    incluir_geometria: bool = False  # GeoJSON: guarda o desenho (coluna "geometria"); padrao: so as propriedades

    @field_validator("url")
    @classmethod
    def _url_ok(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^https?://[^\s/]+", v):
            raise ValueError("URL invalida — use http(s)://host/caminho")
        return v

    @field_validator("caminho", "cabecalhos")
    @classmethod
    def _trim(cls, v: str) -> str:
        return v.strip()

    @model_validator(mode="after")
    def _offset_precisa_de_passo(self):
        if "{offset}" in self.url and self.passo < 1:
            raise ValueError("Com {offset} na URL, informe o 'passo' (quantos registros vem por página)")
        return self


def _cabecalhos(cfg: ColetaConfig) -> dict:
    out = {}
    for linha in cfg.cabecalhos.splitlines():
        nome, sep, valor = linha.partition(":")
        if sep and nome.strip():
            out[nome.strip()] = valor.strip()
    return out


# ---------- extracao ----------


def _achata(obj: dict, prefixo: str = "") -> dict:
    out = {}
    for k, v in obj.items():
        chave = f"{prefixo}{k}"
        if isinstance(v, dict):
            out.update(_achata(v, chave + "."))
        elif isinstance(v, list):
            out[chave] = json.dumps(v, ensure_ascii=False)
        else:
            out[chave] = v
    return out


def _eh_feicao(x) -> bool:
    return isinstance(x, dict) and x.get("type") == "Feature" and isinstance(x.get("properties"), dict)


def _registros(lista: list, incluir_geometria: bool = False) -> list[dict]:
    out = []
    for x in lista:
        if _eh_feicao(x):  # GeoJSON: as propriedades viram colunas; o desenho so se pedido (pesa muito)
            r = _achata(x["properties"])
            if x.get("id") not in (None, ""):
                r.setdefault("feicao_id", x["id"])
            if incluir_geometria and x.get("geometry"):
                r["geometria"] = json.dumps(x["geometry"], ensure_ascii=False, separators=(",", ":"))
            out.append(r)
        else:
            out.append(_achata(x) if isinstance(x, dict) else {"valor": x})
    return out


csv.field_size_limit(50_000_000)  # uma coluna de geometria pode passar do limite padrao (128 mil)


def linhas_csv(dados: bytes) -> list[dict]:
    """CSV -> linhas. Detecta a codificacao (UTF-8 com/sem BOM, senao Latin-1) e o separador (, ; tab |)."""
    try:
        texto = dados.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = dados.decode("latin-1")
    if not texto.strip():
        return []
    primeira = texto.splitlines()[0]
    separador = max(",;\t|", key=primeira.count)
    linhas = list(csv.reader(io.StringIO(texto), delimiter=separador))
    cabecalho = _unicos([c.strip() for c in linhas[0]])
    return [dict(zip(cabecalho, r)) for r in linhas[1:] if any(c.strip() for c in r)]


def linhas_json(data, caminho: str = "", incluir_geometria: bool = False) -> list[dict]:
    if caminho:
        atual = data
        for parte in caminho.split("."):
            if isinstance(atual, dict) and parte in atual:
                atual = atual[parte]
            elif isinstance(atual, list) and parte.isdigit() and int(parte) < len(atual):
                atual = atual[int(parte)]
            else:
                raise ValueError(f"Caminho '{caminho}' nao existe na resposta (parou em '{parte}')")
        data = atual
    if isinstance(data, list):
        return _registros(data, incluir_geometria)
    if isinstance(data, dict):
        if caminho:
            return _registros([data], incluir_geometria)
        # autodetecta: primeira lista de objetos (busca em largura)
        fila = [data]
        while fila:
            d = fila.pop(0)
            for v in d.values():
                if isinstance(v, list) and v and all(isinstance(i, dict) for i in v):
                    return _registros(v, incluir_geometria)
            fila.extend(v for v in d.values() if isinstance(v, dict))
        return _registros([data], incluir_geometria)  # resposta unica: 1 registro
    raise ValueError("A resposta JSON nao e uma lista nem um objeto")


def _unicos(nomes: list[str]) -> list[str]:
    vistos: dict[str, int] = {}
    out = []
    for i, n in enumerate(nomes, 1):
        n = n or f"coluna_{i}"
        vistos[n] = vistos.get(n, 0) + 1
        out.append(n if vistos[n] == 1 else f"{n}_{vistos[n]}")
    return out


def linhas_tabela(html: str, seletor: str = "", base_url: str = "") -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    if seletor:
        achados = soup.select(seletor)
        tabelas = [e if e.name == "table" else e.find("table") for e in achados]
        tabelas = [t for t in tabelas if t is not None]
    else:
        tabelas = soup.find_all("table")
    if not tabelas:
        raise ValueError(
            f"Nenhuma tabela encontrada{f' com o seletor {seletor!r}' if seletor else ''} — "
            "se a pagina carrega os dados por JavaScript, marque 'página com JavaScript'"
        )
    tabela = max(tabelas, key=lambda t: len(t.find_all("tr")))
    cabecalho, linhas = None, []
    for tr in tabela.find_all("tr"):
        cels = tr.find_all(["th", "td"])
        textos = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in cels]
        if not any(textos):
            continue
        if cabecalho is None:
            cabecalho = _unicos(textos)
            continue
        linha = dict(zip(cabecalho, textos))
        for nome, c in zip(cabecalho, cels):
            a = c.find("a", href=True)
            if a and not a["href"].lower().startswith(("javascript:", "#", "mailto:")):
                linha[f"{nome} (link)"] = urljoin(base_url, a["href"])
        linhas.append(linha)
    return linhas


# ---------- protecao: a coleta nao pode ler os servicos internos ----------
# Sem isso, "Testar" com http://minio:9000, http://rabbitmq:15672 ou
# http://host.docker.internal:5432 devolvia o conteudo dos servicos do proprio
# sistema. Redes privadas comuns (10.x, 192.168.x) continuam liberadas — podem
# ser intranet de orgao; so a rede interna do Docker e bloqueada.

_HOSTS_BLOQUEADOS = {"host.docker.internal", "gateway.docker.internal", "metadata.google.internal"}


@lru_cache(maxsize=1)
def _rede_docker():
    """Sub-rede do proprio container (/16) — onde vivem os servicos internos."""
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(socket.gethostname()))
        if ip.is_private:
            return ipaddress.ip_network(f"{ip}/16", strict=False)
    except (OSError, ValueError):
        pass
    return None


def checa_destino(url: str) -> None:
    """ValueError se a URL aponta para o proprio sistema/rede interna."""
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    msg = f"Endereço interno bloqueado por segurança: {host or url}"
    if not host or host in _HOSTS_BLOQUEADOS or host.endswith(".localhost"):
        raise ValueError(msg)
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is None and "." not in host:
        raise ValueError(msg)  # nomes sem dominio: localhost, minio, postgres...
    try:
        ips = {ipaddress.ip_address(i[4][0]) for i in socket.getaddrinfo(host, None)}
    except (OSError, ValueError):
        return  # nao resolve: a propria requisicao falha com erro de rede
    rede = _rede_docker()
    for ip in ips:
        if (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast
                or ip.is_reserved or (rede is not None and ip in rede)):
            raise ValueError(msg)


def _checa_requisicao(request) -> None:
    checa_destino(str(request.url))  # roda tambem a cada redirecionamento


def urls_de_arquivos(linhas, url_base: str) -> list[str]:
    """URLs de download dos arquivos citados nos registros de uma lista (modo ``arquivos``).

    - ``link`` do Google Drive ou do Google Sheets -> link de download direto,
      com o nome do documento;
    - registro SEM link e com ``id`` -> ``<site da lista>/files/DOC-<id>``
      (arquivo guardado no proprio portal; se nao existir, o download falha
      com o motivo e aparece em Falhas);
    - qualquer outro link (pagina de outro orgao, site que bloqueia robos) fica
      de fora: nao e um arquivo que este modo saiba pegar.
    Sem repeticao, na ordem em que aparecem."""
    from app import spa_js

    p = urlparse(url_base)
    origem = f"{p.scheme}://{p.netloc}"
    vistas: dict[str, str] = {}  # sem o nome na query -> url (o mesmo arquivo vem com rotulos diferentes)
    for r in linhas:
        link = str(r.get("link") or "").strip()
        if link:
            u = spa_js.link_google(link, str(r.get("nome") or "").strip())
        elif r.get("id") not in (None, ""):
            u = f"{origem}/files/DOC-{r['id']}"
        else:
            u = None
        if u:
            vistas.setdefault(u.split("&nome=")[0], u)
    return list(vistas.values())


def _pagina(cfg: ColetaConfig, url: str) -> list[dict]:
    checa_destino(url)
    if cfg.modo == "tabela_html" and cfg.renderizar:
        return linhas_tabela(http_client.render(url), cfg.caminho, url)
    with http_client.new_client(event_hooks={"request": [_checa_requisicao]}) as c:
        c.headers.update(_cabecalhos(cfg))
        resp = c.get(url)
        resp.raise_for_status()
        if cfg.modo == "csv":
            return linhas_csv(resp.content)
        if cfg.modo in ("json", "arquivos"):
            return linhas_json(resp.json(), cfg.caminho, cfg.incluir_geometria)
        return linhas_tabela(resp.text, cfg.caminho, str(resp.url))


def buscar_linhas(cfg: ColetaConfig, max_paginas: int | None = None, pausa: float = 0) -> Iterator[dict]:
    paginado = "{page}" in cfg.url or "{offset}" in cfg.url
    n = min(cfg.max_paginas, max_paginas or cfg.max_paginas) if paginado else 1
    anterior = None
    for i in range(n):
        linhas = _pagina(cfg, cfg.url.replace("{page}", str(cfg.pagina_inicial + i)).replace("{offset}", str(i * cfg.passo)))
        if not linhas:
            break
        assinatura = hashlib.sha1(
            json.dumps(linhas[:5], sort_keys=True, default=str).encode()
        ).hexdigest()
        if assinatura == anterior:
            break  # o site repete a ultima pagina em vez de vir vazio
        anterior = assinatura
        yield from linhas
        if paginado and i < n - 1 and pausa:
            time.sleep(pausa)


def testar(cfg: ColetaConfig, amostra: int = 15) -> dict:
    """Pre-visualizacao: busca so a 1a pagina e devolve colunas + primeiras linhas."""
    linhas = list(buscar_linhas(cfg, max_paginas=1))
    colunas: list[str] = []
    for r in linhas:
        for k in r:
            if k not in colunas:
                colunas.append(k)
    return {"colunas": colunas, "linhas": linhas[:amostra], "total_na_pagina": len(linhas)}


# ---------- descobrir: "cole o link e va" ----------

LIMITE_DETECCAO = 4_000_000   # bytes lidos do link para descobrir o que ele e
PASSO_WFS = 1000              # registros por pagina quando o sistema monta uma coleta WFS
_GEOMETRIA = ("gml:",)        # tipos de coluna que sao desenho (nao entram na tabela)


def _baixa_amostra(url: str, cabecalhos: dict | None = None) -> tuple[bytes, str, bool]:
    """(bytes, content-type, truncou). Le no maximo LIMITE_DETECCAO bytes."""
    checa_destino(url)
    with http_client.new_client(event_hooks={"request": [_checa_requisicao]}) as c:
        c.headers.update(cabecalhos or {})
        with c.stream("GET", url) as resp:
            resp.raise_for_status()
            tipo = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            partes, total, truncou = [], 0, False
            for pedaco in resp.iter_bytes():
                partes.append(pedaco)
                total += len(pedaco)
                if total >= LIMITE_DETECCAO:
                    truncou = True
                    break
    return b"".join(partes), tipo, truncou


def _json_de(url: str) -> dict:
    dados, _tipo, truncou = _baixa_amostra(url)
    if truncou:
        raise ValueError("a resposta é grande demais para conferir de uma vez")
    return json.loads(dados)


def _camadas_wfs(xml: bytes) -> list[dict]:
    """[{'nome','titulo'}] das camadas de um GetCapabilities WFS."""
    from xml.etree import ElementTree as ET

    raiz = ET.fromstring(xml)
    out = []
    for ft in raiz.iter():
        if ft.tag.rsplit("}", 1)[-1] != "FeatureType":
            continue
        nome = titulo = ""
        for filho in ft:
            marca = filho.tag.rsplit("}", 1)[-1]
            if marca == "Name":
                nome = (filho.text or "").strip()
            elif marca == "Title":
                titulo = (filho.text or "").strip()
        if nome:
            out.append({"nome": nome, "titulo": titulo or nome})
    return out


def _config_wfs(url: str, camada: str) -> dict:
    """Monta a coleta de UMA camada WFS: so as colunas de dados (sem o desenho), paginada por startIndex."""
    base = url.split("?", 1)[0]
    extras = ""
    if "?" in url:  # filtros que a pessoa ja pos no link (cql_filter, etc.) continuam valendo
        for par in url.split("?", 1)[1].split("&"):
            if par.split("=", 1)[0].lower() in ("cql_filter", "filter", "bbox"):
                extras += "&" + par
    desc = _json_de(f"{base}?service=WFS&version=2.0.0&request=DescribeFeatureType"
                    f"&typeNames={quote(camada, safe=':')}&outputFormat=application/json")
    props = desc["featureTypes"][0]["properties"]
    dados = [p["name"] for p in props if not str(p.get("type", "")).startswith(_GEOMETRIA)]
    if not dados:
        raise ValueError("a camada não tem colunas de dados, só desenho")
    ordem = next((n for n in dados if n.lower() in ("uuid", "gid", "fid", "id", "objectid")), dados[0])
    comum = (f"{base}?service=WFS&version=2.0.0&request=GetFeature&typeNames={quote(camada, safe=':')}"
             f"&outputFormat=application/json&propertyName={','.join(dados)}{extras}")
    amostra = _json_de(f"{comum}&count=1")
    total = amostra.get("numberMatched") if isinstance(amostra.get("numberMatched"), int) else amostra.get("totalFeatures")
    paginas = min(5000, math.ceil(total / PASSO_WFS)) if isinstance(total, int) and total > 0 else 5000
    return {"modo": "json", "url": f"{comum}&sortBy={ordem}&count={PASSO_WFS}&startIndex={{offset}}", "caminho": "features",
            "max_paginas": max(1, paginas), "passo": PASSO_WFS, "pagina_inicial": 1,
            "_total": total, "_colunas": dados}


def detectar(url: str, camada: str = "") -> dict:
    """Olha um link e diz o que ele e, com a configuracao sugerida (a pessoa so confere e salva).

    Devolve {"tipo", "explicacao", "sugestao": {...campos de ColetaConfig...} | None, "camadas": [...] | None}.
    Reconhece: API geografica WFS (lista as camadas; com ``camada`` monta a coleta), JSON/GeoJSON, CSV e pagina
    com tabela. O que nao cabe aqui (login, CAPTCHA, painel que so carrega por JavaScript) diz que nao reconheceu."""
    url = url.strip()
    if not re.match(r"^https?://[^\s/]+", url):
        raise ValueError("Endereço inválido — use http(s)://…")
    wfs = bool(re.search(r"service=wfs", url, re.I)) or bool(re.search(r"/(ows|wfs)(\?|$)", url, re.I))
    if wfs and camada:
        cfg = _config_wfs(url, camada)
        total = cfg.pop("_total", None)
        colunas = cfg.pop("_colunas")
        return {"tipo": "wfs", "sugestao": cfg, "camadas": None,
                "explicacao": f"Camada {camada}: {len(colunas)} coluna(s) de dados ({', '.join(colunas[:6])}"
                              f"{'…' if len(colunas) > 6 else ''}), sem o desenho"
                              + (f", {total:,} registro(s)".replace(",", ".") if total else "")
                              + f". Vem {PASSO_WFS} por vez."}
    dados, tipo, truncou = _baixa_amostra(url)
    inicio = dados[:600].lstrip().lower()
    if b"wfs_capabilities" in dados[:3000].lower() or (inicio.startswith(b"<") and b"featuretypelist" in dados[:200000].lower()):
        camadas = _camadas_wfs(dados)
        if not camadas:
            return {"tipo": "wfs", "sugestao": None, "camadas": None, "explicacao": "É uma API geográfica (WFS), mas sem camadas listadas."}
        return {"tipo": "wfs", "sugestao": None, "camadas": camadas[:1000],
                "explicacao": f"É uma API geográfica (WFS) com {len(camadas)} camada(s). Escolha a camada que quer coletar."}
    if tipo in ("application/json", "application/geo+json", "application/vnd.geo+json", "text/json") or inicio[:1] in (b"{", b"["):
        if truncou:
            return {"tipo": "json", "sugestao": {"modo": "json", "url": url, "caminho": ""}, "camadas": None,
                    "explicacao": "É um JSON grande. Sugeri ler a primeira lista que ele traz; use Testar para conferir."}
        data = json.loads(dados)
        geo = isinstance(data, dict) and data.get("type") == "FeatureCollection"
        linhas = linhas_json(data, "features" if geo else "")
        if not linhas:
            return {"tipo": "json", "sugestao": None, "camadas": None, "explicacao": "É um JSON, mas sem registros dentro."}
        return {"tipo": "geojson" if geo else "json",
                "sugestao": {"modo": "json", "url": url, "caminho": "features" if geo else ""},
                "camadas": None,
                "explicacao": f"É {'um GeoJSON' if geo else 'um JSON'} com {len(linhas)} registro(s) e {len(linhas[0])} coluna(s)"
                              + (" (o desenho fica de fora; marque 'incluir geometria' se quiser)" if geo else "") + "."}
    cabeca = dados[:2000].decode("utf-8", "ignore")
    primeira = cabeca.splitlines()[0] if cabeca else ""
    if tipo in ("text/csv", "application/csv") or url.lower().split("?")[0].endswith(".csv") or (
            "<" not in primeira and max(primeira.count(","), primeira.count(";"), primeira.count("\t")) >= 2
            and tipo.startswith("text/plain")):
        linhas = linhas_csv(dados) if not truncou else linhas_csv(dados.rsplit(b"\n", 1)[0])
        if not linhas:
            return {"tipo": "csv", "sugestao": None, "camadas": None, "explicacao": "É um CSV, mas sem linhas."}
        return {"tipo": "csv", "sugestao": {"modo": "csv", "url": url}, "camadas": None,
                "explicacao": f"É um CSV com {len(linhas[0])} coluna(s): {', '.join(list(linhas[0])[:6])}{'…' if len(linhas[0]) > 6 else ''}."}
    if tipo in ("text/html", "application/xhtml+xml") or inicio.startswith((b"<!doctype", b"<html")):
        soup = BeautifulSoup(dados, "html.parser")
        tabelas = [t for t in soup.find_all("table") if len(t.find_all("tr")) >= 3]
        if tabelas:
            return {"tipo": "tabela_html", "sugestao": {"modo": "tabela_html", "url": url}, "camadas": None,
                    "explicacao": f"A página tem {len(tabelas)} tabela(s); vou ler a maior."}
        if len(soup.find_all("script")) >= 3:
            return {"tipo": "javascript", "sugestao": {"modo": "tabela_html", "url": url, "renderizar": True}, "camadas": None,
                    "explicacao": "A página não traz tabela pronta: é montada por JavaScript. Sugeri abri-la num Chrome de verdade; "
                                  "se o Testar não achar dados, os dados vêm de uma API interna (peça para investigar) ou exigem login/CAPTCHA."}
        return {"tipo": "html", "sugestao": None, "camadas": None, "explicacao": "Página sem tabela nem dados que eu reconheça."}
    return {"tipo": tipo or "desconhecido", "sugestao": None, "camadas": None,
            "explicacao": f"Não reconheci o conteúdo ({tipo or 'tipo desconhecido'}). Para arquivos (zip, planilha, PDF) use o modo de arquivos de uma pasta."}
