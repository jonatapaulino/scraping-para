"""Coleta generica de dados de qualquer site, configurada pelo painel (sem codigo).

Modos:
- ``json``: a URL devolve JSON (API) — a lista de registros e achada sozinha
  ou apontada por ``caminho`` (ex.: ``dados.itens``; ``features.*.properties``
  = o campo ``properties`` de cada item de ``features``). GeoJSON (``FeatureCollection``) e ArcGIS
  tambem: cada feicao vira uma linha com as suas propriedades; a geometria so entra se pedida.
- ``csv``: a URL devolve um CSV (separador e codificacao sao detectados).
- ``pasta``: a pagina (ou pasta FTP) lista arquivos para baixar; ``caminho`` filtra pelo nome.
- ``tabela_html``: a pagina tem uma <table> — vira linhas/colunas (a tabela
  com mais linhas, ou a escolhida por ``caminho`` = seletor CSS).
- ``planilha``: a URL devolve um arquivo de dados — CSV ou .xlsx, solto ou
  dentro de .zip/.gz — e as linhas dele viram as linhas da coleta (ver
  app/planilha.py; ``caminho`` = aba ou arquivo dentro do .zip,
  ``linha_cabecalho`` = onde estao os nomes das colunas).
- ``arquivos``: como ``json``, mas em vez de gerar CSV baixa os arquivos citados
  em cada registro: link do Google Drive / planilha do Google, ou, quando o
  registro nao traz link, o arquivo guardado pelo proprio portal
  (``/files/DOC-<id>``). Ver ``urls_de_arquivos``.
- ``arquivo``: guarda o que a URL devolve como veio (PDF, .zip, .xls, mapa...),
  sem ler por dentro.

O endereco (e o corpo do pedido) aceita marcadores:
- ``{page}``: paginacao por numero (``pagina_inicial``, ``pagina_inicial``+1...);
- ``{offset}``: paginacao por deslocamento (0, ``passo``, 2x``passo``...);
- ``{nome}``: uma variavel declarada em ``variaveis`` — a coleta faz um pedido
  por valor (por combinacao, se houver mais de uma) e o valor vira coluna;
- ``{todos-municipios-pa}`` / ``{todos-municipios-pa-6}``: os 144 codigos do
  IBGE separados por virgula, num pedido so.
A paginacao anda ate vir vazia/repetida ou chegar em ``max_paginas``.

``corpo`` preenchido = o pedido vai por POST. ``filtro`` deixa so as linhas que
interessam (ex.: ``SG_UF = PA`` num arquivo do pais inteiro).

``detectar(url)`` olha um link e sugere a configuracao (modo, caminho, paginacao): e o "cole o link e va".
"""
import csv
import ftplib
import gzip
import hashlib
import io
import itertools
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timezone
from typing import IO, Iterable, Iterator, Literal, NamedTuple
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from app import config, http_client, planilha, rede, storage
from app.municipios_pa import MUNICIPIOS_PA

log = logging.getLogger(__name__)

# pre-visualizacao ("Testar"): quanto baixa e quantas linhas le, no maximo
PREVIA_MAX_BYTES = 32 * 1024 * 1024
PREVIA_MAX_LINHAS = 30_000

_NOME_VAR = re.compile(r"^[a-z][a-z0-9_]{0,29}$")
_RESERVADOS = {"page", "offset"}
_FONTES = {
    "municipios-pa": lambda: [(str(c), n) for c, n in MUNICIPIOS_PA],
    "municipios-pa-6": lambda: [(str(c)[:6], n) for c, n in MUNICIPIOS_PA],
}
# marcadores prontos: a lista inteira num pedido so
_LISTAS = {f"todos-{k}": (lambda f=f: ",".join(c for c, _ in f())) for k, f in _FONTES.items()}


class Variavel(NamedTuple):
    nome: str
    valores: tuple  # de (valor, rotulo ou None)


def le_variaveis(texto: str) -> list[Variavel]:
    """`nome = valores`, uma por linha. Valores: `a, b, c` | `2018..2025` |
    `municipios-pa` (codigo de 7 digitos) | `municipios-pa-6` (6 digitos)."""
    out: list[Variavel] = []
    for bruta in (texto or "").splitlines():
        linha = bruta.strip()
        if not linha or linha.startswith("#"):
            continue
        nome, sep, resto = linha.partition("=")
        nome, resto = nome.strip(), resto.strip()
        if not sep or not resto:
            raise ValueError(f"Variável mal escrita: {bruta.strip()!r} — use nome = valores "
                             "(ex.: ano = 2020..2025)")
        if not _NOME_VAR.match(nome) or nome in _RESERVADOS:
            raise ValueError(f"Nome de variável inválido: {nome!r} — use letras minúsculas, números e _ "
                             "(page e offset são reservados)")
        if any(v.nome == nome for v in out):
            raise ValueError(f"A variável {nome!r} aparece duas vezes")
        if resto.lower() in _FONTES:
            valores = tuple(_FONTES[resto.lower()]())
        elif m := re.fullmatch(r"(-?\d+)\s*\.\.\s*(-?\d+)", resto):
            a, b = int(m.group(1)), int(m.group(2))
            if abs(b - a) >= 5000:
                raise ValueError(f"Intervalo grande demais em {nome!r}: {resto}")
            valores = tuple((str(n), None) for n in range(a, b + (1 if b >= a else -1), 1 if b >= a else -1))
        else:
            valores = tuple((v.strip(), None) for v in resto.split(",") if v.strip())
        if not valores:
            raise ValueError(f"A variável {nome!r} está sem valores")
        out.append(Variavel(nome, valores))
    return out


class Condicao(NamedTuple):
    coluna: str
    op: str
    valores: tuple  # ja normalizados; alternativas ("|")


_COND = re.compile(r"^(.+?)\s*(!=|!~|\^=|=|~)\s*(.*)$")


def le_filtro(texto: str) -> list[Condicao]:
    """`coluna = valor`, uma condicao por linha (todas tem de valer).
    Operadores: = (igual), != (diferente), ~ (contem), !~ (nao contem),
    ^= (comeca com). `a|b` = um ou outro. Sem diferenca de maiuscula/acento.
    Valor vazio = celula vazia (`coluna !=` deixa so as preenchidas)."""
    out = []
    for bruta in (texto or "").splitlines():
        linha = bruta.strip()
        if not linha or linha.startswith("#"):
            continue
        m = _COND.match(linha)
        if not m:
            raise ValueError(f"Filtro mal escrito: {linha!r} — use coluna = valor (ou !=, ~, !~, ^=)")
        coluna, op, valor = m.group(1).strip(), m.group(2), m.group(3)
        valores = tuple(planilha.normaliza(v) for v in valor.split("|")) or ("",)
        if op in ("~", "!~", "^=") and not all(valores):
            raise ValueError(f"Filtro {linha!r}: falta o texto depois de {op}")
        out.append(Condicao(coluna, op, valores))
    return out


class ColetaConfig(BaseModel):
    url: str = Field(max_length=4000)
    modo: Literal["json", "csv", "tabela_html", "arquivos", "pasta", "planilha", "arquivo"] = "json"
    # json: caminho ate a lista ("dados.itens"; vazio = autodetecta)
    # tabela_html: seletor CSS da tabela (vazio = a tabela com mais linhas)
    # planilha: aba do .xlsx / arquivo dentro do .zip (vazio = a primeira / o maior)
    # pasta: filtro (regex) do nome dos arquivos a baixar (vazio = zip, planilhas, csv, json, pdf...)
    caminho: str = Field(default="", max_length=255)
    max_paginas: int = Field(default=1, ge=1, le=5000)
    pagina_inicial: int = Field(default=1, ge=0, le=1_000_000)
    renderizar: bool = False  # tabela_html: carrega via Chrome headless (paginas com JS)
    cabecalhos: str = Field(default="", max_length=2000)  # "Nome: valor" por linha
    passo: int = Field(default=0, ge=0, le=1_000_000)  # tamanho da pagina, para {offset}
    incluir_geometria: bool = False  # GeoJSON/ArcGIS: guarda o desenho (coluna "geometria"); padrao: so as propriedades
    corpo: str = Field(default="", max_length=20_000)  # preenchido = POST
    variaveis: str = Field(default="", max_length=4000)  # "nome = valores" por linha
    filtro: str = Field(default="", max_length=2000)  # "coluna = valor" por linha
    linha_cabecalho: int = Field(default=1, ge=1, le=100_000)  # planilha: linha dos nomes das colunas
    # estado de uma leitura (nao faz parte da configuracao):
    # onde a lista de registros foi achada sozinha na 1a pagina (ver linhas_json)
    _achado: list = PrivateAttr(default_factory=list)
    # a pre-visualizacao leu so o comeco de um arquivo maior que o teto dela
    _cortado: bool = PrivateAttr(default=False)
    _notas: list = PrivateAttr(default_factory=list)  # o que ela leu, nesse caso

    @field_validator("url")
    @classmethod
    def _url_ok(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^(https?|ftp)://[^\s/]+", v):
            raise ValueError("URL invalida — use http(s)://host/caminho (ou ftp://host/pasta/ no modo pasta)")
        if re.match(r"^(https?|ftp)://[^/?#]*[{}]", v):
            # o site e fixo: os cabecalhos guardados (chaves de API) so valem para ele
            raise ValueError("O nome do site não aceita marcadores ({...}) — use-os depois da primeira barra "
                             "do endereço")
        return v

    @field_validator("caminho", "cabecalhos", "corpo", "variaveis", "filtro")
    @classmethod
    def _trim(cls, v: str) -> str:
        return v.strip()

    @field_validator("corpo")
    @classmethod
    def _corpo_json(cls, v: str) -> str:
        """Corpo que comeca com { ou [ vai como JSON: tem de ser JSON valido (os marcadores {nome} contam
        como um valor qualquer). Outro texto vai como formulario (a=b&c=d)."""
        v = v.strip()
        if v[:1] in ("{", "["):
            try:
                json.loads(re.sub(r"\{[a-z][a-z0-9_-]*\}", "0", v))
            except ValueError:
                raise ValueError("O corpo da consulta precisa ser um JSON válido")
        return v

    @model_validator(mode="after")
    def _corpo_nao_vale_na_pasta(self):
        if self.corpo and self.modo == "pasta":
            raise ValueError("O modo 'pasta' só lista arquivos: não aceita corpo de pedido (POST)")
        return self

    @model_validator(mode="after")
    def _ftp_so_na_pasta(self):
        if self.url.lower().startswith("ftp://") and self.modo != "pasta":
            raise ValueError("Endereço ftp:// só funciona no modo 'Pasta / página com arquivos'")
        return self

    @model_validator(mode="after")
    def _coerente(self):
        variaveis = le_variaveis(self.variaveis)
        le_filtro(self.filtro)
        onde = self.url + "\n" + self.corpo
        for v in variaveis:
            if "{" + v.nome + "}" not in onde:
                raise ValueError(f"A variável {v.nome!r} não é usada — ponha {{{v.nome}}} no endereço "
                                 "(ou no corpo do pedido)")
        total = 1
        for v in variaveis:
            total *= len(v.valores)
        if total > config.COLETA_MAX_COMBINACOES:
            raise ValueError(f"As variáveis geram {total} pedidos, acima do limite de "
                             f"{config.COLETA_MAX_COMBINACOES} (COLETA_MAX_COMBINACOES)")
        if "{offset}" in onde and not self.passo:
            raise ValueError("Para usar {offset}, informe o tamanho da página (quantas linhas o site "
                             "devolve por pedido)")
        if self.modo == "arquivo":
            if "{page}" in onde or "{offset}" in onde:
                raise ValueError("O modo \"arquivo\" não pagina — para vários arquivos use uma variável "
                                 "(ex.: mes = 1..12)")
            if self.corpo:
                raise ValueError("O modo \"arquivo\" baixa o endereço direto: não aceita corpo de pedido (POST)")
            if self.filtro:
                raise ValueError("O modo \"arquivo\" guarda o arquivo como veio: o filtro não se aplica")
        if self.corpo and self.modo == "tabela_html" and self.renderizar:
            raise ValueError("\"Página com JavaScript\" não envia corpo de pedido (POST) — desmarque uma das duas")
        return self


def _cabecalhos(cfg: ColetaConfig) -> dict:
    out = {}
    for linha in cfg.cabecalhos.splitlines():
        nome, sep, valor = linha.partition(":")
        if sep and nome.strip():
            out[nome.strip()] = valor.strip()
    return out


# Os cabecalhos costumam levar chave de API/senha: o painel recebe so o nome,
# com o valor trocado por MASCARA. Ao salvar/testar, uma linha que volta com a
# MASCARA recebe de novo o valor guardado (mesmo nome).
MASCARA = "********"


def oculta_cabecalhos(texto: str) -> str:
    linhas = []
    for linha in (texto or "").splitlines():
        nome, sep, valor = linha.partition(":")
        linhas.append(f"{nome.strip()}: {MASCARA}" if sep and nome.strip() and valor.strip() else linha)
    return "\n".join(linhas)


def restaura_cabecalhos(novo: str, guardado: str) -> str:
    antigos = {}
    for linha in (guardado or "").splitlines():
        nome, sep, valor = linha.partition(":")
        if sep and nome.strip():
            antigos[nome.strip().lower()] = valor.strip()
    linhas = []
    for linha in (novo or "").splitlines():
        nome, sep, valor = linha.partition(":")
        if sep and valor.strip() == MASCARA:
            antigo = antigos.get(nome.strip().lower())
            if antigo is None:
                continue  # sem valor guardado: nao manda '********' para o site
            linha = f"{nome.strip()}: {antigo}"
        linhas.append(linha)
    return "\n".join(linhas)


# ---------- variaveis e marcadores ----------


def combinacoes(cfg: ColetaConfig) -> list[dict]:
    """Uma entrada por pedido a fazer: {"valores": o que entra no lugar de
    cada {nome}, "colunas": o que cada linha coletada ganha}. Sem variaveis,
    uma entrada vazia."""
    variaveis = le_variaveis(cfg.variaveis)
    out = []
    for escolha in itertools.product(*(v.valores for v in variaveis)):
        valores, colunas = {}, {}
        for v, (valor, rotulo) in zip(variaveis, escolha):
            valores[v.nome] = valor
            colunas[v.nome] = valor
            if rotulo is not None:
                colunas[f"{v.nome}_nome"] = rotulo
        out.append({"valores": valores, "colunas": colunas})
    return out


def _monta(texto: str, valores: dict) -> str:
    for nome, valor in valores.items():
        texto = texto.replace("{" + nome + "}", str(valor))
    for nome, lista in _LISTAS.items():
        if "{" + nome + "}" in texto:
            texto = texto.replace("{" + nome + "}", lista())
    return texto


def _pedido(cfg: ColetaConfig, combo: dict, indice: int = 0) -> tuple[str, str]:
    """(url, corpo) do pedido `indice` (0 = primeira pagina) de uma combinacao."""
    valores = {**combo["valores"], "page": cfg.pagina_inicial + indice, "offset": indice * cfg.passo}
    return _monta(cfg.url, valores), _monta(cfg.corpo, valores)


def primeiro_endereco(cfg: ColetaConfig) -> str:
    """O endereco do primeiro pedido (primeira combinacao, primeira pagina)."""
    return _pedido(cfg, combinacoes(cfg)[0])[0]


def enderecos(cfg: ColetaConfig) -> list[str]:
    """Modo ``arquivo``: o endereco de cada arquivo (um por combinacao)."""
    return list(dict.fromkeys(_pedido(cfg, combo)[0] for combo in combinacoes(cfg)))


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


def _eh_arcgis(x) -> bool:
    return isinstance(x, dict) and isinstance(x.get("attributes"), dict) and "geometry" in x


def _registros(lista: list, incluir_geometria: bool = False) -> list[dict]:
    out = []
    for x in lista:
        if _eh_arcgis(x):  # ArcGIS (FeatureServer/MapServer): {"attributes": {...}, "geometry": {...}}
            r = _achata(x["attributes"])
            if incluir_geometria and x.get("geometry"):
                r["geometria"] = json.dumps(x["geometry"], ensure_ascii=False, separators=(",", ":"))
            out.append(r)
        elif _eh_feicao(x):  # GeoJSON: as propriedades viram colunas; o desenho so se pedido (pesa muito)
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


def _sem_preambulo(texto: str) -> str:
    """Relatorios exportados trazem titulo e data antes do cabecalho, separados por uma linha em branco.
    So corta nesse formato exato (linhas de um campo so + linha em branco + cabecalho com 3 ou mais colunas)."""
    linhas = texto.splitlines(keepends=True)
    for i, linha in enumerate(linhas[:10]):
        if linha.strip() or not i:
            continue
        antes, depois = linhas[:i], linhas[i + 1:]
        um_campo = all(len([c for c in re.split(r"[,;\t|]", x.strip()) if c]) <= 1 for x in antes)
        if um_campo and depois and max(depois[0].count(s) for s in ",;\t|") >= 2:
            return "".join(depois)
        break
    return texto


def linhas_csv(dados: bytes) -> list[dict]:
    """CSV -> linhas. Detecta a codificacao (UTF-8 com/sem BOM, senao Latin-1) e o separador (, ; tab |)."""
    try:
        texto = dados.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = dados.decode("latin-1")
    if not texto.strip():
        return []
    texto = _sem_preambulo(texto)
    primeira = texto.splitlines()[0]
    separador = max(",;\t|", key=primeira.count)
    linhas = list(csv.reader(io.StringIO(texto), delimiter=separador))
    cabecalho = _unicos([c.strip() for c in linhas[0]])
    return [dict(zip(cabecalho, r)) for r in linhas[1:] if any(c.strip() for c in r)]


def _anda(atual, partes: list[str], caminho: str):
    for i, parte in enumerate(partes):
        if parte == "*":
            if not isinstance(atual, list):
                raise ValueError(f"Caminho '{caminho}': o '*' pede uma lista e aqui não há uma")
            resto, saida, erro = partes[i + 1:], [], None
            for item in atual:
                try:
                    v = _anda(item, resto, caminho)
                except ValueError as exc:
                    erro = exc
                    continue
                if isinstance(v, list):
                    saida.extend(v)
                else:
                    saida.append(v)
            if atual and not saida and erro is not None:
                raise erro  # nenhum item tem o campo: o caminho esta errado
            return saida
        if isinstance(atual, dict) and parte in atual:
            atual = atual[parte]
        elif isinstance(atual, list) and parte.isdigit() and int(parte) < len(atual):
            atual = atual[int(parte)]
        else:
            raise ValueError(f"Caminho '{caminho}' nao existe na resposta (parou em '{parte}')")
    return atual


def linhas_json(data, caminho: str = "", achado: list | None = None, incluir_geometria: bool = False) -> list[dict]:
    """`achado` (lista que o chamador guarda entre as paginas): onde a lista de
    registros foi achada sozinha. Nas paginas seguintes vale o mesmo lugar —
    sem isso, a pagina depois da ultima (``{"itens": []}``) era lida como "1
    registro" e entrava no resultado como uma linha de lixo."""
    if caminho:
        data = _anda(data, caminho.split("."), caminho)
    if isinstance(data, list):
        return _registros(data, incluir_geometria)
    if isinstance(data, dict):
        if caminho:
            return _registros([data], incluir_geometria)
        if achado:
            atual = data
            for chave in achado[0]:
                atual = atual.get(chave) if isinstance(atual, dict) else None
            if isinstance(atual, list):
                return _registros(atual, incluir_geometria)
        # autodetecta: primeira lista de objetos (busca em largura)
        fila = [((), data)]
        while fila:
            onde, d = fila.pop(0)
            for k, v in d.items():
                if isinstance(v, list) and v and all(isinstance(i, dict) for i in v):
                    if achado is not None:
                        achado[:] = [onde + (k,)]
                    return _registros(v, incluir_geometria)
            fila.extend((onde + (k,), v) for k, v in d.items() if isinstance(v, dict))
        return _registros([data], incluir_geometria)  # resposta unica: 1 registro
    if data is None and caminho:
        return []  # o campo existe e veio nulo: sem registros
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


# ---------- filtro ----------


def _texto(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return planilha.normaliza(v)


def _vale(cond: Condicao, valor: str) -> bool:
    if cond.op == "=":
        return valor in cond.valores
    if cond.op == "!=":
        return valor not in cond.valores
    if cond.op == "~":
        return any(a in valor for a in cond.valores)
    if cond.op == "!~":
        return not any(a in valor for a in cond.valores)
    return valor.startswith(cond.valores)  # ^=


class _Filtro:
    """Aplica as condicoes; os nomes de coluna do filtro sao casados com os
    dos dados (sem diferenca de maiuscula/acento) nas primeiras linhas — uma
    coluna que nao existe e erro, nao "nenhuma linha"."""

    def __init__(self, texto: str):
        self.condicoes = le_filtro(texto)
        self._chaves: list[str] | None = None

    def _resolve(self, amostra: list[dict]) -> None:
        colunas: dict[str, None] = {}
        for r in amostra:
            colunas.update(dict.fromkeys(r))
        por_norma: dict[str, list[str]] = {}
        for c in colunas:
            por_norma.setdefault(planilha.normaliza(c), []).append(c)
        chaves = []
        for cond in self.condicoes:
            if cond.coluna in colunas:
                chaves.append(cond.coluna)
                continue
            parecidas = por_norma.get(planilha.normaliza(cond.coluna), [])
            if len(parecidas) != 1:
                lista = ", ".join(list(colunas)[:40]) + ("…" if len(colunas) > 40 else "")
                raise ValueError(f"O filtro usa a coluna {cond.coluna!r}, que não existe nos dados — "
                                 f"colunas: {lista}")
            chaves.append(parecidas[0])
        self._chaves = chaves

    def aplica(self, linhas: Iterable[dict]) -> Iterator[dict]:
        if not self.condicoes:
            yield from linhas
            return
        it = iter(linhas)
        if self._chaves is None:
            amostra = list(itertools.islice(it, 200))
            if not amostra:
                return
            self._resolve(amostra)
            it = itertools.chain(amostra, it)
        pares = list(zip(self.condicoes, self._chaves))
        for r in it:
            if all(_vale(cond, _texto(r.get(chave))) for cond, chave in pares):
                yield r


# ---------- protecao: a coleta nao pode ler os servicos internos ----------
# Sem isso, "Testar" com http://minio:9000, http://rabbitmq:15672 ou
# http://host.docker.internal:5432 devolvia o conteudo dos servicos do proprio
# sistema. A regra (e a conexao no IP conferido) fica em app/rede.py e vale
# para todo pedido da coleta, inclusive redirecionamentos.


def checa_destino(url: str) -> None:
    """ValueError (rede.DestinoBloqueado) se a URL aponta para o proprio
    sistema/rede interna — conferencia antecipada, com mensagem clara na tela."""
    rede.checa_url(url)


def _checa_requisicao(request: httpx.Request) -> None:
    """Gancho de pedido: confere o destino de cada pedido, inclusive de redirecionamentos."""
    checa_destino(str(request.url))


def _so_no_host_da_fonte(url: str, nomes: set):
    """Gancho de pedido: os cabecalhos da fonte (chaves de API, tokens) so vao
    para o host da propria fonte — num redirecionamento para outro host saem do
    pedido (o httpx so tira o Authorization; um X-Api-Key ia junto)."""
    origem = httpx.URL(url).host

    def gancho(request: httpx.Request) -> None:
        if request.url.host != origem:
            for nome in nomes:
                request.headers.pop(nome, None)
    return gancho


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


MAX_ARQUIVOS_PASTA = 3000


# sites do gov.br (Plone) entregam o arquivo em ".../nome.csv/@@download/file": o nome vem ANTES do sufixo
_SUFIXO_PLONE = re.compile(r"/@@(?:download|display-file)/file/?(?=$|[?#])")


def sem_sufixo_plone(url: str) -> str:
    return _SUFIXO_PLONE.sub("", url)


def listar_arquivos(cfg: ColetaConfig) -> list[dict]:
    """Modo 'pasta': acha os arquivos que uma pagina (ou listagem de pasta) oferece para baixar.
    `caminho` filtra pelo nome (regex); `max_paginas` = quantas paginas/subpastas visitar (1 = so esta).
    So segue subpastas abaixo da pasta inicial. Devolve [{nome, tipo, url}]."""
    inicio = cfg.url.split("#")[0]
    limpo = sem_sufixo_plone(inicio)
    if _EXT_ARQUIVO.search(limpo.split("?")[0] + "?"):  # o proprio link ja e um arquivo
        nome = unquote(urlparse(limpo).path.rsplit("/", 1)[-1])
        return [{"nome": nome, "tipo": nome.rsplit(".", 1)[-1].lower(), "url": inicio}]
    filtro = re.compile(cfg.caminho, re.I) if cfg.caminho else None
    sem_query = inicio.split("?")[0]
    pasta_base = sem_query if sem_query.endswith("/") else sem_query.rsplit("/", 1)[0] + "/"
    fila, vistas, achados = [inicio], {inicio}, {}
    visitadas = 0
    while fila and visitadas < cfg.max_paginas and len(achados) < MAX_ARQUIVOS_PASTA:
        pagina = fila.pop(0)
        visitadas += 1
        checa_destino(pagina)
        if cfg.renderizar:
            html, base = http_client.render(pagina), pagina
        else:
            with http_client.new_client(pagina, event_hooks={"request": [_checa_requisicao]}) as c:
                c.headers.update(_cabecalhos(cfg))
                resp = c.get(pagina)
                resp.raise_for_status()
                html, base = resp.text, str(resp.url)
        for a in BeautifulSoup(html, "html.parser").find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("#", "?", "javascript:", "mailto:", "tel:")):
                continue
            u = urljoin(base, href).split("#")[0]
            if not re.match(r"^https?://[^\s/]+", u):
                continue
            caminho = urlparse(sem_sufixo_plone(u)).path
            if caminho.endswith("/"):  # subpasta: so desce, nunca sobe
                if u.startswith(pasta_base) and u not in vistas:
                    vistas.add(u)
                    fila.append(u)
                elif filtro is not None and u not in vistas and filtro.search(unquote(caminho.rstrip("/").rsplit("/", 1)[-1])):
                    # fora da pasta e pedido pelo filtro: pode ser um botao de download que redireciona
                    # para o arquivo (ex.: portalfns.saude.gov.br/idg_download/...). So vale se de fato vira arquivo.
                    vistas.add(u)
                    final = _destino_do_redirecionamento(u)
                    if final and final not in achados:
                        nome_final = unquote(urlparse(sem_sufixo_plone(final)).path.rsplit("/", 1)[-1])
                        achados[final] = {"nome": nome_final, "tipo": nome_final.rsplit(".", 1)[-1].lower(), "url": final}
                continue
            nome = unquote(caminho.rsplit("/", 1)[-1])
            if not nome or u in achados:
                continue
            if filtro is not None:
                if not filtro.search(nome):
                    continue
            elif not _EXT_ARQUIVO.search(sem_sufixo_plone(u)):
                continue
            try:
                checa_destino(u)
            except ValueError:
                continue  # link para endereco interno: ignora
            achados[u] = {"nome": nome, "tipo": nome.rsplit(".", 1)[-1].lower() if "." in nome else "", "url": u}
        if visitadas == 1 and not achados:
            _links_no_conteudo(html, filtro, achados)
    return list(achados.values())


def _destino_do_redirecionamento(url: str) -> str | None:
    """Segue o redirecionamento de um link (sem baixar o arquivo) e devolve o endereco final, se ele
    terminar em extensao de arquivo e nao for endereco interno. Senao, None."""
    try:
        checa_destino(url)
        with http_client.new_client(url, timeout=30, event_hooks={"request": [_checa_requisicao]}) as c:
            with c.stream("GET", url) as resp:
                final = str(resp.url)
                ok = resp.status_code < 400
    except Exception:
        return None
    if not ok or not _EXT_ARQUIVO.search(sem_sufixo_plone(final).split("?")[0] + "?"):
        return None
    try:
        checa_destino(final)
    except ValueError:
        return None
    return final


_URL_SOLTA = re.compile(r"""https?://[^\s"'<>\\]+""")


def _links_no_conteudo(html: str, filtro, achados: dict) -> None:
    """Paginas montadas por JavaScript (ex.: dadosabertos.saude.gov.br) trazem os enderecos dos arquivos
    soltos no conteudo, sem <a href>. So vale quando a pagina nao tem nenhum link comum para arquivo."""
    for u in _URL_SOLTA.findall(html.replace("\\/", "/")):
        u = u.rstrip(".,;)")
        if len(achados) >= MAX_ARQUIVOS_PASTA or u in achados:
            continue
        caminho = urlparse(u).path
        nome = unquote(caminho.rsplit("/", 1)[-1])
        if not nome or not _EXT_ARQUIVO.search(sem_sufixo_plone(u)) or (filtro is not None and not filtro.search(nome)):
            continue
        try:
            checa_destino(u)
        except ValueError:
            continue
        achados[u] = {"nome": nome, "tipo": nome.rsplit(".", 1)[-1].lower(), "url": u}


def _partes_ftp(url: str) -> tuple[str, int, str]:
    p = urlparse(url)
    return p.hostname or "", p.port or 21, unquote(p.path) or "/"


def _conectar_ftp(host: str, porta: int) -> ftplib.FTP:
    """FTP anonimo (so leitura). Endereco interno e barrado como em qualquer outra coleta."""
    checa_destino(f"ftp://{host}")
    # latin-1 le qualquer byte e devolve o mesmo byte no comando: servidor antigo com acento no
    # nome (ftp.mtps.gov.br) derrubava a listagem lida como UTF-8
    f = ftplib.FTP(timeout=60, encoding="latin-1")
    f.connect(host, porta)
    f.login()
    f.set_pasv(True)
    return f


_LINHA_DOS = re.compile(r"^\d{2}-\d{2}-\d{2,4}\s+\d{1,2}:\d{2}\s*[AP]?M?\s+(<DIR>|\d+)\s+(.+)$", re.I)


def _entradas_ftp(f: ftplib.FTP, caminho: str) -> list[tuple[str, bool, int | None]]:
    """[(nome, e_pasta, tamanho)] pelo comando LIST (Unix ou Windows/IIS), que todo servidor entende."""
    linhas: list[str] = []
    f.retrlines(f"LIST {caminho}", linhas.append)
    out = []
    for ln in linhas:
        ln = ln.rstrip()
        m = _LINHA_DOS.match(ln)
        if m:
            eh_pasta = m.group(1).upper() == "<DIR>"
            out.append((m.group(2), eh_pasta, None if eh_pasta else int(m.group(1))))
            continue
        partes = ln.split(None, 8)
        if len(partes) == 9 and partes[0][:1] in "-d":  # atalhos (l) ficam de fora: podem apontar para qualquer lugar
            out.append((partes[8], partes[0][0] == "d", int(partes[4]) if partes[4].isdigit() else None))
    return [e for e in out if e[0] not in (".", "..")]


def _nome_legivel(nome: str) -> str:
    """Nome vindo do FTP (lido como latin-1) para mostrar: desfaz a troca quando o servidor usa UTF-8."""
    try:
        return nome.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return nome


def listar_ftp(cfg: ColetaConfig) -> list[dict]:
    """Modo pasta num servidor FTP publico: lista os arquivos (com subpastas, ate `max_paginas` pastas)."""
    host, porta, caminho = _partes_ftp(cfg.url)
    filtro = re.compile(cfg.caminho, re.I) if cfg.caminho else None
    base = f"ftp://{host}" + (f":{porta}" if porta != 21 else "")
    achados: dict[str, dict] = {}
    with _conectar_ftp(host, porta) as f:
        try:
            f.cwd(caminho)
        except ftplib.error_perm:  # nao e pasta: o proprio link e um arquivo
            nome = caminho.rsplit("/", 1)[-1]
            try:
                f.voidcmd("TYPE I")
                tam = f.size(caminho)
            except ftplib.Error:
                tam = None
            return [{"nome": nome, "tipo": nome.rsplit(".", 1)[-1].lower() if "." in nome else "",
                     "url": base + quote(caminho), "tamanho": tam}]
        raiz = caminho if caminho.endswith("/") else caminho + "/"
        fila, visitadas = [raiz], 0
        while fila and visitadas < cfg.max_paginas and len(achados) < MAX_ARQUIVOS_PASTA:
            pasta = fila.pop(0)
            visitadas += 1
            for nome, eh_pasta, tam in _entradas_ftp(f, pasta):
                if eh_pasta:
                    fila.append(pasta + nome + "/")
                elif filtro is None or filtro.search(nome):
                    u = base + quote(pasta + nome)
                    achados[u] = {"nome": _nome_legivel(nome), "tipo": nome.rsplit(".", 1)[-1].lower() if "." in nome else "",
                                  "url": u, "tamanho": tam}
    return list(achados.values())[:MAX_ARQUIVOS_PASTA]


def cabecalho_ftp(url: str) -> tuple[int | None, datetime | None]:
    """Tamanho (SIZE) e data de modificacao (MDTM, em UTC) de um arquivo no FTP, sem baixar."""
    host, porta, caminho = _partes_ftp(url)
    try:
        f = _conectar_ftp(host, porta)
        try:
            f.voidcmd("TYPE I")
            tam = f.size(caminho)
            try:
                quando = f.voidcmd(f"MDTM {caminho}").split()[1][:14]
                mod = datetime.strptime(quando, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            except (ftplib.error_perm, IndexError, ValueError):
                mod = None
        finally:
            f.close()
    except (*ftplib.all_errors, ValueError):
        return None, None
    return tam, mod


def baixar_ftp(url: str, tmp, sha) -> tuple[int, bytes]:
    """Baixa um arquivo de um FTP publico para `tmp`, atualizando `sha`. Devolve (tamanho, primeiros bytes).
    ftplib.error_perm (arquivo nao existe/sem permissao) sobe como esta; falha transitoria vira ConnectionError."""
    host, porta, caminho = _partes_ftp(url)
    primeiros = bytearray()
    total = 0

    def recebe(bloco: bytes) -> None:
        nonlocal total
        if len(primeiros) < 64:
            primeiros.extend(bloco[: 64 - len(primeiros)])
        sha.update(bloco)
        tmp.write(bloco)
        total += len(bloco)

    try:
        with _conectar_ftp(host, porta) as f:
            f.voidcmd("TYPE I")
            try:
                esperado = f.size(caminho)
            except ftplib.Error:
                esperado = None
            f.retrbinary(f"RETR {caminho}", recebe, blocksize=256 * 1024)
    except (ftplib.error_temp, EOFError) as exc:
        raise ConnectionError(f"FTP: {exc}") from exc
    if esperado is not None and total != esperado:
        raise ConnectionError(f"arquivo truncado ({total} de {esperado} bytes)")
    return total, bytes(primeiros)


# ---------- pedidos ----------


def cliente(cfg: ColetaConfig, url: str) -> httpx.Client:
    """Cliente HTTP com os cabecalhos da fonte (que so vao para o site dela)."""
    cabecalhos = _cabecalhos(cfg)
    c = http_client.new_client(url=url, event_hooks={"request": [_so_no_host_da_fonte(url, set(cabecalhos))]})
    c.headers.update(cabecalhos)
    return c


def _envio(cfg: ColetaConfig, corpo: str) -> tuple[str, dict]:
    """(metodo, extras do pedido). Corpo que comeca com { ou [ vai como JSON;
    o resto, como formulario — salvo se os cabecalhos da fonte disserem outro."""
    if not corpo:
        return "GET", {}
    extras: dict = {"content": corpo.encode("utf-8")}
    if not any(n.lower() == "content-type" for n in _cabecalhos(cfg)):
        tipo = "application/json" if corpo.lstrip()[:1] in ("{", "[") else "application/x-www-form-urlencoded"
        extras["headers"] = {"Content-Type": tipo}
    return "POST", extras


def _uma_vez_mais(fn):
    """Repete uma vez se a conexao nem chegou a abrir (ha site que derruba
    uma conexao a cada tantas): nada foi enviado, entao repetir e seguro."""
    try:
        return fn()
    except httpx.ConnectError:
        time.sleep(1)
        return fn()


def _baixa(cfg: ColetaConfig, url: str, corpo: str, limite: int, corta: bool) -> tuple[IO[bytes], bool]:
    """Baixa a resposta para um arquivo temporario em disco. Devolve (arquivo,
    cortado). Acima de `limite`: `corta` = guarda so o comeco (pre-visualizacao);
    senao ValueError."""
    metodo, extras = _envio(cfg, corpo)
    tmp = tempfile.TemporaryFile()
    try:
        with cliente(cfg, url) as c, c.stream(metodo, url, **extras) as resp:
            resp.raise_for_status()
            total, cortado = 0, False
            for bloco in resp.iter_bytes(256 * 1024):
                if total + len(bloco) > limite:
                    if not corta:
                        raise ValueError(f"o arquivo de {url} passa de {limite // (1024 * 1024)} MB "
                                         "(ARQUIVO_MAX_BYTES)")
                    tmp.write(bloco[: limite - total])
                    cortado = True
                    break
                tmp.write(bloco)
                total += len(bloco)
        tmp.seek(0)
        return tmp, cortado
    except BaseException:
        tmp.close()
        raise


def _linhas_do_arquivo(cfg: ColetaConfig, url: str, corpo: str, previa: bool) -> Iterator[dict]:
    limite = PREVIA_MAX_BYTES if previa else config.ARQUIVO_MAX_BYTES

    def baixa():
        return _baixa(cfg, url, corpo, limite, corta=previa)

    tmp, cortado = _uma_vez_mais(baixa)
    cfg._cortado = cfg._cortado or cortado
    try:
        yield from planilha.linhas(tmp, cfg.caminho, cfg.linha_cabecalho, incompleto=cortado, notas=cfg._notas)
    finally:
        tmp.close()


ESPERAS_PAGINA = (5, 20, 60)  # segundos entre as novas tentativas de uma pagina


def _pagina_insistindo(cfg: ColetaConfig, url: str, corpo: str = "") -> Iterable[dict]:
    """Numa coleta de centenas de paginas, uma falha passageira (site lento, erro 5xx, resposta
    cortada) jogava fora tudo o que ja tinha vindo: insiste so naquela pagina antes de desistir."""
    for espera in ESPERAS_PAGINA:
        try:
            return _pagina(cfg, url, corpo) if corpo else _pagina(cfg, url)
        except (httpx.TransportError, json.JSONDecodeError):
            pass
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code < 500 and code not in (408, 429):
                raise
        log.warning("Pagina falhou, nova tentativa em %ss: %s", espera, url)
        time.sleep(espera)
    return _pagina(cfg, url, corpo) if corpo else _pagina(cfg, url)


PAGINAS_VALEM_SEGUNDOS = 24 * 3600


class _PaginasGuardadas:
    """Paginas ja baixadas de uma coleta paginada, numa pasta oculta: se a coleta desistir no meio, a proxima
    tentativa continua de onde parou em vez de recomecar. Vale por 24h e e apagada quando a coleta termina.
    Falha ao ler ou gravar aqui nunca derruba a coleta: a pagina e simplesmente buscada no site."""

    def __init__(self, cfg: ColetaConfig):
        base = storage.raiz() / ".paginas"
        self.pasta = base / hashlib.sha1(cfg.model_dump_json().encode()).hexdigest()
        limite = time.time() - PAGINAS_VALEM_SEGUNDOS
        try:
            for velha in base.iterdir() if base.exists() else []:
                if velha.stat().st_mtime < limite:
                    shutil.rmtree(velha, ignore_errors=True)
        except OSError:
            log.warning("Nao consegui limpar as paginas guardadas", exc_info=True)

    def ler(self, chave) -> list[dict] | None:
        try:
            with gzip.open(self.pasta / f"{chave}.json.gz", "rt", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError, EOFError):
            return None

    def gravar(self, chave, linhas: list[dict]) -> None:
        try:
            self.pasta.mkdir(parents=True, exist_ok=True)
            parcial = self.pasta / f"{chave}.parcial"
            with gzip.open(parcial, "wt", encoding="utf-8") as f:
                json.dump(linhas, f, ensure_ascii=False, default=str)
            os.replace(parcial, self.pasta / f"{chave}.json.gz")
        except OSError:
            log.warning("Nao consegui guardar a pagina %s", chave, exc_info=True)

    def apagar(self) -> None:
        shutil.rmtree(self.pasta, ignore_errors=True)


def _pagina(cfg: ColetaConfig, url: str, corpo: str = "", previa: bool = False) -> Iterable[dict]:
    if cfg.modo == "pasta":
        return listar_ftp(cfg) if cfg.url.lower().startswith("ftp://") else listar_arquivos(cfg)
    checa_destino(url)
    if cfg.modo == "tabela_html" and cfg.renderizar:
        return linhas_tabela(http_client.render(url), cfg.caminho, url)
    if cfg.modo == "planilha":
        return _linhas_do_arquivo(cfg, url, corpo, previa)
    metodo, extras = _envio(cfg, corpo)

    def busca():
        with cliente(cfg, url) as c:
            if metodo == "GET":
                return http_client.get(c, url)  # com teto de bytes (RESPOSTA_MAX_BYTES)
            return http_client.pedido(c, metodo, url, **extras)

    resp, dados = _uma_vez_mais(busca)
    if cfg.modo == "csv":
        return linhas_csv(dados)
    if cfg.modo in ("json", "arquivos"):
        if resp.status_code == 204 or not dados.strip():
            return []  # "sem conteudo": pagina vazia
        return linhas_json(json.loads(dados), cfg.caminho, cfg._achado, cfg.incluir_geometria)
    return linhas_tabela(http_client.texto(resp, dados), cfg.caminho, str(resp.url))


class _SemDados(Exception):
    """A primeira pagina de uma combinacao respondeu HTTP 404."""

    def __init__(self, erro: httpx.HTTPStatusError):
        super().__init__(str(erro))
        self.erro = erro


def _avisa(avisos: list[str] | None, url: str, aviso: str) -> None:
    log.warning("Coleta %s: %s", url, aviso)
    if avisos is not None and aviso not in avisos:
        avisos.append(aviso)


def _linhas_da_combinacao(cfg: ColetaConfig, combo: dict, n: int, pausa: float,
                          avisos: list[str] | None, previa: bool, insiste: bool = False,
                          guardadas: "_PaginasGuardadas | None" = None, k: int = 0) -> Iterator[dict]:
    onde = cfg.url + "\n" + cfg.corpo
    por_offset = "{offset}" in onde
    paginado = por_offset or "{page}" in onde
    n = n if paginado else 1
    anterior, curta = None, 0
    for i in range(n):
        url, corpo = _pedido(cfg, combo, i)
        guardada = guardadas.ler(f"{k}-{i}") if guardadas else None
        veio_do_site = guardada is None
        try:
            if guardada is not None:
                linhas = guardada
            elif previa:
                linhas = _pagina(cfg, url, corpo, True)
            elif insiste and paginado:
                # so na coleta de verdade: na previa o erro volta na hora
                linhas = _pagina_insistindo(cfg, url, corpo) if corpo else _pagina_insistindo(cfg, url)
            else:
                # (cfg, url) quando nao ha mais nada a dizer: e a forma antiga da chamada
                linhas = _pagina(cfg, url, corpo) if corpo else _pagina(cfg, url)
            if guardadas and veio_do_site:
                linhas = list(linhas)
                if linhas:
                    guardadas.gravar(f"{k}-{i}", linhas)
            it = iter(linhas)
            cabeca = list(itertools.islice(it, 5))  # no modo planilha o download acontece aqui
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
            if i == 0:
                raise _SemDados(exc) from exc
            break  # ha API que responde 404 depois da ultima pagina
        if not cabeca:
            break
        assinatura = hashlib.sha1(
            json.dumps(cabeca, sort_keys=True, default=str).encode()
        ).hexdigest()
        if assinatura == anterior:
            break  # o site repete a ultima pagina em vez de vir vazio
        if curta:
            raise ValueError(f"O site devolveu {curta} linhas num pedido, menos que o tamanho da página "
                             f"informado ({cfg.passo}), e ainda havia dados depois — ficariam linhas de fora. "
                             f"Diminua o tamanho da página para {curta}")
        anterior = assinatura
        lidas = 0
        for linha in itertools.chain(cabeca, it):
            lidas += 1
            yield linha
        if por_offset:
            if lidas < cfg.passo:
                curta = lidas
            elif lidas > cfg.passo:
                _avisa(avisos, cfg.url, f"o site devolveu {lidas} linhas num pedido, mais que o tamanho da página "
                                        f"informado ({cfg.passo}) — pode haver linhas repetidas; confira o endereço")
        if paginado and i < n - 1 and pausa and veio_do_site:
            time.sleep(pausa)
    else:
        # a previa le uma pagina so, de proposito; pagina menor que o tamanho = acabou
        if paginado and not previa and not curta:
            _avisa(avisos, cfg.url, f"parou no limite de {n} página(s) com a última cheia — o site pode ter mais; "
                                    "aumente \"páginas\" na fonte")


def _linhas(cfg: ColetaConfig, max_paginas: int | None, pausa: float, avisos: list[str] | None,
            previa: bool = False, retomar: bool = False) -> Iterator[dict]:
    combos = combinacoes(cfg)
    if previa:
        combos = combos[:1]
    n = min(cfg.max_paginas, max_paginas or cfg.max_paginas)
    filtro = _Filtro(cfg.filtro)
    sem_dados: list[httpx.HTTPStatusError] = []
    insiste = max_paginas is None and not previa
    paginada = "{page}" in cfg.url + "\n" + cfg.corpo or "{offset}" in cfg.url + "\n" + cfg.corpo
    # retomar so onde a pagina cabe em memoria (os modos de arquivo leem em fluxo)
    guardadas = (_PaginasGuardadas(cfg) if retomar and paginada and not previa
                 and cfg.modo in ("json", "csv", "tabela_html", "arquivos") else None)
    for k, combo in enumerate(combos):
        colunas = combo["colunas"]
        brutas = _linhas_da_combinacao(cfg, combo, n, pausa, avisos, previa, insiste, guardadas, k)
        if colunas:
            brutas = ({**colunas, **linha} for linha in brutas)
        try:
            yield from filtro.aplica(brutas)
        except _SemDados as exc:
            if len(combos) == 1:
                raise exc.erro from None
            sem_dados.append(exc.erro)
        if pausa and k < len(combos) - 1:
            time.sleep(pausa)
    if guardadas:
        guardadas.apagar()  # terminou: so uma coleta que desiste no meio deixa paginas para retomar
    if sem_dados and len(sem_dados) == len(combos):
        raise sem_dados[0]  # nenhuma combinacao existe no site: o endereco esta errado
    if sem_dados:
        _avisa(avisos, cfg.url, f"{len(sem_dados)} de {len(combos)} combinações das variáveis não têm dados "
                                "no site (HTTP 404) e ficaram de fora")


def buscar_linhas(cfg: ColetaConfig, max_paginas: int | None = None, pausa: float = 0,
                  avisos: list[str] | None = None, retomar: bool = False) -> Iterator[dict]:
    """avisos: recebe o que a coleta deixou de fora sem falhar — parou no
    limite de paginas com a ultima cheia (o site pode ter mais), combinacoes
    de variaveis sem dados no site."""
    return _linhas(cfg, max_paginas, pausa, avisos, retomar=retomar)


def _colunas(linhas: list[dict]) -> list[str]:
    colunas: dict[str, None] = {}
    for r in linhas:
        colunas.update(dict.fromkeys(r))
    return list(colunas)


def _testa_arquivo(cfg: ColetaConfig) -> dict:
    """Modo ``arquivo``: lista os enderecos e confere o primeiro (tipo/tamanho)."""
    urls = enderecos(cfg)
    url = urls[0]
    checa_destino(url)

    def espia():
        with cliente(cfg, url) as c, c.stream("GET", url) as resp:
            resp.raise_for_status()
            inicio = b""
            for bloco in resp.iter_bytes(4096):
                inicio += bloco
                if len(inicio) >= 2048:
                    break
            return resp.headers.get("content-type", ""), resp.headers.get("content-length", ""), inicio

    tipo, tamanho, inicio = _uma_vez_mais(espia)
    if parece_pagina(inicio, tipo):
        raise ValueError("O endereço devolve uma página (HTML), não um arquivo — confira se o link é o do "
                         "arquivo, e não o da página que o lista")
    linhas = [{"endereço": u, "tipo": "", "tamanho": ""} for u in urls[:15]]
    linhas[0]["tipo"] = tipo.split(";")[0].strip() or "não informado"
    linhas[0]["tamanho"] = f"{int(tamanho) / (1024 * 1024):.1f} MB" if tamanho.isdigit() else "não informado"
    return {"colunas": ["endereço", "tipo", "tamanho"], "linhas": linhas, "total_na_pagina": len(urls),
            "combinacoes": len(urls), "parcial": False, "avisos": []}


def parece_pagina(inicio: bytes, tipo: str = "") -> bool:
    """Pagina HTML no lugar do arquivo (erro com HTTP 200, tela de login...)."""
    cabeca = inicio.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if cabeca.startswith((b"<!doctype html", b"<html", b"<head", b"<body")) or b"<html" in cabeca[:1024]:
        return True
    return (tipo or "").split(";")[0].strip().lower() in ("text/html", "application/xhtml+xml")


def testar(cfg: ColetaConfig, amostra: int = 15) -> dict:
    """Pre-visualizacao: busca so a 1a pagina da 1a combinacao e devolve colunas
    + primeiras linhas. `parcial`: a leitura parou antes do fim (arquivo grande)
    — o total e so do trecho lido."""
    if cfg.modo == "arquivo":
        return _testa_arquivo(cfg)
    avisos: list[str] = []
    linhas, parcial = [], False
    cfg._cortado = False
    cfg._notas.clear()
    for linha in _linhas(cfg, 1, 0, avisos, previa=True):
        linhas.append(linha)
        if len(linhas) >= PREVIA_MAX_LINHAS:
            parcial = True
            break
    avisos.extend(n for n in cfg._notas if n not in avisos)
    return {"colunas": _colunas(linhas), "linhas": linhas[:amostra], "total_na_pagina": len(linhas),
            "combinacoes": len(combinacoes(cfg)), "parcial": parcial or cfg._cortado, "avisos": avisos}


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
    if re.match(r"^ftp://[^\s/]+", url, re.I):
        return {"tipo": "ftp", "sugestao": {"modo": "pasta", "url": url}, "camadas": None,
                "explicacao": "É um servidor FTP público. Vou listar a pasta e baixar os arquivos como estão; "
                              "use o filtro para escolher só alguns e 'páginas' para entrar nas subpastas."}
    if not re.match(r"^https?://[^\s/]+", url):
        raise ValueError("Endereço inválido — use http(s)://… ou ftp://…")
    arc = _arcgis(url)
    if arc:
        return {"tipo": "arcgis", "sugestao": arc, "camadas": None,
                "explicacao": "É uma camada ArcGIS (FeatureServer). Monto a coleta só com a tabela de dados (sem o desenho), 1000 por vez."}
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
                "sugestao": {"modo": "json", "caminho": "features" if geo else "", **_paginar(url)},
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
        return {"tipo": "csv", "sugestao": {"modo": "csv", **_paginar(url)}, "camadas": None,
                "explicacao": f"É um CSV com {len(linhas[0])} coluna(s): {', '.join(list(linhas[0])[:6])}{'…' if len(linhas[0]) > 6 else ''}."}
    if tipo in ("text/html", "application/xhtml+xml") or inicio.startswith((b"<!doctype", b"<html")):
        soup = BeautifulSoup(dados, "html.parser")
        tabelas = [t for t in soup.find_all("table") if len(t.find_all("tr")) >= 3]
        if tabelas:
            return {"tipo": "tabela_html", "sugestao": {"modo": "tabela_html", "url": url}, "camadas": None,
                    "explicacao": f"A página tem {len(tabelas)} tabela(s); vou ler a maior."}
        n_arq = len({a["href"] for a in soup.find_all("a", href=True) if _EXT_ARQUIVO.search(sem_sufixo_plone(a["href"]))})
        if n_arq:
            return {"tipo": "pasta", "sugestao": {"modo": "pasta", "url": url}, "camadas": None,
                    "explicacao": f"A página oferece {n_arq} arquivo(s) para baixar (zip, planilha, CSV, PDF…). "
                                  "Vou baixar todos como estão; use o filtro para escolher só alguns."}
        if len(soup.find_all("script")) >= 3:
            return {"tipo": "javascript", "sugestao": None, "camadas": None, "investigar": True,
                    "explicacao": "A página não traz tabela pronta: é montada por JavaScript. Vou abri-la num navegador de verdade para ver de onde ela busca os dados."}
        return {"tipo": "html", "sugestao": None, "camadas": None, "investigar": True,
                "explicacao": "Página sem tabela nem dados prontos. Vou abri-la num navegador de verdade para ver se ela busca dados por trás."}
    if _EXT_ARQUIVO.search(sem_sufixo_plone(url.split("#")[0]).split("?")[0] + "?"):
        return {"tipo": "arquivo", "sugestao": {"modo": "pasta", "url": url}, "camadas": None,
                "explicacao": "É um arquivo para baixar (zip, planilha, PDF…). Vou guardá-lo como está, sem converter."}
    return {"tipo": tipo or "desconhecido", "sugestao": None, "camadas": None,
            "explicacao": f"Não reconheci o conteúdo ({tipo or 'tipo desconhecido'})."}


# ---------- detetive: abre a pagina num Chrome de verdade e anota de onde vem o dado ----------

INVESTIGA_SEGUNDOS = 150
MAX_CANDIDATAS = 16
_RUIDO = re.compile(
    r"(google-analytics|googletagmanager|gtag/|doubleclick|facebook\.|hotjar|sentry|clarity\.ms|newrelic|"
    r"/analytics|/collect\b|manifest\.json|i18n|/locale|translation|favicon|\.map(\?|$)|/sw\.js|"
    r"recaptcha|gstatic|fonts\.googleapis|cloudflare|/beacon|/telemetry|/logs?\b)", re.I)
_TIPO_DADO = ("json", "csv", "text/plain", "geo")
_EXT_DADO = re.compile(r"\.(csv|json|geojson)(\?|$)", re.I)
_EXT_ARQUIVO = re.compile(r"\.(zip|csv|xlsx?|json|geojson|gpkg|shp|kml|kmz|ods|pdf)(\?|$)", re.I)

# Roda DENTRO do Chrome (Browserless /function). Bloqueia enderecos internos (o navegador nao pode ser usado
# para olhar a rede do proprio sistema), nao carrega imagem/fonte/estilo e anota as respostas de dados.
_JS_DETETIVE = r"""
module.exports = async ({ page, context }) => {
  const bloqueado = (h) => !h.includes('.') || h === 'localhost' || h.includes(':') ||
    /^(0|10|127)\./.test(h) || /^192\.168\./.test(h) || /^172\.(1[6-9]|2\d|3[01])\./.test(h) ||
    /^169\.254\./.test(h) || /\.(local|internal|localhost)$/.test(h);
  const vistos = [];
  let bytesCorpo = 0;
  page.on('dialog', (d) => d.dismiss().catch(() => {}));
  await page.setRequestInterception(true);
  page.on('request', (req) => {
    try {
      if (/^https?:/.test(req.url()) && bloqueado(new URL(req.url()).hostname)) return req.abort();
      if (['image', 'media', 'font', 'stylesheet'].includes(req.resourceType())) return req.abort();
    } catch (e) {}
    req.continue();
  });
  page.on('response', async (resp) => {
    try {
      if (vistos.length >= 400) return;
      const req = resp.request();
      const tipo = req.resourceType();
      if (!['xhr', 'fetch', 'document', 'other'].includes(tipo)) return;
      const ct = (resp.headers()['content-type'] || '').split(';')[0].trim().toLowerCase();
      const item = { url: resp.url(), status: resp.status(), ct, metodo: req.method(), tipo, tamanho: null, corpo: null };
      if (item.status < 400 && /json|csv|text\/plain|geo|xml/.test(ct)) {
        const buf = await resp.buffer();
        item.tamanho = buf.length;
        if (bytesCorpo < 12000000) {
          item.corpo = buf.slice(0, 200000).toString('utf8');
          bytesCorpo += item.corpo.length;
        }
      }
      vistos.push(item);
    } catch (e) {}
  });
  await page.setUserAgent('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36');
  await page.goto(context.url, { waitUntil: 'networkidle2', timeout: 60000 }).catch(() => {});
  await new Promise((r) => setTimeout(r, 4000));
  // clica nas abas e botoes (um por vez, sem sair da pagina) e anota o que cada um carrega
  const inicial = page.url().split('#')[0];
  const t0 = Date.now();
  let cliques = 0;
  for (let i = 0; i < 25 && Date.now() - t0 < 50000; i++) {
    let clicou = false;
    try {
      clicou = await page.evaluate(() => {
        const RUIM = /sair|logout|login|entrar|excluir|apagar|delete|remov|enviar|salvar|imprimir|print|baixar|download|cookie|aceit|fechar|close|cancel|limpar|reset/i;
        const grupos = [
          '[role=tab], .nav-tabs a, .nav-pills a, .nav-link, .tabs a, .tabs li, li[data-tab], [data-bs-toggle=tab], [data-toggle=tab], [data-bs-toggle=pill], .mat-tab-label, .tab',
          'button, [role=button]',
        ];
        for (const sel of grupos) {
          for (const e of document.querySelectorAll(sel)) {
            if (e.dataset.det || e.offsetParent === null) continue;
            if (e.getAttribute('aria-selected') === 'true' || e.classList.contains('active')) continue;
            const txt = (e.innerText || e.getAttribute('aria-label') || e.title || '').trim();
            if (txt.length > 40 || RUIM.test(txt)) continue;
            if (e.tagName === 'A') {
              const h = e.getAttribute('href');
              if (h && !h.startsWith('#') && !h.startsWith('javascript:')) continue;
            }
            if (e.closest('form') || e.type === 'submit') continue;
            e.dataset.det = '1';
            e.click();
            return true;
          }
        }
        return false;
      });
    } catch (e) { break; }
    if (!clicou) break;
    cliques++;
    await new Promise((r) => setTimeout(r, 2500));
    if (page.url().split('#')[0] !== inicial) break;
  }
  const sinais = await page.evaluate(() => ({
    titulo: document.title,
    senha: !!document.querySelector('input[type=password]'),
    captcha: !!document.querySelector('iframe[src*=recaptcha],iframe[src*=hcaptcha],.g-recaptcha,.h-captcha,.cf-turnstile,[data-sitekey]'),
    tabelas: document.querySelectorAll('table').length,
    links: [...document.querySelectorAll('a[href]')].map((a) => a.href).filter((h) => /\.(zip|csv|xlsx?|json|geojson|gpkg|shp|kml|kmz|ods|pdf)(\?|$)/i.test(h)).slice(0, 80),
  })).catch(() => ({}));
  if (sinais) sinais.cliques = cliques;
  return { data: { vistos, sinais, urlFinal: page.url() }, type: 'application/json' };
};
"""


def _navegador(url: str) -> dict:
    """Abre a pagina no Chrome (Browserless) e devolve {'vistos': [...], 'sinais': {...}, 'urlFinal': ...}."""
    endpoint = f"{config.BROWSERLESS_URL}/function?token={config.BROWSERLESS_TOKEN}"
    with http_client.new_client(interno=True, timeout=INVESTIGA_SEGUNDOS) as c:
        r = c.post(endpoint, json={"code": _JS_DETETIVE, "context": {"url": url}})
        http_client.checa_navegador(r)
        return r.json()


_PARAM_PAGINA = re.compile(r"^(page|pagina|página|pag|p)$", re.I)
_PARAM_POSICAO = re.compile(r"^(offset|startindex|start|skip|resultoffset)$", re.I)
_PARAM_TAMANHO = re.compile(r"^(limit|count|pagesize|page_size|per_page|size|rows|top|resultrecordcount|maxfeatures)$", re.I)


def _paginar(url: str) -> dict:
    """Se a URL ja tem um parametro de pagina (page=1) ou de posicao (offset=0 + limit=100), devolve a URL com
    {page}/{offset} no lugar e os campos de paginacao. Senao, so a URL."""
    p = urlparse(url)
    pares = [x.split("=", 1) if "=" in x else [x, ""] for x in p.query.split("&") if x]
    tamanho = next((int(v) for k, v in pares if _PARAM_TAMANHO.match(k) and v.isdigit() and int(v) > 0), 0)
    novos, achou = [], None
    for k, v in pares:
        if achou is None and _PARAM_POSICAO.match(k) and v.isdigit() and tamanho:
            achou = "offset"
            novos.append(f"{k}={{offset}}")
        elif achou is None and _PARAM_PAGINA.match(k) and v.isdigit():
            achou = ("page", int(v))
            novos.append(f"{k}={{page}}")
        else:
            novos.append(f"{k}={v}" if v != "" or "=" in k else k)
    if achou is None:
        return {"url": url}
    nova = p._replace(query="&".join(novos)).geturl().replace("%7Bpage%7D", "{page}").replace("%7Boffset%7D", "{offset}")
    if achou == "offset":
        return {"url": nova, "passo": tamanho, "max_paginas": 5000}
    return {"url": nova, "pagina_inicial": achou[1], "max_paginas": 1000}


def _arcgis(url: str) -> dict | None:
    """URL de uma camada ArcGIS (.../FeatureServer/N ou /MapServer/N) -> coleta da tabela, sem o desenho, paginada."""
    m = re.match(r"^(https?://[^?#]+/(?:FeatureServer|MapServer)/\d+)(?:/query)?(?:[?#].*)?$", url, re.I)
    if not m:
        return None
    return {"modo": "json", "caminho": "features", "passo": 1000, "max_paginas": 5000, "pagina_inicial": 1,
            "url": f"{m.group(1)}/query?where=1%3D1&outFields=*&returnGeometry=false&f=json"
                   "&orderByFields=OBJECTID&resultOffset={offset}&resultRecordCount=1000"}


def _avalia(v: dict) -> dict | None:
    """Uma resposta anotada pelo Chrome -> candidata (ou None se nao parece dado)."""
    url, ct = v.get("url") or "", (v.get("ct") or "").lower()
    if v.get("status", 0) >= 400 or v.get("metodo") != "GET" or _RUIDO.search(url) or not v.get("corpo"):
        return None
    corpo = v["corpo"]
    eh_json = "json" in ct or corpo.lstrip()[:1] in ("{", "[")
    eh_csv = "csv" in ct or bool(re.search(r"\.csv(\?|$)", url, re.I))
    if not (eh_json or eh_csv) or not any(t in ct for t in _TIPO_DADO) and not _EXT_DADO.search(url):
        return None
    truncado = (v.get("tamanho") or 0) > len(corpo.encode("utf-8", "ignore")) + 16
    try:
        if eh_json:
            data = json.loads(corpo)
            geo = isinstance(data, dict) and data.get("type") == "FeatureCollection"
            linhas = linhas_json(data, "features" if geo else "")
            tipo = "geojson" if geo else "json"
        else:
            linhas = linhas_csv(corpo.encode("utf-8") if not truncado else corpo.encode("utf-8").rsplit(b"\n", 1)[0])
            tipo = "csv"
    except Exception:
        if not truncado:
            return None
        linhas, tipo, geo = [], "json" if eh_json else "csv", False  # grande demais para ler inteiro: confere depois
    if not truncado and len(linhas) < 2:
        return None  # configuracao, texto de tela, um unico valor...
    return {"url": url, "tipo": tipo, "registros": None if truncado else len(linhas),
            "colunas": list(linhas[0])[:12] if linhas else [], "tamanho": v.get("tamanho"),
            "_geo": tipo == "geojson"}


def _confere_replay(c: dict) -> None:
    """Pede a mesma URL de novo, SEM os cookies e cabecalhos do navegador: se nao vier, a coleta automatica
    tambem nao conseguiria (a API exige sessao ou chave)."""
    try:
        dados, tipo, truncou = _baixa_amostra(c["url"])
        ok = True
        if c["tipo"] != "csv" and not truncou:
            ok = len(linhas_json(json.loads(dados), "features" if c["_geo"] else "")) >= 2
        c["replicavel"], c["motivo"] = ok, "" if ok else "a resposta sem o navegador veio diferente"
    except Exception as exc:
        resp = getattr(exc, "response", None)
        c["replicavel"] = False
        c["motivo"] = (f"sem o navegador o site respondeu HTTP {resp.status_code}" if resp is not None
                       else f"sem o navegador não consegui buscar ({str(exc)[:80] or type(exc).__name__})")


def investigar(url: str) -> dict:
    """Modo detetive: abre a pagina num Chrome de verdade, anota de onde ela busca os dados e diz quais dessas
    fontes a coleta consegue repetir sozinha. Tambem avisa de CAPTCHA, login e paineis fechados (Power BI).

    Devolve {"tipo": "investigacao", "explicacao", "candidatas": [{url, tipo, registros, colunas, replicavel,
    motivo, sugestao}], "bloqueios": [...], "arquivos": [{url, nome, sugestao}]}."""
    url = url.strip()
    if not re.match(r"^https?://[^\s/]+", url):
        raise ValueError("Endereço inválido — use http(s)://…")
    checa_destino(url)
    nav = _navegador(url)
    vistos, sinais = nav.get("vistos") or [], nav.get("sinais") or {}
    final = (nav.get("urlFinal") or url)

    bloqueios = []
    corpo_todo = " ".join((v.get("url") or "") for v in vistos).lower() + " " + final.lower()
    if sinais.get("captcha"):
        bloqueios.append("A página tem CAPTCHA: a coleta automática não consegue passar (e eu não vou contornar).")
    if sinais.get("senha") or re.search(r"/(login|signin|entrar|auth)\b", final, re.I):
        bloqueios.append("A página pede login. Sem uma conta e uma chave de acesso, não dá para coletar.")
    if "powerbi.com" in corpo_todo or "analysis.windows.net" in corpo_todo:
        bloqueios.append("É um painel Power BI: os dados só saem por chamadas internas frágeis. O melhor é achar a base de origem.")
    if sum(1 for v in vistos if v.get("status") in (401, 403)) >= 2:
        bloqueios.append("Várias chamadas de dados foram recusadas (401/403): a API exige acesso autorizado.")

    candidatas, vistas = [], set()
    for v in vistos:
        cand = _avalia(v)
        if cand and cand["url"] not in vistas:
            vistas.add(cand["url"])
            candidatas.append(cand)
    candidatas.sort(key=lambda x: -(x["registros"] if x["registros"] is not None else 10**9))
    candidatas = candidatas[:MAX_CANDIDATAS]
    for cand in candidatas:
        try:
            checa_destino(cand["url"])
        except ValueError:
            cand["replicavel"], cand["motivo"] = False, "endereço interno bloqueado"
            continue
        _confere_replay(cand)
        arc = _arcgis(cand["url"])
        if arc:
            cand["sugestao"] = arc
        elif cand["tipo"] == "csv":
            cand["sugestao"] = {"modo": "csv", **_paginar(cand["url"])}
        else:
            cand["sugestao"] = {"modo": "json", "caminho": "features" if cand["_geo"] else "", **_paginar(cand["url"])}
        if not cand["replicavel"]:
            cand["sugestao"] = None
    for cand in candidatas:
        cand.pop("_geo", None)

    arquivos = []
    for link in sinais.get("links") or []:
        if link not in {a["url"] for a in arquivos} and _EXT_ARQUIVO.search(link):
            nome = urlparse(link).path.rsplit("/", 1)[-1] or link
            ext = _EXT_ARQUIVO.search(link).group(1).lower()
            sug = {"modo": "csv", "url": link} if ext == "csv" else {"modo": "json", "url": link} if ext in ("json", "geojson") else {"modo": "pasta", "url": link}
            arquivos.append({"url": link, "nome": nome, "sugestao": sug})

    boas = [c for c in candidatas if c["replicavel"]]
    if boas:
        expl = f"Achei {len(boas)} fonte(s) de dados que a página usa e que a coleta consegue repetir sozinha. Escolha uma."
    elif candidatas:
        expl = "A página busca dados, mas nenhuma das chamadas dá para repetir fora do navegador (precisam de sessão ou chave)."
    elif sinais.get("tabelas"):
        expl = f"Não achei API, mas a página tem {sinais['tabelas']} tabela(s) na tela: use o modo 'Página com tabela' marcando 'página com JavaScript'."
    else:
        expl = "Não achei nenhuma fonte de dados que a coleta consiga repetir sozinha."
    if sinais.get("cliques"):
        expl += f" (Cliquei em {sinais['cliques']} aba(s)/botão(ões) para ver o que cada um carrega.)"
    if arquivos:
        expl += f" A página também oferece {len(arquivos)} arquivo(s) para baixar."
    return {"tipo": "investigacao", "explicacao": expl, "sugestao": None, "camadas": None,
            "pasta": {"modo": "pasta", "url": final} if arquivos else None,
            "cliques": sinais.get("cliques") or 0,
            "candidatas": candidatas, "bloqueios": bloqueios, "arquivos": arquivos[:30],
            "titulo": sinais.get("titulo") or ""}
