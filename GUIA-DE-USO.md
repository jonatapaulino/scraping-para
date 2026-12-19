# Guia de uso

Tudo é feito pelo painel: **http://localhost:8000/ui**. O sistema roda no servidor, 24 horas por dia, mesmo com o seu computador desligado.

## Abrir o painel
1. Na pasta do projeto, dê dois cliques em **`abrir-painel-servidor.bat`**.
2. Abre uma janela preta: **deixe-a aberta**. Ela é a ponte até o servidor. Em alguns segundos o navegador abre:
   - **Painel:** http://localhost:8000/ui
   - **Arquivos guardados** (só leitura: tamanho das pastas, espaço livre, abrir e baixar): http://localhost:8001
3. Para sair, feche a janela preta. As coletas continuam no servidor.

Se uma aba mostrar "recusou a se conectar", espere uns segundos e aperte F5. Depois de uma atualização do sistema, aperte **Ctrl+F5** para o navegador não mostrar a tela antiga.

> O painel só aceita acesso por `localhost` (ou pelo IP do servidor). Quem tentar por outro nome recebe "403". Um script que chame o servidor por um nome interno (por exemplo `http://api:8000`) precisa de `PAINEL_HOSTS=api` no `.env`.

Mudanças no código ou no `.env` do servidor: peça ao administrador (ele faz `git pull` e reconstrói os contêineres).

## As telas (menu à esquerda)
| Tela | Para que serve |
|---|---|
| **Início** | Visão geral: de onde os dados vêm, por onde passam e onde ficam |
| **Painel** | O que está rodando, o que já foi guardado e o que falhou |
| **Coletar** | Dispara uma coleta, põe na fila ou cadastra uma fonte nova |
| **Agendamentos** | O que o sistema atualiza sozinho, e a que horas |
| **Fontes** | Lista de portais, coletas e APIs cadastrados, com a agenda de cada um |
| **Documentos** | Cada arquivo guardado, com filtros, arquivos brutos (DATASUS) e catálogo |
| **Relatórios** | O que foi baixado e o que não foi, por dado e por órgão |
| **Saúde** | Teste semanal das fontes (o número vermelho é quantas estão com problema) |
| **Envios e avisos** | Aviso por e-mail de arquivos novos e envio opcional ao Google Drive |

No canto superior direito: **atualizar sozinho (5s)** renova os números a cada 5 segundos, e os três botões escolhem a aparência (automática, clara, escura).

## Qual caminho usar?
| O site... | Use |
|---|---|
| tem links de **PDFs** | **Fontes → Adicionar portal** (seção 1) |
| é uma **API (JSON)**, uma **tabela**, um **arquivo de dados** (CSV, planilha, zip) ou uma **pasta de arquivos** | **Coletar → Fonte de dados — qualquer site** (seção 2) |
| é o **Portal da Transparência** do Pará (folha, despesas, diárias…), DATASUS, IBGE ou INEP | **Coletar → Dados abertos — transparência** (seção 3) |
| **recusa o sistema** (login, CAPTCHA, bloqueio) | baixar à mão e **enviar o arquivo** (seção 4) |

## 1. Site com lista de PDFs (portal)
Tela **Fontes**, bloco **Adicionar portal**:

| Campo | O que colocar |
|---|---|
| **Sigla** | nome curto da fonte (vira a pasta dos arquivos) |
| **URL do portal** | a página onde estão os links dos PDFs |
| **Profundidade** | quantos cliques o robô anda a partir da URL até achar os PDFs. `0` = só aquela página, `1` = ela e as páginas que ela linka, `2` = mais um nível (quanto maior, mais lento) |
| **PDFs a baixar** | **vazio** = só financeiros (edital, contrato, convênio…) · `*` = **todos** · ou uma regex, ex.: `remunera\|inativ` |

Clique em **Adicionar**. Para rodar, use **Coletar → Iniciar raspagem**.

> **Terminou com 0 PDFs?** Quase sempre é o filtro: coloque `*` em *PDFs a baixar* (✎ na tabela) e rode de novo.

## 2. Site com API, tabela ou arquivo de dados
Tela **Coletar**, bloco **Fonte de dados — qualquer site**:
1. **Caminho mais fácil:** em **Base pronta**, escolha uma das bases já conferidas (IBAMA, INCRA, SICAR, SIOPE, IPS, vacinação…). O formulário se preenche sozinho. **Escolher não coleta nada** até você salvar.
2. **Ou:** cole o **Endereço (URL)** e clique em **Descobrir**: o sistema olha o link e sugere como coletar.
3. Dê um nome curto em **Sigla**. Escolha o **Tipo de leitura**: *API / JSON*, *CSV simples*, *Página com tabela*, *Arquivo de dados (CSV, planilha, zip)*, *Lista de arquivos*, *Guardar o arquivo como está* ou *Pasta / página com arquivos*.
4. Se o site tem várias páginas, use `{page}` na URL (`https://site/api?pagina={page}`) e defina **Páginas**. Para sites que contam por posição, use `{offset}` e **Por página**.
5. Clique em **Testar**: mostra as colunas e uma amostra, **sem gravar nada**.
6. **Salvar fonte** (com *coletar agora* se quiser rodar já). Sai um CSV (ou o arquivo como veio).

Em **avançado** ficam variáveis, filtro, pedido por POST e cabeçalhos (`Authorization: Bearer …`). Se a tabela só aparece com JavaScript, marque *página com JavaScript*.
**Não funciona** com login, formulário com campos ou CAPTCHA.

## 3. Dados abertos (Transparência, DATASUS, IBGE, INEP)
Tela **Coletar**, bloco **Dados abertos — transparência**: escolha o **Dataset**, o período (**De** / **Até**) e os órgãos (*todos os órgãos* ou *ou selecione órgãos específicos*) e clique em **Coletar**. Gera um CSV por mês e órgão. Marque **recoletar** só se quiser baixar de novo o que já existe. Uma janela de confirmação mostra o que vai ser pedido (e, quando dá, o tamanho estimado e se cabe no disco).

### Fila automática (várias coletas, uma de cada vez)
Em vez de **Coletar**, clique em **Pôr na fila (uma por vez)**. A fila roda **sozinha, uma coleta de cada vez, na ordem**, de dia ou de noite.
- **Tudo de um período:** dataset *— todos os datasets —*, de `2019-01` até `2025-12`, *todos os órgãos* → **Pôr na fila**. Vira um item por dataset.
- O Diário Oficial não entra em "todos": escolha *Diário Oficial (IOEPA)* e ponha na fila separado.
- A lista mostra **Na fila → Rodando → Concluída/Falhou**. **limpar terminadas** e **esvaziar fila** estão ao lado.
- Para parar a que está rodando, use **cancelar** em "Progresso das tarefas": a fila segue para a próxima.
- Uma coleta que falhou **não trava** a fila. Para repetir o que falhou, ponha o mesmo dataset na fila outra vez (sem *recoletar*): o que já deu certo é pulado.
- Se o servidor reiniciar no meio, a fila continua de onde parou.

Órgão que não publicou nada no período aparece como **Sem dados** (cinza): não é erro.

### Coletas grandes
Microdados (Censo, PNAD, vacinação…) levam horas. Cada tarefa tem um tempo máximo (cerca de 3h50) e, se passar dele, **continua sozinha numa nova tarefa**. Se o espaço livre do servidor ficar abaixo do limite (500 GB), o sistema pausa as coletas por conta própria.

## 4. Quando o site recusa o sistema
O sistema **não contorna** CAPTCHA, login nem bloqueios. Baixe o arquivo à mão no seu navegador e, em **Coletar → 📤 Enviar um arquivo baixado à mão**, informe a sigla e escolha o arquivo. Ele entra na lista como os coletados. Enviar de novo com o mesmo nome substitui o antigo.

## 5. Raspar as fontes cadastradas
Tela **Coletar**, bloco **Iniciar raspagem**: clique em **Escolher as fontes** (a lista fica recolhida e mostra quantas estão marcadas), marque as que devem rodar agora (portais, coletas e Diário Oficial) e clique em **Iniciar tarefa**. *Profundidade* muda quantos cliques o robô anda; *forçar raspagem completa* refaz tudo.

## 6. Atualizar sozinho (agendamentos)
**Dados abertos** (tela **Agendamentos**):
1. Escolha a **Frequência padrão** e a hora (horário de Belém; o padrão é 03:00).
2. Marque os dados que devem se atualizar. Cada um pode ter a sua: **todo dia**, **segunda** ou **dia 1**. **aplicar sugestão** marca "todo dia" nos dados que mudam no dia a dia (despesas, empenhos, diárias, pagamentos).
3. Ligue **Atualizar sozinho** e clique em **Salvar**.

Cada atualização entra na fila, confere o mês anterior e o atual e pula o que já foi baixado. A faixa verde no alto mostra quantos dados estão ativos e a **última execução**.

**Fontes cadastradas** (tela **Fontes**): marque a caixa **⏰ Agenda diária** da fonte e escolha o horário. **Nada roda sozinho sem essa caixa.** Roda todo dia nesse horário; se você marcar depois do horário de hoje, começa só amanhã. Vale para portal, coleta e Diário Oficial (baixa só as edições novas do ano corrente).

## 7. A tabela Fontes
| Coluna | O que é |
|---|---|
| **Tipo** | **Portal** (baixa PDFs) · **Coleta** (API/tabela → CSV) · **Diário** (IOEPA) · **API** (Transparência) · **Envio** (arquivo enviado à mão) |
| **Profundidade** / **PDFs** | só valem para Portal; ✎ edita |
| **Agenda diária** | caixa + horário |
| **Situação** | **Ativa** ou **Inativa** (fonte inativa não roda nem na agenda) |
| **Ações** | *desativar/reativar* · *excluir* remove a fonte e o histórico (os arquivos baixados **não** são apagados). Fontes de Coleta: ✎ config abre o formulário para editar |

## 8. Acompanhar e controlar
- **Painel → Progresso das tarefas:** barra de cada tarefa. **cancelar** interrompe (o que já baixou fica); **×** tira da lista.
- **Painel → Tarefas recentes:** **⬇ zip** baixa tudo da tarefa (o download começa na hora, enquanto o zip é montado). Se aparecer "Já há downloads em .zip em andamento", espere uns minutos.
- **Painel → Falhas → ver e resolver:** mostra o motivo de cada uma. **Tentar de novo o que dá** refaz o que pode dar certo; **Descartar links quebrados** tira da lista o que não tem jeito.
- **Documentos:** filtre por secretaria ou situação; o nome abre o arquivo, a seta baixa. Mais abaixo: **Arquivos brutos (DATASUS)** (o original, intocado) e **Catálogo e exportação** (tudo o que está guardado, por fonte).
- **Relatórios:** o que foi baixado e o que não foi, por dado e por órgão.
- **Saúde:** o sistema testa todas as fontes uma vez por semana (o site responde, a lista de períodos vem, os links não estão quebrados). **↻ Testar agora** testa na hora (leva alguns minutos). Um problema vira uma ocorrência e, se o e-mail estiver configurado, um aviso.

## 9. Envios e avisos
Tela **Envios e avisos**:
- **Aviso por e-mail de arquivos novos:** informe os e-mails que recebem o aviso e a conta que envia (servidor, porta, usuário, senha); **Enviar e-mail de teste** confere. Chega um e-mail por coleta, com a lista e o link de cada arquivo (só do que chegar depois de ativar). Senha vazia mantém a atual.
- **Enviar para o Google Drive** (opcional): **uma vez**, abra *Conectar conta Google* e siga os passos (rclone no computador, `.\rclone.exe authorize "drive"`, entrar com a conta, colar o código). Depois, cole o **link da pasta** do Drive, escolha o que enviar e clique em **Enviar para o Drive**. Roda no servidor (pode fechar o painel) e só envia o que ainda não está lá. Se aparecer "a autorização do Google expirou", conecte de novo.

> **Cuidado com dados pessoais.** Algumas bases (IBAMA com nome e CPF/CNPJ, microdados, Bolsa Família bruto) devem ficar **só no servidor**. Ao enviar ao Drive, escolha **só a pasta** de um órgão e nunca "todos os arquivos".

## Onde ficam os arquivos
No servidor, em pastas por fonte e por ano (`<fonte>/<ano>/…`). É a **única cópia**: a pasta de arquivos não vai para o GitHub, então **faça backup** (ou envie ao Drive) se forem importantes. O navegador de pastas está em http://localhost:8001 (só leitura). A conexão com o Google e a senha do e-mail ficam no volume `segredos-data`, fora da pasta de arquivos.

## Problemas comuns
| Sintoma | O que fazer |
|---|---|
| Painel não abre | A janela preta do `abrir-painel-servidor.bat` está aberta? Espere uns segundos e aperte F5 |
| Tela antiga depois de atualizar | **Ctrl+F5** |
| Tarefa com 0 PDFs | filtro de PDFs → `*` (seção 1) |
| **Testar** deu erro | leia a mensagem: costuma ser URL errada, "não é JSON" (use *tabela*) ou caminho inexistente |
| Tarefa travada | **cancelar** e rodar de novo |
| Falhas na lista | **Painel → Falhas → ver e resolver** (seção 8). Itens **Sem dados** não são falha |
| Fonte com problema em **Saúde** | **↻ Testar agora** para ver a situação atual; se continuar, confira se o site mudou de endereço |
| "Endereço interno bloqueado por segurança" | a URL (ou um redirecionamento) aponta para dentro da rede do sistema; por segurança isso não é permitido. Se for um portal interno que **deve** ser coletado, um técnico libera em `DESTINOS_PERMITIDOS` no `.env` |
| "atenção: parou no limite de N página(s)" | o site pode ter mais páginas: aumente **Páginas** na fonte e rode de novo |
| "arquivo maior que o limite…" / "passou de … MB" | o arquivo ou a página passou do teto (`ARQUIVO_MAX_BYTES`, padrão 20 GiB, ou `RESPOSTA_MAX_BYTES`, 100 MB, no `.env`) |
| "Filtro lento demais" ao salvar o filtro de PDFs | a expressão tem repetição aninhada, como `(a+)+`; simplifique (ex.: `remunera\|inativ`) |
| Mudou o site e parou de achar PDFs | aumente a **profundidade** ou ajuste o **filtro** |

## Quando ainda precisa de ajuda técnica
Só nestes casos (não dá para resolver pelo painel):
- site com **login, formulário ou CAPTCHA**;
- API que exige um fluxo próprio (vários passos): vira código novo;
- ajustes globais no `.env` (proxy, e-mail, limites, `PAINEL_HOSTS`): exige reiniciar;
- **mudar o código** do sistema: siga o `FLUXO-DE-MUDANCA.md`.

## Abrir em outro aparelho (celular, outro PC)
Por segurança o painel só abre neste computador, pelo túnel do `abrir-painel-servidor.bat`. O painel **não tem senha**: não o exponha em rede pública (café, hotel). O banco e o armazenamento continuam fechados.
