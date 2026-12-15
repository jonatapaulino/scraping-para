"""Silver da vacinacao e do Bolsa Familia com zips ficticios. Sem banco e sem internet."""
import importlib.util
import tempfile
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


def carrega(nome):
    spec = importlib.util.spec_from_file_location(nome, RAIZ / "silver" / f"{nome}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


vac, bf, pi = carrega("vacinacao"), carrega("bolsa_familia"), carrega("populacao_idade")
tmp = Path(tempfile.mkdtemp())

# ---- vacinacao
check([vac.faixa_etaria(x) for x in (b"0", b"4", b"5", b"19", b"70", b"", b"200")] == ["0", "4", "5-9", "15-19", "70+", "ignorada", "ignorada"], "faixas de idade")
cab = ";".join(vac.CAMPOS) + ";outro"


def linha(mun, uf, vac_, sg, dt, dose, tp, idade, deletado=""):
    return ";".join([mun, uf, vac_, sg, dt, dose, tp, idade, deletado, "x"])


corpo = "\n".join([cab,
                   linha("150010", "PA", "42", "Penta", "2025-02-26", "1", "1a Dose", "0"),
                   linha("150010", "PA", "42", "Penta", "2025-02-27", "1", "1a Dose", "0"),
                   linha("150010", "PA", "42", "Penta", "2025-02-27", "1", "1a Dose", "0", "2025-09-01"),  # deletada
                   linha("240770", "RN", "42", "Penta", "2025-02-26", "1", "1a Dose", "0"),  # fora do PA
                   linha("159999", "PA", "42", "Penta", "2025-02-26", "1", "1a Dose", "0"),  # municipio invalido
                   linha("150010", "PA", "42", "Penta", "2025-03-01", "1", "1a Dose", "0"),  # fora do mes do arquivo
                   "linha;quebrada"]) + "\n"
z = tmp / "vacinacao_fev_2025_csv__abc.zip"
with zipfile.ZipFile(z, "w") as zf:
    zf.writestr("vacinacao_fev_2025.csv", corpo.encode("latin-1"))
r = vac.ler_arquivo((str(z), {b"150010"}))
c = r["controle"]
check(sum(r["doses"].values()) == 3 and c["deletadas_no_rnds"] == 1 and c["residentes_fora_do_para"] == 1, f"vacinacao: doses e descartes ({c})")
check(c["residentes_no_para_sem_municipio_valido"] == 1 and c["linhas_com_campos_errados"] == 1 and c["data_fora_do_mes_do_arquivo"] == 1, "vacinacao: municipio invalido, linha quebrada e mes de fora contados")
check(r["doses"][(b"2025-02", b"150010", b"42", b"Penta", b"1", b"1a Dose", "0")] == 2, "vacinacao: soma por chave")

# ---- bolsa familia
check([bf.centavos(x) for x in (b"750,00", b"1.200,50", b"0,00", b"x")] == [75000, 120050, 0, None], "valores em centavos")
check(bf.reais(25353926 * 100) == "25353926.00" and bf.reais(5) == "0.05", "centavos para reais")
mun = [{"nome_municipio": "Eldorado do Carajás", "cod_ibge_7": "1502954", "cod_ibge_6": "150295"},
       {"nome_municipio": "Belém", "cod_ibge_7": "1501402", "cod_ibge_6": "150140"}]
ach, ajustes = bf.equivalencia({("0377", "ELDORADO DOS CARAJAS"), ("0001", "BELEM")}, mun)
check(ach["0377"][0]["cod_ibge_7"] == "1502954" and ach["0001"][0]["cod_ibge_7"] == "1501402" and len(ajustes) == 1, "equivalencia SIAFI-IBGE (grafia parecida pareada)")
mun2 = mun + [{"nome_municipio": "Santa Izabel do Pará", "cod_ibge_7": "1506500", "cod_ibge_6": "150650"}]
ach2, _ = bf.equivalencia({("0529", "SANTA ISABEL DO PARA"), ("0377", "ELDORADO DOS CARAJAS"), ("0001", "BELEM")}, mun2)
check(ach2["0529"][0]["cod_ibge_7"] == "1506500" and ach2["0377"][0]["cod_ibge_7"] == "1502954", "duas grafias diferentes pareadas pelo nome parecido, nao pela ordem")
try:
    bf.equivalencia({("0377", "ELDORADO DOS CARAJAS"), ("0378", "OUTRO NOME QUALQUER")}, mun)
    check(False, "equivalencia ambigua deveria falhar")
except SystemExit:
    check(True, "equivalencia ambigua e recusada")
cabecalho = '"MÊS COMPETÊNCIA";"MÊS REFERÊNCIA";"UF";"CÓDIGO MUNICÍPIO SIAFI";"NOME MUNICÍPIO";"CPF FAVORECIDO";"NIS FAVORECIDO";"NOME FAVORECIDO";"VALOR PARCELA"'


def b(comp, ref, uf, siafi, nis, valor):
    return f'"{comp}";"{ref}";"{uf}";"{siafi}";"X";"***.1-**";"{nis}";"FULANO";"{valor}"'


zb = tmp / "202510_NovoBolsaFamilia__abc.zip"
with zipfile.ZipFile(zb, "w") as zf:
    zf.writestr("202510_NovoBolsaFamilia.csv", "\n".join([cabecalho,
                b("202510", "202510", "PA", "0001", "111", "600,00"), b("202510", "202510", "PA", "0001", "111", "150,00"),
                b("202510", "202507", "PA", "0001", "222", "600,00"), b("202510", "202510", "SP", "0001", "333", "600,00"),
                b("202510", "202510", "PA", "9999", "444", "600,00")]).encode("latin-1"))
r = bf.ler_arquivo((str(zb), {"0001": mun[1]}))
check(r["soma"][(b"202510", "0001", "mes_corrente")] == (2, 75000) and r["soma"][(b"202510", "0001", "retroativa")] == (1, 60000), "bolsa: parcelas e centavos por tipo")
check(r["favorecidos"][(b"202510", "0001")] == 2 and r["controle"]["municipio_sem_equivalencia"] == 1, "bolsa: favorecidos distintos e municipio sem equivalencia")

# ---- populacao por idade: layouts diferentes entre anos (largura e caixa dos nomes)
import struct


def dbf(campos, linhas):
    cab = b"\x03" + bytes(3) + struct.pack("<I", len(linhas)) + struct.pack("<H", 33 + 32 * len(campos)) + struct.pack("<H", 1 + sum(w for _, w in campos)) + bytes(20)
    desc = b"".join(n.encode().ljust(11, b"\0") + b"C" + bytes(4) + bytes([w]) + bytes(15) for n, w in campos) + b"\r"
    return cab + desc + b"".join(b" " + "".join(v.rjust(w) for v, (_, w) in zip(r, campos)).encode() for r in linhas)


novo = dbf([("cod_mun", 7), ("ano", 4), ("sexo", 4), ("idade", 5), ("pop", 9)], [("1500107", "2025", "1", "0", "148")])
velho = dbf([("COD_MUN", 7), ("ANO", 4), ("SEXO", 4), ("IDADE", 3), ("POP", 9)], [("1500107", "2015", "2", "80", "31")])
check(list(pi.registros_dbf(novo)) == [("1500107", "2025", "1", "0", "148")], "populacao por idade: layout novo")
check(list(pi.registros_dbf(velho)) == [("1500107", "2015", "2", "80", "31")], "populacao por idade: layout antigo (maiusculas, idade com 3)")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
