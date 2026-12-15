"""Silver da populacao por idade: denominador das coberturas (vacinacao, escola, natalidade) por municipio do Para.

So organiza: quem calcula os indicadores e o Fabricio. Fonte: estimativas do Ministerio da Saude/SVS com base no IBGE,
arquivos POPSBRaa.zip do FTP do DATASUS (uma linha por municipio, ano, sexo e idade em anos; 80 = 80 anos ou mais).
Grava em silver/saida/:
  populacao_idade.csv       cod_ibge_7, cod_ibge_6, uf_sigla, cod_uf, ano, periodicidade, tipo, sexo (M/F), idade, populacao
  populacao_idade_controle.csv  por ano: total desta tabela x total de populacao.csv (municipios que divergem)
  manifest_populacao_idade.json
Celula vazia = nao ha dado; 0 = zero de verdade.

Uso:  python3 -I silver/populacao_idade.py [--de 2015] [--ate 2025] [--saida pasta]    (precisa de municipio.csv e populacao.csv na pasta)
So usa a biblioteca padrao."""

import argparse
import csv
import io
import json
import struct
import urllib.request
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SAIDA = Path(__file__).resolve().parent / "saida"
URL = "ftp://ftp.datasus.gov.br/dissemin/publicos/IBGE/POPSVS/POPSBR{aa}.zip"
UF, COD_UF = "PA", "15"
SEXO = {"1": "M", "2": "F"}
COLUNAS = ["cod_ibge_7", "cod_ibge_6", "uf_sigla", "cod_uf", "ano", "periodicidade", "tipo", "sexo", "idade", "idade_aberta", "confere_com_populacao_csv", "populacao"]


def registros_dbf(raw: bytes):
    """dBase III com cod_mun, ano, sexo, idade e pop em texto. A largura dos campos e a caixa dos nomes mudam
    de um ano para outro, entao as posicoes vem do cabecalho de cada arquivo."""
    n = struct.unpack("<I", raw[4:8])[0]
    cab = struct.unpack("<H", raw[8:10])[0]
    tam = struct.unpack("<H", raw[10:12])[0]
    pos, p, off = {}, 32, 1
    while raw[p] != 0x0D:
        pos[raw[p:p + 11].split(b"\0")[0].decode().lower()] = (off, off + raw[p + 16])
        off += raw[p + 16]
        p += 32
    if set(pos) != {"cod_mun", "ano", "sexo", "idade", "pop"}:
        raise SystemExit(f"Layout inesperado do arquivo: {sorted(pos)}")
    (a0, a1), (b0, b1), (c0, c1), (d0, d1), (e0, e1) = (pos[k] for k in ("cod_mun", "ano", "sexo", "idade", "pop"))
    for k in range(n):
        r = raw[cab + k * tam:cab + (k + 1) * tam].decode("latin-1")
        yield r[a0:a1].strip(), r[b0:b1].strip(), r[c0:c1].strip(), r[d0:d1].strip(), r[e0:e1].strip()


def baixa(ano: int) -> bytes:
    with urllib.request.urlopen(URL.format(aa=str(ano)[2:]), timeout=300) as r:
        z = zipfile.ZipFile(io.BytesIO(r.read()))
    return z.read(z.infolist()[0])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--de", type=int, default=2015)
    ap.add_argument("--ate", type=int, default=2025)
    ap.add_argument("--saida", default=str(SAIDA))
    a = ap.parse_args()
    saida = Path(a.saida)
    with open(saida / "municipio.csv", encoding="utf-8-sig", newline="") as f:
        mun = {r["cod_ibge_7"]: r for r in csv.DictReader(f)}
    ref = defaultdict(dict)  # ano -> {cod7: populacao total de populacao.csv}
    with open(saida / "populacao.csv", encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["populacao"]:
                ref[int(r["ano"])][r["cod_ibge_7"]] = int(r["populacao"])
    linhas, controle = [], []
    for ano in range(a.de, a.ate + 1):
        tot, novas = defaultdict(int), []
        for cod7, ano_r, sexo, idade, pop in registros_dbf(baixa(ano)):
            if cod7 not in mun:
                continue
            if sexo not in SEXO or not idade.isdigit() or not pop.isdigit() or int(ano_r) != ano:
                raise SystemExit(f"Registro inesperado: {cod7} {ano_r} {sexo} {idade} {pop}")
            m, n = mun[cod7], int(idade)
            novas.append({"cod_ibge_7": cod7, "cod_ibge_6": m["cod_ibge_6"], "uf_sigla": UF, "cod_uf": COD_UF, "ano": ano,
                           "periodicidade": "anual", "tipo": "estimativa", "sexo": SEXO[sexo], "idade": n,
                           "idade_aberta": "80_ou_mais" if n == 80 else "", "confere_com_populacao_csv": "", "populacao": int(pop)})
            tot[cod7] += int(pop)
        dif = sorted(c for c, v in tot.items() if c in ref[ano] and ref[ano][c] != v)
        for x in novas:
            x["confere_com_populacao_csv"] = ("sem_referencia" if not ref[ano] else "nao" if dif else "sim")
        linhas += novas
        controle.append({"ano": ano, "municipios": len(tot), "populacao_total": sum(tot.values()),
                         "populacao_total_em_populacao_csv": sum(ref[ano].get(c, 0) for c in tot) if ref[ano] else "",
                         "municipios_com_total_diferente": len(dif), "exemplos_diferentes": ";".join(dif[:5])})
        print(controle[-1], flush=True)
    linhas.sort(key=lambda x: (x["ano"], x["cod_ibge_7"], x["sexo"], x["idade"]))
    for nome, cols, dados in (("populacao_idade.csv", COLUNAS, linhas), ("populacao_idade_controle.csv", list(controle[0]), controle)):
        with open(saida / nome, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, cols)
            w.writeheader()
            w.writerows(dados)
    manifest = {"gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"), "tabelas": {"populacao_idade.csv": {
        "orgao_fonte": "Ministerio da Saude / SVS, estimativas com base no IBGE", "modo_de_coleta": "ftp_dbc",
        "origem": "ftp://ftp.datasus.gov.br/dissemin/publicos/IBGE/POPSVS/ (POPSBRaa.zip)", "periodo_coberto": [a.de, a.ate],
        "periodicidade": "anual", "unidade": "pessoas", "chave_territorial": "municipio de residencia (144 do Para)",
        "regras": ["sexo M/F (codigos 1 e 2 da fonte)", "idade em anos completos; 80 = 80 anos ou mais (idade_aberta = 80_ou_mais)",
                   "so existe estimativa ate 2025: para 2026 usar 2025 ou projetar",
                   "confere_com_populacao_csv: 'sim' so em 2024 e 2025. De 2015 a 2022 a serie e de uma edicao anterior das estimativas (totais diferentes de populacao.csv; em 2022 difere do Censo); 2023 nao tem total em populacao.csv. Nao misturar as duas fontes no mesmo calculo"],
        "controle": "populacao_idade_controle.csv"}}}
    (saida / "manifest_populacao_idade.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("linhas:", len(linhas), flush=True)


if __name__ == "__main__":
    main()
