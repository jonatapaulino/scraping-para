"""Transformacoes do piloto silver. Sem banco e sem internet."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("gerar", Path(__file__).resolve().parent.parent / "silver" / "gerar.py")
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

falhas = 0


def check(cond, msg):
    global falhas
    print(("OK   " if cond else "FALHA"), msg)
    falhas += 0 if cond else 1


casos = {"030": "neonatal_precoce", "112": "neonatal_precoce", "206": "neonatal_precoce", "207": "neonatal_tardio",
         "227": "neonatal_tardio", "228": "pos_neonatal", "311": "pos_neonatal", "401": None, "000": None, "": None}
check(all(g.faixa_de_idade(k) == v for k, v in casos.items()), "faixas de idade do SIM")
muns = g.municipios([{"id": "1500107", "nome": "Abaetetuba"}, {"id": "1500131", "nome": "Abel Figueiredo"}])
check(muns[0]["cod_ibge_6"] == "150010" and muns[0]["cod_uf"] == "15", "chave territorial")
obitos = g.conta_obitos([{"IDADE": "206", "CODMUNRES": "150010", "TIPOBITO": "2"},
                         {"IDADE": "305", "CODMUNRES": "150010", "TIPOBITO": "2"},
                         {"IDADE": "206", "CODMUNRES": "150010", "TIPOBITO": "1"},
                         {"IDADE": "443", "CODMUNRES": "150010", "TIPOBITO": "2"}])
linhas = g.mortalidade(muns, 2020, obitos, g.conta_nascidos([{"CODMUNRES": "150010"}] * 3))
check(linhas[0]["obitos_menores_1ano"] == 2 and linhas[0]["nascidos_vivos"] == 3, "conta menores de 1 ano, sem fetais")
check(linhas[1]["nascidos_vivos"] == "" and linhas[1]["obitos_menores_1ano"] == "", "sem registro fica vazio, nao zero")
pop = g.populacao([{"D1C": "Município (Código)", "V": "Valor"},
                   {"D1C": "1500107", "D3C": "2020", "V": "100"}, {"D1C": "1500107", "D3C": "2021", "V": "..."}])
check([x["populacao"] for x in pop] == [100, ""], "simbolo do IBGE vira vazio")
check(g.populacao([{"D1C": "1500107", "D3C": "2022", "V": "5"}], "censo")[0]["tipo"] == "censo", "marca o censo")
check(g._leitor_dbc().dbc_para_dbf and linhas[0]["situacao"] == "final", "leitor de dbc e situacao")
rgf = [{"exercicio": "2025", "periodo": "3", "anexo": "RGF-Anexo 01", "coluna": c, "cod_conta": k, "valor": v}
       for k, c, v in (("DespesaComPessoalTotal", "Valor", "17"), ("DespesaComPessoalTotal", "% sobre a RCL Ajustada", "38"),
                       ("ReceitaCorrenteLiquidaAjustada", "Valor", "44"))]
r = g.pessoal_rcl(rgf)
check(len(r) == 1 and r[0]["despesa_total_pessoal"] == "17" and r[0]["receita_corrente_liquida_ajustada"] == "44"
      and r[0]["competencia"] == "2025-12", f"numerador e denominador separados ({r})")

print("falhas:", falhas)
raise SystemExit(1 if falhas else 0)
