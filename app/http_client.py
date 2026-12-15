import json
import logging
import re
import os
import random
import ssl
import threading
import time

import httpx

from app import config

log = logging.getLogger(__name__)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:127.0) Gecko/20100101 Firefox/127.0",
]

JS_APP_MARKERS = ('id="app"', 'id="root"', "__NEXT_DATA__", "ng-app", "data-reactroot")


def _proxy() -> str | None:
    return random.choice(config.PROXY_POOL) if config.PROXY_POOL else None


# ---- Perfil por site -------------------------------------------------------------------------
# Regras de UM site ficam numa tabela (host -> perfil), nao espalhadas pelo codigo. Chaves do perfil:
#   cadeia      certificado intermediario (.pem; nome dentro de app/certs ou caminho) para sites que servem
#               o certificado sem o intermediario. O HTTPS e o nome do site continuam verificados.
#   proxy       endereco de proxy so para este site
#   cabecalhos  cabecalhos extras (ex.: {"Referer": "..."})
#   ritmo_s     segundos minimos entre requisicoes a este site (educacao com servidores frageis)
# Os perfis embutidos abaixo valem sempre; o arquivo PERFIS_SITES (um JSON {host: perfil}) pode acrescentar
# ou trocar perfis SEM lancar versao nova. Um arquivo invalido e ignorado (o sistema segue com o padrao).
_CERTS = os.path.join(os.path.dirname(__file__), "certs")
PERFIS_PADRAO = {"download.inep.gov.br": {"cadeia": "rnp_icpedu_gr46_ov_tls_ca_2025.pem"},
                 "geoserver.funai.gov.br": {"cadeia": "sectigo_ov_r36.pem"}}
PERFIS_ARQUIVO = os.getenv("PERFIS_SITES", os.path.join(config.ARQUIVOS_DIR, ".perfis", "sites.json"))
_perfis_cache: dict = {"mtime": None, "dados": {}}
_ctx_cache: dict = {}
_ultimo_acesso: dict = {}
_trava_ritmo = threading.Lock()


def _valida_perfil(host: str, p: dict) -> dict:
    """So deixa passar chaves com o tipo certo; uma entrada ruim (ex.: "ritmo_s": "5s") e descartada
    com aviso, em vez de derrubar toda requisicao ao site."""
    ok = {}
    for chave in ("cadeia", "proxy"):
        if isinstance(p.get(chave), str) and p[chave].strip():
            ok[chave] = p[chave].strip()
        elif chave in p:
            log.warning("Perfil de %s: '%s' invalido, ignorado", host, chave)
    if isinstance(p.get("cabecalhos"), dict):
        ok["cabecalhos"] = {str(k): str(v) for k, v in p["cabecalhos"].items()}
    elif "cabecalhos" in p:
        log.warning("Perfil de %s: 'cabecalhos' invalido, ignorado", host)
    if "ritmo_s" in p:
        try:
            ritmo = float(p["ritmo_s"])
            if ritmo > 0:
                ok["ritmo_s"] = ritmo
        except (TypeError, ValueError):
            log.warning("Perfil de %s: 'ritmo_s' invalido, ignorado", host)
    return ok


def perfis() -> dict:
    """Perfis embutidos + os do arquivo (relido quando o arquivo muda)."""
    try:
        mtime = os.path.getmtime(PERFIS_ARQUIVO)
    except OSError:
        mtime = None
    if _perfis_cache["mtime"] != mtime or mtime is None and _perfis_cache["dados"]:
        extra = {}
        if mtime is not None:
            try:
                with open(PERFIS_ARQUIVO, encoding="utf-8") as f:
                    bruto = json.load(f)
                extra = {str(h).lower(): _valida_perfil(str(h), p) for h, p in bruto.items() if isinstance(p, dict)}
            except (OSError, ValueError, AttributeError):
                log.warning("Arquivo de perfis de sites invalido (%s): ignorado", PERFIS_ARQUIVO)
        _perfis_cache.update(mtime=mtime, dados=extra)
    return {**PERFIS_PADRAO, **_perfis_cache["dados"]}


def perfil_para(url: str) -> dict:
    return perfis().get(_host(url).split(":")[0], {})


def verify_para(url: str):
    """Contexto SSL para o host da URL (True = verificacao padrao do sistema)."""
    cadeia = perfil_para(url).get("cadeia")
    if not cadeia:
        return True
    pem = cadeia if os.path.isabs(cadeia) else os.path.join(_CERTS, cadeia)
    if pem not in _ctx_cache:
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(cafile=pem)
        # o intermediario fica na loja de confianca: aceita a cadeia que termina nele (ja conferido ate a raiz)
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        _ctx_cache[pem] = ctx
    return _ctx_cache[pem]


def _reserva_vez(host: str, ritmo: float) -> float:
    """Reserva o proximo horario livre do site e devolve quanto esperar. O horario fica num arquivo
    com trava, para os varios processos do trabalhador dividirem UM ritmo (e nao um cada)."""
    agora = time.time()
    try:
        import fcntl

        os.makedirs(os.path.dirname(PERFIS_ARQUIVO), exist_ok=True)
        seguro = "".join(c if c.isalnum() or c in ".-" else "_" for c in host)
        with open(os.path.join(os.path.dirname(PERFIS_ARQUIVO), f"ritmo-{seguro}"), "a+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                f.seek(0)
                texto = f.read().strip()
                vez = max(agora, float(texto) if texto else 0.0)
                f.seek(0)
                f.truncate()
                f.write(repr(vez + ritmo))
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
        return vez - agora
    except (ImportError, OSError, ValueError):
        with _trava_ritmo:  # sem trava de arquivo (ex.: Windows): vale so dentro do processo
            vez = max(agora, _ultimo_acesso.get(host, 0.0))
            _ultimo_acesso[host] = vez + ritmo
        return vez - agora


def respeitar_ritmo(url: str) -> None:
    """Espera o necessario para nao passar do ritmo (ritmo_s) do perfil do site; sem perfil, nao espera.
    A espera acontece FORA de qualquer trava: um site lento nao segura os outros."""
    ritmo = perfil_para(url).get("ritmo_s")
    if not ritmo:
        return
    espera = _reserva_vez(_host(url), float(ritmo))
    if espera > 0:
        time.sleep(espera)


def _hook_perfil(request) -> None:
    """Roda em TODA requisicao de TODO cliente: cabecalhos extras e ritmo do site, mesmo onde o endereco
    nao foi passado a new_client (o proxy e o certificado, que sao do cliente, ainda pedem o endereco)."""
    url = str(request.url)
    for chave, valor in (perfil_para(url).get("cabecalhos") or {}).items():
        request.headers[chave] = valor
    respeitar_ritmo(url)


def new_client(url: str | None = None, **kwargs) -> httpx.Client:
    """Cliente HTTP. Com `url`, aplica o perfil do site (certificado, proxy, cabecalhos)."""
    kwargs.setdefault("timeout", config.HTTP_TIMEOUT_SECONDS)
    cabecalhos = {"User-Agent": random.choice(USER_AGENTS)}
    proxy = _proxy()
    if url:
        perfil = perfil_para(url)
        if "verify" not in kwargs:
            kwargs["verify"] = verify_para(url)
        proxy = perfil.get("proxy") or proxy
        cabecalhos.update(perfil.get("cabecalhos") or {})
    cabecalhos.update(kwargs.pop("headers", None) or {})
    hooks = dict(kwargs.pop("event_hooks", None) or {})
    hooks["request"] = [_hook_perfil, *hooks.get("request", [])]
    return httpx.Client(proxy=proxy, follow_redirects=True, headers=cabecalhos, event_hooks=hooks, **kwargs)


# hosts que nao conectam em http:// mas respondem em https:// (ex.: saude.pa.gov.br):
# depois da primeira vez, vai direto para https e nao espera o timeout a cada pagina.
HOSTS_SO_HTTPS: set[str] = set()


def _host(url: str) -> str:
    return url.split("//", 1)[-1].split("/", 1)[0].lower()


def prefere_https(url: str) -> str:
    if url.startswith("http://") and _host(url) in HOSTS_SO_HTTPS:
        return "https://" + url[len("http://"):]
    return url


def get_com_https(client: httpx.Client, url: str) -> httpx.Response:
    """GET que, se o http:// nao conecta, tenta o mesmo endereco em https://."""
    url = prefere_https(url)
    try:
        return client.get(url)
    except (httpx.ConnectTimeout, httpx.ConnectError):
        if not url.startswith("http://"):
            raise
        resp = client.get("https://" + url[len("http://"):])
        HOSTS_SO_HTTPS.add(_host(url))
        log.info("%s nao conectou em http — passou a usar https", _host(url))
        return resp


def fetch_html(url: str, force_render: bool = False) -> str:
    """Baixa o HTML. Se force_render ou a pagina parecer SPA sem links, renderiza via Browserless."""
    if not force_render:
        with new_client() as c:
            resp = get_com_https(c, url)
            resp.raise_for_status()
            html = resp.text
        if config.RENDER_FALLBACK and "<a " not in html and any(m in html for m in JS_APP_MARKERS):
            log.info("Pagina parece SPA — rerenderizando via Browserless: %s", url)
            return render(url)
        return html
    return render(url)


def _esconde_token(registro: logging.LogRecord) -> bool:
    """O httpx registra cada pedido com o endereco inteiro, inclusive o ?token= do Browserless."""
    texto = registro.getMessage()
    if "token=" in texto:
        registro.msg, registro.args = re.sub(r"token=[^&\s\"']+", "token=***", texto), ()
    return True


logging.getLogger("httpx").addFilter(_esconde_token)


def checa_navegador(resp: httpx.Response) -> None:
    """raise_for_status para o Browserless: o erro padrao do httpx traz o endereco com o ?token=, que iria
    parar na tela e nos registros."""
    if resp.is_success:
        return
    codigo = resp.status_code
    limpo = httpx.Request("POST", str(resp.request.url.copy_with(query=None)))
    raise httpx.HTTPStatusError(f"O navegador do servidor respondeu HTTP {codigo}", request=limpo, response=resp)


def render(url: str) -> str:
    """Consome o Browserless (headless Chrome) para renderizar a pagina."""
    endpoint = f"{config.BROWSERLESS_URL}/content?token={config.BROWSERLESS_TOKEN}"
    with new_client(timeout=config.HTTP_TIMEOUT_SECONDS * 3) as c:
        resp = c.post(
            endpoint,
            json={"url": url, "gotoOptions": {"waitUntil": "networkidle2"}},
        )
        checa_navegador(resp)
        return resp.text
