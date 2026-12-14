# Como ler os dados do coletor (RAG, indicadores)

A API responde no mesmo endereço do painel (rede do servidor ou túnel SSH). **Ela não tem senha**: não a
exponha fora da rede.

## O que existe
`GET /api/v1/catalogo` — uma linha por fonte: `fonte`, `nome`, `arquivos`, `bytes`, `alterado_em`, `colunas`
(do arquivo mais recente) e `colunas_pessoais` (aviso pelo nome da coluna; confira).

## Os arquivos
`GET /api/v1/catalogo/arquivos?fonte=datasus_sih&desde=2026-12-01T00:00:00Z&limite=200`

- Vêm do mais antigo para o mais novo pela data da última mudança de conteúdo (`alterado_em`).
- Enquanto `proximo` vier preenchido, chame de novo com `apos=<proximo>`.
- Cada item traz `url` para baixar o arquivo, `periodo`, `orgao`, `bytes`, `sha256` (pode vir vazio) e `colunas`.

## Rotina sugerida
1. Guarde o maior `alterado_em` que já processou.
2. Na próxima vez, peça `desde=<esse valor>` e siga o `proximo`.
3. Substitua o arquivo pelo `id`: o mesmo `id` volta quando o conteúdo é refeito.

## Limites
- Arquivos apagados ou descartados não são avisados.
- Os espelhos do IBGE e do INEP (pastas de microdados) aparecem no resumo, mas não na lista de arquivos.
- Registros antigos não têm a data da mudança: usam a data do download.
