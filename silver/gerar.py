"""Piloto da camada silver (AGENTS.md, secao 3). So organiza: quem calcula os indicadores e o Fabricio.

Le os arquivos brutos pela API do sistema (nada e alterado la) e grava em silver/saida/:
  municipio.csv              chave territorial dos 144 municipios do Para
  populacao.csv              denominador populacional (IBGE: estimativas, contagem de 2007 e Censos)
  mortalidade_infantil.csv   SAU01: obitos de menores de 1 ano e nascidos vivos, por municipio de residencia
  pessoal_rcl.csv            FIS02: despesa total com pessoal (Executivo) e receita corrente liquida
  manifest.json              de onde cada tabela veio, unidades e periodo
Celula vazia = nao ha dado; 0 = zero de verdade.

Uso:  python silver/gerar.py            (painel aberto em http://localhost:8000)
      SILVER_API=http://host:porta python silver/gerar.py
So usa a biblioteca padrao."""

import csv
import importlib.util
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

API = os.getenv("SILVER_API", "http://localhost:8000").rstrip("/")
SAIDA = Path(__file__).resolve().parent / "saida"
COD_UF, UF = "15", "PA"
ANOS = range(2010, 2025)  # SIM e SINASC finais
PRELIMINARES = (2025, 2026)  # ainda em .dbc e incompletos
CHAVE = ["cod_ibge_7", "cod_ibge_6", "uf_sigla", "cod_uf"]
SEM_VALOR = {"", "-", "..", "...", "X"}  # simbolos do SIDRA para "nao ha dado"
FAIXAS = ("neonatal_precoce", "neonatal_tardio", "pos_neonatal")


# ---------- transformacoes (sem rede) ----------


def chave(cod7: str) -> dict:
    cod7 = str(cod7).strip().zfill(7)
    return {"cod_ibge_7": cod7, "cod_ibge_6": cod7[:6], "uf_sigla": UF, "cod_uf": cod7[:2]}


def municipios(linhas) -> list[dict]:
    return sorted(({**chave(x["id"]), "nome_municipio": x["nome"]} for x in linhas), key=lambda x: x["cod_ibge_7"])


def populacao(linhas, tipo: str = "estimativa") -> list[dict]:
    """SIDRA 6579. A primeira linha da resposta e o rotulo das colunas e fica de fora."""
    saida = []
    for x in linhas:
        cod = (x.get("D1C") or "").strip()
        if len(cod) != 7 or not cod.startswith(COD_UF):
            continue
        valor = (x.get("V") or "").strip()
        saida.append({**chave(cod), "ano": int(x["D3C"]), "periodicidade": "anual", "tipo": tipo,
                      "populacao": "" if valor in SEM_VALOR else int(valor)})
    return sorted(saida, key=lambda x: (x["cod_ibge_7"], x["ano"]))


def faixa_de_idade(idade: str) -> str | None:
    """Idade do SIM: 1o digito = unidade (0 minutos, 1 horas, 2 dias, 3 meses, 4 anos). None = nao e
    menor de 1 ano, ou a idade e ignorada."""
    idade = (idade or "").strip()
    if len(idade) != 3 or not idade.isdigit() or idade == "000":
        return None
    unidade, quanto = idade[0], int(idade[1:])
    if unidade in "01":
        return "neonatal_precoce"
    if unidade == "2":
        return "neonatal_precoce" if quanto <= 6 else "neonatal_tardio" if quanto <= 27 else "pos_neonatal"
    if unidade == "3":
        return "pos_neonatal"
    return None


def conta_obitos(linhas) -> dict:
    """{cod_ibge_6: {faixa: obitos}} dos menores de 1 ano (sem os fetais), por municipio de residencia."""
    total: dict = {}
    for x in linhas:
        if (x.get("TIPOBITO") or "").strip() == "1":
            continue
        faixa = faixa_de_idade(x.get("IDADE"))
        if faixa:
            mun = total.setdefault((x.get("CODMUNRES") or "").strip()[:6], dict.fromkeys(FAIXAS, 0))
            mun[faixa] += 1
    return total


def conta_nascidos(linhas) -> dict:
    total: dict = {}
    for x in linhas:
        cod = (x.get("CODMUNRES") or "").strip()[:6]
        total[cod] = total.get(cod, 0) + 1
    return total


def mortalidade(muns, ano: int, obitos: dict, nascidos: dict, situacao: str = "final") -> list[dict]:
    saida = []
    for m in muns:
        cod6 = m["cod_ibge_6"]
        nasc = nascidos.get(cod6)
        linha = {**{k: m[k] for k in CHAVE}, "ano": ano, "periodicidade": "anual", "situacao": situacao}
        if nasc is None:  # nenhum registro no ano: nao ha dado (nao e zero)
            linha.update({"obitos_menores_1ano": "", **{f"obitos_{f}": "" for f in FAIXAS}, "nascidos_vivos": ""})
        else:
            o = obitos.get(cod6, dict.fromkeys(FAIXAS, 0))
            linha.update({"obitos_menores_1ano": sum(o.values()), **{f"obitos_{f}": o[f] for f in FAIXAS},
                          "nascidos_vivos": nasc})
        saida.append(linha)
    return saida


def pessoal_rcl(linhas) -> list[dict]:
    """RGF, anexo 01, poder Executivo: os dois valores que formam o FIS02."""
    contas = {"DespesaComPessoalTotal": "despesa_total_pessoal",
              "ReceitaCorrenteLiquidaAjustada": "receita_corrente_liquida_ajustada"}
    por_periodo: dict = {}
    for x in linhas:
        nome = contas.get(x.get("cod_conta", ""))
        if nome and x.get("anexo") == "RGF-Anexo 01" and x.get("coluna") == "Valor":
            por_periodo.setdefault((int(x["exercicio"]), int(x["periodo"])), {})[nome] = x["valor"]
    return [{"cod_ibge_7": "", "cod_ibge_6": "", "uf_sigla": UF, "cod_uf": COD_UF, "ano": ano,
             "competencia": f"{ano}-{quad * 4:02d}", "periodicidade": "quadrimestral",
             **{n: v.get(n, "") for n in contas.values()}}
            for (ano, quad), v in sorted(por_periodo.items())]


# ---------- leitura pela API ----------


def _abre(caminho: str):
    return urllib.request.urlopen(API + caminho, timeout=300)


def arquivos(fonte: str) -> list[dict]:
    itens, apos = [], ""
    while True:
        with _abre(f"/api/v1/catalogo/arquivos?fonte={quote(fonte)}&limite=1000" + (f"&apos={quote(apos)}" if apos else "")) as r:
            pagina = json.load(r)
        itens += pagina["itens"]
        apos = pagina["proximo"]
        if not apos:
            return itens


def _leitor_dbc():
    """app/dbc.py do repositorio, ou uma copia ao lado deste arquivo (ao rodar fora dele)."""
    aqui = Path(__file__).resolve().parent
    for pasta in (aqui, aqui.parent / "app"):
        if (pasta / "dbc.py").exists():
            spec = importlib.util.spec_from_file_location("leitor_dbc", pasta / "dbc.py")
            modulo = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(modulo)
            return modulo
    raise SystemExit("Falta o dbc.py (copie app/dbc.py para junto deste arquivo)")


def ler(item: dict):
    """Baixa o arquivo bruto para saida/raw/ (intacto) e devolve as linhas (CSV ou .dbc)."""
    destino = SAIDA / "raw" / item["fonte"] / item["arquivo"]
    if not destino.exists() or destino.stat().st_size != item["bytes"]:
        destino.parent.mkdir(parents=True, exist_ok=True)
        with _abre(f"/api/v1/documents/{item['id']}/file") as r, open(destino, "wb") as f:
            while parte := r.read(1 << 20):
                f.write(parte)
    if destino.suffix.lower() == ".dbc":
        dbc = _leitor_dbc()
        yield from dbc.linhas_dbf(dbc.dbc_para_dbf(destino.read_bytes()))
        return
    with open(destino, encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def grava(nome: str, linhas: list[dict]) -> None:
    if not linhas:
        raise SystemExit(f"{nome}: nenhuma linha — confira a fonte")
    with open(SAIDA / nome, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(linhas[0]))
        w.writeheader()
        w.writerows(linhas)
    print(f"{nome}: {len(linhas)} linhas")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    csv.field_size_limit(10_000_000)
    SAIDA.mkdir(exist_ok=True)
    usados: dict = {}

    def ultimo(fonte):
        itens = arquivos(fonte)
        if not itens:
            raise SystemExit(f"Fonte {fonte} sem arquivo no servidor")
        item = itens[-1]  # do mais antigo para o mais novo
        usados[fonte] = [item]
        return ler(item)

    muns = municipios(ultimo("IBGE-MUNICIPIOS"))
    grava("municipio.csv", muns)
    pop = populacao(ultimo("IBGE-POP"))
    for fonte, tipo in (("IBGE-POP-2007", "contagem"), ("IBGE-CENSO-2010", "censo"), ("IBGE-CENSO-2022", "censo")):
        pop += populacao(ultimo(fonte), tipo)
    grava("populacao.csv", sorted(pop, key=lambda x: (x["cod_ibge_7"], x["ano"])))
    fiscais = ("SICONFI-RGF-Q1", "SICONFI-RGF-Q2", "SICONFI-RGF")
    grava("pessoal_rcl.csv", pessoal_rcl([x for f in fiscais for x in ultimo(f)]))

    finais = {f: {x["periodo"]: x for x in arquivos(f) if x["orgao"] == UF} for f in ("datasus_sim", "datasus_sinasc")}
    linhas, sem_municipio = [], {}
    for ano in ANOS:
        sim, sinasc = (finais[f].get(str(ano)) for f in ("datasus_sim", "datasus_sinasc"))
        if not sim or not sinasc:
            raise SystemExit(f"Falta SIM ou SINASC de {ano}")
        usados.setdefault("datasus_sim", []).append(sim)
        usados.setdefault("datasus_sinasc", []).append(sinasc)
        obitos, nascidos = conta_obitos(ler(sim)), conta_nascidos(ler(sinasc))
        linhas += mortalidade(muns, ano, obitos, nascidos)
        conhecidos = {m["cod_ibge_6"] for m in muns}
        fora = sum(sum(v.values()) for k, v in obitos.items() if k.startswith(COD_UF) and k not in conhecidos)
        if fora:
            sem_municipio[ano] = fora

    previas = {"SIM-PRELIM": arquivos("SIM-PRELIM"), "SINASC-PRELIM": arquivos("SINASC-PRELIM")}
    for ano in PRELIMINARES:
        sim, sinasc = (next((x for x in previas[f] if x["arquivo"].upper().startswith(f"{pre}{UF}{ano}")), None)
                       for f, pre in (("SIM-PRELIM", "DO"), ("SINASC-PRELIM", "DN")))
        if not sim or not sinasc:
            print(f"{ano}: sem arquivo preliminar no servidor")
            continue
        usados.setdefault("SIM-PRELIM", []).append(sim)
        usados.setdefault("SINASC-PRELIM", []).append(sinasc)
        linhas += mortalidade(muns, ano, conta_obitos(ler(sim)), conta_nascidos(ler(sinasc)), "preliminar")
    grava("mortalidade_infantil.csv", sorted(linhas, key=lambda x: (x["cod_ibge_7"], x["ano"])))

    def tabela(fontes, colunas, **extra):
        return {"fontes": [{"fonte": f, "arquivo": i["arquivo"], "sha256": i["sha256"],
                            "alterado_em": i["alterado_em"]} for f in fontes for i in usados[f]],
                "unidades": colunas, **extra}

    manifesto = {
        "gerado_em": datetime.now(timezone.utc).isoformat(), "modo_coleta": "api", "origem": API,
        "observacao": "Somente dados harmonizados; nenhuma taxa calculada. Celula vazia = sem dado.",
        "tabelas": {
            "municipio.csv": tabela(["IBGE-MUNICIPIOS"], {}),
            "populacao.csv": tabela(["IBGE-POP", "IBGE-POP-2007", "IBGE-CENSO-2010", "IBGE-CENSO-2022"],
                                    {"populacao": "pessoas"},
                                    atencao="A coluna 'tipo' diz se e estimativa, contagem ou censo. 2023 nao foi "
                                            "publicado pelo IBGE."),
            "pessoal_rcl.csv": tabela(list(fiscais), {"despesa_total_pessoal": "R$",
                                                        "receita_corrente_liquida_ajustada": "R$"},
                                      atencao="Cada linha soma os 12 meses ate o fim do quadrimestre: nao some "
                                              "as linhas. Nivel estadual, poder Executivo."),
            "mortalidade_infantil.csv": tabela(
                [f for f in ("datasus_sim", "datasus_sinasc", "SIM-PRELIM", "SINASC-PRELIM") if f in usados],
                {"obitos_*": "obitos", "nascidos_vivos": "nascidos vivos"},
                periodo=[ANOS.start, max(x["ano"] for x in linhas)],
                atencao="situacao='preliminar': dados ainda incompletos, sobretudo no ano corrente.",
                recorte="municipio de residencia; obitos fetais fora",
                obitos_sem_municipio_identificado=sem_municipio),
        },
    }
    (SAIDA / "manifest.json").write_text(json.dumps(manifesto, ensure_ascii=False, indent=2), encoding="utf-8")
    print("manifest.json gravado em", SAIDA)


if __name__ == "__main__":
    main()
