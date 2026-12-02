"""Arquivos do Drive citados no JavaScript de sites SPA (sem rede)."""
from app import spa_js

ID1 = "1NJ-IPCxovdn8hmiWeHNRkt8-02rjFP_m"
ID2 = "1w5e4g5x0BN95ykYq4YiQ3jQllu9YLi8j"
ID3 = "1GHsR6GsWXf2HX0BYHGlHBVkV2ns9SEit"

JS_INDEX = (
    "x=[{docs:[{label:`Edital nº 01/2025 – Abertura`,href:`https://drive.google.com/file/d/" + ID1 + "/view?usp=x`},"
    "{label:`Notice 01`,href:`https://drive.google.com/file/d/" + ID2 + "/view`}]}];"
    "import(`./contratos-AbC123.js`)"
)
JS_CONTRATOS = "y=`https://drive.google.com/file/d/" + ID3 + "/view`"
HTML = '<html><body><div id="root"></div><script src="/assets/index-1.js"></script></body></html>'

achados = spa_js.links_drive_em_js(JS_INDEX)
assert set(achados) == {ID1, ID2}, achados
assert achados[ID1].startswith("Edital nº 01/2025"), achados
assert spa_js.links_drive_em_js(JS_CONTRATOS) == {ID3: ""}

url = spa_js.url_download(ID1, "Edital nº 01/2025 – Abertura")
assert f"id={ID1}" in url and url.endswith(".pdf") and "nome=" in url, url
assert "2025" in url

dados = {"https://x.pa.gov.br/assets/index-1.js": JS_INDEX, "https://x.pa.gov.br/assets/contratos-AbC123.js": JS_CONTRATOS}
spa_js._baixa_js = lambda u: dados[u]
docs = spa_js.documentos_do_drive("https://x.pa.gov.br/editais", HTML)
assert len(docs) == 3, docs  # segue o chunk citado no index
assert any(ID3 in d for d in docs)
assert spa_js.documentos_do_drive("https://x.pa.gov.br/", "<a href='https://drive.google.com/file/d/" + ID1 + "/view'>") == []
assert spa_js.documentos_do_drive("https://x.pa.gov.br/", "<html>sem script</html>") == []
print("ok")
