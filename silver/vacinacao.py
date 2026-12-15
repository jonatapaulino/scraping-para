"""Silver da vacinacao (SAU03): doses aplicadas a residentes do Para, por municipio, mes, vacina, dose e idade.

So organiza e soma: quem calcula a cobertura vacinal e o Fabricio (a populacao-alvo vem de populacao.csv).
Le os zips mensais do OpenDataSUS (SI-PNI / RNDS) em fluxo, sem descompactar em disco, e grava em silver/saida/:
  vacinacao_pa.csv        doses por competencia, municipio de RESIDENCIA, vacina, dose e faixa etaria
  vacinacao_pa_controle.csv  o que foi lido, usado e descartado em cada arquivo
  manifest_vacinacao.json    origem, regras e unidade
Nenhum dado individual sai daqui: o identificador do paciente e hash e nem e lido.
Celula vazia = nao informado; 0 = zero de verdade.

Uso:  python3 -I silver/vacinacao.py --pasta ~/scraper-downloads [--arquivo vacinacao_dez_2026] [--processos 4]
So usa a biblioteca padrao."""

import argparse
import csv
import json
import zipfile
from collections import Counter
from datetime import datetime, timezone
from multiprocessing import Pool
from pathlib import Path

SAIDA = Path(__file__).resolve().parent / "saida"
UF, COD_UF = "PA", "15"
MESES = {m: i for i, m in enumerate("jan fev mar abr mai jun jul ago set out nov dez".split(), 1)}
CAMPOS = ("co_municipio_paciente", "sg_uf_paciente", "co_vacina", "sg_imunobiologico", "dt_vacina",
          "co_dose_vacina", "ds_tipo_dose", "nu_idade_paciente", "dt_deletado_rnds")
COLUNAS = ["ano", "mes", "competencia", "cod_ibge_7", "cod_ibge_6", "uf_sigla", "cod_uf", "co_vacina",
           "sg_imunobiologico", "co_dose_vacina", "ds_tipo_dose", "faixa_etaria", "doses"]
CONTROLE = ["arquivo", "linhas_lidas", "linhas_com_campos_errados", "deletadas_no_rnds", "residentes_fora_do_para",
            "residentes_no_para_sem_municipio_valido", "data_invalida", "data_fora_do_mes_do_arquivo", "doses_gravadas"]


def faixa_etaria(idade: bytes) -> str:
    """Idade em anos completos. Menores de 5 anos ficam um a um (cobertura infantil); depois, faixas."""
    try:
        n = int(idade)
    except ValueError:
        return "ignorada"
    if n < 0 or n > 120:
        return "ignorada"
    if n < 5:
        return str(n)
    for ate, nome in ((9, "5-9"), (14, "10-14"), (19, "15-19"), (29, "20-29"), (39, "30-39"), (49, "40-49"),
                      (59, "50-59"), (69, "60-69")):
        if n <= ate:
            return nome
    return "70+"


def ler_arquivo(args: tuple) -> dict:
    """Soma as doses de um zip. Devolve {'arquivo', 'doses': {chave: n}, 'controle': {...}}."""
    caminho, validos = args
    nome = Path(caminho).name
    _, mes_nome, ano_nome, *_ = nome.split("_")
    mes_arquivo = f"{ano_nome}-{MESES[mes_nome]:02d}".encode()
    ctl = Counter()
    doses: Counter = Counter()
    with zipfile.ZipFile(caminho) as z:
        interno = next(i for i in z.infolist() if i.filename.lower().endswith(".csv"))
        with z.open(interno) as f:
            cab = f.readline().decode("latin-1").rstrip("\r\n").split(";")
            ix = {c: cab.index(c) for c in CAMPOS}
            n_col = len(cab)
            i_mun, i_uf, i_cv, i_sg, i_dt, i_dose, i_tp, i_id, i_del = (ix[c] for c in CAMPOS)
            for linha in f:
                ctl["linhas_lidas"] += 1
                c = linha.rstrip(b"\r\n").split(b";")
                if len(c) != n_col:
                    ctl["linhas_com_campos_errados"] += 1
                    continue
                if c[i_del]:
                    ctl["deletadas_no_rnds"] += 1
                    continue
                if c[i_uf] != b"PA":
                    ctl["residentes_fora_do_para"] += 1
                    continue
                if c[i_mun] not in validos:
                    ctl["residentes_no_para_sem_municipio_valido"] += 1
                    continue
                d = c[i_dt]
                if len(d) < 7 or not (d[:4].isdigit() and d[5:7].isdigit()):
                    ctl["data_invalida"] += 1
                    continue
                if d[:7] != mes_arquivo:
                    ctl["data_fora_do_mes_do_arquivo"] += 1
                doses[(d[:7], c[i_mun], c[i_cv], c[i_sg], c[i_dose], c[i_tp], faixa_etaria(c[i_id]))] += 1
    ctl["doses_gravadas"] = sum(doses.values())
    return {"arquivo": nome, "doses": dict(doses), "controle": dict(ctl)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pasta", required=True, help="pasta com os zips (procura em todas as subpastas)")
    ap.add_argument("--arquivo", default="", help="parte do nome, para processar so alguns (teste)")
    ap.add_argument("--processos", type=int, default=4)
    ap.add_argument("--saida", default=str(SAIDA))
    a = ap.parse_args()
    saida = Path(a.saida)
    with open(saida / "municipio.csv", encoding="utf-8-sig", newline="") as f:
        mun = {r["cod_ibge_6"].encode(): r for r in csv.DictReader(f)}
    zips = sorted(p for p in Path(a.pasta).rglob("vacinacao_*_csv__*.zip") if a.arquivo in p.name)
    print(len(zips), "arquivos", flush=True)
    soma: Counter = Counter()
    controle = []
    with Pool(a.processos) as pool:
        for r in pool.imap_unordered(ler_arquivo, [(str(p), set(mun)) for p in zips]):
            for k, v in r["doses"].items():
                soma[k] += v
            controle.append({"arquivo": r["arquivo"], **{k: r["controle"].get(k, 0) for k in CONTROLE[1:]}})
            print(r["arquivo"], r["controle"], flush=True)
    linhas = []
    for (comp, cod6, cv, sg, dose, tp, fx), n in soma.items():
        m, comp = mun[cod6], comp.decode()
        linhas.append({"ano": int(comp[:4]), "mes": int(comp[5:7]), "competencia": comp, "cod_ibge_7": m["cod_ibge_7"],
                       "cod_ibge_6": m["cod_ibge_6"], "uf_sigla": UF, "cod_uf": COD_UF, "co_vacina": cv.decode("latin-1"),
                       "sg_imunobiologico": sg.decode("latin-1"), "co_dose_vacina": dose.decode("latin-1"),
                       "ds_tipo_dose": tp.decode("latin-1"), "faixa_etaria": fx, "doses": n})
    linhas.sort(key=lambda x: (x["competencia"], x["cod_ibge_7"], x["co_vacina"], x["co_dose_vacina"], x["faixa_etaria"]))
    for nome, cols, dados in (("vacinacao_pa.csv", COLUNAS, linhas), ("vacinacao_pa_controle.csv", CONTROLE, sorted(controle, key=lambda x: x["arquivo"]))):
        with open(saida / nome, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, cols)
            w.writeheader()
            w.writerows(dados)
    comps = sorted({x["competencia"] for x in linhas})
    manifest = {
        "gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tabelas": {"vacinacao_pa.csv": {
            "orgao_fonte": "Ministerio da Saude (SI-PNI / RNDS), OpenDataSUS", "modo_de_coleta": "microdado",
            "origem": "https://dadosabertos.saude.gov.br/dataset/doses-aplicadas-pelo-programa-de-nacional-de-imunizacoes-pni-2025 (e -2026)",
            "arquivos_lidos": len(zips), "periodo_coberto": [comps[0], comps[-1]] if comps else [], "periodicidade": "mensal",
            "unidade": "doses aplicadas (uma linha de registro = uma dose)", "chave_territorial": "municipio de RESIDENCIA do paciente",
            "regras": ["so residentes do Para com codigo de municipio entre os 144 de municipio.csv",
                       "registros com dt_deletado_rnds preenchida ficam de fora",
                       "competencia = mes de dt_vacina (a data da dose, nao a de envio ao RNDS)",
                       "faixa_etaria pela idade em anos: 0 a 4 um a um; depois 5-9, 10-14, 15-19, 20-29, 30-39, 40-49, 50-59, 60-69, 70+",
                       "nenhuma taxa ou cobertura foi calculada; denominador esta em populacao.csv",
                       "ds_tipo_dose vem como informado (ex.: 1a Dose, Reforco, Unica)"],
            "controle": "vacinacao_pa_controle.csv"}}}
    (saida / "manifest_vacinacao.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("linhas gravadas:", len(linhas), "| doses:", sum(soma.values()), flush=True)


if __name__ == "__main__":
    main()
