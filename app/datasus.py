"""DATASUS (Ministerio da Saude) — microdados publicos por FTP.

Os arquivos ficam em ftp://ftp.datasus.gov.br/dissemin/publicos/ no formato .dbc
(um .dbf comprimido com PKWARE DCL "implode"). Este modulo baixa o .dbc, descomprime
(implementacao propria em Python puro, sem compilador) e entrega as linhas como
dicionarios — o resto do sistema grava o CSV.

O "orgao" aqui e a UF (sigla de 2 letras) ou BR (o Brasil inteiro). Sem escolher orgao
("todos os orgaos" no painel) vale so o Para: o nacional e 27 vezes maior e so entra se
for escolhido de proposito (BR, ou as UFs marcadas uma a uma).

Datasets: datasus_sim (ano), datasus_sinasc (ano), datasus_sih (mes).
SOMENTE leitura do FTP publico."""

import ftplib
import logging
import os
import re
import struct
import tempfile
import time
from contextvars import ContextVar
from typing import Iterator, Optional

from app import bruto

log = logging.getLogger(__name__)

# True durante um "reprocessar": le so os arquivos brutos ja guardados, sem tocar no FTP
SO_BRUTO: ContextVar[bool] = ContextVar("datasus_so_bruto", default=False)

FTP_HOST = os.getenv("DATASUS_FTP_HOST", "ftp.datasus.gov.br")
UFS = {
    "AC": "Acre", "AL": "Alagoas", "AM": "Amazonas", "AP": "Amapá", "BA": "Bahia", "CE": "Ceará",
    "DF": "Distrito Federal", "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão",
    "MG": "Minas Gerais", "MS": "Mato Grosso do Sul", "MT": "Mato Grosso", "PA": "Pará",
    "PB": "Paraíba", "PE": "Pernambuco", "PI": "Piauí", "PR": "Paraná", "RJ": "Rio de Janeiro",
    "RN": "Rio Grande do Norte", "RO": "Rondônia", "RR": "Roraima", "RS": "Rio Grande do Sul",
    "SC": "Santa Catarina", "SE": "Sergipe", "SP": "São Paulo", "TO": "Tocantins",
}
PADRAO = {"PA"}  # o que vale quando nenhum orgao e escolhido

# base, regex do nome (UF e periodo), como ler o periodo
FONTES = {
    "datasus_sim": {
        # CID-10 (1996 em diante) e CID-9 (1979-1995): historico completo
        "dirs": ["/dissemin/publicos/SIM/CID10/DORES", "/dissemin/publicos/SIM/CID9/DORES"],
        "padrao": r"^DOR?(?P<uf>[A-Z]{2})(?P<ano>\d{4}|\d{2})\.dbc$",
    },
    "datasus_sinasc": {
        # 1996 em diante e 1994-1995 (pasta ANT)
        "dirs": ["/dissemin/publicos/SINASC/1996_/Dados/DNRES", "/dissemin/publicos/SINASC/ANT/DNRES"],
        "padrao": r"^DNR?(?P<uf>[A-Z]{2})(?P<ano>\d{4}|\d{2})\.dbc$",
    },
    "datasus_sih": {
        "dirs": ["/dissemin/publicos/SIHSUS/200801_/Dados", "/dissemin/publicos/SIHSUS/199201_200712/Dados"],
        "padrao": r"^RD(?P<uf>[A-Z]{2})(?P<aa>\d{2})(?P<mes>\d{2})\.dbc$",
    },
}


# CNES (Cadastro Nacional de Estabelecimentos de Saude): arquivos MENSAIS por UF desde 08/2005.
# ST estabelecimentos · LT leitos · EQ equipamentos · PF profissionais · SR servicos especializados
# EP equipes · HB habilitacoes.  SIA/PA: producao ambulatorial (grande: ~1,4 milhao de linhas por mes no Para).
_CNES = "/dissemin/publicos/CNES/200508_/Dados/"
for _t in ("ST", "LT", "EQ", "PF", "SR", "EP", "HB"):
    FONTES[f"datasus_cnes_{_t.lower()}"] = {
        "dirs": [_CNES + _t],
        "padrao": r"^" + _t + r"(?P<uf>[A-Z]{2})(?P<aa>\d{2})(?P<mes>\d{2})\.dbc$",
    }
FONTES["datasus_sia_pa"] = {
    "dirs": ["/dissemin/publicos/SIASUS/200801_/Dados"],
    # SP, MG, RJ... publicam o mes em partes (PASP2410a, b, c): todas entram no mesmo CSV
    "padrao": r"^PA(?P<uf>[A-Z]{2})(?P<aa>\d{2})(?P<mes>\d{2})(?P<parte>[a-z]?)\.dbc$",
}

# Colunas que identificam PESSOAS e nao servem a analise: ficam FORA do CSV (nome, cartao SUS, CPF e
# registro no conselho dos profissionais de saude). O restante (ocupacao, vinculo, municipio,
# estabelecimento) continua.
DESCARTAR = {"datasus_cnes_pf": ("CPF_PROF", "NOMEPROF", "CNS_PROF", "REGISTRO")}


# ---------------------------------------------------------------- descompressao (blast)
# Port do "blast" do zlib (contrib/blast): PKWARE Data Compression Library.
_LITLEN = (11, 124, 8, 7, 28, 7, 188, 13, 76, 4, 10, 8, 12, 10, 12, 10, 8, 23, 8, 9, 7, 6, 7, 8, 7, 6, 55, 8, 23,
           24, 12, 11, 7, 9, 11, 12, 6, 7, 22, 5, 7, 24, 6, 11, 9, 6, 7, 22, 7, 11, 38, 7, 9, 8, 25, 11, 8, 11,
           9, 12, 8, 12, 5, 38, 5, 38, 5, 11, 7, 5, 6, 21, 6, 10, 53, 8, 7, 24, 10, 27, 44, 253, 253, 253, 252,
           252, 252, 13, 12, 45, 12, 45, 12, 61, 12, 45, 44, 173)
_LENLEN = (2, 35, 36, 53, 38, 23)
_DISTLEN = (2, 20, 53, 230, 247, 151, 248)
_BASE = (3, 2, 4, 5, 6, 7, 8, 9, 10, 12, 16, 24, 40, 72, 136, 264)
_EXTRA = (0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8)
_MAXBITS = 13


def _huffman(rep: tuple) -> tuple[list, list]:
    """Tabela canonica (contagem por comprimento, simbolos ordenados) a partir da
    representacao compacta do blast (cada byte: comprimento no nibble baixo,
    repeticoes-1 no alto)."""
    lengths = []
    for r in rep:
        lengths += [r & 15] * ((r >> 4) + 1)
    count = [0] * (_MAXBITS + 1)
    for ln in lengths:
        count[ln] += 1
    offs = [0] * (_MAXBITS + 2)
    for ln in range(1, _MAXBITS + 1):
        offs[ln + 1] = offs[ln] + count[ln]
    symbol = [0] * len(lengths)
    for sym, ln in enumerate(lengths):
        if ln:
            symbol[offs[ln]] = sym
            offs[ln] += 1
    return count, symbol


_LIT, _LEN, _DIST = _huffman(_LITLEN), _huffman(_LENLEN), _huffman(_DISTLEN)


def blast(data: bytes) -> bytes:
    """Descomprime um fluxo PKWARE DCL. Levanta ValueError se estiver corrompido."""
    if len(data) < 3:
        raise ValueError("fluxo DCL curto demais")
    lit, dict_bits = data[0], data[1]
    if lit > 1 or not 4 <= dict_bits <= 6:
        raise ValueError("cabecalho DCL invalido")
    pos, bitbuf, bitcnt = 2, 0, 0
    out = bytearray()
    n = len(data)

    def bits(need):
        nonlocal pos, bitbuf, bitcnt
        val = bitbuf
        while bitcnt < need:
            if pos >= n:
                raise ValueError("fluxo DCL truncado")
            val |= data[pos] << bitcnt
            pos += 1
            bitcnt += 8
        bitbuf = val >> need
        bitcnt -= need
        return val & ((1 << need) - 1)

    def decode(tab):
        count, symbol = tab
        code = first = index = 0
        for ln in range(1, _MAXBITS + 1):
            code |= bits(1) ^ 1
            c = count[ln]
            if code - c < first:
                return symbol[index + (code - first)]
            index += c
            first += c
            first <<= 1
            code <<= 1
        raise ValueError("codigo DCL invalido")

    while True:
        if bits(1):  # par comprimento/distancia
            s = decode(_LEN)
            length = _BASE[s] + bits(_EXTRA[s])
            if length == 519:
                break
            extra = 2 if length == 2 else dict_bits
            dist = (decode(_DIST) << extra) + bits(extra) + 1
            if dist > len(out):
                raise ValueError("distancia DCL alem do inicio")
            start = len(out) - dist
            if dist >= length:
                out += out[start:start + length]
            else:  # sobreposicao: repete o trecho
                for i in range(length):
                    out.append(out[start + i])
        else:
            out.append(decode(_LIT) if lit else bits(8))
    return bytes(out)


def dbc_para_dbf(dados: bytes) -> bytes:
    """Um .dbc e o cabecalho do .dbf (tamanho nos bytes 8-9) + 4 bytes de CRC + o
    resto do .dbf comprimido."""
    if len(dados) < 12:
        raise ValueError("arquivo .dbc curto demais")
    tam_cab = struct.unpack("<H", dados[8:10])[0]
    return dados[:tam_cab] + blast(dados[tam_cab + 4:])


def linhas_dbf(dbf: bytes) -> Iterator[dict]:
    """Linhas do .dbf (todas as colunas como texto, sem interpretar tipos — os dados
    do DATASUS trazem datas e numeros fora do padrao)."""
    n_reg, tam_cab, tam_reg = struct.unpack("<IHH", dbf[4:12])
    # numero de colunas pelo tamanho do cabecalho (32 + 32 por coluna + 1 de terminador): alguns
    # arquivos (CNES/ST) trazem o byte terminador zerado em vez de 0x0D, entao nao se pode contar com ele
    campos, pos = [], 32
    for _ in range((tam_cab - 33) // 32):
        nome = dbf[pos:pos + 11].split(b"\x00")[0].decode("latin-1")
        campos.append((nome, dbf[pos + 16]))  # nome, tamanho
        pos += 32
    nomes = [c[0] for c in campos]
    off = [0]
    for _, tam in campos:
        off.append(off[-1] + tam)
    base = tam_cab
    for i in range(n_reg):
        reg = dbf[base + i * tam_reg: base + (i + 1) * tam_reg]
        if not reg or reg[0] == 0x2A:  # registro apagado
            continue
        reg = reg[1:]
        yield {nomes[j]: reg[off[j]:off[j + 1]].decode("latin-1").strip() for j in range(len(nomes))}


# ---------------------------------------------------------------- FTP
def _ftp() -> ftplib.FTP:
    f = ftplib.FTP(timeout=60)
    f.connect(FTP_HOST)
    f.login()
    f.set_pasv(True)
    return f


_cache: dict = {}


def _listagem(dir_: str) -> list[str]:
    """Nomes de arquivo de uma pasta do FTP (cache de 1 hora por processo)."""
    agora = time.time()
    hit = _cache.get(dir_)
    if hit and agora - hit[0] < 3600:
        return hit[1]
    with _ftp() as f:
        nomes = f.nlst(dir_)
    nomes = [os.path.basename(x) for x in nomes]
    _cache[dir_] = (agora, nomes)
    return nomes


def _arquivos(slug: str) -> list[dict]:
    """[{'dir','nome','uf','ano','mes'?}] de todos os arquivos da fonte."""
    fonte = FONTES[slug]
    rx = re.compile(fonte["padrao"], re.IGNORECASE)
    achados = {}
    for d in fonte["dirs"]:
        for nome in _listagem(d):
            m = rx.match(nome)
            if not m:
                continue
            g = m.groupdict()
            uf = g["uf"].upper()
            if "aa" in g:
                aa = int(g["aa"])
                ano = 1900 + aa if aa >= 90 else 2000 + aa
                mes = int(g["mes"])
            else:
                ano, mes = int(g["ano"]), None
                if ano < 100:  # ano com 2 digitos (arquivos antigos): 79..99 = 1979..1999
                    ano += 1900
            achados[(uf, ano, mes, (g.get("parte") or "").lower())] = {"dir": d, "nome": nome, "uf": uf, "ano": ano, "mes": mes}
    return [achados[k] for k in sorted(achados, key=lambda k: (k[0], k[1], k[2] or 0, k[3]))]


# Quanto o CSV (com colunas legiveis) pesa em relacao ao .dbc compactado da fonte, MEDIDO nas coletas
# do Para (CSV guardado / .dbc na fonte). Para uma estimativa, nao para contabilidade.
FATOR_CSV = {"datasus_sinasc": 6.0, "datasus_sim": 4.2, "datasus_sih": 7.8, "datasus_sia_pa": 9.4,
             "datasus_cnes_st": 10.7, "datasus_cnes_lt": 9.5, "datasus_cnes_eq": 12.7, "datasus_cnes_pf": 3.2,
             "datasus_cnes_sr": 13.4, "datasus_cnes_ep": 8.9, "datasus_cnes_hb": 5.8}
_tam_cache: dict = {}


def _tamanhos(dir_: str) -> dict:
    """{nome do arquivo: bytes} de uma pasta do FTP (cache de 1 hora)."""
    agora = time.time()
    hit = _tam_cache.get(dir_)
    if hit and agora - hit[0] < 3600:
        return hit[1]
    linhas: list[str] = []
    with _ftp() as f:
        f.dir(dir_, linhas.append)
    out = {}
    for ln in linhas:
        p = ln.split()
        if len(p) < 4:
            continue
        # a listagem pode vir no estilo DOS ("12-31-24 10:00AM 1847356 NOME") ou Unix ("-rw-r--r-- 1 u g 1847356 Dec 31 NOME")
        tam = p[2] if p[2].isdigit() else (p[4] if len(p) > 4 and p[4].isdigit() else None)
        if tam:
            out[p[-1]] = int(tam)
    _tam_cache[dir_] = (agora, out)
    return out


def estimar_bytes(slug: str, unidades: list[tuple[dict, str]]) -> int:
    """Tamanho estimado do CSV para as unidades (recorte, UF): soma dos .dbc na fonte x fator medido."""
    por_chave = {}
    for a in _arquivos(slug):
        por_chave.setdefault((a["uf"], a["ano"], a["mes"]), []).append(a)
    total = 0
    for recorte, uf in unidades:
        for a in por_chave.get((str(uf).upper(), recorte.get("ano"), recorte.get("mes")), []):
            total += _tamanhos(a["dir"]).get(a["nome"], 0)
    return int(total * FATOR_CSV.get(slug, 8.0))


def periodos(slug: str) -> list[dict]:
    vistos = {(a["ano"], a["mes"]) for a in _arquivos(slug) if a["uf"] in UFS}
    return [{"ano": ano, "mes": mes} for ano, mes in sorted(vistos, key=lambda x: (x[0], x[1] or 0))]


def orgaos(ano=None, mes=None) -> list[dict]:
    """Para primeiro, depois BR (Brasil inteiro) e as demais UFs em ordem alfabetica."""
    resto = sorted((uf, n) for uf, n in UFS.items() if uf != "PA")
    return ([{"sigla": "PA", "orgao": "Pará"}, {"sigla": "BR", "orgao": "Brasil — todas as UFs (grande)"}]
            + [{"sigla": uf, "orgao": n} for uf, n in resto])


def _baixa(dir_: str, nome: str) -> bytes:
    with tempfile.TemporaryFile() as tmp, _ftp() as f:
        f.retrbinary(f"RETR {dir_}/{nome}", tmp.write, blocksize=1 << 16)
        tmp.seek(0)
        return tmp.read()


def _ufs(siglas: Optional[list]) -> set:
    ufs = {str(s).upper() for s in siglas} if siglas else set(PADRAO)
    if "BR" in ufs:
        ufs = set(UFS)
    return ufs & set(UFS)


def guarda_bruto(slug: str) -> bool:
    """Fontes com dados pessoais (DESCARTAR) NAO guardam o bruto: ele teria CPF e nome das pessoas."""
    return slug not in DESCARTAR


def _info(dir_: str, nome: str) -> tuple:
    """(tamanho, data de modificacao) do arquivo no FTP; None no que o servidor nao informar."""
    tam = mdtm = None
    try:
        with _ftp() as f:
            f.voidcmd("TYPE I")
            tam = f.size(f"{dir_}/{nome}")
            mdtm = f.sendcmd(f"MDTM {dir_}/{nome}").split()[-1]
    except (ftplib.Error, OSError, EOFError):
        pass
    return tam, mdtm


def _obtem(slug: str, a: dict) -> bytes:
    """Conteudo do .dbc: o bruto guardado se o FTP ainda tem o mesmo arquivo (tamanho e data), senao baixa
    e guarda."""
    if not guarda_bruto(slug):
        return _baixa(a["dir"], a["nome"])
    man = bruto.manifesto(slug, a["uf"], a["nome"])
    if man:
        tam, mdtm = _info(a["dir"], a["nome"])
        if tam == man["bytes"] and (mdtm is None or mdtm == man.get("mdtm")):
            try:
                dados = bruto.ler(man)
                log.info("DATASUS: %s sem mudanca no FTP — usando o bruto guardado", a["nome"])
                return dados
            except ValueError as exc:
                log.warning("DATASUS: %s — baixando de novo", exc)
    log.info("DATASUS: baixando %s/%s", a["dir"], a["nome"])
    dados = _baixa(a["dir"], a["nome"])
    try:
        _, mdtm = _info(a["dir"], a["nome"])
        bruto.guardar(slug, a, dados, mdtm, f"ftp://{FTP_HOST}{a['dir']}/{a['nome']}")
    except OSError:
        log.exception("DATASUS: nao consegui guardar o bruto de %s (a coleta continua)", a["nome"])
    return dados


def _brutos(slug: str, recorte: dict, ufs: set) -> list[dict]:
    achados = [m for m in bruto.manifestos(slug)
               if m["uf"] in ufs and m["ano"] == recorte.get("ano") and m.get("mes") == recorte.get("mes")]
    return sorted(achados, key=lambda m: (m["uf"], m["nome"]))


def indice_bruto(slug: str) -> set:
    """{(uf, ano, mes)} com bruto guardado. Quem confere muitas coletas monta uma vez so (ler os manifestos
    para cada uma das milhares de coletas travaria o painel)."""
    return {(m["uf"], m["ano"], m.get("mes")) for m in bruto.manifestos(slug)}


def tem_bruto(slug: str, recorte: dict, siglas: Optional[list], indice: Optional[set] = None) -> bool:
    """True se ha bruto guardado para TODAS as UFs da coleta (da para reprocessar)."""
    ufs = _ufs(siglas)
    if indice is None:
        indice = indice_bruto(slug)
    return bool(ufs) and all((uf, recorte.get("ano"), recorte.get("mes")) in indice for uf in ufs)


def linhas(slug: str, recorte: dict, siglas: Optional[list]) -> Iterator[dict]:
    """Linhas do recorte (ano ou ano+mes) para as UFs pedidas (padrao: so o Para; BR = todas)."""
    ufs = _ufs(siglas)
    if SO_BRUTO.get():
        if not tem_bruto(slug, recorte, siglas):
            raise ValueError("Não há arquivo bruto guardado para este período: colete de novo")
        # sem a tabela de municipios o CSV bom seria trocado por um sem os nomes: melhor tentar depois
        if TRADUCOES.get(slug, {}).get("municipios") and not _municipios():
            raise ConnectionError("Tabela de municípios do IBGE indisponível agora")
        for m in _brutos(slug, recorte, ufs):
            for row in linhas_dbf(dbc_para_dbf(bruto.ler(m))):
                yield enriquecer(slug, {"UF_ARQUIVO": m["uf"], **row})
        return
    for a in _arquivos(slug):
        if a["uf"] not in ufs or a["ano"] != recorte["ano"] or a["mes"] != recorte.get("mes"):
            continue
        for row in linhas_dbf(dbc_para_dbf(_obtem(slug, a))):
            yield enriquecer(slug, {"UF_ARQUIVO": a["uf"], **row})


# ---------------------------------------------------------------- colunas legiveis
# Os microdados vem em CODIGOS. Para o RAG entender, cada coluna traduzida ganha uma coluna
# irma ao lado (a original NUNCA e alterada): <COL>_DESC (significado), <COL>_ISO (data
# AAAA-MM-DD) e <COL>_NOME (municipio, "Cidade - UF").
# So entram aqui as colunas cujo significado dos codigos e o MESMO em todos os anos. Colunas que
# mudaram de codificacao ao longo do tempo (escolaridade, semanas de gestacao, consultas de
# pre-natal...) ficam sem traducao: traduzir errado e pior do que deixar o codigo.
_SEXO = {"1": "Masculino", "2": "Feminino", "0": "Ignorado", "9": "Ignorado"}
_RACA = {"1": "Branca", "2": "Preta", "3": "Amarela", "4": "Parda", "5": "Indígena"}
_ESTCIV = {"1": "Solteiro(a)", "2": "Casado(a)", "3": "Viúvo(a)",
           "4": "Separado(a) judicialmente/divorciado(a)", "5": "União estável", "9": "Ignorado"}
_LOCAL_NASC = {"1": "Hospital", "2": "Outros estabelecimentos de saúde", "3": "Domicílio", "4": "Outros",
               "5": "Aldeia indígena", "9": "Ignorado"}
_LOCAL_OBITO = {"1": "Hospital", "2": "Outros estabelecimentos de saúde", "3": "Domicílio", "4": "Via pública",
                "5": "Outros", "6": "Aldeia indígena", "9": "Ignorado"}
# SIH usa outra tabela: sexo 1/3 e raça/cor em outra ordem
_SEXO_SIH = {"1": "Masculino", "3": "Feminino", "0": "Ignorado", "9": "Ignorado"}
_RACA_SIH = {"01": "Branca", "02": "Preta", "03": "Parda", "04": "Amarela", "05": "Indígena", "99": "Sem informação"}

TRADUCOES = {
    "datasus_sinasc": {
        "codigos": {"SEXO": _SEXO, "RACACOR": _RACA, "ESTCIVMAE": _ESTCIV, "LOCNASC": _LOCAL_NASC,
                    "PARTO": {"1": "Vaginal", "2": "Cesário", "9": "Ignorado"},
                    "GRAVIDEZ": {"1": "Única", "2": "Dupla", "3": "Tripla ou mais", "9": "Ignorado"}},
        "datas": {"DTNASC": "%d%m%Y"}, "municipios": ("CODMUNNASC", "CODMUNRES"),
    },
    "datasus_sim": {
        "codigos": {"SEXO": _SEXO, "RACACOR": _RACA, "ESTCIV": _ESTCIV, "LOCOCOR": _LOCAL_OBITO,
                    "TIPOBITO": {"1": "Fetal", "2": "Não fetal"}},
        "datas": {"DTOBITO": "%d%m%Y", "DTNASC": "%d%m%Y"}, "municipios": ("CODMUNRES", "CODMUNOCOR"),
    },
    "datasus_sih": {
        "codigos": {"SEXO": _SEXO_SIH, "RACA_COR": _RACA_SIH},
        "datas": {"DT_INTER": "%Y%m%d", "DT_SAIDA": "%Y%m%d", "NASC": "%Y%m%d"},
        "municipios": ("MUNIC_RES", "MUNIC_MOV"),
    },
}

for _t in ("st", "lt", "eq", "pf", "sr", "ep", "hb"):
    TRADUCOES[f"datasus_cnes_{_t}"] = {"codigos": {}, "datas": {}, "municipios": ("CODUFMUN",)}
TRADUCOES["datasus_sia_pa"] = {"codigos": {}, "datas": {}, "municipios": ("PA_UFMUN", "PA_MUNPCN")}

_mun_cache: dict = {}


def _municipios() -> dict:
    """{codigo IBGE de 6 digitos: 'Cidade - UF'} (a API do IBGE; vazio se ela nao responder agora)."""
    if "tabela" in _mun_cache:
        return _mun_cache["tabela"]
    if time.time() < _mun_cache.get("nao_antes", 0):
        return {}
    import httpx
    try:
        r = httpx.get("https://servicodados.ibge.gov.br/api/v1/localidades/municipios", timeout=60)
        r.raise_for_status()
        tabela = {}
        for m in r.json():
            uf = ((m.get("microrregiao") or {}).get("mesorregiao") or {}).get("UF")                 or ((m.get("regiao-imediata") or {}).get("regiao-intermediaria") or {}).get("UF") or {}
            tabela[str(m["id"])[:6]] = f"{m['nome']} - {uf.get('sigla', '')}".rstrip(" -")
        _mun_cache["tabela"] = tabela
        return tabela
    except Exception:
        log.warning("DATASUS: nao consegui a tabela de municipios do IBGE agora — nomes ficam vazios")
        _mun_cache["nao_antes"] = time.time() + 300
        return {}


def _data_iso(valor: str, formato: str) -> str:
    from datetime import datetime
    valor = (valor or "").strip()
    if len(valor) != 8 or not valor.isdigit():
        return ""
    try:
        return datetime.strptime(valor, formato).strftime("%Y-%m-%d")
    except ValueError:
        return ""  # data invalida (o DATASUS tem 00/00/0000 e afins)


def enriquecer(slug: str, row: dict) -> dict:
    """Devolve a linha com as colunas legiveis ao lado das originais."""
    if slug in DESCARTAR:
        row = {c: v for c, v in row.items() if c not in DESCARTAR[slug]}
    t = TRADUCOES.get(slug)
    if not t:
        return row
    out = {}
    mun = None
    for col, val in row.items():
        out[col] = val
        if col in t["codigos"]:
            out[f"{col}_DESC"] = t["codigos"][col].get((val or "").strip(), "")
        elif col in t["datas"]:
            out[f"{col}_ISO"] = _data_iso(val, t["datas"][col])
        elif col in t["municipios"]:
            if mun is None:
                mun = _municipios()
            out[f"{col}_NOME"] = mun.get((val or "").strip()[:6], "") if len((val or "").strip()) >= 6 else ""
    return out


def sim_iter(recorte, siglas):
    return linhas("datasus_sim", recorte, siglas)


def sinasc_iter(recorte, siglas):
    return linhas("datasus_sinasc", recorte, siglas)


def sih_iter(recorte, siglas):
    return linhas("datasus_sih", recorte, siglas)


def sim_periods():
    return periodos("datasus_sim")


def sinasc_periods():
    return periodos("datasus_sinasc")


def sih_periods():
    return periodos("datasus_sih")


def fabrica(slug: str):
    """(list_periods, list_orgaos, iter_rows) no formato do DatasetSpec."""
    return (lambda: periodos(slug), orgaos, lambda recorte, siglas: linhas(slug, recorte, siglas))
