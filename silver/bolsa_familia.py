"""Silver do Bolsa Familia (SOC03): parcelas pagas, valor e favorecidos distintos, por municipio do Para e competencia.

So organiza e soma: quem calcula os indicadores e o Fabricio (populacao-alvo em populacao.csv).
Le os zips mensais do Portal da Transparencia (CGU) em fluxo e grava em silver/saida/:
  bolsa_familia_pa.csv              parcelas e valor por competencia, municipio e tipo de referencia
  bolsa_familia_pa_favorecidos.csv  favorecidos distintos (NIS) por competencia e municipio
  siafi_ibge_pa.csv                 equivalencia entre o codigo SIAFI do arquivo e o codigo IBGE (144 municipios)
  bolsa_familia_pa_controle.csv     o que foi lido, usado e descartado em cada arquivo
  manifest_bolsa_familia.json       origem, regras e unidade
Os arquivos da fonte trazem nome, NIS e CPF parcial de cada beneficiario. NADA disso e gravado:
o NIS e usado so em memoria para contar pessoas distintas, e o nome e o CPF nem sao lidos.
Celula vazia = nao informado; 0 = zero de verdade.

Uso:  python3 -I silver/bolsa_familia.py --pasta ~/scraper-downloads [--arquivo 202510] [--processos 4]
So usa a biblioteca padrao."""

import argparse
import csv
import json
import unicodedata
import zipfile
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from datetime import datetime, timezone
from multiprocessing import Pool
from pathlib import Path

SAIDA = Path(__file__).resolve().parent / "saida"
UF, COD_UF = "PA", "15"
COL = {"competencia": 0, "referencia": 1, "uf": 2, "siafi": 3, "nome": 4, "nis": 6, "valor": 8}
N_COL = 9
CONTROLE = ["arquivo", "linhas_lidas", "linhas_com_campos_errados", "linhas_do_para", "municipio_sem_equivalencia",
            "competencia_diferente_do_arquivo", "valor_invalido", "parcelas_gravadas"]


def norm(nome: str) -> str:
    """So para montar a equivalencia SIAFI-IBGE uma vez (nao e usado linha a linha)."""
    s = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().upper()
    return " ".join(s.replace("-", " ").replace("'", " ").split())


def equivalencia(pares: set, municipios: list) -> tuple[dict, list]:
    """pares = {(siafi, nome_no_arquivo)}. Primeiro pareia pelo nome igual (sem acento e caixa). Os que sobrarem
    so entram se, para cada um, houver um unico nome do IBGE com grafia muito parecida (>= 0,9) e esse par for
    o melhor dos dois lados. Qualquer duvida interrompe, em vez de chutar."""
    if len({s for s, _ in pares}) != len(pares) or len({n for _, n in pares}) != len(pares):
        raise SystemExit("Equivalencia SIAFI-IBGE ambigua: codigo ou nome repetido no arquivo")
    por_nome = {norm(m["nome_municipio"]): m for m in municipios}
    achado, sobra_arq = {}, []
    for siafi, nome in sorted(pares):
        m = por_nome.get(norm(nome))
        if m:
            achado[siafi] = (m, nome)
        else:
            sobra_arq.append((siafi, nome))
    usados = {v[0]["cod_ibge_7"] for v in achado.values()}
    sobra_ibge = {k: m for k, m in por_nome.items() if m["cod_ibge_7"] not in usados}

    def melhor(nome, candidatos):
        notas = sorted(((SequenceMatcher(None, norm(nome), c).ratio(), c) for c in candidatos), reverse=True)
        ok = notas and notas[0][0] >= 0.9 and (len(notas) == 1 or notas[1][0] < notas[0][0])
        return notas[0][1] if ok else None

    ajustes = []
    for siafi, nome in sobra_arq:
        cand = melhor(nome, sobra_ibge)
        if cand is None or melhor(sobra_ibge[cand]["nome_municipio"], [norm(n) for _, n in sobra_arq]) != norm(nome):
            raise SystemExit(f"Equivalencia SIAFI-IBGE ambigua para {siafi} {nome}")
        achado[siafi] = (sobra_ibge[cand], nome)
        ajustes.append((siafi, nome))
    if len({v[0]["cod_ibge_7"] for v in achado.values()}) != len(municipios) or len(achado) != len(municipios):
        raise SystemExit("Equivalencia SIAFI-IBGE nao cobre os 144 municipios uma a uma")
    return achado, ajustes


def campos(linha: bytes):
    c = linha.rstrip(b"\r\n").strip(b'"').split(b'";"')
    return c if len(c) == N_COL else None


def pares_do_para(caminho: str) -> set:
    pares = set()
    with zipfile.ZipFile(caminho) as z, z.open(z.infolist()[0]) as f:
        f.readline()
        for linha in f:
            c = campos(linha)
            if c and c[COL["uf"]] == UF.encode():
                pares.add((c[COL["siafi"]].decode("latin-1"), c[COL["nome"]].decode("latin-1")))
    return pares


def centavos(v: bytes) -> int | None:
    try:
        v = v.replace(b".", b"")
        inteiro, _, dec = v.partition(b",")
        return int(inteiro) * 100 + int((dec + b"00")[:2])
    except ValueError:
        return None


def ler_arquivo(args: tuple) -> dict:
    caminho, siafi_para_ibge = args
    nome = Path(caminho).name
    comp_arquivo = nome[:6].encode()
    ctl = Counter()
    soma: dict = defaultdict(lambda: [0, 0])  # (comp, siafi, tipo_ref) -> [parcelas, centavos]
    nis: dict = defaultdict(set)  # (comp, siafi) -> NIS (so em memoria)
    with zipfile.ZipFile(caminho) as z, z.open(z.infolist()[0]) as f:
        f.readline()
        for linha in f:
            ctl["linhas_lidas"] += 1
            c = campos(linha)
            if c is None:
                ctl["linhas_com_campos_errados"] += 1
                continue
            if c[COL["uf"]] != UF.encode():
                continue
            ctl["linhas_do_para"] += 1
            siafi = c[COL["siafi"]].decode("latin-1")
            if siafi not in siafi_para_ibge:
                ctl["municipio_sem_equivalencia"] += 1
                continue
            comp = c[COL["competencia"]]
            if comp != comp_arquivo:
                ctl["competencia_diferente_do_arquivo"] += 1
            cent = centavos(c[COL["valor"]])
            if cent is None:
                ctl["valor_invalido"] += 1
                continue
            tipo = "mes_corrente" if c[COL["referencia"]] == comp else "retroativa"
            a = soma[(comp, siafi, tipo)]
            a[0] += 1
            a[1] += cent
            nis[(comp, siafi)].add(c[COL["nis"]])
    ctl["parcelas_gravadas"] = sum(v[0] for v in soma.values())
    return {"arquivo": nome, "soma": {k: tuple(v) for k, v in soma.items()},
            "favorecidos": {k: len(v) for k, v in nis.items()}, "controle": dict(ctl)}


def reais(cent: int) -> str:
    return f"{cent // 100}.{cent % 100:02d}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pasta", required=True)
    ap.add_argument("--arquivo", default="", help="parte do nome, para testar com poucos arquivos")
    ap.add_argument("--processos", type=int, default=4)
    ap.add_argument("--saida", default=str(SAIDA))
    a = ap.parse_args()
    saida = Path(a.saida)
    with open(saida / "municipio.csv", encoding="utf-8-sig", newline="") as f:
        municipios = list(csv.DictReader(f))
    zips = sorted(p for p in Path(a.pasta).rglob("*_NovoBolsaFamilia__*.zip") if a.arquivo in p.name)
    print(len(zips), "arquivos", flush=True)
    achado, ajustes = equivalencia(pares_do_para(str(zips[0])), municipios)
    siafi_ibge = {s: m for s, (m, _) in achado.items()}
    with open(saida / "siafi_ibge_pa.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["cod_siafi", "cod_ibge_7", "cod_ibge_6", "uf_sigla", "nome_no_arquivo_da_fonte", "nome_ibge", "pareado_por"])
        for s, (m, nome) in sorted(achado.items()):
            w.writerow([s, m["cod_ibge_7"], m["cod_ibge_6"], UF, nome, m["nome_municipio"],
                        "grafia_parecida" if (s, nome) in ajustes else "nome_igual"])
    soma, favs, controle = Counter(), Counter(), []
    with Pool(a.processos) as pool:
        for r in pool.imap_unordered(ler_arquivo, [(str(p), siafi_ibge) for p in zips]):
            for k, (n, cent) in r["soma"].items():
                soma[k, "n"] += n
                soma[k, "c"] += cent
            for k, n in r["favorecidos"].items():
                favs[k] += n
            controle.append({"arquivo": r["arquivo"], **{k: r["controle"].get(k, 0) for k in CONTROLE[1:]}})
            print(r["arquivo"], r["controle"], flush=True)
    chaves = sorted({k for k, _ in soma}, key=lambda k: (k[0], siafi_ibge[k[1]]["cod_ibge_7"], k[2]))
    base = lambda comp, m: {"competencia": f"{comp[:4].decode()}-{comp[4:6].decode()}", "ano": int(comp[:4]), "mes": int(comp[4:6]),  # noqa: E731
                            "cod_ibge_7": m["cod_ibge_7"], "cod_ibge_6": m["cod_ibge_6"], "uf_sigla": UF, "cod_uf": COD_UF}
    linhas = [{**base(c, siafi_ibge[s]), "referencia": t, "parcelas": soma[(c, s, t), "n"], "valor_total_reais": reais(soma[(c, s, t), "c"])}
              for c, s, t in chaves]
    f_linhas = [{**base(c, siafi_ibge[s]), "favorecidos_distintos": n}
                for (c, s), n in sorted(favs.items(), key=lambda kv: (kv[0][0], siafi_ibge[kv[0][1]]["cod_ibge_7"]))]
    for nome, dados in (("bolsa_familia_pa.csv", linhas), ("bolsa_familia_pa_favorecidos.csv", f_linhas)):
        with open(saida / nome, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, list(dados[0]))
            w.writeheader()
            w.writerows(dados)
    with open(saida / "bolsa_familia_pa_controle.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, CONTROLE)
        w.writeheader()
        w.writerows(sorted(controle, key=lambda x: x["arquivo"]))
    comps = sorted({x["competencia"] for x in linhas})
    manifest = {
        "gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tabelas": {"bolsa_familia_pa.csv": {
            "orgao_fonte": "CGU - Portal da Transparencia (Novo Bolsa Familia, pagamentos)", "modo_de_coleta": "arquivo",
            "origem": "https://portaldatransparencia.gov.br/download-de-dados/novo-bolsa-familia/AAAAMM", "arquivos_lidos": len(zips),
            "periodo_coberto": [comps[0], comps[-1]] if comps else [], "periodicidade": "mensal",
            "unidade": "parcelas pagas (uma linha da fonte = uma parcela) e valor em reais", "chave_territorial": "municipio de pagamento (codigo SIAFI -> IBGE)",
            "regras": ["so UF = PA", "competencia = mes do pagamento; referencia 'mes_corrente' quando o mes de referencia e o da competencia, 'retroativa' nos demais",
                       "valor_total_reais soma 'VALOR PARCELA'; favorecidos_distintos conta NIS distintos por competencia e municipio (pessoas que receberam, nao familias)",
                       "o municipio vem como codigo SIAFI; a equivalencia com o IBGE esta em siafi_ibge_pa.csv (144 para 144, uma por uma)",
                       "nenhum nome, CPF ou NIS e gravado", "nenhuma taxa ou cobertura foi calculada; denominador esta em populacao.csv"],
            "controle": "bolsa_familia_pa_controle.csv"}}}
    (saida / "manifest_bolsa_familia.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("linhas gravadas:", len(linhas), len(f_linhas), flush=True)


if __name__ == "__main__":
    main()
