"""DATASUS: descompressao .dbc, leitura do .dbf e filtro por UF/periodo (sem internet)."""
import struct

from pydantic import ValidationError

from app import datasus, transparencia
from app.schemas import FolhaStartRequest

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


# --- descompressao: vetor de teste do proprio zlib (contrib/blast) ---
check(datasus.blast(bytes.fromhex("00048224258f807f")) == b"AIAIAIAIAIAIA", "blast: vetor conhecido do zlib")
for ruim in (b"", b"\x05\x04\x00", b"\x00\x09\x00\x00"):
    try:
        datasus.blast(ruim)
        check(False, f"fluxo invalido deveria dar erro: {ruim!r}")
    except ValueError:
        check(True, f"fluxo invalido recusado: {ruim!r}")


# --- .dbf montado a mao (2 campos, 3 registros, 1 apagado) ---
def faz_dbf(campos, registros):
    tam_reg = 1 + sum(t for _, t in campos)
    tam_cab = 32 + 32 * len(campos) + 1
    cab = bytearray(32)
    cab[0] = 3
    cab[4:8] = struct.pack("<I", len(registros))
    cab[8:10] = struct.pack("<H", tam_cab)
    cab[10:12] = struct.pack("<H", tam_reg)
    for nome, tam in campos:
        d = bytearray(32)
        d[0:len(nome)] = nome.encode("latin-1")
        d[11] = ord("C")
        d[16] = tam
        cab += d
    cab += b"\x0d"
    corpo = b"".join((b"*" if apagado else b" ") + "".join(v.ljust(t) for v, (_, t) in zip(vals, campos)).encode("latin-1")
                     for apagado, vals in registros)
    return bytes(cab) + corpo + b"\x1a"


DBF = faz_dbf([("CODMUN", 7), ("NOME", 10)], [(False, ("1500107", "Abaetetuba")), (True, ("9999999", "apagado")),
                                              (False, ("1501402", "Belém"))])
# cabecalho com o terminador zerado (como no CNES/ST): as colunas vem pelo tamanho do cabecalho
sem_term = bytearray(DBF)
sem_term[32 + 32 * 2] = 0x00
check(list(datasus.linhas_dbf(bytes(sem_term)))[0] == {"CODMUN": "1500107", "NOME": "Abaetetuba"},
      "cabecalho sem o byte terminador (0x0D) tambem e lido")
linhas = list(datasus.linhas_dbf(DBF))
check(len(linhas) == 2, f"registro apagado e ignorado: {len(linhas)} linhas")
check(linhas[0] == {"CODMUN": "1500107", "NOME": "Abaetetuba"}, "colunas e valores lidos como texto")
check(linhas[1]["NOME"] == "Belém", "acento (latin-1) preservado")

# --- recorte por UF e periodo, sem tocar a rede ---
ARQS = [{"dir": "/d", "nome": "DNPA2020.dbc", "uf": "PA", "ano": 2020, "mes": None},
        {"dir": "/d", "nome": "DNPA2021.dbc", "uf": "PA", "ano": 2021, "mes": None},
        {"dir": "/d", "nome": "DNSP2020.dbc", "uf": "SP", "ano": 2020, "mes": None}]
baixados = []
_arquivos_real = datasus._arquivos
datasus._arquivos = lambda slug: ARQS
datasus._baixa = lambda d, n: baixados.append(n) or b""
datasus._info = lambda d, n: (None, None)  # sem rede: nao pergunta tamanho/data ao FTP
datasus.dbc_para_dbf = lambda dados: DBF

res = list(datasus.linhas("datasus_sinasc", {"ano": 2020}, None))
check(baixados == ["DNPA2020.dbc"], f"so baixa o arquivo do periodo e da UF permitida: {baixados}")
check(len(res) == 2 and res[0]["UF_ARQUIVO"] == "PA", "linhas saem com a UF do arquivo")
baixados.clear()
check(len(list(datasus.linhas("datasus_sinasc", {"ano": 2020}, ["SP"]))) == 2 and baixados == ["DNSP2020.dbc"],
      "UF escolhida de proposito (SP) baixa so a dela")
baixados.clear()
list(datasus.linhas("datasus_sinasc", {"ano": 2020}, ["BR"]))
check(sorted(baixados) == ["DNPA2020.dbc", "DNSP2020.dbc"], f"BR = todas as UFs do periodo: {sorted(baixados)}")
orgs = datasus.orgaos()
check(orgs[0]["sigla"] == "PA" and orgs[1]["sigla"] == "BR" and len(orgs) == 28, "orgaos: Para, BR e as outras 26 UFs + DF")
check(datasus.periodos("datasus_sinasc") == [{"ano": 2020, "mes": None}, {"ano": 2021, "mes": None}],
      "periodos: um por ano")

# --- registro no sistema ---
for slug, gran in (("datasus_sim", "ano"), ("datasus_sinasc", "ano"), ("datasus_sih", "mes")):
    spec = transparencia.DATASETS.get(slug)
    check(spec is not None and spec.granularity == gran and not spec.incluir_em_todos,
          f"{slug} registrado ({gran}) e fora de 'todos os datasets'")

# --- colunas legiveis: a original fica, a traducao vem ao lado ---
datasus._mun_cache["tabela"] = {"150140": "Belém - PA", "150080": "Ananindeua - PA"}
nasc = datasus.enriquecer("datasus_sinasc", {"UF_ARQUIVO": "PA", "SEXO": "2", "RACACOR": "4", "DTNASC": "09071996",
                                              "CODMUNRES": "1501402", "CODMUNNASC": "1500000", "ESCMAE": "6", "PARTO": "2"})
check(nasc["SEXO"] == "2" and nasc["SEXO_DESC"] == "Feminino", "a coluna original continua igual e a traducao vem ao lado")
check(nasc["RACACOR_DESC"] == "Parda" and nasc["PARTO_DESC"] == "Cesário", "raca/cor e tipo de parto traduzidos")
check(nasc["DTNASC"] == "09071996" and nasc["DTNASC_ISO"] == "1996-07-09", "data no formato AAAA-MM-DD, original preservada")
check(nasc["CODMUNRES_NOME"] == "Belém - PA", "municipio pelo codigo de 7 digitos do IBGE")
check(nasc["CODMUNNASC_NOME"] == "", "codigo que nao e municipio fica vazio (sem inventar)")
check("ESCMAE_DESC" not in nasc, "escolaridade NAO e traduzida (a codificacao mudou ao longo dos anos)")
sih = datasus.enriquecer("datasus_sih", {"SEXO": "3", "RACA_COR": "03", "DT_INTER": "20240115", "MUNIC_RES": "150080"})
check(sih["SEXO_DESC"] == "Feminino" and sih["RACA_COR_DESC"] == "Parda", "SIH usa tabela propria (sexo 3 = feminino, raca 03 = parda)")
check(sih["DT_INTER_ISO"] == "2024-01-15" and sih["MUNIC_RES_NOME"] == "Ananindeua - PA", "SIH: data AAAAMMDD e municipio de 6 digitos")
check(datasus.enriquecer("datasus_sim", {"DTOBITO": "00000000"})["DTOBITO_ISO"] == "", "data invalida vira vazio")
check(datasus.enriquecer("outro", {"SEXO": "1"}) == {"SEXO": "1"}, "dado sem traducao passa direto")

# --- CNES e SIA: registrados, mensais, so o Para por padrao; profissionais sem dados pessoais ---
for slug in ("datasus_cnes_st", "datasus_cnes_lt", "datasus_cnes_eq", "datasus_cnes_pf", "datasus_cnes_sr",
             "datasus_cnes_ep", "datasus_cnes_hb", "datasus_sia_pa"):
    sp = transparencia.DATASETS.get(slug)
    check(sp is not None and sp.granularity == "mes" and sp.orgaos_padrao == ("PA",) and not sp.incluir_em_todos,
          f"{slug} registrado (mensal, padrao = Para, fora de 'todos os datasets')")
pf = datasus.enriquecer("datasus_cnes_pf", {"CNES": "0073482", "CODUFMUN": "150140", "CBO": "223405", "CPF_PROF": "{{{|",
                                            "NOMEPROF": "FULANA DE TAL", "CNS_PROF": "708002878382129", "REGISTRO": "8287"})
check(not ({"CPF_PROF", "NOMEPROF", "CNS_PROF", "REGISTRO"} & set(pf)), "profissionais: nome, CPF, cartao SUS e registro NAO vao para o CSV")
check(pf["CBO"] == "223405" and pf["CODUFMUN_NOME"] == "Belém - PA", "profissionais: ocupacao e municipio continuam")
st = datasus.enriquecer("datasus_cnes_st", {"CNES": "1", "CODUFMUN": "150080"})
check(st["CODUFMUN_NOME"] == "Ananindeua - PA", "estabelecimentos: municipio pelo nome")
rx = datasus.FONTES["datasus_cnes_lt"]["padrao"]
import re as _re
m = _re.match(rx, "LTPA2410.dbc")
check(m is not None and m.group("uf") == "PA" and m.group("aa") == "24" and m.group("mes") == "10", "nome do arquivo CNES lido (UF, ano, mes)")
check(_re.match(datasus.FONTES["datasus_sia_pa"]["padrao"], "PAPA2410.dbc") is not None, "nome do arquivo SIA lido")

# --- SIA em partes (SP, MG, RJ) e "BR" virando uma coleta por UF ---
from app import tasks

sp_dir = ["PASP2410a.dbc", "PASP2410b.dbc", "PASP2410c.dbc", "PAPA2410.dbc", "ABAC2410.dbc"]
_listagem, _arquivos_falso = datasus._listagem, datasus._arquivos
datasus._arquivos, datasus._listagem = _arquivos_real, lambda d: sp_dir
nomes = [a["nome"] for a in datasus._arquivos("datasus_sia_pa")]
check(nomes == ["PAPA2410.dbc", "PASP2410a.dbc", "PASP2410b.dbc", "PASP2410c.dbc"], f"SIA: todas as partes entram, em ordem: {nomes}")
datasus._listagem, datasus._arquivos = _listagem, _arquivos_falso

spec = transparencia.DATASETS["datasus_sia_pa"]
br = tasks.expande_grupos(spec, ["BR"])
check(len(br) == 27 and "SP" in br and "BR" not in br, f"BR vira uma coleta por UF: {len(br)}")
check(len(tasks.expande_grupos(spec, ["PA", "BR"])) == 27, "PA + BR nao repete o Para")
check(tasks.expande_grupos(spec, ["PA"]) == ["PA"], "so o Para continua so o Para")
check(tasks.expande_grupos(transparencia.DATASETS["folha"], ["BR"]) == ["BR"], "dados sem grupo nao mudam")

# --- o painel aceita anos antigos (DATASUS desde 1979, IBGE desde 1970), nao so a partir de 2016 ---
ok = FolhaStartRequest(dataset="datasus_sim", ano_ini=1979, mes_ini=1, ano_fim=2024, mes_fim=12)
check(ok.ano_ini == 1979, "pedido de coleta com ano de 1979 e aceito")
try:
    FolhaStartRequest(dataset="datasus_sim", ano_ini=1800, mes_ini=1, ano_fim=2024, mes_fim=12)
    check(False, "ano absurdo (1800) deveria ser recusado")
except ValidationError:
    check(True, "ano absurdo (1800) continua recusado")

raise SystemExit(1 if falhas else 0)
