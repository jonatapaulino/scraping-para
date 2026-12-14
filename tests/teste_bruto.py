"""Fase 2 (piloto DATASUS): o arquivo bruto fica guardado intocado, e reprocessar refaz o CSV sem tocar no FTP.
Sem rede (FTP e IBGE de mentira)."""
from app import bruto, datasus, storage

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


ARQS = [{"dir": "/d", "nome": "RDPA2401.dbc", "uf": "PA", "ano": 2024, "mes": 1},
        {"dir": "/d", "nome": "RDAM2401.dbc", "uf": "AM", "ano": 2024, "mes": 1}]
CONTEUDO = {"RDPA2401.dbc": b"PA-original", "RDAM2401.dbc": b"AM-original"}
baixados, info = [], {"RDPA2401.dbc": (11, "20240101000000"), "RDAM2401.dbc": (11, "20240101000000")}
datasus._arquivos = lambda slug: ARQS
datasus._baixa = lambda d, n: baixados.append(n) or CONTEUDO[n]
datasus._info = lambda d, n: info[n]
datasus._municipios = lambda: {"150140": "Belém - PA"}
datasus.dbc_para_dbf = lambda dados: dados
datasus.linhas_dbf = lambda dbf: iter([{"SEXO": "1", "MUNIC_RES": "150140", "CONTEUDO": dbf.decode()}])

R = {"ano": 2024, "mes": 1}
check(not datasus.tem_bruto("datasus_sih", R, ["PA"]), "antes de coletar: nao ha bruto")
l1 = list(datasus.linhas("datasus_sih", R, ["PA"]))
check(l1[0]["SEXO_DESC"] == "Masculino" and l1[0]["MUNIC_RES_NOME"] == "Belém - PA" and baixados == ["RDPA2401.dbc"], "1a coleta baixa e trata")
man = bruto.manifesto("datasus_sih", "PA", "RDPA2401.dbc")
check(man and man["bytes"] == 11 and man["mdtm"] == "20240101000000" and man["origem"].startswith("ftp://") and len(man["sha256"]) == 64,
      f"bruto guardado com manifesto ({man})")
check(bruto.ler(man) == b"PA-original", "o bruto e o arquivo como veio")
check(datasus.tem_bruto("datasus_sih", R, ["PA"]) and not datasus.tem_bruto("datasus_sih", R, ["PA", "AM"]),
      "reprocessavel so se TODAS as UFs da coleta tem bruto")

# muitas coletas conferidas: os manifestos sao lidos uma vez so
leituras, original = [], bruto.manifestos
bruto.manifestos = lambda slug: leituras.append(1) or original(slug)
indice = datasus.indice_bruto("datasus_sih")
achou = [datasus.tem_bruto("datasus_sih", {"ano": 2024, "mes": m}, ["PA"], indice) for m in range(1, 13)]
check(achou == [True] + [False] * 11 and len(leituras) == 1, f"com o indice, 12 coletas = 1 leitura dos manifestos ({len(leituras)})")
bruto.manifestos = original

list(datasus.linhas("datasus_sih", R, ["PA"]))
check(baixados == ["RDPA2401.dbc"], "recoletar sem mudanca no FTP usa o bruto (nao baixa de novo)")
info["RDPA2401.dbc"] = (11, "20240601000000")
list(datasus.linhas("datasus_sih", R, ["PA"]))
check(baixados == ["RDPA2401.dbc", "RDPA2401.dbc"], "o DATASUS republicou (data mudou): baixa de novo")
info["RDPA2401.dbc"] = (None, None)
list(datasus.linhas("datasus_sih", R, ["PA"]))
check(len(baixados) == 3, "se o servidor nao informa o tamanho, na duvida baixa")

# reprocessar: nenhuma chamada ao FTP, e a traducao nova vale
baixados.clear()


def proibido(*a, **k):
    raise AssertionError("reprocessar nao pode tocar no FTP")


datasus._arquivos = datasus._baixa = datasus._info = proibido
datasus.TRADUCOES["datasus_sih"]["codigos"]["SEXO"] = {"1": "Homem"}
datasus.SO_BRUTO.set(True)
l2 = list(datasus.linhas("datasus_sih", R, ["PA"]))
check(l2[0]["SEXO_DESC"] == "Homem" and l2[0]["CONTEUDO"] == "PA-original" and l2[0]["UF_ARQUIVO"] == "PA",
      "reprocessar: traducao nova sobre o bruto, sem tocar no FTP")
try:
    list(datasus.linhas("datasus_sih", R, ["AM"]))
    check(False, "sem bruto deveria avisar")
except ValueError as e:
    check("colete de novo" in str(e), "sem bruto: avisa para coletar de novo")
datasus._municipios = lambda: {}
try:
    list(datasus.linhas("datasus_sih", R, ["PA"]))
    check(False, "sem IBGE deveria adiar")
except ConnectionError:
    check(True, "sem a tabela do IBGE, adia (nao troca o CSV bom por um sem nomes)")
datasus._municipios = lambda: {"150140": "Belém - PA"}
storage.salvar_bytes(b"estragado", "_bruto/datasus/datasus_sih/PA/RDPA2401.dbc")
try:
    list(datasus.linhas("datasus_sih", R, ["PA"]))
    check(False, "bruto corrompido deveria falhar")
except ValueError as e:
    check("corrompido" in str(e), "bruto alterado e detectado pelo hash")
datasus.SO_BRUTO.set(False)

# dados pessoais: CNES profissionais nao guarda bruto
check(not datasus.guarda_bruto("datasus_cnes_pf") and datasus.guarda_bruto("datasus_sih"), "CNES profissionais (CPF, nome) fica fora da zona bruta")
datasus._arquivos = lambda slug: [{"dir": "/d", "nome": "PFPA2401.dbc", "uf": "PA", "ano": 2024, "mes": 1}]
datasus._baixa = lambda d, n: b"com-cpf"
datasus._info = lambda d, n: (7, None)
list(datasus.linhas("datasus_cnes_pf", R, ["PA"]))
check(bruto.manifestos("datasus_cnes_pf") == [], "...nada dele fica guardado")
check(not any(k.startswith("_bruto") for k in storage.listar()), "a zona bruta nao entra no envio para o Drive nem nas listagens")

raise SystemExit(1 if falhas else 0)
