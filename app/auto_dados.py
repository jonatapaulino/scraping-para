"""Atualizacao automatica dos dados abertos, configurada pelo painel.

Em vez de variaveis de ambiente (que exigem mexer no servidor), a pessoa marca no
painel QUAIS dados atualizar, com que frequencia e a que horas. A configuracao
fica num arquivo ao lado dos arquivos baixados.

Cada disparo poe os dados marcados na FILA de coletas (uma por vez, em ordem),
pedindo o periodo que pode ter mudado: o mes anterior + o atual (dados mensais),
o ano corrente (dados anuais) ou um novo retrato (inventarios).
"""
import json
import os
from datetime import datetime, timedelta, timezone

from app import config

CAMINHO = os.getenv("AUTO_DADOS_CONFIG", os.path.join(config.ARQUIVOS_DIR, ".auto", "dados.json"))
BRT = timezone(timedelta(hours=-3))
FREQUENCIAS = ("diaria", "semanal", "mensal")  # semanal = segunda-feira; mensal = dia 1

PADRAO = {"ativa": False, "datasets": [], "frequencia": "mensal", "hora": "03:00", "ultima_execucao": None}


def carregar() -> dict:
    try:
        with open(CAMINHO, encoding="utf-8") as f:
            dados = json.load(f)
    except (OSError, ValueError):
        dados = {}
    return {**PADRAO, **{k: v for k, v in dados.items() if k in PADRAO}}


def _grava(cfg: dict) -> None:
    os.makedirs(os.path.dirname(CAMINHO), exist_ok=True)
    tmp = CAMINHO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    os.replace(tmp, CAMINHO)


def salvar(dados: dict, slugs_validos) -> dict:
    cfg = carregar()
    if "datasets" in dados:
        escolhidos = [d for d in dict.fromkeys(dados["datasets"] or [])]
        invalidos = [d for d in escolhidos if d not in slugs_validos]
        if invalidos:
            raise ValueError("Dado desconhecido: " + ", ".join(invalidos))
        cfg["datasets"] = escolhidos
    if dados.get("frequencia"):
        if dados["frequencia"] not in FREQUENCIAS:
            raise ValueError("Frequência inválida")
        cfg["frequencia"] = dados["frequencia"]
    if dados.get("hora"):
        try:
            h, m = dados["hora"].split(":")
            assert 0 <= int(h) <= 23 and 0 <= int(m) <= 59
        except (ValueError, AssertionError):
            raise ValueError("Hora inválida (use HH:MM)")
        cfg["hora"] = f"{int(h):02d}:{int(m):02d}"
    if "ativa" in dados:
        cfg["ativa"] = bool(dados["ativa"])
    if cfg["ativa"] and not cfg["datasets"]:
        raise ValueError("Marque pelo menos um dado para atualizar")
    # ligar (ou mudar a agenda) vale a partir do proximo horario, nao retroativo
    cfg["ultima_execucao"] = datetime.now(BRT).isoformat()
    _grava(cfg)
    return cfg


def marcar_execucao(agora: datetime) -> None:
    cfg = carregar()
    cfg["ultima_execucao"] = agora.astimezone(BRT).isoformat()
    _grava(cfg)


def vence(cfg: dict, agora: datetime) -> bool:
    """True se ja passou o horario de hoje, o dia combina com a frequencia e ainda nao rodou neste horario."""
    if not cfg["ativa"] or not cfg["datasets"]:
        return False
    local = agora.astimezone(BRT)
    if cfg["frequencia"] == "semanal" and local.weekday() != 0:
        return False
    if cfg["frequencia"] == "mensal" and local.day != 1:
        return False
    h, m = (int(x) for x in cfg["hora"].split(":"))
    slot = local.replace(hour=h, minute=m, second=0, microsecond=0)
    if local < slot:
        return False
    ultima = cfg.get("ultima_execucao")
    return not ultima or datetime.fromisoformat(ultima) < slot


def periodo(granularidade: str, agora: datetime) -> tuple[int, int, int, int]:
    """(ano_ini, mes_ini, ano_fim, mes_fim) que vale reconferir."""
    local = agora.astimezone(BRT)
    ano, mes = local.year, local.month
    if granularidade == "mes":
        ant = (ano, mes - 1) if mes > 1 else (ano - 1, 12)
        return ant[0], ant[1], ano, mes
    if granularidade in ("ano", "range"):
        return ano, 1, ano, mes
    return ano, mes, ano, mes
