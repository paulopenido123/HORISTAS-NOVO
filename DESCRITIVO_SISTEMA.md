# Lifemax "Reserva de Horas" — Descritivo completo do sistema

> **Para quem vai ler (outro Claude):** este documento descreve, de ponta a ponta, um sistema Flask
> independente que será **migrado/adaptado para dentro de um sistema-mãe** (o projeto Flask do
> Lifemax/Lifedoctor — `lifemax-assistant`). O dono é **Paulo Penido** (não técnico; comunicação e
> código em **português do Brasil**). Leia tudo antes de mexer. Onde digo **[CONFIRMAR NO MÃE]** é um
> ponto que só dá pra decidir olhando o código/banco do sistema-mãe.
>
> Versão descrita: `lifemax_v32` (19–20/10/2026). Fonte da verdade = o código; os comentários do código
> (em português) trazem a história de cada decisão, com data e "pedido do Paulo".

---

## 1. O que o sistema faz (visão de negócio)

A **Lifemax/Biomax** é um coworking médico (~62 consultórios, em andares). Médicos **alugam consultório por
hora** sem contrato fixo. Fluxo de negócio:

1. O médico se cadastra sozinho (telefone + senha), aceita o **contrato digital** e completa o cadastro.
2. **Compra horas** em pacotes fechados (6h/12h/24h/48h) pagando por **PIX ou cartão (Asaas)**. O dinheiro vira
   **saldo** na carteira dele (`saldo_creditos`, em R$), exibido sempre em **horas**.
3. **Reserva consultórios** numa grade (dia × consultório × horário), debitando o saldo.
4. Cancela com **reembolso das horas** se faltar ≥ 12h para o início; com menos de 12h cancela **sem reembolso**.
5. Associa **pacientes** às reservas (agenda do médico) e pode mandar e-mail de confirmação ao paciente.
6. O **admin** (Paulo/equipe) cadastra consultórios e fotos, gera a **Matriz** (período em que a grade está aberta e
   horários reservados pelo admin), ajusta saldos, vê relatórios, emite NF (stub), envia e-mails em lote.

**Todo médico é "avulso".** Os conceitos antigos "fixo" e "horista" (e as telas Agenda Fixos / Agenda Horistas) foram
**removidos** em 30/09/2026. A coluna `medicos.tipo_vinculo` ainda existe e vale sempre `'avulso'`.

**IA foi removida** em 19/10/2026 (carteira de IA, compra de uso de IA, controle de IA, transferência entre carteiras,
chaves Anthropic/OpenAI/Gemini). Restam colunas/tabelas de IA no banco **sem uso** (ver §12). O sistema-mãe é quem tem a
IA/Dora.

---

## 2. Stack e execução

| Item | Detalhe |
|---|---|
| Linguagem/Framework | Python 3.11, **Flask 3.0.3** (application factory em `app/__init__.py`, `create_app()`) |
| Servidor | `gunicorn` (produção, Render), `run.py` usa `socketio.run(...)` localmente |
| Banco | **PostgreSQL (Neon)** via `psycopg2-binary`, **sem ORM**. Camada `app/services/pg_query.py` emula a API encadeada do Supabase (`get_client().table("x").select().eq().execute().data`) — **o código inteiro foi escrito nesse estilo Supabase** |
| Storage | Fotos de consultórios no **Neon Object Storage (S3-compatível)** via `boto3` (`neon_storage.py`) |
| Pagamento | **Asaas** (PIX + cartão) via `requests` (`asaas_client.py`) + webhook |
| E-mail | SMTP (Gmail com senha de app etc.) via `email_service.py` |
| WhatsApp | `whatsapp_client.py` (Meta Cloud API) — usado só para avisos a admins/médico (boas-vindas, saldo baixo) |
| Agenda Google | `google_calendar_service.py` (opcional; ver §11) |
| Segurança web | `flask-wtf` (CSRF), `flask-limiter` (rate limit em memória), cookies HttpOnly/SameSite=Lax, sessão permanente 8h |
| Front | **Jinja2 server-side**, CSS e JS **inline** em cada template, `fetch()` para APIs JSON. Sem framework JS. PWA mínimo (`static/manifest.json`, `service-worker.js`) |
| PDF | `reportlab` (contrato em PDF) — *voltou ao requirements.txt na v32; havia sido removido por engano* |
| Timezone | Brasília fixo (`utcnow() - 3h`); não guarda fuso por médico |

`requirements.txt`: flask, requests, python-dotenv, psycopg2-binary, boto3, gunicorn, flask-socketio, google-auth(+oauthlib,
api-client), flask-limiter, flask-wtf, tzdata, reportlab.

`flask-socketio` está registrado mas **não há nenhum evento/handler** (resquício; pode ser descartado na adaptação).

`painel.py` (Tkinter) é um painel gráfico para o Paulo configurar `.env`/instalar/rodar **localmente no Windows** — **não faz
parte do sistema web**; ignorar na migração. `scripts_migracao/` tem importação de horistas históricos do sistema maior (uso
único); ignorar.

---

## 3. Estrutura de pastas

```
run.py                         # entrypoint (socketio.run)
painel.py                      # GUI Tkinter local (ignorar)
requirements.txt  .env.example
app/
  __init__.py                  # create_app: config, blueprints, CSRF, /, /consultorios, /health
  config.py  extensions.py     # Config (env vars) | socketio, limiter, csrf
  routes/
    auth.py                    # /primeiro-acesso /login /logout /esqueci-senha /redefinir-senha /confirmar-email/<t>
    turnos.py                  # /turnos + /api/turnos/* (grade de reserva do médico)
    medico_painel.py           # /painel, /painel/agenda, /painel/dados-pessoais, /painel/pacientes, /api/creditos/*, /api/pacientes*, /api/reservas/*, /api/perfil/*
    admin.py                   # /admin/* (dashboard, clientes, consultórios, fotos, horas, matriz, relatórios, NF)
    termos.py                  # /termos (aceite do contrato), /contrato/baixar (PDF)
    api_dora.py                # /api/dora/* (API p/ o WhatsApp "Dora", chave X-API-Key)
    webhooks_asaas.py          # POST /webhooks/asaas
  services/
    supabase_client.py         # "db": consultórios, reservas, médicos, grade, fotos, aceite de termo... (nome histórico; usa PgClient)
    pg_query.py                # emulador PostgREST→SQL (QueryBuilder)
    reserva_service.py         # **núcleo**: reservar_turno, reservar_por_hora, cancelar, pacientes da reserva, pós-reserva
    creditos_service.py        # **núcleo**: preços/pacotes, saldo, registrar_transacao, pagamentos, estatísticas
    template_service.py        # grade de horários, bloqueios (Semana Padrão), data_tem_matriz_gerada
    asaas_client.py  nfe_service.py  email_service.py  whatsapp_client.py  google_calendar_service.py
    neon_storage.py  pacientes_service.py  secretarias_service.py  modulos_service.py
    recuperacao_senha_service.py  auth_service.py  termo_service.py  contrato_service.py  pdf_service.py
    relatorios_service.py  notificacao_saldo.py  notificacao_boas_vindas.py  notificacoes_operacionais_service.py
    telefone_utils.py
  templates/                   # 24 HTMLs (ver §9)
  static/                      # icons/, images/ (logo), js/socket.io.min.js, manifest.json, service-worker.js, favicon.ico
sql/
  INSTALL_ALL.sql              # instalação completa (gerado por build_install_all.py a partir das migration_*.sql)
  schema.sql + migration_*.sql # histórico de migrações (idempotentes)
```

---

## 4. Modelo de dados (tabelas realmente usadas)

> `sql/INSTALL_ALL.sql` contém também tabelas do **sistema maior** (prontuários, contabilidade, IA, vídeo etc.) por
> herança — **não são usadas por este código**. Só as abaixo importam.

**`medicos`** — id (uuid), nome, telefone (E.164 sem `+`, ex. `5531999999999`, **único de fato**), email, email_confirmado,
especialidade, crm, cpf_cnpj, data_nascimento, endereço (`endereco_cep/rua/numero/complemento/bairro/cidade/estado`),
convenios (text; lista), `senha_hash` (Werkzeug), `saldo_creditos` (numeric R$ — **a carteira**), `saldo_horas` (legado, não
é a fonte), `alerta_saldo_baixo_enviado`, `autorizado` (bool; default true), `ativo`, `assistente_ativo`, `tipo_vinculo`
(sempre `'avulso'`), `termo_aceito/_em/_ip/_versao`, `is_beta_tester`, campos de atendimento (`valor_consulta`,
`tempo_consulta`, `formas_pagamento`, `politica_cancelamento`, `retorno_*`, `observacoes_atendimento`, `idade_minima`,
`telefone_publico`), campos de "rede pública" (`visivel_rede_lifemax`, `bio_publica`, `latitude/longitude`...),
`google_*` (tokens do Google Calendar), `foto_perfil_url`.

**`consultorios`** — id, nome (ordenação "natural": "Sala 2" < "Sala 10"), descricao, `preco_periodo` (legado), `fotos text[]`
(URLs), `ativo`, `andar` (derivado do nome via `andar_a_partir_do_nome`).

**`reservas`** — id, consultorio_id, medico_id, `data` (date), `periodo` (`manha`/`tarde`/`noite`, **só nos turnos**),
`tipo_reserva` (turno | hora), `hora_inicio`, `hora_fim`, `quantidade_horas`, `status` (`pendente` | `confirmada` | `cancelada`; **toda reserva nasce `pendente` e este pacote nunca chama `confirmar_reserva`** — `pendente` já conta como reserva ativa em todas as consultas; só `cancelada` libera o horário),
`criado_por_admin`, `cancelado_por_admin`, `cancelado_em`, `google_evento_id`, `hora_confirmada` (text, edição pelo médico),
`paciente_id`, `tryout` (legado), `intervalo_ocupado` (**tsrange**; usada para impedir sobreposição no banco —
ver `sql/migration_protecao_conflito.sql`).

**`creditos_transacoes`** — extrato: id, medico_id, `tipo` (`compra` | `consumo` | `ajuste`), `valor` (+ crédito / − consumo),
`saldo_apos`, descricao, reserva_id, pagamento_id, `quantidade_horas`, `categoria` (`horas`), `carteira` (hoje só `salas`).

**`pagamentos_pix`** — cobranças Asaas (PIX e cartão, nome histórico): medico_id, asaas_payment_id, asaas_customer_id, valor,
`valor_salas`, `horas_pacote`, `parcelas`, `forma_pagamento`, status (`pendente`/`pago`), qr_code_base64, copia_e_cola,
invoice_url, pago_em, `nota_fiscal_status/_numero/_url/_emitida_em/_enviada_em`. (`valor_ia` é coluna morta.)

**`pacotes_horas_avulsas`** — catálogo vendido: `horas` (6/12/24/48), `valor_hora`, `valor_total`, `max_parcelas`, `ativo`.
Seed: 6h R$65,00/h (R$390) 1x · 12h R$58/h (R$696) 1x · 24h R$49/h (R$1.176) até 2x · 48h R$45/h (R$2.160) até 3x.
*(Não confundir com a tabela antiga `pacotes_horas`, só lista de quantidades.)*

**`precos`** — linha única de configuração: `horas_minimas` (mínimo de horas por reserva), `endereco_padrao_*` (endereço da
Lifemax usado no e-mail ao paciente). Colunas `preco_hora_1/2/3`, `preco_turno`, `ia_*` são **legado, não lidas**.

**Matriz / Semana Padrão:**
- `matriz_template` (consultorio_id, dia_semana 0=dom…6=sáb, horario) — **padrão semanal de horários que o admin quer deixar
  "reservados"** (marca a matriz).
- `matriz_reservas_admin` (consultorio_id, data, horario, descricao) — **bloqueios/reservas do admin em datas reais** (resultado da replicação).
- `matriz_replicacoes` (tipo `periodo`/`mes`, data_inicio, data_fim, aplicados, conflitos) — **registra quais períodos o admin já
  "gerou"**. **O médico só consegue reservar datas cobertas por alguma replicação.**
- `template_semanal_bloqueios` (consultorio_id, dia_semana, hora_inicio) — bloqueios da "Semana Padrão"; hoje **sem tela de edição**
  (a função `alternar_bloqueio` existe mas ninguém a chama); a regra efetiva vem do código (§6.4).

**Pacientes:** `pacientes` (por médico: dados pessoais, responsável etc.), `reserva_pacientes` (N:N reserva↔paciente, com
`email_enviado_em`).
**Outras:** `secretarias` (nome, telefone, senha_hash, email, ativo — **papel existe no `auth_service` mas as rotas de
secretária NÃO estão neste pacote**), `tokens_recuperacao_senha` (token **hasheado sha256**, tipo, usuario_id, expira_em, usado,
`contexto`: recuperação / primeiro acesso / confirmar e-mail), `modulos` (cards do painel; `modulos_service`), `funcionarios`
(e-mails que recebem aviso de reserva), `agenda_*`/outros (sem uso aqui).

> Atenção ao `pg_query`: joins PostgREST (`select("*, medicos(nome)")`) só funcionam se a **coluna FK estiver no select**
> (ex.: `medico_id`). Isso já causou bug (nome vazio). Se o sistema-mãe usa o Supabase real, esse detalhe desaparece.

---

## 5. Autenticação e papéis

- **Médico:** login por **telefone + senha** (`/login`, rate-limit 8/min). `normalizar_telefone` guarda só dígitos e prefixa
  DDI `55` se vier com 10/11 dígitos; `telefone_sem_ddi` é só para exibição. Sessão Flask: `session["medico_id"]`.
  Decoradores: `requer_login_medico`, `requer_termo_aceito` (gate do contrato).
- **Cadastro (`/primeiro-acesso`)** em etapas: informa telefone → se não existe, **auto-cadastro** (nome, especialidade, senha ≥ 6) e
  já entra; se existe sem senha, define a senha; se já tem senha, manda ao login. Médico novo nasce `autorizado=True`; o admin
  é avisado por WhatsApp e e-mail (`ADMIN_EMAIL`, `ADMIN_PHONE*`).
- **Esqueci a senha:** por e-mail (`/esqueci-senha` → link com token → `/redefinir-senha`). Token guardado só como hash, com validade.
  O mesmo mecanismo serve ao "link de primeiro acesso" que o admin envia e à **confirmação de e-mail** (⭐ na lista do admin).
- **Admin:** **senha única** em `ADMIN_PASSWORD` (env), `session["admin"]`; decorador `requer_admin` / `_admin`. Sem usuário, sem
  recuperação.
- **Dora (WhatsApp):** `X-API-Key` == `DORA_API_KEY` (servidor→servidor, rota isenta de CSRF). Sem chave configurada, tudo é recusado.
- **Webhook Asaas:** header `asaas-access-token` == `ASAAS_WEBHOOK_TOKEN` (isento de CSRF).
- **Privacidade:** o médico logado **nunca** vê o nome de outro médico na grade (`r["medicos"] = None` se `medico_id` ≠ o da
  sessão). As rotas de reserva **ignoram qualquer `medico_id` vindo do navegador** — usam sempre o da sessão. O admin vê tudo.

---

## 6. Regras de negócio (o coração do sistema)

### 6.1 Grade de horários (constante em todo o sistema)
11 horários por dia, em hora cheia, com pausa de almoço (12–13h) e limpeza (17–17:30):
- **manhã:** 08:00 09:00 10:00 11:00 · **tarde:** 13:00 14:00 15:00 16:00 · **noite:** 17:30 18:30 19:30 (termina 20:30).
- Turnos (`PERIODOS_HORARIOS`): manhã 08:00–12:00, tarde 13:00–17:00, noite 17:30–20:30.
- `dia_semana`: 0=domingo … 6=sábado (igual `Date.getDay()` do JS).

### 6.2 Dois tipos de reserva
- **Por hora** (`reservar_por_hora(medico, consultorio, data, hora_inicio, quantidade_horas)`): N horas **seguidas** a partir de um horário.
  Respeita `precos.horas_minimas`.
- **Por turno** (`reservar_turno`): manhã/tarde/noite inteiros (4h/4h/3h).
Ambas exigem, **nesta ordem**: (1) cadastro completo e médico autorizado (admin ignora); (2) data/hora **não passada**; (3) a
**Matriz gerada** para aquela data (admin ignora); (4) horários **não bloqueados** na Semana Padrão; (5) sem conflito com
`matriz_reservas_admin`; (6) **saldo suficiente**; (7) sem conflito no **Google Agenda** do médico (se conectado; timeout 2,5s;
não bloqueia, só sinaliza); (8) inserção da reserva (o banco impede sobreposição via `intervalo_ocupado`, sem corrida) →
(9) **débito** no extrato → (10) pós-reserva **em segundo plano** (thread): evento no Google Agenda, e-mail aos `funcionarios`, e-mail de
confirmação ao médico (com saldo), alerta de saldo baixo. Falha de e-mail **nunca** derruba a reserva já feita.

### 6.3 Preço e saldo
- O saldo é **monetário** (`saldo_creditos`, R$), mas a UI mostra **horas**. `saldo_em_horas_medico` = `saldo // preço da hora avulsa`.
- **Preço da hora avulsa** = `valor_hora` do **menor pacote ativo** (hoje o de 6h = R$65). Reservar N horas debita `N × esse preço`
  (comprar pacote maior sai mais barato; reservar direto sai "no cheio"). Não existe mais preço escalonado nem preço de turno fixo.
- Erros de saldo falam em **horas** ("você tem Xh e precisa de Yh. Compre mais horas").
- **Cortesia/tryout está DESATIVADA** (`TRYOUT_TOTAL = 0`; `tryout_restante()` sempre 0). Toda reserva debita.
- **Toda movimentação de saldo passa por `creditos_service.registrar_transacao`** (atualiza `medicos.saldo_creditos` + insere extrato; se o
  saldo sobe, rearma o alerta de saldo baixo). Nunca alterar saldo direto.

### 6.4 Bloqueios fixos (código, não banco)
`template_service._bloqueios_fixos_fim_de_semana`: **domingo inteiro bloqueado**; **sábado manhã e tarde (13h–17h) abertos, só a noite bloqueada** (desde 04/12/2026; antes só a manhã) — aplicado a
todos os consultórios (cache de 60s da lista de consultórios). Somam-se às linhas de `template_semanal_bloqueios`.

### 6.5 Cadastro mínimo para reservar (fonte única: `_CAMPOS_OBRIGATORIOS_PARA_RESERVAR`)
telefone, e-mail, especialidade, CPF/CNPJ, CEP, rua, número, bairro, cidade, UF. (Complemento e **data de nascimento NÃO bloqueiam**.)
Se faltar algo: `DadosPessoaisIncompletosError(faltando)` → a tela leva o médico a "Meus dados". `autorizado=False` é um **bloqueio manual
excepcional** do admin (`NaoAutorizadoError`).

### 6.6 Cancelamento e reembolso (`_efetivar_cancelamento`)
- Médico cancela a própria reserva; admin cancela qualquer uma (`cancelar_reserva_admin`).
- Faltam **≥ 12h** do início → **reembolso** do valor **exato da transação de consumo original** (protege contra mudança de preço); lança
  transação `ajuste` positiva "Reembolso por cancelamento". Faltam **< 12h** → cancela **sem reembolso**. Vale igual para admin (o reembolso vai ao médico dono).
- Cancela evento do Google Agenda e manda e-mail de confirmação de cancelamento em segundo plano.

### 6.7 Compra de horas (Asaas)
1. Médico escolhe um **pacote** (`pacote_horas`) e **PIX** (`/api/creditos/comprar`) ou **cartão** com `parcelas ≤ max_parcelas`
   (`/api/creditos/comprar-cartao`). Exige **CPF/CNPJ** (cria/recupera cliente Asaas: `criar_ou_obter_cliente`).
2. Cria cobrança Asaas, grava em `pagamentos_pix` com `status=pendente`, `horas_pacote`, `valor_salas`. PIX devolve QR + copia-e-cola;
   cartão devolve `invoice_url` (checkout hospedado do Asaas).
3. **Confirmação:** o webhook `/webhooks/asaas` (eventos `PAYMENT_RECEIVED`/`PAYMENT_CONFIRMED`) **e** o polling `/api/creditos/status/<id>` chamam a
   mesma função **idempotente** `confirmar_pagamento_e_creditar`: marca pago, `registrar_transacao(tipo="compra", valor=valor_salas,
   quantidade_horas=horas_pacote)`, manda **recibo por e-mail**; se for o **primeiro pagamento** do médico, ativa `assistente_ativo`,
   manda boas-vindas por WhatsApp e avisa os admins.
4. **NF-e/NFS-e:** `nfe_service.emitir_nf` é **stub** — sempre levanta `NfeNaoConfiguradaError` até haver certificado A1 + provedor
   (`NFE_*`). A tela Relatórios mostra "Transações ainda não faturadas" com botão "Emitir NF" que hoje só exibe o aviso.

### 6.8 Matriz do admin ("Gerar Matriz")
Duas fases:
1. **Padrão semanal** (`matriz_template`): o admin marca, por consultório × dia da semana × horário, o que fica **reservado pelo admin**. Não permite marcar
   o que já está bloqueado pela Semana Padrão.
2. **Replicar** (`_aplicar_template_no_periodo`, "por período" ou "por mês"): aplica o padrão em datas reais, escrevendo `matriz_reservas_admin` e
   registrando em `matriz_replicacoes`. Regras: (a) cria o que falta; (b) **libera** horários que uma replicação anterior marcou mas saíram do
   padrão; (c) se uma célula alvo colide com **reserva real de médico**, devolve `precisa_confirmar` com a lista de conflitos; só com
   `confirmar=true` as reservas dos médicos são **canceladas** (com a regra normal de reembolso) e o bloqueio é aplicado.
**Consequência-chave:** sem replicação cobrindo a data, o médico **não consegue reservar** (`MatrizNaoGeradaError`). "Visualizar agenda" mostra a
grade completa com nomes (`/admin/api/matriz/grade`).

### 6.9 Pacientes na reserva
O médico cadastra pacientes (`/painel/pacientes`), associa **1 paciente principal** (`reservas.paciente_id`) e/ou **vários** (`reserva_pacientes`) a uma
reserva, define `hora_confirmada` e pode enviar e-mail de confirmação ao paciente (usa o endereço padrão da Lifemax de `precos`). Cada médico só vê os seus.

### 6.10 Alertas de saldo baixo
`notificacao_saldo`: após cada reserva, se o saldo não paga a reserva mínima, avisa (WhatsApp, com e-mail de fallback) **uma vez**
(`alerta_saldo_baixo_enviado`, rearmado quando o saldo sobe). Limite por env `LIMITE_ALERTA_SALDO_BAIXO` (padrão 100,00).

### 6.11 Contrato digital
Todo médico precisa **aceitar o contrato** (`/termos`) antes de usar o painel; guarda data/hora, IP e versão
(`contrato_service.CONTRATO_VERSAO`). Texto integral em `contrato_service.py` ("Contrato de Prestação de Serviços de Coworking e Cessão de
Infraestrutura — Horas — modelo BIOMAX"). `/contrato/baixar` gera o PDF (reportlab) com os dados do aceite.

---

## 7. Rotas (todas as registradas)

**Públicas:** `GET /` (home), `GET /consultorios` (carrossel de fotos), `GET /health`, `GET|POST /login`, `/logout`, `/primeiro-acesso`, `/esqueci-senha`,
`/redefinir-senha`, `GET /confirmar-email/<token>`.

**Médico (login + termo aceito):** `GET /painel` (saldo, comprar horas, histórico, minha agenda, botões), `/painel/agenda`, `/painel/dados-pessoais`,
`/painel/pacientes`, `/turnos` (grade de reserva), `GET|POST /termos`, `GET /contrato/baixar`.
APIs: `POST /api/creditos/comprar`, `/api/creditos/comprar-cartao`, `GET /api/creditos/status/<pagamento_id>`;
`GET /api/turnos/grade|medicos|precos`, `POST /api/turnos/reservar|reservar-horas|cancelar`;
`POST /api/perfil/dados-pessoais|cpf-cnpj|crm`; `POST /api/pacientes`, `/api/pacientes/<id>`; `POST /api/reservas/<id>/paciente|hora-confirmada|pacientes-agendados`
(+ `/<paciente_id>/remover`, `/<paciente_id>/enviar-email`).

**Admin (`/admin`, senha única):** `/admin` (dashboard), `/admin/login|logout`, `/admin/clientes` (lista) · `/novo` · `/<id>` (visualizar) · `/<id>/editar` ·
`/<id>/ajustar-saldo` · `/<id>/autorizacao` · `/<id>/enviar-link`; `POST /admin/api/clientes/enviar-email-lote` e `/enviar-link-lote`;
`/admin/consultorios` (+ `/<id>/editar|excluir|fotos|fotos/excluir`); `/admin/horas` (+ `/endereco-padrao`); `/admin/matriz`, `/admin/matriz/visualizar-agenda`,
`/admin/api/matriz/template|template/toggle|grade|replicar-periodo|replicar-mes|intervalo-criado|relatorio`; `/admin/relatorios` (+ `POST /admin/pagamentos/<id>/emitir-nf`).

**Integrações:** `POST /webhooks/asaas`; `GET /api/dora/medico?telefone=`, `GET /api/dora/consultorios`, `GET /api/dora/disponibilidade`, `POST /api/dora/reservar`
(todas com `X-API-Key`; reaproveitam 100% `reserva_service`, então o resultado é idêntico ao do site).

---

## 8. Integrações externas e variáveis de ambiente

**Obrigatórias (`Config.validate`):** `DATABASE_URL`, `FLASK_SECRET_KEY`, `ADMIN_PASSWORD`.
**Opcionais (o sistema degrada com elegância quando faltam):**
`ASAAS_API_KEY`, `ASAAS_ENV` (`sandbox`|`production`), `ASAAS_WEBHOOK_TOKEN` · `SMTP_HOST/PORT/USER/PASSWORD`, `EMAIL_FROM`, `ADMIN_EMAIL` (vírgulas) ·
`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_API_VERSION`, `ADMIN_PHONE`, `ADMIN_PHONE_PATRICIA` ·
`DORA_API_KEY` · `NEON_S3_ENDPOINT_URL/REGION/ACCESS_KEY_ID/SECRET_ACCESS_KEY/BUCKET` · `GOOGLE_CLIENT_ID/SECRET/REDIRECT_URI` ·
`NFE_A1_CERTIFICADO_PATH/SENHA`, `NFE_CNPJ_EMISSOR` · `FORCE_HTTPS_COOKIES` · `LIMITE_ALERTA_SALDO_BAIXO` · `PORT`, `DEBUG`.
Há também `ENCRYPTION_KEY`, `GOOGLE_REVIEW_URL`, `PLANILHA_MEDICOS_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON` no `config.py` — **sem uso neste pacote**.

Padrão de robustez: e-mail/WhatsApp/Google/NF não configurados → registram no log e **não quebram** o fluxo principal.

---

## 9. Telas (templates) e UX

- `home_reserva_horas.html` (home) · `consultorios_publicos.html` (carrossel de fotos) · `login.html`, `primeiro_acesso.html`, `esqueci_senha.html`,
  `redefinir_senha.html`, `confirmar_email.html`, `termo_uso.html`.
- **Painel do médico** `painel_medico.html`: faixa azul-escura no topo com logo, título "Área do cliente — Seu painel Lifemax", **Saldo de horas** (valor ao lado do
  rótulo) e botões centralizados **[+ Comprar horas] [Reservar consultórios] [Meus dados] [LifeDoctor]** (o LifeDoctor abre
  `https://www.lifedoctor.com.br/primeiro-acesso` em nova aba, com o logo hotlinkado e fallback só-texto); "Minha agenda" (reservas de hoje em diante, ordem crescente, horários
  marcados em verde claro, botão Cancelar preto/branco); bloco **"Visão geral da conta"** (2 células: Saldo para reserva de salas + Meu perfil); modal de compra de horas
  (pacote → PIX ou cartão → QR/checkout, com polling); histórico de transações; notas fiscais.
- `turnos.html` (grade de reserva, fonte grande p/ celular, número do consultório com botão "ver foto", horário 08:00 sem corte), `minha_agenda.html`,
  `painel_dados_pessoais.html` ("Meus dados" — tela única de contato, endereço e atendimento), `painel_pacientes.html`.
- **Admin:** `admin_login`, `admin_dashboard`, `admin_clientes` (lista, e-mail em lote, 5 colunas), `admin_cliente_form`, `admin_cliente_visualizar` (dados, saldo, **ajuste de saldo**,
  histórico), `admin_consultorios`, `admin_fotos`, `admin_horas` (vendidas/utilizadas/saldo na praça + endereço padrão), `admin_matriz`, `admin_matriz_visualizar_agenda`,
  `admin_relatorios` (Agendamentos, Transações, faturadas / não faturadas).
- Todo template tem `<head>` com favicon/ícone novo do Lifemax (duas pilhas de barras verde-azulado/oliva); logo novo em `static/images/logo.png` (e `logo-light.png`,
  usado no topo azul dentro de caixa branca). Cores da marca: verde-azulado `#028B8A`, oliva `#A0AA73`, azul-escuro `#082A3D`.
- Padrão de front: HTML com Jinja + `fetch()` enviando o token CSRF (`X-CSRFToken`, via `<meta name="csrf-token">`).

---

## 10. Fluxos principais passo a passo

**A. Novo médico → primeira reserva:** `/primeiro-acesso` (telefone, nome, especialidade, senha) → entra → `/termos` (aceite) → `/painel` → "Meus dados" (completar campos
obrigatórios) → "+ Comprar horas" (pacote + PIX/cartão) → webhook credita + e-mail recibo (+ boas-vindas WhatsApp no 1º pagamento) → "Reservar consultórios" (`/turnos`):
escolhe consultório/dia/horário → `POST /api/turnos/reservar-horas` → débito, e-mails, Google Agenda → aparece em "Minha agenda".

**B. Cancelamento:** `POST /api/turnos/cancelar` → regra das 12h (§6.6) → saldo e e-mail.

**C. Admin prepara um mês:** `/admin/matriz` → marca padrão semanal → "Replicar por mês" → (se conflito, confirma sobreposição) → só então os médicos conseguem reservar aquele mês.

**D. Dora (WhatsApp):** `GET /api/dora/medico` (é médico?) → `/consultorios` (fotos) → `/disponibilidade` → `POST /api/dora/reservar` (mesmo motor do site).

---

## 11. Pontos de atenção, legados e dívidas conhecidas

1. **Google Agenda:** o serviço (checar conflito, criar/cancelar evento) funciona **se o médico já tiver conectado** a conta, mas **as rotas OAuth (`/google/connect|callback`) e a
   tela para conectar NÃO existem neste pacote** (ficaram no sistema-mãe). **[CONFIRMAR NO MÃE]** — provavelmente o mãe já tem; reaproveitar.
2. **Secretárias:** `secretarias_service`/`auth_service` têm helpers, mas **não há rotas/telas de secretária aqui**.
3. **NF-e:** stub (§6.7). Nenhuma nota é emitida de verdade.
4. **Semana Padrão:** sem tela; só vale a regra fixa de fim de semana (+ linhas legadas).
5. **`flask-socketio`:** sem uso. **`painel.py`**, **`scripts_migracao/`**: ignorar.
6. **Tryout/cortesia:** desativada (constante 0). **Colunas legadas** em `precos` (`preco_hora_*`, `preco_turno`, `ia_*`), `medicos` (`saldo_ia`, `alerta_saldo_ia_baixo_enviado`, `saldo_horas`,
   `horista_*`, `ia_trial_creditado`), `pagamentos_pix.valor_ia`, `creditos_transacoes.carteira='ia'` (movimentos antigos), tabelas `ia_*`, `medico_ia_contadores`, `grade_medico_fixo` etc.: **sem uso**. Existe
   `sql/migration_remover_fixo_horista.sql` (o Paulo precisa ter rodado o passo 1 no Neon). **Não há SQL para dropar as colunas/tabelas de IA** — ofereça ao Paulo se desejar.
7. **Rate limit em memória** (`flask-limiter` sem Redis): com vários workers, cada um conta separado.
8. **Concorrência:** a proteção contra reserva dupla é no banco (`intervalo_ocupado` tsrange); manter essa constraint ao migrar.
9. **E-mail/WhatsApp em thread** (`_rodar_em_segundo_plano`): sem fila. Em ambiente serverless, trocar por fila/worker.
10. **Testes automatizados: não existem.** A validação histórica foi: `py_compile` de todo `app/`, parse Jinja + `node --check` dos scripts inline dos templates, e boot do app com libs simuladas.

---

## 12. Guia para a adaptação ao sistema-mãe

**Antes de codar, no mãe:** (a) listar tabelas/colunas existentes e **comparar com o §4** — nomes como `medicos`, `consultorios`, `reservas`, `pacientes`, `precos`, `modulos`,
`secretarias`, `funcionarios`, `pagamentos_pix`, `creditos_transacoes` **provavelmente já existem com esquemas diferentes** (este sistema nasceu de um recorte do mãe, por isso o
`INSTALL_ALL.sql` traz tabelas dele). Decidir por tabela: reaproveitar, estender (migration `ADD COLUMN IF NOT EXISTS`) ou prefixar. **[CONFIRMAR NO MÃE]**
(b) Ver como o mãe autentica o médico (aqui: telefone+senha; a decisão do Paulo para o Lifedoctor é **e-mail** — ver nota abaixo) e unificar **uma** identidade, não duas.
(c) Ver se o mãe já tem Asaas/SMTP/WhatsApp/Google Calendar e **reaproveitar** os clientes em vez de duplicar.

**O que migrar (módulos independentes, em ordem):**
1. **Núcleo de saldo/reserva:** `creditos_service` + `reserva_service` + `template_service` + as tabelas `reservas`, `creditos_transacoes`, `pacotes_horas_avulsas`, `precos`, `matriz_*`.
   Preservar as regras do §6 **exatamente** (ordem das validações, 12h, preço da hora = menor pacote, tudo por `registrar_transacao`).
2. **Compra de horas:** `asaas_client` + `webhooks_asaas` + `pagamentos_pix` + rotas `/api/creditos/*` (manter idempotência e o polling).
3. **Grade do médico** (`turnos` + `turnos.html`) e **painel** (`painel_medico.html`, agenda, dados pessoais, pacientes).
4. **Admin:** clientes, consultórios/fotos (precisa Neon S3 ou o storage que o mãe usa — trocar `neon_storage` por equivalente), horas, matriz, relatórios.
5. **Contrato/termo** (`contrato_service`, `pdf_service`, `termos`), **e-mails** (`email_service`) e **notificações**.
6. **API da Dora** — se a Dora e este módulo passarem a viver no mesmo processo, **chamar `reserva_service` direto** e descartar o HTTP/`X-API-Key` (decisão do Paulo em 16/10: a Dora fica exclusiva do Lifemax por ora).

**Mapeamentos práticos:**
- Se o mãe usa **Supabase real**, `pg_query.py`/`PgClient` pode ser descartado: `supabase_client.get_client()` passa a devolver o cliente Supabase (a API é a mesma). Lembrar do ponto do embed (FK no select) só para o `PgClient`.
- Blueprints: prefixar para evitar colisão (`/login`, `/painel`, `/admin`, `/api/...` provavelmente já existem no mãe). Rotas atuais usam nomes de endpoint como `medico_painel.painel`, `admin.dashboard` em `url_for` nos templates — **se renomear blueprints, atualizar todos os `url_for`**.
- Templates têm CSS/JS inline e dependem de `csrf_token()`; garantir CSRF habilitado no mãe.
- Manter o **gate do termo** e o **cadastro mínimo** (§6.5): são regras do contrato/negócio.
- Constantes de negócio a preservar: horários (§6.1), fim de semana (§6.4), 12h (§6.6), pacotes/preços (seed do §4, editáveis no banco), fuso -03:00.
- Segredos: nada de chave no código; tudo por env (§8). **Nunca** commitar `.env`.

**Nota sobre identidade (decisão do Paulo, 2026):** no Lifedoctor/sistema todo, médicos devem **entrar por e-mail**; admin segue só com senha; secretárias com telefone+senha. Este pacote ainda usa
**telefone** como chave de login e de integração com a Dora/WhatsApp. Na adaptação, manter telefone como **dado** (obrigatório p/ reservar) mas alinhar o **login** com a regra do mãe. **[CONFIRMAR COM O PAULO/NO MÃE]**.

**Critérios de aceite da migração (checklist):** reserva por hora e por turno funcionam e debitam; conflito é recusado no banco; data sem matriz recusada; cancelamento ≥12h reembolsa o valor exato e <12h não;
compra PIX e cartão creditam **uma única vez** (webhook + polling); primeiro pagamento ativa assistente; cadastro incompleto bloqueia reserva e leva a "Meus dados"; contrato bloqueia painel até aceitar e baixa em PDF;
médico não vê nomes de outros; admin ajusta saldo e cancela/reserva por qualquer médico; e-mails e alertas não derrubam o fluxo quando SMTP/WhatsApp faltam; nenhum `url_for` quebrado; nenhuma referência a IA/fixo/horista.

---

## 13. Histórico resumido de decisões do Paulo (contexto)

10–11/09: migração Supabase→Neon; saldo em horas; pacotes 6/12/24/48; reembolso 12h; relatórios; pacientes; contrato BIOMAX · 14/09: privacidade na grade; layout do hero · 21/09: Matriz como padrão semanal + replicação;
Dora API; tryout · 23–24/09: cadastro obrigatório em vez de liberação manual; tryout desligado; velocidade da reserva (1 busca do médico, queries em lote); Matriz obrigatória p/ reservar; sobreposição de matriz cancela com confirmação ·
30/09: data de nascimento deixa de bloquear; **todos "avulso"**, removidas Agenda Fixos/Horistas · 19/10: **IA removida**, botão LifeDoctor, "Meus dados" sem texto da planilha, "Visão geral da conta" em 2 colunas, novo logo e favicon.

## Atualização 21/10/2026 — Matriz v2
- Matriz mais rápida (buscas por Set, atualização otimista de uma célula, inserções/remoções em lote).
- Visualizar agenda (admin): modo "Bloquear/desbloquear horários" (clique), botão direito para dar nome do médico, botão verde por dia para ocultar/exibir o dia para os médicos, dicas ao passar o mouse.
- "Matrizes geradas": últimas 5 replicações com "Desfazer a matriz" (tabela `matriz_replicacao_itens`; colunas novas em `matriz_replicacoes`).
- Dias ocultos: tabela `dias_ocultos`; somem da grade do médico e bloqueiam novas reservas (site e Dora).
- Migração: `sql/migration_matriz_desfazer_e_ocultar_dias.sql` (também em INSTALL_ALL.sql).
- Endpoints: GET /admin/api/matriz/replicacoes; POST .../replicacoes/<id>/desfazer, .../celula/bloquear, .../celula/nome, .../dia/ocultar.

## Atualização 22/10/2026 — Painel do médico
- "Minha agenda": removidos a coluna Paciente, "Incluir/alterar paciente" e "E-mail de agendamento" (e as rotas/serviços ligados a eles). Novo botão "Enviar e-mail de confirmação" em cada agendamento: mensagem padrão (Rua Gonçalves Dias, 82 + sala + data/horário), botão "Paciente" (lista de pacientes cadastrados, e-mail puxado do cadastro) e "Enviar email". Rotas: GET /api/reservas/<id>/confirmacao-previa, POST /api/reservas/<id>/enviar-confirmacao.
- Cadastro rápido de paciente: só nome, telefone e e-mail (nova coluna `pacientes.telefone` — `sql/migration_paciente_telefone.sql`).
- Opções para contratação (antes "Venda de horas avulsas"; colunas: horas sem título, Valor hora avulsa, Total, Condição): botão "Comprar" por pacote (abre a compra com valor preenchido; PIX ou cartão parcelado via Asaas).
- Verde padrão dos botões: #0EA5A0 (hover #0C8B87). Regra única de celular em /static/css/base-mobile.css.


## Atualização 22/10/2026 (v46) — Novo padrão visual do painel do médico
- `painel_medico.html` redesenhado conforme a foto enviada pelo Paulo (celular idêntico; PC segue o mesmo padrão, centralizado, menu inferior flutuante).
- Topo azul-petróleo com logo, "Bem-vindo, <nome>!", botão Sair; cartão "Saldo de horas" com + Comprar horas / Meus dados; cartões Reservar consultórios e LifeDoctor.
- Minha agenda: Ver todos, Cadastrar paciente, busca (por data/consultório), abas Próximas/Hoje/Semana/Mês, cartões de consulta (Confirmada/Cancelada, Enviar e-mail, menu ⋮ com cancelar).
- Visão geral da conta (saldo e atalho para Histórico de uso) e menu inferior fixo: Início, Agenda, Pacientes, Meu perfil.
- Removidos: botão Ocultar/Exibir da agenda (substituído por Ver todos), célula "Meu perfil" e botão Pacientes no cabeçalho (agora no menu inferior).

## Atualização 22/10/2026 (v47) — Grade de turnos (`turnos.html`) no novo padrão
- Visual igual ao painel do médico: topo com logo, cartão de saldo (Meus dados / Voltar ao painel), caixa Reservar/Cancelar geral, navegação de mês, legenda e um cartão por consultório. Celular exibe os 7 dias inteiros sem rolagem lateral (como na foto); PC usa o mesmo estilo centralizado.
- Cada consultório ganhou os botões **Ver foto | Reservar | Cancelar**, todos do mesmo tamanho. O modo escolhido num consultório vale só para ele; os botões gerais do topo valem para todos (`modoConsultorio` em JS; `clicarSlotLivre`/`clicarBlocoReservado` validam o consultório).
- Cores: livre = menta claro, reservado por mim = verde, reservado (outros/admin) = azul, indisponível = azul-marinho.
- Removido "Ver detalhes" (duplicava Ver foto, que já mostra descrição).

## Atualização 22/10/2026 (v48)
- **Grade de turnos:** removidos os botões Reservar/Cancelar do alto da página (ficam só em cada consultório); avisos de reserva agora numa faixa flutuante no topo da tela; setas de semana maiores (54 px), verde-água com seta branca; **reserva otimista** — o horário aparece reservado no instante do clique e é confirmado/desfeito conforme a resposta do servidor (`clicarSlotLivre`).
- **Painel:** removida a busca da agenda (`#ag-busca`); cartão LifeDoctor agora usa o logo oficial (`static/images/lifedoctor-logo.png`, fundo transparente).
- **Meus dados e Pacientes:** novo padrão visual compartilhado — `static/css/padrao-medico.css`, `templates/_topo_medico.html` (topo com logo e Sair) e `templates/_nav_medico.html` (menu inferior). Em Meus dados, sair/menu continuam salvando antes de navegar.
- (v50) Grade de turnos, **só no celular**: dentro de cada consultório, ao lado do número da sala, aparece o mês em exibição com seta ← à esquerda e → à direita; as setas acionam os mesmos botões do alto da página (trocam a semana de todos os consultórios).
- (v51) Meus dados: botão "← Voltar" (ao lado de Salvar) leva ao painel e salva os dados antes de sair.
- (v52) /admin (admin_dashboard.html) no novo padrão visual: topo com logo, cartão de números, atalhos (Gerar Matriz, Consultórios, Clientes, Horas, Relatórios), reservas recentes em cartões, aviso de clientes pendentes. Demais telas do admin ainda no visual antigo.

## Atualização 22/10/2026 (v53) — Login
- Tela `/login` no novo padrão. Campo único **"E-mail ou telefone"** + senha (`identificador`; se tiver "@" busca por e-mail sem diferenciar maiúsculas — `supabase_client.listar_medicos_por_email`; senão por telefone). E-mail repetido em mais de um cadastro: entra o cadastro cuja senha confere.

## Atualização 22/10/2026 (v55) — Login
- **Removido** o "Entrar com Google" (rotas `/login/google*`, botão e variáveis `GOOGLE_LOGIN_*` não são mais usadas; `GOOGLE_CLIENT_ID/SECRET/REDIRECT_URI` seguem só para o Google Agenda).
- Botão **"Recuperar senha"** na tela de login → `/esqueci-senha` (novo padrão visual): aceita e-mail OU telefone; o link de redefinição (30 min) sempre vai para o **e-mail cadastrado** na conta, com a mesma mensagem genérica quando não há cadastro (`recuperacao_senha_service.solicitar_recuperacao(tipo, identificador)`). Depende do SMTP configurado.

## Atualização 22/10/2026 (v56) — Relatórios > Receitas
- Nova aba preta **"Receitas"** (`/admin/relatorios?tipo=receitas`), à direita de "Transações faturadas" (que não foi alterada — ela mostra notas fiscais emitidas).
- Lista todo dinheiro **efetivamente recebido** (`pagamentos_pix` com status `pago`, Pix e cartão), por **data do pagamento em horário de Brasília**, com subtotal por dia e total do período. Independe de nota fiscal.
- Filtros: **Por período (de/até)** e **Mês** (escolher o mês já mostra o relatório). Sem filtro, mostra automaticamente os **últimos 120 dias**. Botão "Baixar planilha (CSV)" exporta o que está na tela.
- Código: `relatorios_service.periodo_receitas / listar_receitas`, `routes/admin.py` (`tipo == 'receitas'`), `admin_relatorios.html`.
- Limite: só aparecem pagamentos que o sistema registrou como pagos (webhook/consulta do Asaas); não há importação direta do extrato do Asaas.

## Atualização 22/10/2026 (v57) — Link de primeiro acesso permanente
- O link enviado pelo admin (Clientes > Enviar link de acesso) **não expira e pode ser usado quantas vezes for preciso** (`recuperacao_senha_service`: expiração em 2099, nunca marcado como usado; contexto `primeiro_acesso`). Cada envio cria um novo link e os anteriores continuam valendo. Links de "Recuperar senha" continuam de 30 min e uso único. Quem abre o link define a senha e entra direto no painel do médico — tratar o link como credencial.
- (v58) Tela do link de primeiro acesso (`redefinir_senha.html`): aviso de contato mostra só os telefones (31) 99754-6473 e (31) 97207-8423, sem nomes.

## Atualização 22/10/2026 (v59) — Relatórios no novo padrão
- `admin_relatorios.html` (Agendamentos, Transações, Não faturadas, Faturadas e Receitas) com o visual do painel: topo com logo, menu em botões, filtros em cartão, abas coloridas. No **celular** cada linha da tabela vira um **cartão** com rótulo/valor, borda colorida (verde = ok/agendamento/NF emitida, vermelho = cancelamento/NF não emitida, verde-água = demais) e linhas separando os campos; no PC continua em tabela com linhas separadas por cor. Sem rolagem lateral.

## v60
- Relatórios > Receitas: coluna "Profissional" em cada pagamento; novo botão "Profissionais" (ranking por total: nome, compras feitas, total) com os mesmos filtros de período e mês; CSV para as duas visões.
- Padrão visual do celular aplicado a todas as páginas do admin: parcial `_admin_topo.html` (cabeçalho + menu) e `static/css/admin-padrao.css` (tabelas viram cartões com `class="cartoes"` + `data-label`; grades empilham no celular). Páginas: login, clientes, cliente (ver/editar/novo), consultórios, fotos, horas, matriz e agenda da matriz.

## v61 — Usuários do admin
- Tabelas `usuarios_admin` e `tokens_admin_usuarios` (sql/migration_usuarios_admin.sql, também no INSTALL_ALL.sql).
- /admin/login: e-mail ou telefone + senha. Só usuário cadastrado e ATIVO entra; a situação é conferida a cada acesso (bloquear derruba a sessão na hora).
- Transição: a senha antiga (ADMIN_PASSWORD, campo e-mail em branco) vale só até o primeiro usuário ativo criar senha.
- Botão "Usuários" (ao lado de Relatórios): pede senha master (ADMIN_MASTER_PASSWORD no Render; padrão definido no código), liberada por 15 min na sessão. Lista usuários, "Novo Usuário" (cadastra e envia link), "Enviar link de acesso", "Bloquear/Ativar" (não permite bloquear a si mesmo).
- Link de acesso: /admin/definir-senha?token=..., NÃO expira e pode ser reutilizado (nova senha quando preciso); se o SMTP não estiver configurado o link aparece na tela para copiar.

## v64 — Página Horas simplificada
- /admin/horas mostra só "Horas na praça" (soma do saldo em horas de todos os profissionais, agora) + endereço padrão. Removidos filtro por mês, horas vendidas/utilizadas (mês e total) e "na praça (mês)". `creditos_service.estatisticas_horas` foi substituída por `horas_na_praca_total()`.

## v66 — Agenda, e-mail de acesso e Manual
- Painel > Minha agenda: status "Confirmada" vira só o ícone; no celular a linha de ações desce para baixo do horário (sem sobreposição); sala exibida como "SL 402"; menu ⋮ com "Reserva confirmada" (verde; mostra SL + endereço — o padrão de Admin > Horas, ou "Rua Gonçalves Dias, 82" se vazio) e "Cancelar reserva" (vermelho).
- E-mail do link de acesso (notificar_primeiro_acesso): novo texto de migração + manual em PDF anexo (static/docs/Manual_do_Cliente_Lifemax.pdf).
- Botão "Manual" sob o logo (topo do painel, turnos, dados, pacientes) → /manual (templates/manual_cliente.html; tabela de pacotes vem do banco). **Regra: ao alterar o sistema, atualizar manual_cliente.html (e o PDF, se mudar o que é enviado).**

## v67 — Primeiro acesso pede e-mail
- Tela do link de primeiro acesso (redefinir_senha.html / auth.redefinir_senha): o campo obrigatório é o E-mail (usado para entrar); o telefone não é mais pedido nem alterado (continua o cadastrado). E-mail já usado por outro profissional é recusado.
- Manual: botão "← Voltar" no topo (volta à página anterior; sem origem, vai ao painel).

## v69 — E-mail de confirmação com horário opcional; /primeiro-acesso por e-mail
- Agenda > "Enviar e-mail": a mensagem NÃO inclui mais o horário automático; novo campo "Horário (opcional)" (texto livre, até 40 caracteres) — se preenchido, entra a linha "Horário: ..." depois da data (prévia atualiza ao digitar). Manual atualizado.
- /primeiro-acesso (página pública): pede o E-MAIL (não mais o telefone). E-mail já cadastrado sem senha → cria a senha; e-mail novo → auto-cadastro só com nome, e-mail e senha (telefone fica NULL; migration_telefone_opcional.sql tira o NOT NULL). O cliente novo só consegue reservar depois de preencher os dados exigidos em "Meus dados" (reserva_service._CAMPOS_OBRIGATORIOS_PARA_RESERVAR); o aviso no painel lista o que falta. Código que usava medico['telefone'] passou a tolerar vazio (Asaas, WhatsApp, Dora, webhook).

## v71 — Perfil "Secretária" + Acesso administrativo
- `usuarios_admin.perfil` ('admin' | 'secretaria'; sql/migration_usuarios_admin_perfil.sql). Em Usuários (senha master) escolhe-se o tipo ao cadastrar.
- Secretária: acessa Dashboard, Matriz (incl. Visualizar agenda, onde aparece o nome do profissional em cada horário reservado), Consultórios, Fotos e Clientes. NÃO acessa Horas, Relatórios (incl. emissão de NF), Usuários, nem altera saldo de cliente (rotas com `requer_admin_total` → 403; menus/atalhos escondidos via `admin_total`). Perfil conferido a cada requisição (bloquear derruba a sessão).
- Página principal e /consultorios: botão "Acesso administrativo" → /admin/login. "Esqueci minha senha" (/admin/esqueci-senha) reenvia o link de acesso (permanente) ao e-mail cadastrado, resposta sempre igual.
- Removido código morto de secretária antiga (auth_service: login_secretaria etc.; blueprint inexistente). Tabela `secretarias`/secretarias_service legados permanecem sem uso no fluxo admin.

## v72 — Visualizar agenda: setas; menu "Visualizar agenda"; botões da página inicial
- Visualizar agenda: setas fixas nas laterais movem TODAS as salas juntas, 3 dias por clique (salas desenhadas depois entram na mesma posição).
- Menu do admin: novo item "Visualizar agenda" à direita de "Usuários" (também no dashboard). A secretária o acessa (e só o que ele precisa: grade, intervalo, bloquear/nomear horário, ocultar dia); "Gerar Matriz" e suas APIs (template, replicar, relatório, replicações, desfazer) passaram a ser só do Administrador.
- Página inicial: Consultórios, Entrar, Primeiro acesso e Acesso administrativo com o mesmo tamanho e cor (2x2 no celular).

## v162
- **Botões "Bloquear" e "Desbloquear" separados, só Administrador**, na Matriz > Visualizar agenda (pedido do Paulo, 17/12/2026; casos pontuais, sem gerar matriz nova). "Bloquear" só age em horário livre; "Desbloquear" só age em horário bloqueado, inclusive os marcados pela Matriz (com nome de médico). Reserva de médico não é afetada (usar Cancelar). O botão antigo "Bloquear/desbloquear horários" continua para Administrador e secretária. Usa a mesma rota de antes (`/admin/api/matriz/celula/bloquear`). Só tela; sem SQL.

## v161
- **Remarcar e agendar sobre a Matriz — só Administrador** (pedido do Paulo, 17/12/2026), na tela *Matriz > Visualizar agenda*, sem gerar matriz nova (ocasiões pontuais). A secretária não vê o botão e o servidor também a barra.
  - **Botão "Remarcar"**: liga o modo, clica no que quer mudar (reserva de médico por hora, ou horário bloqueado/marcado pela Matriz) e depois num horário **livre** de destino (pode ser outra sala ou outro dia; setas funcionam; Esc cancela). Confirma numa janela; reserva de médico pode avisar por e-mail (marcado por padrão). Horas e saldo do médico **não mudam**. Bloqueio da Matriz leva junto o nome.
  - **Reservar sobre horário bloqueado pela Matriz** (modo Reservar): o Administrador clica no horário cinza, escolhe o médico e o bloqueio sai e a reserva entra no lugar (se algo falhar, o bloqueio volta).
  - **Bloquear/desbloquear e Reservar/Cancelar** já existiam e continuam iguais.
  - Recusas: turno inteiro (cancelar e reservar de novo), destino que não comporta as N horas seguidas, data passada, regra fixa (domingo/sábado noite/etc.), destino bloqueado ou já reservado, e reserva com consulta de paciente da Dora marcada.
  - Limite conhecido: o evento do Google Agenda do médico **não** é atualizado na remarcação.
  - Rotas: `POST /admin/api/matriz/remarcar` (`api_matriz_remarcar`, `@_admin_total`), `api_matriz_reservar` aceita `liberar_bloqueio`; serviço `reserva_service.remarcar_reserva_admin`. Sem SQL.

## v160
- Painel do médico: cartão de divulgação da Dora refeito conforme o modelo do Paulo (foto com selo do WhatsApp, etiquetas NOVIDADE e 100% GRÁTIS, título "Conheça a Dora, sua secretária virtual no WhatsApp", 3 vantagens, botão "Quero conhecer a Dora" e link "Ver como funciona" → manual da Dora). **O cartão some para quem já habilitou a Dora** (contrato aceito); o Quadro de avisos com as consultas da Dora continua. Só visual; sem SQL.

## v159
- Página principal: removidos os dois botões grandes da direita ("Primeiro acesso" e "Consultórios"), que repetiam os dois botões pequenos acima de "Entrar" ("Primeiro acesso" e "Conhecer consultórios"). Ficam: os dois pequenos + "Entrar" e "Acesso administrativo". Só visual; sem SQL.

## v158
- **Olho para ver a senha** nas telas do administrador: entrada do admin, criar senha (dois campos) e código master de usuários. Clicar no olho mostra/esconde o que foi digitado. Só visual; sem SQL.

## v157
- **Exportar Excel em Admin > Clientes** (botão "⬇ Exportar Excel"): baixa a lista que está na tela (respeita busca e filtros) com nome, e-mail, telefone, especialidade, saldo em R$, saldo em horas (inteiras, igual ao relatório "Horas na praça", e exato), acesso, ativo, Dora, última compra/reserva, cadastro e linha de TOTAL. Rota: `/admin/clientes?...&exportar=1` (`_exportar_clientes_xlsx`). Sem SQL. (v157b: `openpyxl==3.1.5` incluído no requirements.txt — faltava e a tela dava erro 500.)

## v156
- Sábado à tarde (13h–17h) **bloqueado até 07/01/2027 e liberado a partir de 08/01/2027** (pedido do Paulo, 07/12/2026), em todos os consultórios. Regra por DATA em `template_service` (`dia_chave`, `sabado_tarde_liberado_em`): sábados anteriores à data de liberação usam o "dia 7" (tarde + noite bloqueadas); a partir da data valem as regras normais do sábado (só noite bloqueada). Data ajustável no Render pela variável `SABADO_TARDE_LIBERADO_A_PARTIR_DE` (AAAA-MM-DD). Vale para reserva do médico, Dora/Lana (`horarios_livres`), Matriz ao replicar e as 3 grades (Agenda Horistas, Visualizar agenda, Grade de turnos). Sem SQL.

## v155
- **Sábado à tarde aberto (13h às 17h).** A regra fixa de bloqueio de fim de semana (`template_service._HORARIOS_BLOQUEADOS_SABADO`) passou a bloquear só a **noite** de sábado; domingo continua inteiro bloqueado. A tarde de sábado usa os mesmos 4 horários da tarde de segunda a sexta (13:00, 14:00, 15:00, 16:00), então reserva por hora, turno da tarde, preço (4 horas), reembolso, relatórios e cancelamento funcionam sem outra mudança.
- Como Matriz, Visualizar agenda, Grade de turnos do médico e verificação de disponibilidade leem a mesma lista de bloqueios, as células de sábado à tarde passaram a aparecer livres e marcáveis na Matriz (padrão semanal) e reserváveis pelo médico.
- Períodos que já tinham a matriz replicada: o sábado à tarde fica reservável por médicos de imediato nesses períodos (a matriz só bloqueia o que foi marcado). Para fechar algum sábado, marque a tarde na Matriz e replique.
- Contrato e termo (`contrato_service`): "sábados (08h às 12h)" passou a "sábados (08h às 12h e 13h às 17h)" (vale para contratos novos; os já assinados não mudam). Textos de ajuda das telas da Matriz atualizados.
- Sem SQL novo.

## v154
- **API da Dora — lembrete de confirmação 24 h antes** (mesma chave `X-API-Key` / `HORISTAS_API_KEY`; sem chave = 401; nada do que existia foi alterado):
  - `GET /api/dora/horista/lembretes-pendentes?horas_antes=24&tolerancia=1`: consultas ativas, COM telefone do paciente, daqui a 23–25 h (Brasília) e ainda sem lembrete. Cada item: `consulta_id, paciente_nome, paciente_telefone (55+DDD+número), medico_nome, especialidade, data, horario, endereco, sala, status` (`agendada` ou `confirmada`).
  - `POST /api/dora/horista/lembrete-enviado` `{"consulta_id"}`: marca o envio (idempotente; guarda data/hora do primeiro envio em `lembrete_enviado_em`).
  - `POST /api/dora/horista/confirmar` `{"consulta_id","paciente_telefone"}`: paciente confirma; só vale se o telefone for o da consulta (senão 404 "não encontrada", sem revelar a consulta). Guarda `confirmada_paciente_em`; o status da consulta no banco continua `agendada` (a confirmação é um carimbo à parte).
  - Se a consulta é remarcada (pelo paciente ou pelo médico), `lembrete_enviado_em` e `confirmada_paciente_em` são zerados.
  - Só entram consultas que existem em `consultas_horista` (marcadas pela Dora). Paciente anexado pelo médico na agenda não tem consulta nessa tabela e não recebe lembrete.
- SQL novo: `sql/migration_lembretes_dora.sql` (2 colunas em `consultas_horista`). Sem ele os 3 endpoints novos respondem 503 pedindo o SQL; todo o resto continua normal.
- Comparação de telefone da consulta passou a ser feita já normalizada.

## v153
- **Tempo de consulta (Meus dados):** o campo livre "Tempo médio de consulta" virou a lista **"Tempo de consulta"**: 20 minutos (até 3 consultas por hora), 30 minutos (2 por hora) ou 60 minutos (1 por hora). Sem escolha, vale o padrão de sempre: 30 em 30 minutos. O servidor só grava "20/30/60 minutos" (valor antigo digitado à mão vira o mais próximo: 45 -> 30).
- A escolha muda sozinha a divisão das horas na Minha agenda do painel (1, 2 ou 3 campos por hora reservada) e em "Horários com paciente", e o tempo que a Dora usa para marcar (mesma função `duracao_consulta_min`). Só para quem usa a Dora (quem não usa continua com a agenda de antes).
- Cadastro da Dora: aviso no termo e no cartão da Dora dizendo para preencher o tempo de consulta ou deixar a configuração original (30 em 30 minutos), mostrando o que está valendo. Manual da Dora atualizado.
- Consultas da Dora já marcadas não mudam quando o tempo é trocado depois; só os horários livres.
- Sem SQL novo.

## v152
- **Meus dados sem documento de identidade:** removidos o quadro e o botão "Enviar documento" e a exigência no servidor (o cliente salva sem anexar nada). Documentos já enviados continuam guardados e visíveis ao administrador em Clientes. A rota `/api/perfil/documento` segue existindo, sem uso na tela. Manual do cliente (página) atualizado; o PDF `Manual_do_Cliente_Lifemax.pdf` ainda cita o documento e precisa ser refeito.
- **Editar / Salvar:** os campos ficam travados (fundo cinza) até clicar em "Editar"; "Salvar" grava e trava de novo. Os dois botões aparecem no topo e de novo logo abaixo de "Observações gerais". Cliente com campo obrigatório vazio (cadastro novo) abre já em modo de edição. "Voltar"/"Sair" só salvam automaticamente se estiver editando.
- **Dora:** título "Assistentes de WhatsApp 24H"; no lugar do "Grátis", o selo vermelho "R$ 199" riscado + "/mês" (`static/images/preco-199.png`, a imagem enviada pelo Paulo), com "sem mensalidade" embaixo.
- **Painel do médico:** logo da Lifedoctor menor (32 px) e, abaixo dele, "Seu trabalho merece ser encontrado. Divulgue seu perfil gratuitamente!", sem mudar a altura do cartão.
- Sem SQL novo.

## v151
- **SEO (domínio horistas.lifemaxconsultorios.com.br):** `<meta name="robots" content="noindex, nofollow">` no `<head>` do login, do primeiro acesso e de todas as páginas de administração (`admin_*.html`, 25 arquivos); `<link rel="canonical" href="https://lifemaxconsultorios.com.br/horistas/">` na página inicial pública. Não existe robots.txt, e nada é bloqueado por ele (as páginas precisam ser rastreáveis para o Google ler o noindex).
- Sem SQL novo.

## v150
- **Limite de envio do e-mail (HostGator/Titan):** em 03/12/2026 o servidor recusou com "Sender Hourly Quota Exceeded ... sent_emails=50 out of limit=50" (limite de 50 e-mails por hora da conta contato@lifemaxconsultorios.com.br). O intervalo padrão do envio em Mensagens passou de 15 s para **80 s (45 por hora)**; pode ser trocado no Render pela variável `INTERVALO_ENVIO_SEG`.
- A tela Mensagens **para sozinha após 2 falhas seguidas**, mostra o motivo exato do servidor, o horário em que ele libera novos envios (lido da própria mensagem de erro, em horário de Brasília) e quantos/quais não chegaram a ser tentados.
- Sem SQL novo.

## v149
- **Aviso de e-mail automático em TODOS os e-mails enviados pelo sistema** (campanhas, cobranças, confirmações, teste de SMTP): "Este é um e-mail automático, não responda para este e-mail. Use os canais de contato disponíveis na nossa página www.lifemaxconsultorios.com.br ou pelo WhatsApp da Lana, nossa secretária disponível para clientes 24 horas por dia (WhatsApp 31-99004-3853)". O texto fica em `RODAPE_EMAIL_AUTOMATICO` (`email_service.py`), é sempre acrescentado (o parâmetro `rodape_automatico` não desliga mais) e nunca duplica.
- Campanhas de Mensagens: removidos "basta responder este e-mail" e o cabeçalho Reply-To; o texto do Modelo 3 manda falar com a Lana.
- Sem SQL novo.

## v148
- **Campanhas refeitas com os dois argumentos em cada uma: Dora + consultórios novos.** Os 3 modelos de Mensagens (texto, assunto e arte) agora falam da Dora gratuita e dos consultórios novos com mais horários. As 3 artes (`app/static/campanhas/modelo1-3.png`) foram redesenhadas com os dois assuntos.
- Tela Mensagens mostra a prévia da arte escolhida. A arte (ou a imagem própria anexada) vai **embutida no corpo do e-mail** (Content-ID inline, abaixo da saudação), nunca como anexo.
- Sem SQL novo.

## v147
- **"Não quero receber" (descadastro de marketing).** Cada e-mail de divulgação enviado pela tela Mensagens leva no rodapé "Se não quiser mais receber mensagens de divulgação da Lifemax, clique aqui" com link único e assinado por cliente (`/descadastro/<token>`). O cliente vê uma página de confirmação e, ao confirmar, é marcado `nao_receber_marketing` (com data e origem). Só abrir o link não descadastra. O cabeçalho `List-Unsubscribe` também é enviado.
- Quem está marcado é **pulado** em todos os envios de Mensagens (prévia mostra quem não será enviado; envio devolve a lista de bloqueados). Só marketing: e-mails do sistema (cobrança, reserva etc.) continuam.
- Em Clientes: etiqueta "🚫 Não quer marketing", botões "Não enviar marketing" / "Voltar a enviar marketing" (para quem responder "NÃO QUERO RECEBER" por e-mail) e filtro "Só quem não quer marketing".
- SQL novo: `sql/migration_marketing_descadastro.sql` (3 colunas em `medicos`). Sem o SQL o envio continua funcionando, mas o descadastro não grava.

## v146 — "Marcar / desmarcar todos" em Mensagens (03/12/2026)
- Em Admin > Mensagens, ao escolher "Escolher clientes manualmente" em "Para quem enviar", a lista ganhou a caixa **"Marcar / desmarcar todos"** (com contador "N marcados de M"). Respeita a busca: com um nome digitado, marca/desmarca só os que aparecem. A prévia de destinatários é atualizada de uma vez.
- Corrigido junto: a busca da lista manual não deve tratar a nova caixa como cliente.

## v145 — Campanha de marketing: envio um a um, modelos, saudação formal e contador (03/12/2026)
- **Clientes > "Enviar mensagem para clientes marcados"** mudou: NÃO usa mais cópia oculta (campo e rota da v144 retirados). Os marcados chegam à tela Mensagens já selecionados (grupo "Escolher clientes manualmente") e o sistema envia **um médico por vez, a cada 15 segundos**, até acabar, cada um com o seu nome. A fila é conduzida pela própria tela: precisa ficar aberta; há botão "Parar envio", contagem regressiva e barra de progresso.
- **Mensagens:** novo grupo **"Sem comprar E sem reservar há N dias"** (parou nas duas coisas); saudação **"Prezado(a) Dr(a). Nome completo,"** (padrão; tira "Dr./Dra." duplicado do cadastro) ou "Olá, primeiro nome!"; opção de rodapé "responda NÃO QUERO RECEBER" (marcada por padrão); **3 modelos de campanha** (texto + arte com a foto da Dora e o logo do WhatsApp, em `static/campanhas/modelo1..3.png`) que preenchem assunto, mensagem e arte.
- **Contador do filtro:** ao lado de "Filtrar" (Clientes) e de "Aplicar filtros" (Relatórios: agendamentos, transações, não faturadas) aparece "N encontrados".
- O envio em massa passou a ter o mesmo intervalo de 15 s para qualquer grupo (evita bloqueio por spam).

## v144 — Enviar mensagem para clientes marcados, com cópia oculta (02/12/2026)
- **Admin > Clientes:** caixinha pequena em cada cliente, "Selecionar todos da lista abaixo" no topo (marca só os clientes visíveis, já com os filtros) e o botão **"Enviar mensagem para clientes marcados"**, que abre a tela Mensagens.
- **Admin > Mensagens:** novo campo **"Receber cópia oculta"** abaixo de "Para quem enviar", já preenchido com os e-mails dos marcados (quem não tem e-mail é avisado). Opção "Ninguém" em "Para quem enviar" para usar só esse campo.
- **Envio:** com o campo preenchido, o sistema manda UM e-mail para `contato@lifemaxconsultorios.com.br` (variável opcional `EMAIL_CONTATO`) e todos os clientes recebem em CÓPIA OCULTA: os endereços vão só no envelope do SMTP, nunca nos cabeçalhos nem no corpo, então ninguém vê o e-mail dos outros. Lotes de até 50 endereços por e-mail (limite dos provedores). O admin escreve o título (assunto), a mensagem e, se quiser, uma imagem.
- `email_service.enviar_email` ganhou o parâmetro `copia_oculta`.

## v143 — Filtro "Dora ON / Dora OFF" em Clientes (02/12/2026)
- Em `/admin/clientes` há um novo filtro **Dora** (Todos / Dora ON / Dora OFF), que usa o mesmo estado do botão "Dora ON/OFF" de cada cliente (`dora_liberada`). Combina com os outros filtros e com a busca; é mantido ao ligar/desligar a Dora de alguém.

## v142 — Divulgação da Dora no painel do médico (02/12/2026)
- **Primeira página do médico:** faixa pequena (acima de "Minha agenda") com a foto redonda da Dora, o ícone do WhatsApp, o texto "Conheça a Dora, assistente virtual de WhatsApp da Lifemax" (grátis, 24 h/dia) e o botão **Quero conhecer**, que leva direto ao cartão da Dora em Meus dados (`/painel/dados-pessoais#dora-card`). Mesmas cores e botão arredondado do restante do site. Aparece para todos os médicos.
- **Meus dados > cartão da Dora:** novo bloco **"Divulgue para seus contatos"** com o WhatsApp da Dora (31) 99015-7705, botões "Abrir no WhatsApp" e "Copiar número".
- Imagens novas: `static/images/dora.png` (foto redonda) e `whatsapp.png`.

## v141 — Agenda, Faturamento (cobrança avulsa pelo Asaas) e ajustes nos Relatórios (02/12/2026)
- **Menu do admin:** "Gerar Matriz" virou **Agenda** (abre a mesma tela; de lá continua o botão "Visualizar agenda"; a secretária vai direto à agenda). O botão à direita de Backup (antes "Visualizar agenda") agora é **Faturamento** (só administrador).
- **Faturamento > Gerar cobrança** (`/admin/faturamento`): busca de cliente já cadastrado + valor + horas. O sistema cria no Asaas uma cobrança com link (`billingType UNDEFINED`: o cliente escolhe Pix ou cartão na página segura do Asaas, vence em 7 dias). Ao lado do link: **Copiar link** e **Enviar por e-mail** (com lista de clientes para escolher o destinatário). Lista "Cobranças geradas" com situação (aguardando/pago).
- Ao pagar, o webhook existente credita EXATAMENTE as horas informadas (valor_salas = horas × hora avulsa) e grava a forma usada (Pix/cartão); o valor pago entra em Relatórios > Receitas ("Cobrança avulsa · Nh"). Aviso repetido do Asaas não credita duas vezes.
- SQL: `migration_cobranca_avulsa.sql` (colunas `origem` e `criado_por` em `pagamentos_pix`). O sistema funciona sem ele, mas a lista "Cobranças geradas" fica vazia e o rótulo "Cobrança avulsa" não aparece.
- **Relatórios:** Agendamentos ganhou "Ordenar por > Ordem alfabética" (pelo nome do cliente, sem diferenciar acento); "Mês de ocorrência" ao lado de início/fim (Agendamentos, Transações e Transações ainda não faturadas); Transações: cancelamentos em vermelho (mesmo vermelho de Agendamentos); Horas/consultório: filtro "Por consultórios" (como era) ou "Ordem crescente" (do consultório com menos horas para o com mais).

## v140 — Dora indica horistas por especialidade; agenda por horário com paciente anexado
- **Dora por especialidade (API `GET /api/dora/horista/por-especialidade`):** devolve até 5 horistas que usam a Dora (termo aceito + ON + permitido), com a especialidade igual à pedida (sem acento; "Cardiologia" = "cardiologista") e **pelo menos um horário em aberto**. Quem está com todas as janelas ocupadas não aparece. O lado da Dora (sistema mãe, v1.91.0) passou a usar isso: nas buscas por especialidade ela mostra os horistas junto com os demais, sem dizer de qual sistema é cada um; no menu de botões, se há horista da especialidade com horário, a conversa passa para a Dora com IA.
- **Minha agenda (só quem usa a Dora):** cada hora reservada é dividida nas consultas (tempo de consulta de Meus dados; padrão 30 min). Linha **azul** = com paciente (nome, telefone, selo "Confirmada", botão **Enviar e-mail**; consulta marcada pela Dora aparece com "Agendada pela Dora"); linha **verde** = "Horário livre / Sem paciente agendado" com o botão **Agendar**. Quem não usa a Dora vê a agenda como antes.
- **⋮ de cada horário:** livre → *Anexar paciente* e *Cadastrar paciente neste horário*; ocupado → *Trocar/Anexar paciente* e *Liberar este horário*; consulta da Dora → atalho para Consultas da Dora. Embaixo, as opções da reserva inteira (Reserva confirmada, Cancelar a hora inteira).
- **Anexar paciente:** lista os pacientes cadastrados do médico, com **Buscar por nome** e **Buscar por tel**; ao clicar no nome, o paciente entra no horário e a Dora deixa de oferecê-lo.
- **Cadastrar o seu paciente (só Dora):** abaixo dos dados aparece "Em qual horário colocar este paciente?", com os horários em aberto das reservas futuras; toque marca com ✕ e o paciente já entra naquele horário ao salvar (opcional).
- **SQL novo:** `sql/migration_dora_agenda_pacientes.sql` (coluna `paciente_id` em `horista_slots_ocupados`). Sem o SQL tudo funciona, só não liga o paciente ao horário (o sistema avisa).
- Testes: `teste_v140` (~45 checagens) + `test_dora_horista_especialidade_v1910` no sistema mãe.

## v139 — Dora GRÁTIS, com Termo de Adesão (aceite por senha), manual, limite de 8 cancelamentos e "tem paciente agendado?"
- **Fim da cobrança:** sumiram da tela e das rotas a assinatura (cartão/Pix), "Já paguei" e "Cancelar renovação". O sistema deixou de desligar a Dora por "prazo vencido" (`expirar_vencidas` não é mais chamada). O webhook do Asaas continua respondendo, mas não é mais usado pela Dora.
- **Meus dados → cartão da Dora:** no alto, o texto "A LifeMax está disponibilizando gratuitamente, por tempo indefinido, a Dora…". Botão **Eu desejo utilizar a Dora** abre o **Termo de Adesão** (o texto enviado pelo Paulo, em `app/data/dora_termo_v1.txt`, com Nome e CPF do médico). Só depois de rolar até o fim o botão **Gerar a senha do termo** é liberado; a senha (ex.: K7M2-9QXD) é **individual daquele termo**, aparece com botão **Copiar**, e embaixo há o campo **Cole a senha aqui** e o botão **Iniciar o uso da Dora**. Senha certa = aceite.
- **Registro do aceite** (`dora_contratos`): texto integral que ele leu, nome, CPF, **data e hora (Brasília)**, IP e aparelho; a senha fica só como hash. O médico vê o termo em **Ver o termo aceito** (com opção de imprimir/PDF) e o admin em Cliente → "ver o termo assinado". O aceite grava `medicos.dora_contrato_aceito_em` e liga a Dora (ON + permitir).
- **Regra para a Dora agendar** (`dora_pode_agendar`): termo aceito + Dora ON (admin) + "permitir" marcado + cadastro não bloqueado. O ON do admin sozinho não basta. Cadastro incompleto continua só avisando (Meus dados pisca, campos em vermelho) e não impede.
- **Manual da Dora** (`/painel/dora-manual`): resumo do termo (grátis, 60 dias de aviso, condições, tempo da consulta, agenda é do médico, faltas de pacientes, cancelamentos), com o contador "você já usou N de 8 cancelamentos".
- **Tempo da consulta:** usa o campo "Tempo médio de consulta" de Meus dados (aceita "30 minutos", "45", "1h"…); em branco = **30 min** (2 horários por hora). Só entram janelas que cabem dentro da hora (45 min = 1 por hora).
- **Cancelamentos (só quem aceitou o termo):** até **8 por mês** (mês de Brasília, contados a partir do aceite; cancelamentos feitos pelo admin não contam). Do **9º em diante a hora é perdida, sem reembolso** (a regra das 12 h continua valendo). A tela de reservas avisa antes ("você já usou N de 8") e depois. Quem não usa a Dora: nada muda.
- **"Tem algum paciente agendado?" (só Dora):** depois de reservar uma hora, abre uma janela pequena com a mensagem pedida e, para cada janela de consulta (ex.: 08:00–08:30 e 08:30–09:00), "Sim, tenho paciente" / "Não, deixar em aberto"; botão OK. As marcadas ficam em `horista_slots_ocupados` e **a Dora não as oferece nem agenda**. Dá para corrigir depois em **Horários com paciente** (`/painel/dora-horarios`). Cancelar a reserva apaga as marcações dela.
- **Botões padronizados** (cores do site, mesmo tamanho): cartão da Dora, janela do termo, janela "tem paciente", página Horários e botões da página Consultas da Dora.
- **SQL novo:** `sql/migration_dora_gratis.sql` (colunas em `medicos`, tabelas `dora_contratos` e `horista_slots_ocupados`). Enquanto não for rodado, nada quebra, mas ninguém consegue aceitar o termo. Quem já pagava/estava ON precisa **aceitar o termo** para a Dora voltar a agendar.
- Testes: `teste_v139` (~55 checagens).

## v138 — Quadro de avisos: retirado o selo "Nenhuma consulta nova da Dora"
- O selo só aparece quando há consulta nova ("N consulta(s) nova(s) agendada(s) pela Dora"); sem novas, o topo do quadro fica só com o título. Sem SQL.

## v137 — Quadro de avisos da Dora no painel do médico + nova aparência da página "Consultas da Dora"
- **Painel inicial do médico:** o aviso vermelho foi substituído pelo **Quadro de avisos** (logo antes de "Minha agenda"): selo com a quantidade de consultas novas agendadas pela Dora e **só as 3 últimas consultas marcadas** (data, hora, paciente, "Agendada pela Dora", telefone e sala) e **um único botão "Ver todas/alterar"**, que abre a página para ver, alterar horário ou cancelar. Aparece só para quem tem consultas da Dora ou Dora ON; mais nada do painel mudou.
- **Página Consultas da Dora:** só aparência (cartões com ícone, selo "Nova"/"Cancelada", local com sala e endereço, botões "Alterar horário" e "Cancelar consulta"), usando as cores que o sistema já tem (verde-água, azul-marinho, coral).
- Sem SQL novo e sem mudança de regra. Testes: teste_v137 (inclui "só 3 no quadro" e "botão único").

## v136 — Cartão da Dora redesenhado (Meus dados) e botão ON/OFF nas cores padrão
- **Meus dados → Assistentes de WhatsApp:** novo visual conforme o desenho do Paulo: cabeçalho com ícone e selo "Serviço Ativo/Inativo", cartão da Dora com avatar, preço (R$ 49,00/mês), faixa de situação da assinatura, três botões grandes (cartão, Pix, "Já paguei – confirmar"), "Cancelar renovação" em contorno e a caixa "Permitir que a Dora agende…" com a linha verde "Dora liberada para agendar na sua agenda". Funciona no celular. **Foto da Dora:** hoje aparece um círculo com "D"; para pôr a foto, salvar o arquivo como `app/static/images/dora.png` (aparece sozinho).
- **Admin → Clientes:** botão "Dora ON/OFF" nas mesmas cores de "Liberar acesso" (verde-água #0EA5A0) e "Bloquear acesso" (vermelho #B33).
- Sem SQL novo; sem mudança de regra.

## v135 — Pagamento é o único pré-requisito da Dora; pendências do cadastro viram aviso (não bloqueio)
- **Caso real (02/12/2026):** o médico Paulo estava ON, com caixa marcada, mas sem "valor da consulta particular" e a Dora não o achava. Nova regra do Paulo: o **único pré-requisito é o pagamento** (ON). Especialidade, forma de atendimento e valor da consulta **não bloqueiam mais** a assinatura, a ativação nem a busca da Dora.
- **Aviso ao médico (só quem contratou a Dora / está ON):** faixa vermelha no dashboard listando o que falta; botão **"Meus dados" pisca**; em Meus dados os campos (especialidade, convênios/formas de pagamento, valor da consulta) ficam **em vermelho** com "A Dora precisa desta informação" até serem preenchidos (não impedem salvar). Some sozinho ao preencher.
- Painel das consultas da Dora: mensagens novas (Dora OFF / desativada por ele / falta completar).
- Diagnóstico (v134): os 3 itens de cadastro aparecem como "só alerta o médico; não bloqueia".
- Risco conhecido: com cadastro incompleto, a Dora pode não ter valor/forma de atendimento para informar ao paciente (ela informa o que existir).
- Sem SQL novo. Testes: teste_v134 (~50 verificações; inclui o caso do Paulo).

## v134 — Diagnóstico da Dora (por que ela não acha o médico)
- **Admin → Clientes → "🔎 Diagnóstico da Dora"** (`/admin/dora-diagnostico`, só admin total): digite o nome e veja, médico a médico, cada condição (Dora ON, caixa do médico, autorizado, especialidade, forma de atendimento, valor da consulta) com ✅/❌; se a chave `DORA_API_KEY` está configurada; e as **últimas 30 chamadas da Dora** a este sistema (rota, resposta 200/401/404/500, se enviou chave). Sem chamadas = o problema está no sistema da Dora.
- No sistema mãe (v1.90.2): chave recusada (401/403) deixa de parecer "médico sem agenda" — a Dora diz que não conseguiu consultar e o Paulo é avisado.
- Sem SQL novo.

## v133 — Dora ON/OFF vira o interruptor (pagou = liga, venceu = desliga, admin manda)
- **Interruptor único:** "Dora ON" (`dora_liberada`) basta para a Dora achar e agendar o médico (além da caixa "permitir" do médico, que o pagamento já marca, e do cadastro completo: especialidade, forma de atendimento e valor da consulta particular). A regra antiga "precisa estar com pagamento em dia" saiu da checagem: o pagamento agora **liga** o ON sozinho e o vencimento **desliga**.
- **Pagou (webhook do Asaas ou "Já paguei"):** ON + caixa do médico marcada. **Prazo vencido:** OFF (`expirar_vencidas`, roda ao buscar da Dora, abrir a lista de clientes e abrir Meus dados; cada prazo é desligado uma vez só — `dora_expirado_ate`). **Admin** liga/desliga à mão na lista de clientes a qualquer hora, com ou sem pagamento; religado à mão, o sistema não desliga de novo o mesmo prazo.
- **Plano visível para todos:** o bloco da Dora (R$ 49/mês, cartão/Pix) aparece em Meus dados para **todos** os médicos (senão quem está OFF não teria como pagar). As consultas já marcadas e a faixa vermelha continuam visíveis mesmo com a Dora OFF.
- **Botão:** classes `.dora-btn on/off` com `!important` (🟢 verde ON / 🔴 vermelho OFF).
- **Por que a Dora não achava o médico:** ao tirar a cortesia, o médico sem pagamento deixou de aparecer na busca mesmo com o botão ON.
- SQL novo: `sql/migration_dora_expiracao.sql` (coluna `dora_expirado_ate`). Sem a coluna o sistema segue funcionando, só não desliga os vencidos.
- Testes: teste_v133 (~45 verificações); teste_v130 ajustado (consultas da Dora agora não dão 403 a quem está OFF).

## v132 — Botão "Dora ON/OFF" na lista de clientes, valor da consulta obrigatório, sem cortesia
- **Dora ON/OFF:** botão ao lado do nome do cliente em Admin → Clientes (verde = ON, vermelho = OFF; só admin total). Substitui o botão "liberar Dora" da página do médico. O balão mostra se ela já pode agendar ou o que falta (médico não marcou a caixa, assinatura vencida, falta especialidade/forma de atendimento/valor). Desligar derruba tudo e desmarca a escolha do médico.
- **Valor da consulta particular** (campo já existente em Meus dados, agora com esse nome): sem ele o médico **não consegue assinar a Dora nem ativá-la** (`faltando_para_dora`) e a Dora não agenda.
- **Cortesia removida** (botão, rota e regra): só agenda quem tem assinatura paga. A coluna `dora_cortesia` fica no banco sem uso (nada a rodar).
- **Dora não achava o horista "Paulo":** a causa era o texto do prompt (procurava horista só se o nome não fosse de médico fixo). Corrigido no sistema mãe (v1.90.1): com um nome dito, busca nos dois sistemas e, se achar nos dois, pergunta qual. Se o texto foi salvo em Admin → WhatsApp, é preciso restaurar o padrão ou colar a nova regra.
- Sem SQL novo. Teste: teste_v132 (inclui valor obrigatório, lista ON/OFF, cortesia recusada).

## v131 — Dora com assinatura paga (R$ 49/mês), ciência do paciente, endereço e aviso vermelho; Lana suspensa
- **Lana SUSPENDIDA (30/11/2026):** `LANA_HABILITADA` (padrão 0). Desligada, `/api/lana/*` responde 503 e o admin/painel não mostram a Lana. Para religar: variável `LANA_HABILITADA=1` no Render. Nada do código da Lana foi apagado.
- **Dora só para médico que PAGA:** R$ 49,00/mês (`DORA_PRECO_MENSAL`). Regra única `dora_pode_agendar`: liberada pelo admin **e** ativada pelo médico **e** autorizado **e** (cortesia **ou** `dora_pago_ate` >= hoje) **e** especialidade preenchida **e** forma de atendimento (convênios ou formas de pagamento) preenchida. Sem carência: venceu, a Dora para; para o paciente o médico "não existe" (404 sem motivo, nem o nome é citado).
- **Pagamento (Asaas):** em Meus dados o médico assina por **cartão (recorrente mensal)** ou **Pix** (`asaas_client.criar_assinatura`); "Já paguei — conferir" sincroniza; "Cancelar renovação" mantém o acesso até o fim do período pago. Webhook `/webhooks/asaas` trata PAYMENT_RECEIVED/CONFIRMED, PAYMENT_REFUNDED e SUBSCRIPTION_DELETED/INACTIVATED (idempotente por `asaas_payment_id`). Admin pode dar **acesso grátis (cortesia)** por médico.
- **Paciente:** `horista/agendar` exige `paciente_ciente=true` (paciente sabe como o médico atende: convênios/formas de pagamento) e `endereco_confirmado=true`, senão 400 (`falta_ciencia` / `falta_endereco`). `buscar` devolve `atendimento` (para a Dora ler ao paciente) e `horarios`/`agendar` devolvem `endereco`. **Endereço:** sala com número > 1200 → Av. Barão Homem de Melo, 4500; demais → Rua Gonçalves Dias, 82 (`Config.ENDERECO_*`).
- **Painel do médico:** faixa **vermelha** no alto "NOVA(S) consulta(s) agendada(s) pela Dora" (dia, paciente, telefone, horário); na agenda/reserva aparece "👤 hora — paciente · telefone (agendada pela Dora)". Médico pode alterar o horário, mas o sistema o instrui a **ligar para o paciente**; o aviso ao paciente também fica pendente para a Dora.
- SQL: `sql/migration_dora_assinatura.sql` (colunas dora_cortesia, dora_assinatura_*, dora_pago_ate; tabela dora_pagamentos; consultas_horista: visto_em, ciente_atendimento, endereco). Ordem no Neon: historico_dados → lana → agenda_dora → dora_assinatura.
- Testes: teste_v131 (~35 verificações com Asaas simulado); regressão v100/118/121/127/128/130 ok. NÃO testado: Asaas real (cartão recorrente sem dados de cartão, eventos SUBSCRIPTION_*), Dora real chamando a API, e-mails reais, WhatsApp fora da janela de 24h.

## v130 — Agenda simples de pacientes para a Dora (médicos horistas liberados)
- **Regra do Paulo (26/11/2026):** o Lifedoctor tem agenda completa, mas é contratada à parte; os horistas ganham uma agenda pequena aqui, só para a Dora marcar pacientes. Aparece no painel do médico **somente se o admin liberou a Dora** (e a Dora só agenda se o médico também ativou a caixa em Meus dados). A Dora **não oferece horistas por especialidade**: continua oferecendo só os médicos do Lifedoctor; só procura o horista **quando o paciente diz o nome**.
- **Como funciona:** a Dora só marca dentro das horas de consultório que o médico **já reservou** (reservas não canceladas, de hoje em diante); cada hora é dividida em janelas de `horista_duracao_consulta_min` (padrão 30 min). Tabela `consultas_horista` (`sql/migration_agenda_dora.sql`), com índice único (médico, data, horário) para duas pessoas não pegarem o mesmo horário.
- **API da Dora (mesma `DORA_API_KEY`):** `GET /api/dora/horista/buscar?nome=` (mín. 4 letras, máx. 3 resultados, só médicos liberados+ativos; não há busca por especialidade) · `GET /horista/horarios?medico_id&de&ate` · `POST /horista/agendar` {medico_id, data, horario, paciente_nome, paciente_telefone} · `GET /horista/consultas?paciente_telefone=` · `POST /horista/cancelar` e `/horista/remarcar` (exigem o telefone do paciente) · `GET /horista/avisos-pendentes` + `POST /horista/avisos/<id>/feito`. Máx. 3 consultas futuras por telefone.
- **E-mail ao médico** a cada consulta marcada, remarcada ou cancelada (`email_service.notificar_consulta_dora`).
- **Reserva do consultório cancelada** (`reserva_service._efetivar_cancelamento`): as consultas dessa reserva são canceladas, o médico é avisado e cada paciente fica em "aviso pendente" para a Dora avisar (avisos-pendentes). Médico cancelando uma consulta pelo painel também gera aviso pendente.
- **Painel do médico:** link "Consultas de pacientes marcadas pela Dora" (só liberados) → `/painel/consultas-dora` (lista dos últimos 30 dias em diante, botão Cancelar). Médico não liberado: 404 e nenhuma menção no painel.
- Testes: teste_v130 (≈35 verificações, incluindo 6 pacientes disputando o mesmo horário: só 1 consegue); regressão v100/118/121/127/128/129 ok. NÃO testado: a Dora real (outro projeto) chamando a API; e-mail real pelo Titan; remarcação/cancelamento pelo WhatsApp.
- Para ligar: rodar `migration_agenda_dora.sql` no Neon (depois de `migration_lana.sql`); no admin, liberar a Dora para o médico de teste; ele marca a caixa em Meus dados.

## v129 — Lana atende médicos (senha própria, e-mail com código, disponibilidade e reserva com SIM)
- **Liberação pelo administrador (regra final do Paulo, 26/11/2026):** Lana e Dora só funcionam para médicos marcados pelo admin; **todos começam bloqueados**. Na página do médico (Admin > Clientes > ver) há dois botões: "Lana" e "Dora" (liberar/bloquear; só admin total). Médico não liberado: o painel dele fica **idêntico ao de sempre** (nenhuma menção no HTML nem no JavaScript), as rotas dele respondem 403 e a Lana recusa (403 `lana_nao_liberada`, inclusive no código por e-mail). Liberada a Lana: aparece o bloco da senha da Lana em Meus dados. Liberada a Dora: aparece a caixa "permitir que a Dora agende/remarque/cancele" (`dora_ativa`; bloquear a Dora no admin também desliga a escolha do médico). Colunas `lana_liberada`, `dora_liberada`, `dora_ativa` (em `migration_lana.sql`). A caixa da Dora só grava a escolha: **a agenda de pacientes ainda não existe**, então ela ainda não tem efeito.
- **Decisões do Paulo (26/11/2026):** a Lana atende os médicos neste sistema; identifica o médico por uma **senha própria da Lana** (diferente da senha do site); depois da senha envia a disponibilidade/fotos; ao alugar, mostra o resumo e só reserva e debita as horas **depois do SIM** do médico; esqueceu a senha → **código de 6 dígitos por e-mail, só para o e-mail já cadastrado** (a senha não pode ser enviada: é guardada só como hash). A Dora segue só para pacientes (ver "Pendente" abaixo).
- **Meus dados > "Senha da Lana (WhatsApp)":** o médico cria/troca a senha (mín. 6 caracteres; pede a senha do site para confirmar; exige telefone cadastrado, pois é por ele que a Lana o reconhece). Rota `POST /api/perfil/senha-lana`.
- **API `/api/lana/*`** (header `X-API-Key` = `LANA_API_KEY`; sem a variável, tudo recusado; isenta de CSRF): `POST /identificar` {telefone, senha} → token de 30 min (assinado; deixa de valer se a senha da Lana mudar); `GET /consultorios` (fotos, sem token); `GET /disponibilidade?consultorio_id&data` (token em `X-Medico-Token`); `POST /previa` (resumo: sala, horários, preço/cortesia, saldo; não grava); `POST /reservar` (exige `confirmado_pelo_medico=true`; usa `reserva_service.reservar_por_hora`: mesmo saldo, conflito, contrato, matriz e e-mails do site); `POST /esqueci-senha` {telefone, medico_aceitou=true} (código vai ao e-mail cadastrado; devolve só o e-mail mascarado; máx. 3 por hora; vale 15 min); `POST /redefinir-senha` {telefone, codigo, nova_senha} (5 tentativas; uso único).
- **Segurança:** 5 senhas erradas = bloqueio de 15 min + aviso aos admins; senha e código só como hash; tabela `lana_acoes` registra identificações, bloqueios, códigos e reservas; migration `sql/migration_lana.sql` (colunas `lana_*` em `medicos`, tabelas `lana_codigos_senha` e `lana_acoes`).
- `reserva_service.horarios_livres()` agora é compartilhada (Dora e Lana). E-mail do código: `email_service.notificar_codigo_lana`.
- Testes: teste_v129 (≈45 verificações: liberação/bloqueio pelo admin e painel limpo para não liberados, chave, sem senha, bloqueio, token adulterado/antigo, prévia sem gravar, reserva só com SIM, conflito, saldo insuficiente, código errado/vencido/reuso/limite, e-mail só ao cadastrado, Dora intacta); regressão v100/114/118/119/121/127/128 ok. NÃO testado: a Lana real (outro projeto) chamando a API; envio real do e-mail do código pelo Titan; reserva com as regras de contrato/dados pessoais/matriz reais (no teste foram neutralizadas).
- (Dora: agenda de pacientes criada na v130.)
- Para ligar: Render > Environment > `LANA_API_KEY` (chave longa, igual à configurada no projeto da Lana); rodar `migration_lana.sql` no Neon.

## v128 — Proteções de dados (após incidente de outro sistema)
- **Arquitetura (Etapa 1):** dados em tabelas normais no Neon (Postgres), acessadas só pelo servidor Flask (a string do banco nunca vai ao navegador). Não há cópia local de dados de negócio no navegador, nem "salvar tudo de uma vez": cada gravação é por registro. Não existe polling pesado.
- **Banco fora do ar ≠ "senha inválida":** login de admin e de médico mostram "Problema de conexão" quando o banco falha (antes: o admin podia cair no fallback ADMIN_PASSWORD e a lista de usuários fora do ar parecia vazia). `usuarios_admin_service` só ignora "tabela inexistente" (42P01), qualquer outro erro sobe. Erro de banco em qualquer página → tela amigável 503 (JSON em /api/).
- **Trava contra encolher (servidor, `pg_query.py`):** UPDATE/DELETE sem filtro é bloqueado (`OperacaoPerigosaBloqueada`); DELETE em tabela crítica (medicos, reservas, pagamentos_pix, creditos_transacoes, consultorios, usuarios_admin, pacotes_horas_avulsas, precos, unidades, termos_aceite) que atingiria mais de 20 linhas é bloqueado antes de executar.
- **Várias pessoas ao mesmo tempo:** saldo de créditos agora é atualizado em uma única instrução atômica (`saldo = saldo + x`), sem ler-e-gravar; confirmação de pagamento Asaas "reivindica" o pagamento (só um processo credita, mesmo com webhook duplicado/simultâneo; se o crédito falhar, desfaz a reivindicação).
- **Histórico automático:** tabela `historico_dados` (`sql/migration_historico_dados.sql`, incluída no INSTALL_ALL). Cópia completa (formato do Backup) a cada hora, guarda 48 h; cópias manuais/"antes_restaurar" ficam 7 dias. Não guarda se as linhas caírem abaixo de 50% da última cópia boa (registra "bloqueado" e avisa os admins). Fio em segundo plano com trava do Postgres (só um servidor copia). `historico_service.py`.
- **Admin > Backup > "3. Histórico automático":** lista data/hora/origem/linhas/tamanho; Guardar cópia agora; Baixar; Restaurar (digitar RESTAURAR; antes guarda a versão atual). Restaurar do arquivo também guarda a versão atual antes. Restauração = mesclar (nada é apagado).
- **/recuperar:** página de emergência sem login de admin (só senha master `ADMIN_MASTER_PASSWORD`, 15 min): histórico, baixar, restaurar com RESTAURAR; mostra o motivo real se o banco estiver fora.
- **Aviso de versão nova:** `/versao.json` (`Config.VERSAO_SISTEMA`, env `VERSAO_SISTEMA`, atualizar a cada versão) + `static/js/versao.js` injetado em toda página; a cada 3 min confere; se mudou: recarrega sozinho, ou mostra faixa "Atualizar agora" se houver campo digitado/janela aberta.
- **Testes nunca em produção:** `LIFEMAX_TESTE=1` faz o sistema recusar conectar em banco que não seja local/que seja neon.tech.
- Testes: teste_v128 (22 verificações) + Playwright do aviso de versão; regressão v114/118/119/121/124/127 ok. NÃO testado: Neon real (restauração por console), execução do agendador por horas seguidas, banco muito grande (cópia > 60 MB é recusada).

## v127 — API somente leitura de receitas mensais (para o sistema financeiro)
- Nova rota `GET /api/financeiro/receitas-mensais?de=AAAA-MM&ate=AAAA-MM` (sem parâmetros: últimos 12 meses, incluindo o atual; máximo 60 meses; formato errado ou 'de' > 'ate' = 400).
- Proteção: variável `FINANCEIRO_API_TOKEN` no Render + cabeçalho `Authorization: Bearer <chave>` (comparação em tempo constante). Sem a variável no servidor: 503 (rota desligada; chave vazia nunca é aceita). Sem cabeçalho/chave errada/chave na URL/sessão de admin sem chave: 401 `{"erro":"não autorizado"}`. Sem CORS. Limite de 60 chamadas por minuto.
- Resposta: `{"empresa":"Biomax","moeda":"BRL","geradoEm":"...-03:00","meses":[{"mes":"2026-10","receita":12345.67,"quantidade":42}, ...]}`. Todo mês do período aparece (receita 0.0 se não houve). Só totais: nenhum dado de cliente.
- Mesmos números do relatório Receitas do admin: usa a mesma consulta (`relatorios_service.listar_receitas`: pagamentos com status 'pago', mês pela data local de pagamento, fuso de São Paulo). Novas funções: `relatorios_service.receitas_mensais` e `meses_do_periodo`. Rota em `app/routes/api_financeiro.py`. Somente leitura (só SELECT; POST/PUT/DELETE = 405). Sem mudança de banco.
- Teste (teste_v127): 503/401 (7 casos), centavos (0,10+0,20+100,10 = 100,40), pagamento de 31/10 23:30 conta em outubro, pendente/cancelado/expirado fora, nenhum dado pessoal, e os totais de 4 meses batem com o HTML de /admin/relatorios?tipo=receitas&mes=...
- Para ligar: Render > Environment > `FINANCEIRO_API_TOKEN` = uma chave longa e aleatória (guardar também no sistema financeiro).

## v126 — Dashboard do admin sem os botões repetidos
- Removido do Dashboard o bloco "Operação" (atalhos Gerar Matriz, Visualizar agenda, Consultórios, Clientes, Especialidades, Horas, Alterar valores, Relatórios, Usuários, Backup), que repetia o menu do topo. Ficam: menu do topo, avisos (clientes aguardando liberação / médicos novos), números do painel e Reservas recentes. Limpo também o CSS desses atalhos.
- O único atalho que fica é uma linha "Especialidades e gênero dos profissionais — Ver →" (a Especialidades não faz parte do menu do topo).
- Testes: Dashboard abre (390 e 1280 px), sem rolagem lateral; regressão v118, v119 e v121 OK. Sem mudança de banco.

## v125 — Menu do topo do admin padronizado (11 botões iguais, sem corte)
- Os 11 botões (Dashboard, Gerar Matriz, Consultórios, Clientes, Mensagens, Horas, Alterar valores, Relatórios, Usuários, Backup, Visualizar agenda) agora têm UM só desenho para todas as telas: mesmo tamanho, mesma cor (branco com letra azul) e o botão da tela atual em verde-água. Antes era uma faixa com rolagem lateral (botões cortados no celular) e a tela de Relatórios tinha um menu próprio com só 8 botões.
- Sem rolagem lateral: no celular os botões ficam em grade de 3 colunas; no tablet em 6 colunas; no computador, todos em uma única linha. A secretária vê só os botões que pode usar (5), com o mesmo formato.
- O Dashboard passou a mostrar o mesmo menu (os atalhos coloridos continuam abaixo). Relatórios passou a usar o topo padrão.
- Código: novo templates/_admin_menu.html (estilo e lista de botões num lugar só, usado por _admin_topo.html e pelo Dashboard); removidas as regras antigas de admin-padrao.css e do admin_relatorios.html. Sem mudança de banco.
- Testes: 12 telas x 3 larguras (390, 768, 1280 px): 11 botões, mesma altura/largura/cor, nada cortado e sem rolagem lateral; regressão v114, v118, v119, v121 e v124 OK. Não testado: a visão da secretária no navegador (só a lista de botões, por renderização).

## v124 — "Testar o envio de e-mail" (Admin > Mensagens)
- Novo cartão no topo de Admin > Mensagens: digite seu e-mail e clique em "Enviar teste". O sistema tenta conectar, entrar e enviar, e mostra na tela a ETAPA que falhou, o erro exato, uma dica do que conferir e o servidor/remetente em uso (a senha nunca aparece). Rota: POST /admin/mensagens/testar-smtp; função email_service.testar_smtp.
- Motivo: no log do Render só aparecia erro de e-mail em caso de falha e a saída podia ficar retida; agora o erro é visível na tela. O print de erro do envio também passou a usar flush e mostra o tipo do erro.
- Sem mudança de banco. Testes locais: variáveis vazias, destino inválido, servidor inexistente, servidor sem STARTTLS e a página (OK). NÃO testados: login recusado e envio bem-sucedido (precisam de um servidor SMTP real).

## v123 — Manual do cliente com o e-mail contato@lifemaxconsultorios.com.br
- O manual (página /manual e PDF) passou a citar contato@lifemaxconsultorios.com.br como remetente dos e-mails automáticos (a conta criada no Titan/HostGator). Nada mais mudou. Para o envio funcionar, no Render: SMTP_HOST=smtp.titan.email, SMTP_PORT=465, SMTP_USER=EMAIL_FROM=contato@lifemaxconsultorios.com.br, SMTP_PASSWORD=senha da conta; no Titan, ligar "Ative o Titan em outros aplicativos" (acesso de terceiros) e deixar a verificação em duas etapas desligada.

## v122 — Manual do cliente refeito (página /manual e PDF)
- Página "Manual" (botão sob o logo) e PDF `static/docs/Manual_do_Cliente_Lifemax.pdf` (anexado ao e-mail de primeiro acesso) reescritos com o passo a passo completo: primeiro acesso/senha, Meus dados + documento de identidade obrigatório, contrato digital (inclui "contrato no escritório"), compra de horas (Pix/cartão), aguardar liberação, reservar e cancelar (regra das 12 h), outras opções do painel, e-mails do sistema e contato da Patricia (31-99754-6473).
- Novo capítulo "E-mails do sistema": informa que as mensagens automáticas saem de contato@lifemax.com.br, que não se deve responder e que vale olhar o spam. (O envio em si depende das variáveis SMTP_* no Render.)
- A tabela de preços da página continua vindo do banco; o PDF não traz valores (para não desatualizar).
- Arquivos: templates/manual_cliente.html, static/docs/Manual_do_Cliente_Lifemax.pdf. Sem mudança de banco.

## v121 — Aviso de médicos novos (30 dias), aba "Mensagens" e e-mail da Lifemax
- Dashboard do admin: faixa vermelha "N médicos entraram nos últimos 30 dias: nomes (data)" com botão "Ver lista →". Lista de Clientes ganhou o filtro "Entraram há menos de [__] dias".
- Nova aba "Mensagens" (menu do admin): escolhe o grupo (todos ativos, com saldo, sem saldo, aguardando liberação, entraram nos últimos N dias, sem comprar há N dias, sem reservar há N dias, ou clientes escolhidos à mão), escreve assunto e mensagem (imagem opcional, 3 MB), vê quantos receberão (e quem está sem e-mail) e envia. Envio um e-mail por cliente (não expõe endereços), em lotes de 8 pela tela, com barra de progresso. Cada e-mail começa com "Olá, [primeiro nome]!", termina com a assinatura "Equipe Lifemax Consultórios" e leva Responder-para = e-mail de contato. Histórico dos últimos 40 envios na própria aba (usa a tabela emails_enviados, migration_emails_enviados.sql).
- E-mail do sistema: continua configurado só por variáveis no Render (SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, EMAIL_FROM). Novidades: variável opcional `EMAIL_RESPOSTA` (para onde vão as respostas; padrão = EMAIL_FROM); porta 465 agora usa SSL direto (antes só funcionava STARTTLS/587); tempo limite de 25 s por envio. A aba avisa em vermelho enquanto o SMTP não estiver configurado.
- Arquivos: email_service.py, config.py, admin.py, _admin_topo.html, admin_mensagens.html (novo), admin_dashboard.html, admin_clientes.html. Teste: teste_v121 + visual 390/1200 px OK (e-mail simulado).

## v120 — Consultórios do admin agrupados por endereço e em cartões separados
- Admin > Consultórios: a lista agora é dividida por unidade (faixa azul com nome, endereço e quantidade de salas) e cada consultório é um cartão próprio com borda e sombra: no topo o NOME da sala em destaque + etiquetas (andar, nº de fotos, Ativo/INATIVO); no meio as fotos à esquerda e os campos à direita (no celular, um embaixo do outro); embaixo os botões Salvar/Fotos/Matriz/Excluir. Antes as fotos ficavam acima do nome e se misturavam com os botões da sala anterior.
- Salas inativas ficam com cartão e cabeçalho avermelhados. Os filtros por unidade continuam.
- Arquivos: admin.py (agrupamento), admin_consultorios.html. Teste: visual 390/1280 px + teste_v102/v104/v119 OK.

## v119 — Filtros da lista de clientes com dias digitados e saldo
- Lista de Clientes: no lugar dos botões fixos "sem comprar/reservar há +30 dias", agora há campos para digitar os dias: "Sem comprar há [__] dias" e "Sem reservar há [__] dias" (1 a 3650), mais "Saldo: Todos / Com saldo / Sem saldo" e a caixa "Só aguardando liberação". Os filtros se combinam entre si e com a busca por nome/telefone/e-mail; "Limpar filtros" volta ao normal. Mostra quantos clientes foram encontrados.
- "Com saldo" = saldo em horas maior que zero (o número que aparece na coluna Saldo); "Sem saldo" = zero.
- Regras dos dias iguais à v113: quem nunca comprou/reservou conta a partir do cadastro; só clientes ativos. Links antigos (?filtro=sem_compra_30) continuam funcionando; o atalho do dashboard "Ver lista para liberar" também.
- Ao liberar/bloquear, alterar saldo ou enviar link na lista, a tela volta mantendo os filtros.
- Arquivos: admin.py, admin_clientes.html. Teste: teste_v119 + visual 390/1200 px OK.

## v118 — Quadro "Especialidades" (quantos médicos por especialidade e por gênero)
- Novo botão "Especialidades" no dashboard do admin (atalhos de Operação) e na lista de Clientes. Abre /admin/especialidades: total de médicos ativos, total de mulheres (feminino), homens (masculino) e "não identificado"; abaixo, cada especialidade com a contagem e, ao abrir, a lista dos médicos.
- O cadastro não tem gênero: o sistema DEDUZ pelo primeiro nome (regra simples para nomes brasileiros; "Dra."/"Dr." valem na hora) e marca "deduzido". O admin corrige qualquer médico no seletor (Feminino / Masculino / Automático); a correção fica em `medicos.genero` e atualiza os totais. Nomes que não dá para deduzir ficam "não identificado" (não chuta).
- Especialidades escritas de formas diferentes só em maiúsculas/acentos são somadas; médicos sem especialidade aparecem como "Não informada". Só médicos ativos.
- Migração (opcional, só para salvar correções): `sql/migration_genero_medico.sql`. Sem ela o quadro funciona (por dedução) e, ao tentar corrigir, o sistema avisa para rodá-la.
- Arquivos: especialidades_service.py (novo), admin.py, admin_especialidades.html (novo), admin_dashboard.html, admin_clientes.html. Teste: teste_v118 + visual 390/1200 px OK.

## v117 — Aviso de cada cadastro novo (Dora) e limite de 10 contratos digitais por mês
- Todo cadastro novo pelo site (/primeiro-acesso) já avisava os admins pela Dora (WhatsApp); agora o aviso também diz o contrato: "vaga X de 10 deste mês" ou "CONTRATO PRESENCIAL".
- Limite mensal (variável opcional `AUTENTIQUE_LIMITE_MES`, padrão 10 = plano gratuito da Autentique). Os 10 primeiros cadastros novos do mês recebem contrato digital; do 11º em diante o contrato é PRESENCIAL: o sistema não cria documento na Autentique, avisa a Dora para deixar o contrato impresso no escritório, manda e-mail ao médico ("contrato disponível no escritório") e mostra a mensagem no painel dele. O médico NÃO fica travado para reservar (continua dependendo apenas da liberação de acesso pelo admin).
- Admin: na lista de clientes aparece "Contratos digitais deste mês: X de 10" e a etiqueta "Contrato presencial (escritório)"; na ficha: "Baixar contrato para imprimir" (PDF com linhas de assinatura) e "Marcar como assinado no escritório".
- A contagem usa o maior entre as vagas distribuídas no mês e os documentos já criados na Autentique no mês (não conta documentos de teste).
- Migração: `sql/migration_contrato_assinatura.sql` (novas colunas `contrato_presencial` e `contrato_vaga_mes`). Sem rodar a migração, tudo segue digital como antes.
- Arquivos: autentique_service.py, auth.py, admin.py, api_dora.py, config.py, _aviso_contrato.html, admin_clientes.html, admin_cliente_visualizar.html. Teste: teste_v117 (12 cadastros) + anteriores OK.

## v116 — Cliente já liberado nunca é barrado nem cobrado por dados
- Regra: médico com acesso liberado pelo admin (autorizado) é cliente. Para ele o sistema NÃO exige dados novos: a reserva nunca é barrada por cadastro incompleto, "Meus dados" não pisca, o aviso de "cadastro pendente" não aparece, e salvar "Meus dados" não exige campos nem documento de identidade (os asteriscos e o aviso de obrigatório também somem da tela).
- Continua valendo só para cadastro novo ainda não liberado (campos obrigatórios + documento para salvar). O contrato digital, quando exigido, ainda precisa dos dados para gerar o PDF.
- Arquivos: reserva_service.py (exige_dados_pessoais), medico_painel.py, painel_dados_pessoais.html. Testes: teste_v116 OK; v106/v114 ajustados para cadastro novo.

## v115 — Busca de clientes sem acento e aviso do documento mais completo
- Admin > Clientes: a busca agora ignora acentos e maiúsculas ("camara" acha "Câmara") e aceita telefone com ou sem máscara.
- O aviso "enviou o documento de identificação" (WhatsApp) agora diz se o médico está AGUARDANDO LIBERAÇÃO ou já liberado e traz telefone e e-mail.
- Arquivos: admin.py, medico_painel.py. Teste: teste_v115 (+ v113, v114) OK.

## v114 — "Meus dados" volta a piscar; documento de identidade obrigatório para salvar
- Causa do botão não piscar: os botões no padrão novo (v108) usam `!important` em fundo e sombra, o que anulava a animação. Agora a animação usa `filter` (gira o tom para vermelho + brilho vermelho), que não é anulado. Pisca 3 vezes ao abrir o painel.
- O botão também pisca (e o aviso de cadastro pendente lista "documento de identidade") quando só falta o documento.
- Salvar "Meus dados" exige o documento anexado: sem ele o servidor devolve erro 400 e NADA é gravado. Na tela, o quadro do documento fica vermelho; se o médico já escolheu o arquivo e não clicou em "Enviar documento", o sistema envia automaticamente ao salvar.
- Se a migração do documento (v100) ainda não foi rodada no Neon, a exigência é ignorada para não travar o cadastro de todos.
- Arquivos: medico_painel.py, documentos_medico_service.py, painel_medico.html, painel_dados_pessoais.html. Testes: teste_v114 (+ visual) e v106 ajustado OK.

## v113 — Filtros na lista de clientes e atalho no dashboard
- Dashboard do admin: o aviso "clientes aguardando liberação" agora tem o botão "Ver lista para liberar →", que abre a lista de clientes já filtrada só nos que precisam ser liberados.
- Lista de clientes: filtros em botões — Todos, Aguardando liberação, Sem comprar há +30 dias, Sem reservar há +30 dias — cada um com a contagem. Funcionam junto com a busca por nome.
- Cada cliente mostra "Última compra" e "Última reserva". Compra = pagamento Pix pago, crédito de horas ou compra de créditos. Reserva = reserva não cancelada (data em que foi marcada). Quem nunca comprou/reservou conta a partir da data do cadastro (cliente novo de poucos dias não aparece). Só clientes ativos entram nos filtros de +30 dias.
- Arquivos: admin.py, admin_clientes.html, admin_dashboard.html. Teste: teste_v113 OK.

## v112 — Assinatura não reconhecida, liberar sem contrato, deletar cliente na lista
- "Já assinei": a conferência agora também reconhece o documento concluído pelo arquivo assinado, grava no log da Render quantas assinaturas a Autentique devolveu e, quando ainda não consta, mostra "Conferi o contrato final XXXXXX: 0 de 1 assinatura concluída" (ajuda a ver se foi assinado outro documento, como o e-mail antigo de teste).
- "Liberar acesso" (lista de clientes): se o cliente ainda não assinou, pergunta e, ao confirmar, libera E deixa de exigir o contrato — ele reserva normalmente.
- Botão "Deletar cliente" em cada linha da lista (só Administrador). Pede para digitar o nome; só apaga quem não tem saldo nem histórico (regra já existente); senão avisa e sugere "Bloquear acesso".
- Arquivos: autentique_service.py, admin.py, admin_clientes.html, _aviso_contrato.html. Teste: teste_v112 + v108/v109 OK (Autentique simulada).

## v111 — Contrato da Autentique definitivo por padrão
- Antes: sem a variável AUTENTIQUE_SANDBOX no Render, o sistema criava contratos de TESTE. Agora o padrão é DEFINITIVO; só vira teste se existir AUTENTIQUE_SANDBOX=1.
- Não precisa criar nenhuma variável nova no Render. Basta subir a v111 e usar "Gerar novo contrato" na ficha do médico.
- Arquivos: config.py, autentique_service.py.

## v110 — Mensagem clara quando o e-mail do contrato não sai
- Ao reenviar "Assinar contrato", se o e-mail não puder ser enviado, o sistema agora diz o motivo: SMTP não configurado no Render, ou limite de reenvios da Autentique (tentar novamente em alguns minutos).
- Admin: o aviso mostra o motivo e o link de assinatura para repassar ao médico.
- O botão "Assinar contrato" continua funcionando mesmo sem e-mail.
- Arquivos: autentique_service.py, medico_painel.py, admin.py. Testes: teste_v108 e teste_v109 OK (e-mail e Autentique simulados).

## v109 — Gerar novo contrato (admin) e indicador do modo da Autentique
- Ficha do cliente (Admin > Clientes > Visualizar), quando o contrato está pendente: botão "Gerar novo contrato" (descarta o documento atual, p.ex. de teste, e envia um novo ao médico; recusa se já assinou) e linha "Sistema em MODO TESTE/DEFINITIVO" (mostra também se o contrato atual é de TESTE).
- Reenviar e-mail NÃO cria documento novo: só manda de novo o link do documento existente.
- Sem mudança de banco. Arquivos: routes/admin.py, services/autentique_service.py, templates/admin_cliente_visualizar.html.

## v108 — Botões no padrão da primeira página; reenviar e-mail "Assinar contrato"
- Novo `static/css/botoes-lifemax.css` (incluído em todas as telas, exceto a inicial, que já tem o visual próprio): botão primário em degradê ciano/petróleo com brilho, secundário branco com contorno luminoso, perigo (excluir/bloquear) vermelho com brilho; passar o mouse intensifica o brilho. Só mudam cores, contorno, brilho e cantos; tamanhos e posições seguem os de cada tela. Botões funcionais pequenos (fechar, setas, abas, horários da grade) não foram alterados. Classes utilitárias `lm-primario`, `lm-secundario`, `lm-perigo` para botões novos.
- Removidos os emojis na frente do texto de botões/links-botão (ex.: Salvar, Enviar documento, Assinar contrato, Histórico, Editar) e os ícones desenhados nos botões de ação do painel (`.btn-pad`, `.btn`). Ícones de cartões de navegação, menu inferior e da página inicial foram mantidos.
- Contrato: botão "Reenviar e-mail" no aviso do médico e "Reenviar e-mail "Assinar contrato"" na ficha do cliente (admin). `autentique_service.reenviar_contrato`: manda o e-mail do próprio sistema ("Assinar contrato — Lifemax", com o link) e também pede o reenvio à Autentique (`resendSignatures`; ela limita reenvios muito seguidos, e o e-mail do sistema sai mesmo assim). Quantas vezes o cliente pedir (limite de segurança: 20 por hora por cliente). Se o SMTP não estiver configurado, o médico recebe aviso e o botão de assinar com o link.
- Sem mudança de banco. Arquivos: static/css/botoes-lifemax.css (novo), 34 templates (link do CSS e emojis), services/autentique_service.py, routes/medico_painel.py, routes/admin.py, templates _aviso_contrato.html e admin_cliente_visualizar.html.

## v107 — Contrato da Autentique: de teste para definitivo
- Documento criado em modo teste (sandbox) não tem valor jurídico e a Autentique o apaga em alguns dias. Para valer: no Render, variável `AUTENTIQUE_SANDBOX` = `0` (ou `false`).
- Nova coluna `medicos.contrato_sandbox` (migração: `sql/migration_contrato_assinatura.sql`, idempotente; marca como "teste" tudo que já existia). Quando o sistema está em modo DEFINITIVO, contratos marcados como teste são tratados como não enviados/não assinados (só na leitura, `supabase_client.ajustar_contrato_sandbox`): o médico volta a precisar assinar e o próximo "Enviar contrato" cria um documento DEFINITIVO. Assinatura de teste não libera reserva no modo definitivo.
- Em modo teste, assinar o contrato de teste continua liberando a reserva (para poder testar o fluxo).
- Sem a migração rodada, o envio continua funcionando (grava sem a marca).
- Arquivos: sql/migration_contrato_assinatura.sql, services/autentique_service.py, services/supabase_client.py, routes/admin.py.

## v106 — "Meus dados": botão piscando, novo nome do campo e salvar só com tudo preenchido
- Painel do médico: enquanto o cadastro estiver incompleto, o botão "Meus dados" pisca em vermelho 3 vezes ao abrir o painel (animação CSS `piscar-vermelho`; sem movimento para quem usa "reduzir animações": fica com contorno vermelho fixo). Some quando o cadastro está completo.
- Campo "Especialidade" passou a se chamar "Especialidade/Campo de trabalho" (tela Meus dados, aviso, mensagem "faltam: ...", texto do primeiro acesso). O dado continua na mesma coluna (`especialidade`); contrato/PDF não foram alterados.
- Salvar em "Meus dados": só grava se TODOS os obrigatórios estiverem preenchidos (telefone, e-mail, especialidade/campo de trabalho, CPF/CNPJ, CEP, rua, número, bairro, cidade, UF). Os que faltam ficam em vermelho (borda, rótulo e mensagem "Preencha este campo para poder salvar."), a tela rola até o primeiro e o vermelho some ao digitar. Obrigatórios marcados com * vermelho.
- Regra também no servidor (`POST /api/perfil/dados-pessoais` devolve 400 com `campos_faltando`), então não dá para burlar. Espaços em branco contam como vazio.
- Ao sair da página (Voltar, Sair, menu inferior) com obrigatório vazio: nada é salvo e o sistema pergunta se deseja sair mesmo assim.
- Efeito colateral: cliente antigo com cadastro incompleto precisa completar os obrigatórios para conseguir salvar QUALQUER alteração em "Meus dados" (já não podia reservar sem eles).
- Sem mudança de banco. Arquivos: routes/medico_painel.py, services/reserva_service.py, templates painel_medico.html, painel_dados_pessoais.html, primeiro_acesso.html.

## v105 — Nova aparência da página inicial (2ª versão, a partir do modelo do Paulo)
- `home_reserva_horas.html` refeita conforme o modelo: foto da recepção com a médica como fundo do topo (`static/images/hero-recepcao.jpg`, espelhada para a médica ficar à direita, ~160 KB) com degradê azul-petróleo à esquerda e embaixo; logo OFICIAL da Lifemax (`static/images/logo-light.png`, o mesmo do topo do admin) em placa branca arredondada, seguido da palavra "CONSULTÓRIOS" em ciano; fonte Poppins (Google Fonts); quatro botões grandes arredondados com brilho ciano, ícone e seta (Entrar preenchido, os outros em vidro escuro com borda luminosa); agenda e cartões de benefícios no mesmo estilo (fundo escuro, bordas com brilho).
- TEXTOS INALTERADOS (conferido por comparação automática: nenhuma palavra removida ou acrescentada). A palavra "profissional" do título aparece em ciano; os botões que ficavam no cabeçalho foram para o topo da página.
- Celular: texto, foto da médica em faixa própria, botões em coluna, agenda e benefícios; sem rolagem lateral (390, 820, 1280 e 1440 px testados).
- Sem mudança de banco. Arquivos: templates/home_reserva_horas.html, static/images/hero-recepcao.jpg.

## v104 — Fotos da recepção de cada endereço; nome "Avantgarde Motors"
- Referência do Estoril corrigida para "Em frente à Avantgarde Motors" (telas, páginas públicas e banco: a migração atualiza também quem já tinha o texto antigo).
- Nova coluna `unidades.fotos` (text[]), criada por `sql/migration_unidades.sql` (rodar de novo no Neon; é idempotente).
- Admin > Consultórios: bloco "Fotos da recepção de cada endereço" com um botão por unidade -> `/admin/unidades/<id>/fotos` (envio de várias fotos JPG/PNG/WEBP, excluir). Armazenadas no Neon Storage em `unidades/<id>/`. Admin e secretária.
- As fotos aparecem em miniatura logo abaixo de cada endereço (tela de escolha do médico `/turnos` e página pública `/consultorios`); ao clicar, ampliam em tela cheia (setas, ESC e clique fora fecham) -- parciais `_fotos_unidade.html` e `_lightbox_unidade.html`.
- Sem a coluna (migração não rodada): telas funcionam sem fotos e o envio mostra aviso para rodar a migração.
- Arquivos: sql/migration_unidades.sql, services/supabase_client.py, routes/admin.py, app/__init__.py, templates admin_unidade_fotos.html (novo), _fotos_unidade.html (novo), _lightbox_unidade.html (novo), admin_consultorios.html, turnos_unidades.html, consultorios_publicos.html.

## v103 — Contrato da Autentique no modelo "Biomax / assinatura só do cliente"
- Modelo enviado pelo Paulo (`Contrato_Biomax_Authentic_Assinatura_Somente_Cliente.docx`). As cláusulas 1ª a 9ª foram comparadas por programa com o texto do sistema: idênticas (32 de 32 linhas).
- PDF enviado à Autentique (`pdf_service.gerar_pdf_contrato(..., assinatura_externa=True)`) agora segue o modelo: contratada **BIOMAX SERVICES LTDA** (CNPJ 29.478.011/0001-63), dados do contratante (nome, CPF/CNPJ, registro, especialidade, endereço, e-mail, telefone) preenchidos dentro do texto, e fecho "Declarações e assinatura eletrônica" com assinatura só do contratante. Texto da contratada em `contrato_service.CONTRATADA_ASSINATURA_*`.
- O aceite interno (tela de termo e PDF "Baixar contrato" dos clientes atuais) NÃO mudou: continua citando Lifemax Coworking Eireli, versão 2.0.
- "Local e data" sai como "Belo Horizonte/MG, na data da assinatura eletrônica registrada pela plataforma" (a data real fica no certificado da Autentique).
- Sem mudança de banco. Arquivos: services/pdf_service.py, services/contrato_service.py.

## v102 — Duas unidades (Funcionários e Estoril)
- Nova tabela `unidades` (nome, endereço, referência, ordem) e coluna `consultorios.unidade_id`. Migração: `sql/migration_unidades.sql` (cria as 2 unidades — Funcionários: Rua Gonçalves Dias, 82; Estoril: Av. Barão Homem de Melo, 4494, Sl 1403, em frente à Avantgarde Motors — e coloca todos os consultórios existentes em Funcionários). Pode ser rodada mais de uma vez.
- Médico: ao clicar em "Reservar consultórios" (`/turnos`) aparece primeiro a tela com os dois endereços (`turnos_unidades.html`); ao escolher, abre a grade só daquela unidade (`/turnos?unidade=ID`, `/api/turnos/grade?unidade=ID`), com faixa do endereço e link "Trocar unidade". O saldo de horas vale nas duas unidades.
- Admin > Consultórios: seletor de unidade ao cadastrar (obrigatório), ao editar (permite mover o consultório de unidade) e filtro por unidade na lista. Admin > Visualizar agenda: filtro por unidade (`/admin/api/matriz/grade?unidade=ID`). Secretária: permissões inalteradas.
- Endereço correto da unidade no painel do médico (reservas) e na mensagem/e-mail de confirmação de consulta (`mapa_endereco_por_consultorio`).
- Páginas públicas: `/consultorios` mostra os 2 endereços (Estoril atualizado); fotos filtradas por unidade; Estoril mostra "em breve" até ter fotos.
- Segurança: se a migração ainda não foi rodada, tudo funciona como antes (sem tela de unidades, um endereço só).
- Arquivos: sql/migration_unidades.sql, services/supabase_client.py, services/reserva_service.py, routes/turnos.py, routes/admin.py, routes/medico_painel.py, app/__init__.py, templates turnos_unidades.html (novo), turnos.html, admin_consultorios.html, admin_matriz_visualizar_agenda.html, painel_medico.html, consultorios_publicos.html.

## v101 — Contrato digital (Autentique) obrigatório para reservar

- **Quem assina**: só o médico que se cadastra SOZINHO (`/primeiro-acesso` → `criar_medico(..., exige_contrato=True)`). Clientes antigos, cadastrados ou importados pelo admin **não exigem** (`medicos.exige_contrato=false`, padrão da coluna). O admin pode **Dispensar contrato** (só perfil Administrador).
- **Fluxo**: aviso amarelo no painel e na grade (`_aviso_contrato.html`) → **Assinar contrato** (`POST /api/perfil/contrato/enviar`): exige "Meus dados" completo, gera o PDF com os dados do médico (`pdf_service.gerar_pdf_contrato(..., assinatura_externa=True)`), cria o documento na Autentique com **1 signatário** (o médico, por e-mail) e guarda `contrato_autentique_id/link/enviado_em` (não duplica: documento pendente é reaproveitado, pois cada um gasta um dos 10 gratuitos/mês). **Já assinei** (`POST /api/perfil/contrato/verificar`) consulta a Autentique (`document(id){signatures{signed{created_at}}}`) e grava `contrato_assinado_em`. Sem webhook (a doc da Autentique avisa que webhooks podem exigir plano corporativo; consulta sob demanda).
- **Bloqueio**: `reserva_service._checar_pode_alugar_avulso` lança `ContratoPendenteError` (403 nas rotas de turnos e na API Dora) quando `exige_contrato` e não assinou; antes de barrar, confere na Autentique. Reserva feita pelo admin não é barrada. O termo interno (`termo_service`) é dispensado de quem assina pela Autentique; o contrato assinado o substitui.
- **Admin**: selo ✍️ (assinado / aguardando assinatura / não enviado) na lista; card "Contrato digital" em Visualizar com **Verificar assinatura** e **Dispensar contrato**; link "conferir no CFM" ao lado do registro profissional informado. Faixa **MODO TESTE** na lista enquanto `AUTENTIQUE_SANDBOX=1`.
- **Config (Render)**: `AUTENTIQUE_API_TOKEN` (token em painel.autentique.com.br/perfil/api) e `AUTENTIQUE_SANDBOX` (padrão **1** = documentos de teste, sem custo; trocar para **0** para valer).
- **Conferência automática do CRM: não implementada** — não há API oficial gratuita verificada; só existem serviços pagos de terceiros e só cobrem médicos (CFM); foto de documento pode ser falsa. A liberação segue manual (documento + selos).
- **Pendências manuais**: rodar `sql/migration_contrato_assinatura.sql` no Neon (e a da v100); testar 1 contrato em sandbox e depois 1 real. **A integração foi testada só com a Autentique simulada** (formatos conforme a documentação).

## v100 — Médico novo precisa de liberação; documento de identidade arquivado

- **Liberação do médico novo**: o auto-cadastro público (`/primeiro-acesso`) volta a criar o médico com `autorizado=False` (`auth.primeiro_acesso`). Ele entra, completa dados, **pode comprar horas**, mas não reserva até o administrador clicar em **Liberar acesso** em Admin > Clientes (mecanismo que já existia: `reserva_service.NaoAutorizadoError`, faixa vermelha no painel/grade do médico, aviso no dashboard). Médicos existentes não mudam; quem o admin cadastra/importa segue nascendo autorizado.
- **Documento**: card "Documento profissional" em Meus dados (`painel_dados_pessoais.html`, `POST /api/perfil/documento`). PDF/JPG/PNG (conferido pelo conteúdo, não pelo nome), máx. 4 MB; fotos são reduzidas no navegador (1800 px, JPEG). Um documento por médico; reenviar substitui. Guardado no banco (tabela `documentos_medico`, bytea, `sql/migration_documentos_medico.sql`) — **nunca em bucket público**. O médico só vê que enviou; não baixa de volta.
- **Admin**: lista de Clientes mostra o selo **📄 Documento enviado / Sem documento** ao lado de **Autorizado / Aguardando liberação**; "Liberar acesso" pede confirmação extra se não há documento (não bloqueia). Em Visualizar: card "Acesso e documento" com **Abrir documento** (`GET /admin/clientes/<id>/documento`, `Cache-Control: no-store`) e **Excluir documento** (`POST .../documento/excluir`) — ambos só perfil **Administrador** (`_admin_total`); a secretária vê apenas o selo. `documentos_medico_service.obter` lê via psycopg2 direto (o `PgClient` converteria bytea em texto).
- **Backup**: `documentos_medico` fica **fora** do backup JSON (`backup_service._TABELAS_FORA_DO_BACKUP`) — dado sensível e pesado; depende do backup do próprio Neon. Excluir um cliente apaga o documento junto (cascade).
- Aviso aos administradores (WhatsApp, já existente) quando o médico envia o documento e no auto-cadastro.
- **Pendência manual**: rodar `sql/migration_documentos_medico.sql` no Neon. Atenção ao espaço do plano Neon (documentos de ~0,3–1 MB cada).
- **Assinatura digital de contrato (não implementada)**: ver recomendação na conversa (Autentique: plano gratuito 10 documentos/mês; API cobrada por uso). Hoje vale o aceite do termo já registrado no sistema.

## v99 — Clientes: "Histórico contato", "Editar" na lista e "Excluir cliente"

- **Histórico contato** (botão 📬 na lista de Clientes → `/admin/clientes/<id>/historico-contato`, `admin_cliente_contato.html`): mostra o **último e-mail enviado** (data/hora de Brasília, endereço, assunto, situação) e a lista dos envios para o e-mail atual do cliente. "Enviado" = servidor SMTP aceitou; não garante entrega (Hotmail/Outlook costuma mandar para o lixo).
- **Registro de e-mails**: nova tabela `emails_enviados` (`sql/migration_emails_enviados.sql`, também no `INSTALL_ALL.sql` regenerado). `email_service.enviar_email` grava cada tentativa (`enviado` / `falhou` / `nao_configurado`) via `_registrar_envio` — nunca quebra o envio (se a migração não foi rodada, só escreve no log e a tela avisa). Consulta: `email_service.historico_envios_para(email)` (casa pelo endereço, sem diferenciar maiúsculas). **Não há registro de e-mails anteriores à v99.** Cobre todos os e-mails do sistema (link de acesso, recibos, promoções em lote, avisos), pois o registro está no ponto único de envio.
- **Editar** (botão ✏️ na lista → tela já existente `/admin/clientes/<id>/editar`): botão de salvar agora se chama **Confirmar**; "Voltar/Cancelar" volta para a lista de Clientes.
- **Excluir cliente** (rodapé da tela Editar, só perfil Administrador, rota `POST /admin/clientes/<id>/excluir`, `_admin_total`): exige digitar o nome exato + confirmação do navegador. `supabase_client.excluir_medico` só apaga se o saldo for zero e o banco aceitar o DELETE (sem reservas, compras, transações etc.; senão a chave estrangeira recusa e nada é apagado). Para quem tem histórico, usar "Bloquear acesso". Remove também tokens de link de acesso órfãos.
- Impacto: nenhuma rota existente mudou de comportamento além do texto/destino de cancelar da tela Editar; secretária continua sem excluir (403) mas edita e vê o histórico de contato.
- **Pendência manual**: rodar `sql/migration_emails_enviados.sql` no Neon (sem ela o histórico fica vazio e a tela avisa).

## v98 — Visualizar agenda: botões "Reservar" e "Cancelar"

- **Reservar** (`admin_matriz_visualizar_agenda.html`): liga o modo, o admin clica num horário **livre** → tela com lista de médicos + busca por nome + caixa **"Debitar no saldo de horas do cliente"** (já marcada) → clica no médico → tela de confirmação (médico, consultório, dia/hora, horas a debitar, saldo atual) → **Confirmar** e a célula passa a ficar reservada (1 hora).
- **Cancelar**: liga o modo, clica num horário **reservado** → tela com médico, dia/hora e a caixa **"Reembolsar hora para o médico"** (marcada). Se faltar **menos de 12h**, a caixa fica desmarcada/desabilitada com o aviso de que o saldo não será devolvido; se a reserva foi feita sem débito, também não há o que devolver. **Confirmar** cancela e devolve (ou não) a hora.
- Os três modos (Bloquear, Reservar, Cancelar) são exclusivos entre si.
- **Rotas** (`admin.py`, `@_admin`): `GET /admin/api/matriz/medicos`, `POST /admin/api/matriz/reservar`, `GET /admin/api/matriz/reserva/<id>` (dados p/ cancelar), `POST /admin/api/matriz/reserva/cancelar`.
- **Regras** (`reserva_service.py`): `reservar_por_hora(..., debitar=True)` — sem débito não exige saldo e grava transação de valor 0 (aparece no histórico como "Agendamento (sem débito)"; cancelar essa reserva não reembolsa nada). `cancelar_reserva_admin(id, reembolsar=True)`; `reserva_dentro_de_12h` expõe a regra de 12h. Reserva do admin ignora autorização/cadastro incompleto do médico (regra já existente), mas respeita data passada, conflitos e Semana Padrão.
- Perfil Secretária também pode reservar/cancelar (a tela de Visualizar agenda já era dela). Sem migração de banco.

## v97 — Histórico com saldo na página do próprio médico

- O quadro **Histórico** do painel do médico (`painel_medico.html`) agora mostra o mesmo extrato do admin: data/hora, operação (compra, agendamento, cancelamento, reembolso, ajuste), consultório, horas, **saldo após** (em horas) e quem fez ("Você" ou o nome do usuário do admin). Antes mostrava só recarga/uso/ajuste, as últimas 50 e sem cancelamentos.
- Lógica única em `relatorios_service.historico_medico` (usada pelo painel do médico e por Admin > Clientes > Histórico). O painel a busca em paralelo com as demais consultas (`medico_painel.painel`).
- Sem migração de banco.

## v96 — Correção: pacote com desconto creditava horas a menos

- **Bug (Dr. Gustavo, 30/10/2026)**: comprou 48h e o saldo subiu só ~33h. O saldo é guardado em R$ e convertido em horas pelo preço da hora avulsa (R$ 65, do pacote de 6h); o pacote de 48h custa R$ 45/h (R$ 2.160) e creditava só os R$ 2.160, que valem 33h a R$ 65. Afetava os pacotes de 12h, 24h e 48h (o de 6h não).
- **Correção** (`creditos_service.valor_credito_pacote`, usada em `webhooks_asaas.confirmar_pagamento_e_creditar`): o saldo agora recebe `horas × preço da hora avulsa` (48h = R$ 3.120 = 48h). O valor realmente pago continua em `pagamentos_pix` (Receitas, recibo). A transação de compra passa a gravar o valor creditado.
- **Compras já feitas**: `sql/diagnostico_pacotes_credito_a_menos.sql` (só leitura, lista os afetados) e `sql/correcao_pacotes_credito_a_menos.sql` (credita a diferença com uma linha "Correção de crédito do pacote", ajusta o saldo_apos das movimentações seguintes e o saldo atual; idempotente; testada em Postgres local).
- Limitação conhecida: o saldo continua sendo em R$; se o valor/hora do pacote de 6h for alterado em "Alterar valores", o saldo em horas de todos os médicos é reconvertido.

## v95 — Saldo de horas em cada linha do Histórico do cliente

- Tela `/admin/clientes/<id>/historico`: nova coluna **"Saldo após"** (em horas) em cada operação.
- Cálculo: `listar_transacoes` passou a devolver `saldo_apos_rs` (saldo em R$ gravado na transação); a rota converte em horas com a mesma regra das outras telas (saldo ÷ preço da hora avulsa, arredondado para baixo). Cancelamento sem transação não mexe no saldo e repete o saldo da linha anterior (ordem cronológica).
- O campo extra não afeta Relatórios > Transações. Sem migração de banco.

## v94 — Botão "Histórico" em cada cliente

- **Lista de Clientes**: novo botão **📜 Histórico** em cada linha (e "Ver histórico completo" dentro da tela Visualizar).
- **Nova tela** `GET /admin/clientes/<id>/historico` (`admin_cliente_historico.html`): todas as operações do médico até hoje (compras, agendamentos, cancelamentos, reembolsos, ajustes do admin), com saldo atual, contagem por tipo e ordem (recentes ou antigas primeiro). Usa `relatorios_service.listar_transacoes` (o mesmo extrato do Relatório > Transações), sem limite de período.
- `listar_transacoes` passou a buscar só as reservas do médico quando filtrado por ele (mais rápido com muitos cadastros).
- Sem migração de banco.

## v93 — "Configurar e-mail" (e-mails promocionais para médicos)

- **Tela Clientes (`admin_clientes.html`)**: o botão do topo "Enviar e-mail para clientes" virou **"📧 Configurar e-mail"**; cada linha ganhou também o botão **"📧 Configurar e-mail"**, que abre o mesmo painel já com aquele médico marcado.
- **Painel**: assunto, texto, anexo de **até 5 fotos** (5 MB cada; mostra os nomes escolhidos), seleção de destinatários e botão **Enviar**.
- **Rota `POST /admin/api/clientes/enviar-email-lote`** (`admin.py`): aceita `imagens` (várias; o campo antigo `imagem` continua valendo). Valida: só imagens, máx. 5, máx. 5 MB. As fotos vão embutidas no corpo (`cid:promo0..N`, na ordem escolhida). Um e-mail por médico (não expõe endereços), com o rodapé automático. Retorna enviados / sem e-mail / falhas.
- Sem migração de banco. O envio depende do SMTP configurado.

## v92 — Horário livre em verde claro nas telas do admin
- Gerar Matriz (`admin_matriz.html`) e Visualizar agenda (`admin_matriz_visualizar_agenda.html`): a cor dos horários livres/disponíveis (variável `--verde`, que era um azul bem claro #EAF4FF) passou a ser verde claro #D3F2DF com borda verde #86D4A6; a bolinha "Livre"/"Disponível" da legenda acompanha. Reservas (azul), bloqueios (azul-escuro) e demais estados não mudaram. A Grade de Turnos do médico já usava verde claro com contorno verde.

## v91 — Transações: extrato completo
- Relatórios > Transações lista TODAS as operações: compra de horas, agendamento, cancelamento (com ou sem reembolso — vem do evento da reserva cancelada), reembolso de cancelamento e alteração de saldo de horas pelo admin (acréscimo/subtração manual, com sinal ± e o usuário que fez). Operação "Reserva de horas" renomeada para "Agendamento".
- Data e hora em horário de Brasília (antes: UTC — um lançamento à noite caía no dia seguinte e podia sumir de filtro por data).
- Filtro Usuário: "O próprio cliente", cada usuário do admin e "Administrador (sem identificação / login antigo)" (alterações feitas antes da coluna `criado_por` ou com o login antigo). Cancelamento feito pelo admin conta como feito pelo usuário "Administrador".
- Arquivos: services/relatorios_service.py, routes/admin.py, templates/admin_relatorios.html.

## v90 — Relatórios: sai "Transações faturadas", entra "Horas / consultório"
- Removida a aba "Transações faturadas" (rota `tipo=faturadas` deixa de existir; link antigo cai em Agendamentos). `relatorios_service.listar_faturamento` agora só lista as não faturadas (parâmetro `faturadas` removido). Emissão de NF e "Transações ainda não faturadas" inalteradas.
- Nova aba "Horas / consultório" (`/admin/relatorios?tipo=horas_consultorio&mes=AAAA-MM`): escolher o mês atualiza sozinho; lista todos os consultórios ativos com as horas agendadas no mês e o número de reservas, mais o total. Conta reservas não canceladas pela DATA de uso (turno = horas do turno; hora avulsa = quantidade_horas); reservas manuais do admin na Matriz não entram. Função `relatorios_service.horas_por_consultorio`.
- Arquivos: routes/admin.py, services/relatorios_service.py, templates/admin_relatorios.html.

## v89 — Relatórios > Transações com filtros e ordenação
- Filtros: período (data), Consultório (das reservas ligadas à transação), Usuário (quem fez: um usuário do admin/secretária numa alteração de saldo, ou "o próprio cliente"), Médico (cliente) e Operação (Compra de horas / Alteração de saldo de horas pelo admin / Reembolso de cancelamento / Reserva de horas). Ordenar por: ocorrência (mais recente/antiga), consultório, usuário ou operação.
- Colunas: Ocorrência | Usuário | Médico (cliente) | Operação (+ "por <usuário>" nas alterações do admin) | Consultório | Qtd Horas com sinal (+/−).
- Quem alterou o saldo: nova coluna `creditos_transacoes.criado_por` (sql/migration_transacoes_usuario.sql, também em INSTALL_ALL.sql), gravada por Admin > Cliente > Alterar saldo. Sem a migração o sistema grava a alteração normalmente, só sem o nome (alterações antigas/sem nome aparecem como "Administrador").
- Arquivos: services/relatorios_service.py, services/creditos_service.py (registrar_transacao), routes/admin.py, templates/admin_relatorios.html.

## v88 — Admin > Horas: Saldo de horas mensal
- Card "Horas na praça (mês)" renomeado para "Saldo de horas mensais" (vendidas − utilizadas do mês).
- Novo botão/aba "Saldo de horas mensal" em Horas (`/admin/horas?visao=saldo_mensal&ano=AAAA`): tabela com a "Horas na praça (total)" no fim de cada mês do ano escolhido (campo Ano, troca sozinho). O saldo de cada mês é reconstruído a partir do saldo atual dos médicos desfazendo as transações posteriores (`creditos_service.horas_na_praca_por_mes`); o mês atual bate com o card "Horas na praça (total)"; meses futuros mostram "—". Aba "Resumo do mês" volta à tela anterior.
- Filtro de mês sem botão "Aplicar": escolher o mês já atualiza o resultado.
- Arquivos: routes/admin.py, services/creditos_service.py, templates/admin_horas.html.

## v87 — Reembolso nas horas utilizadas/na praça + setas da semana fixas
- Admin > Horas: o reembolso de cancelamento (transação tipo 'ajuste' com descrição "Reembolso por cancelamento...") agora é DESCONTADO das horas utilizadas (no mês em que o reembolso foi feito, respeitando a data de início da contagem). Ajustes manuais do admin continuam fora da conta. "Horas na praça" do mês (vendidas − utilizadas) passa a refletir o reembolso; "horas na praça" total já vinha do saldo atual dos médicos, que inclui o reembolso. Arquivo: services/creditos_service.py (`estatisticas_horas`, `_somar_vendidas_e_utilizadas`).
- Grade de Turnos: a barra com as setas ← → da semana e o mês fica fixa no alto (position: sticky) enquanto o médico rola a tela; compacta no celular. Arquivo: templates/turnos.html.

## v86 — Rótulo "CRM/Correspondente"
- O campo CRM passou a se chamar "CRM/Correspondente" em Meus dados, no cadastro/visualização de cliente do admin, no PDF do contrato (linha "Registro profissional") e nas mensagens de salvamento. Só o rótulo mudou; o campo no banco continua `crm`.

## v85 — "Meus dados" sem erro interno
- `creditos_service.atualizar_dados_pessoais`: telefone já usado por outro cliente (campo único no banco) → mensagem clara; erros do banco (duplicado, obrigatório, formato, coluna inexistente, outros) viram mensagem amigável na tela e ficam no log do servidor (`[dados_pessoais] erro ao salvar...`) em vez de "erro interno". Cadastro inexistente também tratado.
- A tela já exibia `erro` das respostas 400, sem mudança de front.

## v84 — Relatórios > Receitas sempre por mês
- Receitas (visões Pagamentos e Profissionais) abre sempre num mês: o mês atual (fuso Brasília) ou o escolhido em `mes=AAAA-MM`; mês inválido volta ao atual. Removidos os campos "de/até" e "Últimos 120 dias"; entram setas ← → de mês e "Mês atual". O CSV exporta o mês exibido. Filtros de profissional/cliente preservados ao navegar.
- Arquivos: routes/admin.py (relatorios), templates/admin_relatorios.html.
- Também nesta versão: backup_service trata colunas de intervalo (tstzrange) e tipos desconhecidos.

## v81 — Backup/restauração e limpeza de pagamentos de teste
- Admin > "Backup" (menu + atalho no Dashboard; só Administrador; protegido pela senha master, 15 min): (1) "Baixar backup agora" gera `backup_lifemax_AAAA-MM-DD_HH-MM.json.gz` com TODAS as tabelas do schema public (médicos, reservas, pagamentos, consultórios, valores, usuários admin, fotos no banco...). (2) "Restaurar backup": envia o arquivo, exige digitar RESTAURAR + confirmação; modo mesclar (upsert pela chave primária, nada é apagado), numa única transação (falhou = nada muda).
- Tipos especiais: colunas de intervalo (tstzrange etc.) são salvas como texto e voltam ao tipo certo; qualquer tipo desconhecido vira texto em vez de derrubar o backup.
- Arquivos: services/backup_service.py (novo), routes/admin.py (`/admin/backup`, `/backup/baixar`, `/backup/restaurar`), templates/admin_backup.html (novo), admin_usuarios_master.html (título parametrizável).
- sql/limpeza_testes_receitas.sql: uso único, apaga 3 pagamentos de teste (22/10 R$390; 23/09 e 11/09 R$20) de Receitas e a transação da compra de 6h de 22/10 (Horas vendidas de outubro 30 → 24). Identifica por nome/valor/data (não depende da coluna horas_pacote). Trava: só apaga se achar exatamente 3. Não altera saldo de ninguém.

## v80 — Admin: "Alterar valores"
- Novo botão "Alterar valores" no menu do admin (e atalho no Dashboard), só para perfil Administrador (secretária não vê nem acessa — 403). Rota `/admin/valores` (GET/POST).
- A página lista as opções de "Opções para contratação" (tabela `pacotes_horas_avulsas`: 6h/12h/24h/48h): um campo de valor por hora para cada opção, total calculado (horas × valor/hora) ao vivo, botão "Publicar novos valores" com confirmação.
- Validação (`creditos_service.validar_novos_valores_pacotes`): valor > 0 e ≤ R$ 10.000, aceita vírgula/ponto, pacote maior nunca com valor/hora maior que o menor. Gravação em `atualizar_valores_pacotes` (valor_hora, valor_total, atualizado_em).
- Efeito: painel do médico, janela de compra, manual do cliente e preço de reserva (valor/hora do MENOR pacote) passam a usar os novos valores imediatamente. Pagamentos já gerados mantêm o valor cobrado.
- Sem migração de banco. Arquivos: routes/admin.py, services/creditos_service.py, templates/admin_valores.html, _admin_topo.html, admin_dashboard.html.

## v79 — Login mais rápido e horários vagos destacados
- Painel do médico (`/painel`, destino do login): as ~10 consultas ao banco agora rodam em paralelo (ThreadPoolExecutor, 4 trabalhadores) em vez de uma após a outra.
- Tela de login (GET): acorda o banco e abre conexão em segundo plano (`pg_query.aquecer_banco`) enquanto a pessoa digita. Pool de conexões: min 2 / máx 25, com keepalive.
- Hash de senha NÃO foi enfraquecido (scrypt do Werkzeug mantido).
- Grade de Turnos: horário vago ganhou contorno verde discreto (#5DBFA9) e sombra leve; destaque mais forte ao passar o mouse. O contorno do modo "Reservar" continua.
- Arquivos: routes/medico_painel.py, routes/auth.py, services/pg_query.py, templates/turnos.html.

## v78 — Legibilidade do modal "Ver foto"
- Bloco "Descrição" com fundo verde bem claro (#EAF7F5), borda suave, sombra e texto azul-marinho legível; "Sem foto cadastrada" também com fundo claro. Causa: `--bege` em turnos.html é azul escuro. Arquivo: app/templates/turnos.html.

## v77 — Primeiro nome nos horários reservados
- Grade de Turnos (médicos logados): horário ocupado por outro profissional mostra só o PRIMEIRO NOME (antes "Reservado"); o próprio médico segue vendo "Você". Sobrenome e demais dados nunca saem da API (`/api/turnos/grade` devolve só `{nome: primeiro}`). Sem nome → continua "Reservado". Horários bloqueados pelo admin seguem "Reservado".
- Admin/secretária (Visualizar agenda / Matriz) inalterados: nome completo e demais dados.
- A vitrine pública (sem login) não exibe agenda. Arquivos: app/routes/turnos.py, app/templates/turnos.html (legenda).

## v76 — Recibo automático e aviso de e-mail automático
- Recibo de pagamento: a cada compra de horas confirmada (PIX/cartão, via webhook Asaas ou consulta manual) o médico recebe e-mail com data/hora, horas, valor, forma e código do pagamento. Idempotente (pagamento já pago não reenvia). Só é enviado se o médico tiver e-mail cadastrado.
- Rodapé padrão em TODOS os e-mails (`email_service.enviar_email`, `RODAPE_EMAIL_AUTOMATICO`): informa que é automático, que não se deve responder/escrever para o endereço e que se usem os canais da Lifemax. Exceção: confirmação de consulta ao paciente (`rodape_automatico=False`), pois o paciente fala com o médico.
- Arquivos: app/services/email_service.py, app/routes/webhooks_asaas.py.

## v75 — Descrição do consultório em "Ver foto"
- Grade de Turnos (médico): o modal "Ver foto" mostra, abaixo das fotos, um bloco com o rótulo "Descrição" e o texto cadastrado em Admin > Consultórios (admin ou secretária). Quebras de linha preservadas.
- Se a descrição estiver vazia (ou só espaços), o bloco não aparece.
- Arquivo: app/templates/turnos.html. Sem mudança de banco ou de API.

## v73 — Horas restaurada, com contagem zerada
- Admin > Horas voltou ao formato completo (filtro por mês, horas vendidas/utilizadas/na praça do mês e totais) — só perfil Administrador. Os contadores de vendidas/utilizadas passaram a contar apenas movimentos a partir de 22/10/2026 — primeiro dia com agendamentos liberados; compras e reservas feitas em outubro para novembro contam (`creditos_service.DATA_INICIO_CONTAGEM_HORAS`; pode ser mudada pela variável HORAS_INICIO_CONTAGEM no Render). "Horas na praça (total)" continua sendo o saldo real de todos os profissionais hoje. Nenhum dado foi apagado do banco.
