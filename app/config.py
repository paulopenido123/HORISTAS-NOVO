"""
Configurações centrais do projeto.
Todas as chaves sensíveis vêm de variáveis de ambiente (.env) — nunca
deixe API keys direto no código.
"""
import os
from dotenv import load_dotenv

load_dotenv()

# O Google, na resposta do token OAuth (login com Google e Google Agenda),
# costuma devolver o "scope" reformatado (reordenado, e às vezes com
# "email"/"profile" abreviados junto da URL completa) -- diferente,
# caractere por caractere, do que foi pedido. Por padrão a biblioteca
# oauthlib trata isso como um ERRO ("Scope has changed") e cancela o
# login, mesmo sendo uma reformatação inofensiva do Google, não uma
# falha de verdade. Essa variável desliga essa checagem estrita. SEM
# isso, "Entrar com Google" falha silenciosamente com a mensagem
# genérica "Não consegui confirmar sua conta Google agora" -- precisa
# ser definida ANTES de qualquer client OAuth ser criado, por isso fica
# aqui no topo do config.py (o primeiro arquivo carregado pelo app).
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class Config:
    # v128: versão publicada (atualizar a cada versão nova; /versao.json mostra isso e o navegador avisa quem está com aba velha)
    VERSAO_SISTEMA = os.getenv("VERSAO_SISTEMA", "v151")
    # --- WhatsApp Cloud API (Meta oficial) ---
    WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN")
    WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID")
    WHATSAPP_VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN")
    WHATSAPP_API_VERSION = os.getenv("WHATSAPP_API_VERSION", "v21.0")

    # --- API pro assistente de WhatsApp "Dora" (pedido do Paulo em
    # 21/09/2026) -- a Dora roda num projeto Flask SEPARADO deste (o do
    # Lifemax/Lifedoctor) e chama os endpoints /api/dora/* deste sistema
    # de horistas pra: identificar se quem está falando é médico
    # cadastrado aqui (por telefone), consultar saldo/tryout, reservar
    # horário de consultório em nome do médico, e listar fotos de
    # consultório. Toda chamada precisa do header "X-API-Key" batendo
    # com essa variável -- sem ela configurada, os endpoints recusam
    # QUALQUER chamada (ver app/routes/api_dora.py _exigir_api_key).
    DORA_API_KEY = os.getenv("DORA_API_KEY")
    # v129: chave da Lana (assistente de WhatsApp que atende médicos). Sem ela, /api/lana/* recusa tudo.
    LANA_API_KEY = os.getenv("LANA_API_KEY")
    # v131: a Lana está SUSPENSA por enquanto (decisão do Paulo em 30/11/2026). Para religar: LANA_HABILITADA=1 no Render.
    LANA_HABILITADA = os.getenv("LANA_HABILITADA", "0") == "1"
    # v131: assinatura da Dora (R$/mês) e endereços usados pela Dora
    DORA_PRECO_MENSAL = float(os.getenv("DORA_PRECO_MENSAL", "49.00"))
    ENDERECO_GONCALVES_DIAS = os.getenv("ENDERECO_GONCALVES_DIAS", "Rua Gonçalves Dias, 82 — Belo Horizonte")
    ENDERECO_BARAO_HOMEM_DE_MELO = os.getenv("ENDERECO_BARAO_HOMEM_DE_MELO", "Av. Barão Homem de Melo, 4500 — Belo Horizonte")
    # v127: chave da API somente leitura de receitas mensais (sistema financeiro). Sem ela, a rota fica desligada (503).
    FINANCEIRO_API_TOKEN = os.getenv("FINANCEIRO_API_TOKEN")

    # (Chaves/modelos de IA -- Claude, OpenAI, Gemini -- removidos em 19/10/2026:
    # todo o recurso de IA saiu do sistema a pedido do Paulo.)

    # --- Banco de dados (Neon — Postgres serverless) ---
    # Migrado do Supabase em 10/09/2026 (pedido do Paulo). DATABASE_URL é a
    # "connection string" que o Neon mostra na tela do projeto, algo como:
    #   postgresql://usuario:senha@ep-xxxxx.us-east-2.aws.neon.tech/neondb?sslmode=require
    # Cole ela inteira aqui (ou no painel de configuração do painel.py).
    DATABASE_URL = os.getenv("DATABASE_URL")

    # --- Neon Object Storage (fotos dos consultórios) ---
    # Substitui o Supabase Storage. Veja app/services/neon_storage.py.
    # Todos esses 5 valores vêm da tela "Object Storage" do seu projeto no
    # Neon Console (e da API de credenciais -- veja INSTALAR.md).
    NEON_S3_ENDPOINT_URL = os.getenv("NEON_S3_ENDPOINT_URL")
    NEON_S3_REGION = os.getenv("NEON_S3_REGION", "us-east-2")
    NEON_S3_ACCESS_KEY_ID = os.getenv("NEON_S3_ACCESS_KEY_ID")
    NEON_S3_SECRET_ACCESS_KEY = os.getenv("NEON_S3_SECRET_ACCESS_KEY")
    NEON_S3_BUCKET = os.getenv("NEON_S3_BUCKET", "lifemax-reserva-horas")

    # --- Email (notificação aos funcionários quando um turno é escolhido) ---
    SMTP_HOST = os.getenv("SMTP_HOST")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
    EMAIL_FROM = os.getenv("EMAIL_FROM")
    # v121: endereço que recebe as respostas das mensagens enviadas em Admin > Mensagens (padrão: o próprio EMAIL_FROM)
    EMAIL_RESPOSTA = os.getenv("EMAIL_RESPOSTA") or os.getenv("EMAIL_FROM")
    # v144: endereço que aparece como destinatário visível nos envios com cópia oculta (Admin > Clientes > Mensagens)
    EMAIL_CONTATO = os.getenv("EMAIL_CONTATO") or "contato@lifemaxconsultorios.com.br"

    # --- Asaas (PIX) ---
    ASAAS_API_KEY = os.getenv("ASAAS_API_KEY")
    ASAAS_ENV = os.getenv("ASAAS_ENV", "sandbox")  # "sandbox" ou "production"
    ASAAS_WEBHOOK_TOKEN = os.getenv("ASAAS_WEBHOOK_TOKEN")  # token que você define e configura no Asaas

    # --- Assinatura digital do contrato (Autentique) -- v101 ---
    # Token em painel.autentique.com.br/perfil/api. v111: o padrão agora é DEFINITIVO (contrato com valor
    # jurídico). Só cria documento de TESTE se existir AUTENTIQUE_SANDBOX=1 no Render.
    AUTENTIQUE_API_TOKEN = os.getenv("AUTENTIQUE_API_TOKEN")
    # v117: contratos digitais por mês (plano gratuito = 10). Do 11º cadastro novo do mês em diante o contrato é presencial.
    AUTENTIQUE_LIMITE_MES = int((os.getenv("AUTENTIQUE_LIMITE_MES", "10") or "10").strip() or 10)
    AUTENTIQUE_SANDBOX = (os.getenv("AUTENTIQUE_SANDBOX", "0") or "0").strip().lower() in ("1", "true", "sim", "yes")

    # --- Emissão de Nota Fiscal (NFS-e) da Lifemax pros médicos ---
    # Certificado A1 da PRÓPRIA LIFEMAX (emitente), usado pra emitir a nota
    # cobrada do médico pelo aluguel do consultório/sala -- ver
    # app/services/nfe_service.py. Enquanto essas 3 variáveis não estiverem
    # preenchidas, o botão "Emitir NF" mostra uma mensagem clara em vez de
    # quebrar (mesmo padrão do SMTP/Google Calendar).
    NFE_A1_CERTIFICADO_PATH = os.getenv("NFE_A1_CERTIFICADO_PATH")  # caminho do .pfx/.p12
    NFE_A1_SENHA = os.getenv("NFE_A1_SENHA")
    NFE_CNPJ_EMISSOR = os.getenv("NFE_CNPJ_EMISSOR")  # CNPJ da Lifemax que emite a nota

    @classmethod
    def asaas_base_url(cls):
        if cls.ASAAS_ENV == "production":
            return "https://api.asaas.com/v3"
        return "https://sandbox.asaas.com/api/v3"


    # --- Painel administrativo ---
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")
    # Senha master da área "Usuários" do admin (pedido do Paulo em 22/10/2026).
    # Pode ser trocada no Render pela variável ADMIN_MASTER_PASSWORD.
    ADMIN_MASTER_PASSWORD = os.getenv("ADMIN_MASTER_PASSWORD", "Belvedere5252@")
    ADMIN_PHONE = os.getenv("ADMIN_PHONE")  # formato E.164 sem '+', ex: 5531999999999 — recebe alertas de segurança
    # ⚠️ SEM valor padrão de propósito (corrigido na revisão de produção de
    # 10/09/2026): antes tinha um default fixo ("troque-esta-chave-em-
    # producao") -- se alguém esquecesse de configurar essa variável no
    # Render, o servidor subia normalmente só que com essa mesma chave
    # PÚBLICA (está aqui, neste arquivo) assinando a sessão de todo mundo,
    # o que permite forjar cookie de sessão de qualquer usuário, inclusive
    # admin. Agora, sem essa variável configurada, Config.validate() abaixo
    # recusa o servidor subir -- é melhor não subir do que subir inseguro.
    FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY")

    # --- Google Calendar (integração de agenda) ---
    GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
    GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
    GOOGLE_REDIRECT_URI = os.getenv("GOOGLE_REDIRECT_URI")  # ex: http://localhost:5000/google/callback

    # --- Google Sheets (planilha de médicos, Módulo 2) — Conta de Serviço ---
    GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")  # caminho pro arquivo .json baixado
    PLANILHA_MEDICOS_ID = os.getenv("PLANILHA_MEDICOS_ID")  # o ID que aparece na URL da planilha

    # --- Rede Lifemax: link do perfil do Google Meu Negócio da Lifemax,
    # usado no botão "Avalie-nos também no Google" (perfil do médico e
    # home da Rede Lifemax). Pegue o link em "Peça avaliações" no seu
    # perfil do Google Meu Negócio (g.page/.../review) -- ver
    # PASSO_A_PASSO.md. Sem preencher, o botão simplesmente não aparece.
    GOOGLE_REVIEW_URL = os.getenv("GOOGLE_REVIEW_URL", "")

    # --- Notificação da gerente (Patricia) ---
    ADMIN_PHONE_PATRICIA = os.getenv("ADMIN_PHONE_PATRICIA")

    # --- Avisos operacionais por e-mail pro admin (Paulo/Patricia) ---
    # Usado só pra "novo médico se cadastrou pelo site, precisa ser
    # liberado" (ver app/routes/auth.py, primeiro_acesso) -- separado dos
    # telefones acima porque esses são pro WhatsApp, esses aqui pro
    # e-mail. Aceita mais de um endereço separado por vírgula. Sem
    # preencher, o aviso simplesmente não é mandado por e-mail (o aviso
    # por WhatsApp continua funcionando normalmente se configurado).
    ADMIN_EMAIL = os.getenv("ADMIN_EMAIL")

    # --- Criptografia em repouso (prontuário e exames) ---
    ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY")

    # --- Segurança de sessão ---
    # Deixe "false" enquanto testar local (sem HTTPS). Quando hospedar
    # de verdade com HTTPS (Passo 7 do guia), mude para "true" —
    # assim o cookie de sessão só trafega criptografado.
    FORCE_HTTPS_COOKIES = os.getenv("FORCE_HTTPS_COOKIES", "false").lower() == "true"

    # --- Regras de negócio ---
    # Janela de 24h do WhatsApp: fora dela, só se pode mandar mensagens
    # usando templates pré-aprovados pela Meta.
    RECEPTION_WINDOW_HOURS = 24

    @classmethod
    def validate(cls):
        # Exige o mínimo pro sistema subir com segurança. O assistente de
        # WhatsApp e o envio de email checam suas próprias credenciais na
        # hora de usar (assim dá pra rodar só a grade de turnos sem
        # configurar tudo) -- mas DATABASE_URL (sem ela, nada funciona,
        # é a conexão com o banco Neon), FLASK_SECRET_KEY (sem valor
        # próprio, cookie de sessão fica forjável -- ver comentário acima)
        # e ADMIN_PASSWORD (sem ela, /admin fica acessível a qualquer um
        # que tente logar sem senha nenhuma, já que a checagem de senha
        # vazia falha, mas é fácil esquecer de configurar) são exigidos
        # sempre, mesmo em teste local. NEON_S3_* (fotos dos consultórios)
        # não entra aqui de propósito -- sem essas variáveis o upload de
        # foto só mostra um erro amigável na hora de usar, não impede o
        # resto do sistema de subir e funcionar.
        required = [
            "DATABASE_URL", "FLASK_SECRET_KEY", "ADMIN_PASSWORD",
        ]
        missing = [k for k in required if not getattr(cls, k)]
        if missing:
            raise RuntimeError(
                f"Variáveis de ambiente faltando: {', '.join(missing)}. "
                "Configure o arquivo .env (veja .env.example) antes de iniciar o servidor."
            )
