"""
Envio de email via SMTP.

Funciona com qualquer provedor SMTP (Gmail, Outlook, Zoho, um servidor
próprio, etc). Para Gmail, você precisa gerar uma "senha de app" — a
senha normal da conta não funciona por segurança:
https://myaccount.google.com/apppasswords
"""
import html
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from app.config import Config

# Vários dos e-mails abaixo interpolam nome de médico/paciente direto no
# HTML do corpo do e-mail -- e esses nomes são digitados pelo próprio
# médico (cadastro/primeiro acesso) ou pela recepção, sem checagem de
# conteúdo. Sem escapar, um nome como '<a href="...">texto</a>' vira HTML
# de verdade dentro do e-mail enviado (inclusive pra funcionários/pacientes
# em notificar_turno_escolhido/notificar_nota_fiscal_paciente) -- um jeito
# barato de phishing/injeção de conteúdo. html.escape() neutraliza isso
# sem mudar como o nome aparece pra quem lê normalmente.
_esc = html.escape


# Aviso padrão de e-mail automático -- pedido do Paulo em 23/10/2026: TODO
# e-mail enviado pelo sistema deve avisar que é automático e que ninguém
# deve escrever pra esse endereço, só usar os canais da Lifemax. Fica aqui,
# em enviar_email, pra valer pra todos os e-mails (inclusive os futuros).
_MARCA_RODAPE_AUTOMATICO = "email-automatico-lifemax"
RODAPE_EMAIL_AUTOMATICO = (
    f'<div data-marca="{_MARCA_RODAPE_AUTOMATICO}" style="font-family: Arial, sans-serif; max-width: 560px; '
    'margin-top: 18px; padding-top: 10px; border-top: 1px solid #e3ebef; color: #777; font-size: 12px; line-height: 1.5;">'
    '<strong>Este é um e-mail automático, não responda para este e-mail.</strong> '
    'Use os canais de contato disponíveis na nossa página '
    '<a href="https://www.lifemaxconsultorios.com.br" style="color:#0C8B87">www.lifemaxconsultorios.com.br</a> '
    'ou pelo WhatsApp da Lana, nossa secretária disponível para clientes 24 horas por dia '
    '(WhatsApp <a href="https://wa.me/5531990043853" style="color:#0C8B87">31-99004-3853</a>). '
    'Ela está pronta para responder as suas dúvidas.'
    '</div>'
)


ULTIMO_ERRO_ENVIO = {'msg': ''}   # v150: último erro do servidor de e-mail (a tela Mensagens mostra, para o admin saber se bateu no limite)


def testar_smtp(destino: str) -> dict:
    """v124: teste de envio com diagnóstico passo a passo (conectar, entrar, enviar). Devolve
    {"ok": bool, "etapa": str, "erro": str, "dica": str}. Não grava histórico; só para o admin ver o erro exato na tela."""
    import socket
    if not all([Config.SMTP_HOST, Config.SMTP_USER, Config.SMTP_PASSWORD, Config.EMAIL_FROM]):
        faltam = [n for n, v in (("SMTP_HOST", Config.SMTP_HOST), ("SMTP_USER", Config.SMTP_USER),
                                 ("SMTP_PASSWORD", Config.SMTP_PASSWORD), ("EMAIL_FROM", Config.EMAIL_FROM)) if not v]
        return {"ok": False, "etapa": "configuração", "erro": "Variáveis vazias no Render: " + ", ".join(faltam),
                "dica": "Preencha em Render > Environment, salve e espere o serviço reiniciar."}
    etapa = "conectar ao servidor"
    try:
        if Config.SMTP_PORT == 465:
            srv = smtplib.SMTP_SSL(Config.SMTP_HOST, Config.SMTP_PORT, timeout=20)
        else:
            srv = smtplib.SMTP(Config.SMTP_HOST, Config.SMTP_PORT, timeout=20)
        with srv as server:
            if Config.SMTP_PORT != 465:
                etapa = "iniciar conexão segura (STARTTLS)"
                server.starttls()
            etapa = "entrar com usuário e senha"
            server.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
            etapa = "enviar a mensagem"
            msg = MIMEText("Teste de envio do sistema Lifemax. Se você recebeu esta mensagem, o e-mail está funcionando.\n\nEste é um e-mail automático, não responda para este e-mail. Use os canais de contato em www.lifemaxconsultorios.com.br ou o WhatsApp da Lana, nossa secretária 24 horas por dia: 31-99004-3853.", "plain", "utf-8")
            msg["Subject"] = "Teste de e-mail — Lifemax"
            msg["From"] = Config.EMAIL_FROM
            msg["To"] = destino
            server.sendmail(Config.EMAIL_FROM, [destino], msg.as_string())
        return {"ok": True, "etapa": "", "erro": "", "dica": ""}
    except Exception as e:
        nome = type(e).__name__
        dica = "Copie o erro e envie para o suporte."
        if isinstance(e, smtplib.SMTPAuthenticationError):
            dica = ("Usuário ou senha recusados. Confira SMTP_USER (endereço completo), a senha da conta e se, no Titan, "
                    "'Ative o Titan em outros aplicativos' (acesso de terceiros) está ligado.")
        elif isinstance(e, (socket.timeout, TimeoutError, ConnectionRefusedError, OSError)) and etapa == "conectar ao servidor":
            dica = ("Não foi possível alcançar o servidor. Confira SMTP_HOST (smtp.titan.email) e SMTP_PORT. "
                    "Se estiver certo, o Render pode estar bloqueando a porta: teste a porta 587.")
        elif isinstance(e, smtplib.SMTPSenderRefused) or isinstance(e, smtplib.SMTPRecipientsRefused):
            dica = "O servidor recusou o remetente ou o destinatário. EMAIL_FROM deve ser o mesmo endereço do SMTP_USER."
        return {"ok": False, "etapa": etapa, "erro": f"{nome}: {e}", "dica": dica}


def _registrar_envio(destinatarios: list[str], assunto: str, status: str, erro: str | None = None) -> None:
    """Grava em `emails_enviados` (sql/migration_emails_enviados.sql) a tentativa de envio, para o
    botão "Histórico contato" do admin. Nunca pode quebrar o envio: se a tabela ainda não existe
    (migração pendente) ou o banco falhar, só escreve no log."""
    try:
        from app.services.supabase_client import get_client
        get_client().table("emails_enviados").insert({
            "destinatarios": ", ".join(d.strip().lower() for d in destinatarios),
            "assunto": (assunto or "")[:300],
            "status": status,
            "erro": (erro or None) and str(erro)[:500],
        }).execute()
    except Exception as e:
        print(f"[email] Não consegui registrar o envio no histórico: {e}")


def historico_envios_para(email: str, limite: int = 50) -> dict:
    """Envios registrados para um endereço (mais recentes primeiro). Devolve
    {"linhas": [...], "tabela_ok": bool}; tabela_ok=False quando a migração ainda não foi rodada."""
    email = (email or "").strip().lower()
    if not email:
        return {"linhas": [], "tabela_ok": True}
    try:
        from app.services.supabase_client import get_client
        linhas = (get_client().table("emails_enviados").select("*")
                  .ilike("destinatarios", f"%{email}%").order("criado_em", desc=True)
                  .limit(limite).execute().data)
        return {"linhas": linhas, "tabela_ok": True}
    except Exception as e:
        print(f"[email] Histórico de envios indisponível: {e}")
        return {"linhas": [], "tabela_ok": False}


def enviar_email(destinatarios: list[str], assunto: str, corpo_html: str,
                  anexos: list[tuple] | None = None,
                  imagens_inline: list[tuple] | None = None,
                  rodape_automatico: bool = True,
                  responder_para: str | None = None,
                  copia_oculta: list[str] | None = None,
                  descadastro_url: str | None = None) -> bool:
    """
    Envia um email para uma lista de destinatários.

    copia_oculta (v144): endereços que recebem a mesma mensagem em CÓPIA OCULTA -- entram só no envelope do SMTP
    (RCPT TO) e NUNCA nos cabeçalhos da mensagem, então nenhum destinatário vê o e-mail dos outros.
    Retorna True se enviou com sucesso, False se as credenciais SMTP
    não estiverem configuradas (não quebra o fluxo principal por isso).

    anexos: lista opcional de tuplas (nome_arquivo, bytes, mimetype),
    ex: [("recibo.pdf", pdf_bytes, "application/pdf")] — usado, por
    exemplo, para mandar o recibo em PDF (Módulo 4) ou a planilha de
    exportação para a contabilidade direto por email.

    imagens_inline: lista opcional de tuplas (cid, bytes, mimetype) pra
    imagem(ns) EMBUTIDA(S) no corpo do e-mail (não como anexo pra
    baixar) -- o `corpo_html` referencia cada uma com
    `<img src="cid:SEU_CID">`. Usado pelo "Enviar e-mail para clientes"
    em lote (ver admin.api_clientes_enviar_email_lote, pedido do Paulo
    em 23/09/2026), que deixa o admin anexar uma foto promocional que
    aparece junto com o texto, não como arquivo separado pra baixar.
    """
    if not all([Config.SMTP_HOST, Config.SMTP_USER, Config.SMTP_PASSWORD, Config.EMAIL_FROM]):
        print("[email] SMTP não configurado — pulando envio de email. "
              "Configure SMTP_HOST, SMTP_USER, SMTP_PASSWORD, EMAIL_FROM no .env")
        if destinatarios:
            _registrar_envio(destinatarios, assunto, "nao_configurado", "SMTP não configurado no servidor")
        return False

    ULTIMO_ERRO_ENVIO['msg'] = ''
    oculta = [e.strip() for e in (copia_oculta or []) if e and e.strip()]
    if not destinatarios:
        print("[email] Nenhum destinatário cadastrado — pulando envio.")
        return False

    # v149: o aviso de e-mail automático vai SEMPRE, em todo e-mail do sistema (o parâmetro rodape_automatico não desliga mais)
    if _MARCA_RODAPE_AUTOMATICO not in corpo_html:
        corpo_html = corpo_html + RODAPE_EMAIL_AUTOMATICO

    msg = MIMEMultipart("mixed")
    msg["Subject"] = assunto
    msg["From"] = Config.EMAIL_FROM
    msg["To"] = ", ".join(destinatarios)
    if descadastro_url:   # v147: o Gmail/Outlook mostram "Cancelar inscrição" e ajudam a não cair no spam
        msg["List-Unsubscribe"] = f"<{descadastro_url}>"
    if responder_para:
        msg["Reply-To"] = responder_para  # v121: respostas dos clientes vão para o e-mail de contato da Lifemax

    if imagens_inline:
        # multipart/related: corpo HTML + imagem(ns) referenciadas por
        # Content-ID (cid:) dentro do próprio HTML -- é assim que um
        # cliente de e-mail sabe renderizar a imagem embutida no texto,
        # em vez de listá-la como anexo separado pra baixar.
        envolucro = MIMEMultipart("related")
        corpo = MIMEMultipart("alternative")
        corpo.attach(MIMEText(corpo_html, "html"))
        envolucro.attach(corpo)
        for cid, conteudo_bytes, mimetype in imagens_inline:
            subtipo = (mimetype or "image/png").split("/", 1)[-1]
            imagem = MIMEImage(conteudo_bytes, _subtype=subtipo)
            imagem.add_header("Content-ID", f"<{cid}>")
            imagem.add_header("Content-Disposition", "inline", filename=f"{cid}.{subtipo}")
            envolucro.attach(imagem)
        msg.attach(envolucro)
    else:
        corpo = MIMEMultipart("alternative")
        corpo.attach(MIMEText(corpo_html, "html"))
        msg.attach(corpo)

    for nome_arquivo, conteudo_bytes, mimetype in (anexos or []):
        subtipo = mimetype.split("/", 1)[-1] if mimetype else "octet-stream"
        parte = MIMEApplication(conteudo_bytes, _subtype=subtipo)
        parte.add_header("Content-Disposition", "attachment", filename=nome_arquivo)
        msg.attach(parte)

    try:
        # v121: porta 465 = SSL direto (Locaweb, Hostinger etc.); 587 = STARTTLS (Gmail, Zoho, Brevo...). Timeout evita travar a tela.
        if Config.SMTP_PORT == 465:
            servidor = smtplib.SMTP_SSL(Config.SMTP_HOST, Config.SMTP_PORT, timeout=25)
        else:
            servidor = smtplib.SMTP(Config.SMTP_HOST, Config.SMTP_PORT, timeout=25)
        with servidor as server:
            if Config.SMTP_PORT != 465:
                server.starttls()
            server.login(Config.SMTP_USER, Config.SMTP_PASSWORD)
            server.sendmail(Config.EMAIL_FROM, list(destinatarios) + oculta, msg.as_string())
        _registrar_envio(list(destinatarios) + ([f"(+{len(oculta)} em cópia oculta)"] if oculta else []), assunto, "enviado")
        return True
    except Exception as e:
        print(f"[email] Erro ao enviar: {type(e).__name__}: {e}", flush=True)
        ULTIMO_ERRO_ENVIO['msg'] = f"{type(e).__name__}: {e}"[:300]
        _registrar_envio(list(destinatarios) + ([f"(+{len(oculta)} em cópia oculta)"] if oculta else []), assunto, "falhou", f"{type(e).__name__}: {e}")
        return False


def notificar_turno_escolhido(medico_nome: str, consultorio_nome: str, data: str, periodo: str,
                                destinatarios: list[str]) -> bool:
    periodo_legivel = {"manha": "Manhã", "tarde": "Tarde", "noite": "Noite"}.get(periodo, periodo)

    assunto = f"Turno reservado: {consultorio_nome} — {data} ({periodo_legivel})"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Novo turno reservado</h2>
        <table style="width: 100%; border-collapse: collapse;">
            <tr><td style="padding: 6px 0; color: #555;">Médico:</td>
                <td style="padding: 6px 0; font-weight: bold;">{_esc(medico_nome)}</td></tr>
            <tr><td style="padding: 6px 0; color: #555;">Consultório:</td>
                <td style="padding: 6px 0; font-weight: bold;">{_esc(consultorio_nome)}</td></tr>
            <tr><td style="padding: 6px 0; color: #555;">Data:</td>
                <td style="padding: 6px 0; font-weight: bold;">{data}</td></tr>
            <tr><td style="padding: 6px 0; color: #555;">Turno:</td>
                <td style="padding: 6px 0; font-weight: bold;">{periodo_legivel}</td></tr>
        </table>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Sistema de Turnos Lifemax
        </p>
    </div>
    """
    return enviar_email(destinatarios, assunto, corpo_html)


def notificar_recuperacao_senha(nome: str, link_redefinir: str, destinatario: str) -> bool:
    assunto = "Redefinir sua senha — Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Redefinição de senha</h2>
        <p>Olá, {_esc(nome)}! Recebemos um pedido para redefinir sua senha de acesso ao sistema Lifemax.</p>
        <p>
            <a href="{link_redefinir}" style="background:#1a3c5e; color:white; padding:10px 18px;
               border-radius:6px; text-decoration:none; display:inline-block;">
               Criar nova senha
            </a>
        </p>
        <p style="color: #888; font-size: 12px;">Esse link é válido por 30 minutos e só pode ser usado uma vez.
        Se você não pediu essa redefinição, pode ignorar este e-mail — sua senha continua a mesma.</p>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Sistema Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_codigo_lana(nome: str, codigo: str, destinatario: str) -> bool:
    """v129: código para criar nova senha da Lana (assistente de WhatsApp). Só vai para o e-mail já cadastrado."""
    assunto = "Código para a senha da Lana — Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Código de confirmação</h2>
        <p>Olá, {_esc(nome)}! Você pediu, pelo WhatsApp, para criar uma nova senha da Lana.</p>
        <p>Informe este código à Lana:</p>
        <p style="font-size:30px;font-weight:700;letter-spacing:6px;color:#1a3c5e;margin:12px 0">{_esc(codigo)}</p>
        <p style="color: #888; font-size: 12px;">O código vale por 15 minutos. Se não foi você, ignore este e-mail:
        sem o código ninguém consegue criar a senha, e a sua continua a mesma.</p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_consulta_dora(nome_medico: str, acao: str, paciente_nome: str, paciente_tel: str, data: str, horario: str,
                            sala: str | None, destinatario: str) -> bool:
    """v130: avisa o médico de cada consulta marcada/remarcada/cancelada pela Dora na agenda dele."""
    titulos = {"agendada": "Nova consulta marcada pela Dora", "remarcada": "Consulta remarcada pela Dora",
               "cancelada": "Consulta cancelada pelo paciente (Dora)",
               "cancelada_sala": "Consulta cancelada: a reserva do consultório foi cancelada"}
    titulo = titulos.get(acao, "Agenda atualizada pela Dora")
    d = f"{data[8:10]}/{data[5:7]}/{data[:4]}" if len(data) >= 10 else data
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">{_esc(titulo)}</h2>
        <p>Olá, {_esc(nome_medico)}!</p>
        <table style="width:100%;border-collapse:collapse">
          <tr><td style="padding:5px 0;color:#555">Paciente:</td><td style="font-weight:bold">{_esc(paciente_nome)}</td></tr>
          <tr><td style="padding:5px 0;color:#555">Telefone:</td><td>{_esc(paciente_tel)}</td></tr>
          <tr><td style="padding:5px 0;color:#555">Data e hora:</td><td style="font-weight:bold">{_esc(d)} às {_esc(horario)}</td></tr>
          {f'<tr><td style="padding:5px 0;color:#555">Consultório:</td><td>{_esc(sala)}</td></tr>' if sala else ''}
        </table>
        <p style="color:#888;font-size:12px;margin-top:14px">Você vê todas as consultas em Meu painel &gt; Consultas da Dora.
        Para a Dora deixar de agendar para você, desmarque a opção em Meus dados.</p>
    </div>
    """
    return enviar_email([destinatario], f"{titulo} — Lifemax", corpo_html)


def notificar_acesso_admin(nome: str, link_criar_senha: str, destinatario: str, perfil: str = "") -> bool:
    assunto = "Seu acesso ao painel administrativo Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Acesso ao painel Lifemax</h2>
        <p>Olá, {_esc(nome)}! Você foi cadastrado(a) como usuário{(" (" + _esc(perfil) + ")") if perfil else ""} do painel administrativo da Lifemax.
        Use o botão abaixo para criar sua senha. O link não expira e pode ser usado de novo se você precisar cadastrar uma nova senha.</p>
        <p><a href="{link_criar_senha}" style="background:#1a3c5e; color:white; padding:10px 18px;
           border-radius:6px; text-decoration:none; display:inline-block;">Criar minha senha</a></p>
        <p style="color: #888; font-size: 12px;">Depois, entre em /admin com este e-mail (ou o telefone cadastrado) e a senha criada.</p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def _carregar_manual_cliente() -> tuple | None:
    """Manual do cliente em PDF (static/docs) -- vai em anexo no e-mail do link de acesso."""
    import os
    caminho = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "docs", "Manual_do_Cliente_Lifemax.pdf")
    try:
        with open(caminho, "rb") as f:
            return ("Manual_do_Cliente_Lifemax.pdf", f.read(), "application/pdf")
    except OSError:
        return None


def notificar_primeiro_acesso(nome: str, link_criar_senha: str, destinatario: str) -> bool:
    assunto = "Seu acesso ao novo sistema da Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 520px; color:#222; line-height:1.5;">
        <p>Olá, {_esc(nome)}!</p>
        <p>Informamos que estamos realizando a migração do sistema atual para uma nova plataforma de gestão de
        horas avulsas da Lifemax.</p>
        <p>Você está recebendo um link de acesso para entrar no novo sistema e completar seus dados cadastrais.</p>
        <p>O objetivo dessa mudança é melhorar a experiência de utilização, facilitando a compra de horas, a
        realização de reservas e o acompanhamento do saldo disponível.</p>
        <p>
            <a href="{link_criar_senha}" style="background:#1a3c5e; color:white; padding:10px 18px;
               border-radius:6px; text-decoration:none; display:inline-block;">
               Acessar o novo sistema e criar minha senha
            </a>
        </p>
        <p>Pedimos, por gentileza, que conclua seu cadastro assim que possível. Segue em anexo o manual do cliente
        com o passo a passo de utilização.</p>
        <p>Agradecemos pela compreensão e estamos à disposição para esclarecer eventuais dúvidas!</p>
        <p>Atenciosamente,<br><strong>Equipe Lifemax</strong></p>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Guarde este e-mail: o link não expira e pode ser usado de novo se você precisar cadastrar uma nova senha.
            Depois de criar a senha, use esse mesmo e-mail ou o telefone cadastrado para entrar.
        </p>
    </div>
    """
    manual = _carregar_manual_cliente()
    return enviar_email([destinatario], assunto, corpo_html, anexos=[manual] if manual else None)


def notificar_confirmacao_avaliacao(medico_nome: str, nota: int, link_confirmacao: str,
                                     destinatario: str) -> bool:
    estrelas = "★" * nota + "☆" * (5 - nota)
    assunto = f"Confirme sua avaliação de {medico_nome} — Rede Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #0E2A3B;">Confirme sua avaliação</h2>
        <p>Você avaliou <strong>{_esc(medico_nome)}</strong> com a nota
        <strong style="color:#d4a017;">{estrelas}</strong> na Rede Lifemax.</p>
        <p>Para publicar essa avaliação, confirme clicando no botão abaixo — isso garante
        que a avaliação foi feita mesmo por você, e não por outra pessoa em seu nome.</p>
        <p>
            <a href="{link_confirmacao}" style="background:#0EA5A0; color:white; padding:10px 18px;
               border-radius:6px; text-decoration:none; display:inline-block;">
               Confirmar avaliação
            </a>
        </p>
        <p style="color: #888; font-size: 12px;">Esse link é válido por 48 horas e só pode ser usado
        uma vez. Se você não fez essa avaliação, pode ignorar este e-mail — ela nunca será publicada
        sem essa confirmação.</p>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Rede Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_nota_fiscal(medico_nome: str, valor: float, numero_nota: str, url_nota: str,
                           destinatario: str) -> bool:
    assunto = f"Sua nota fiscal — Lifemax (NF {numero_nota})"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Nota fiscal disponível</h2>
        <p>Olá, {_esc(medico_nome)}! Segue sua nota fiscal referente à recarga de créditos
        no valor de <strong>R$ {valor:.2f}</strong>.</p>
        <p>
            <a href="{url_nota}" style="background:#1a3c5e; color:white; padding:10px 18px;
               border-radius:6px; text-decoration:none; display:inline-block;">
               Baixar Nota Fiscal (NF {numero_nota})
            </a>
        </p>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Sistema Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_nota_fiscal_paciente(medico_nome: str, valor: float, numero_nota: str, url_nota: str,
                                    destinatario: str) -> bool:
    """NF pelo atendimento médico prestado -- e-mail pro PACIENTE, não
    pro médico (diferente de notificar_nota_fiscal, que é sobre a
    recarga de créditos do médico com a Lifemax)."""
    assunto = f"Sua nota fiscal — {medico_nome} (NF {numero_nota})"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Nota fiscal do seu atendimento</h2>
        <p>Segue a nota fiscal referente ao atendimento com <strong>{_esc(medico_nome)}</strong>,
        no valor de <strong>R$ {valor:.2f}</strong>.</p>
        <p>
            <a href="{url_nota}" style="background:#1a3c5e; color:white; padding:10px 18px;
               border-radius:6px; text-decoration:none; display:inline-block;">
               Baixar Nota Fiscal (NF {numero_nota})
            </a>
        </p>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_notas_periodo_contador(medico_nome: str, ano: int, mes: int, notas: list, destinatario: str) -> bool:
    """Resumo em lote das notas fiscais emitidas num período -- pro
    contador do médico, com os números e links de cada uma (não é um
    PDF único consolidado, cada nota já tem o link dela)."""
    meses = ["", "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
             "agosto", "setembro", "outubro", "novembro", "dezembro"]
    linhas_html = "".join(
        f"""<tr>
            <td style="padding:6px 10px; border-bottom:1px solid #eee;">NF {n.get('nota_fiscal_numero', '—')}</td>
            <td style="padding:6px 10px; border-bottom:1px solid #eee;">R$ {float(n.get('valor_bruto', 0)):.2f}</td>
            <td style="padding:6px 10px; border-bottom:1px solid #eee;">
                <a href="{n.get('nota_fiscal_url', '#')}">Abrir</a>
            </td>
        </tr>"""
        for n in notas
    )
    assunto = f"Notas fiscais de {medico_nome} — {meses[mes]}/{ano}"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 560px;">
        <h2 style="color: #1a3c5e;">Notas fiscais do período</h2>
        <p>Segue a lista de notas fiscais de <strong>{_esc(medico_nome)}</strong> emitidas em
        <strong>{meses[mes]}/{ano}</strong> ({len(notas)} nota(s)):</p>
        <table style="border-collapse: collapse; width:100%; font-size: 13px;">
            <thead><tr style="text-align:left; color:#888;">
                <th style="padding:6px 10px;">Número</th><th style="padding:6px 10px;">Valor</th><th style="padding:6px 10px;">Link</th>
            </tr></thead>
            <tbody>{linhas_html}</tbody>
        </table>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


# ---------------------------------------------------------------------
# Avisos automáticos por e-mail -- pedido do Paulo em 11/09/2026 (ver
# sql/migration_notificacoes_email.sql e app/routes/auth.py,
# app/routes/admin.py, app/services/reserva_service.py,
# app/routes/webhooks_asaas.py, que chamam as funções abaixo).
# ---------------------------------------------------------------------

def notificar_confirmar_email(nome: str, link_confirmar: str, destinatario: str) -> bool:
    """Item 1: e-mail com o link de confirmação, mandado toda vez que o
    admin cadastra ou altera o e-mail de um médico (Clientes > Inserir
    novo / Editar dados). Quando o médico clica, aparece uma ⭐ do lado
    do e-mail dele na lista de Clientes do admin."""
    assunto = "Confirme seu e-mail — Sistema Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Confirme seu e-mail</h2>
        <p>Olá, {_esc(nome)}! Pra confirmar que este e-mail é mesmo seu, clique no botão abaixo.</p>
        <p>
            <a href="{link_confirmar}" style="background:#1a3c5e; color:white; padding:10px 18px;
               border-radius:6px; text-decoration:none; display:inline-block;">
               Confirmar meu e-mail
            </a>
        </p>
        <p style="color: #888; font-size: 12px;">Se você não reconhece este cadastro, pode ignorar este e-mail.</p>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Sistema Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)




def notificar_acesso_liberado(nome: str, destinatario: str) -> bool:
    """Item 3: aviso por e-mail ao médico quando o admin clica em
    "Liberar acesso" em Clientes -- a partir daí ele já pode reservar
    consultório (comprar horas ele já podia desde o cadastro)."""
    assunto = "Seu acesso foi liberado — Sistema Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Seu acesso foi liberado!</h2>
        <p>Olá, {_esc(nome)}! Seu cadastro foi conferido e liberado -- você já pode reservar
        consultório e comprar horas normalmente no sistema.</p>
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Sistema Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_recibo_compra_horas(nome: str, valor: float, horas: float | None,
                                   forma_pagamento: str, destinatario: str,
                                   codigo_pagamento: str | None = None) -> bool:
    """Recibo por e-mail toda vez que uma compra de horas é confirmada
    (PIX ou cartão) -- ver webhooks_asaas.confirmar_pagamento_e_creditar.
    Pedido do Paulo em 23/10/2026: um recibo para CADA valor pago, com
    data/hora e código do pagamento."""
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        agora = datetime.now(ZoneInfo("America/Sao_Paulo"))
    except Exception:
        agora = datetime.now()
    data_txt = agora.strftime("%d/%m/%Y às %H:%M")
    valor_txt = f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    linha = lambda r, v: (f"<tr><td style='padding:6px 0; color:#555;'>{r}</td>"
                          f"<td style='padding:6px 0; font-weight:bold;'>{v}</td></tr>")
    linhas = linha("Data do pagamento:", data_txt)
    if horas:
        linhas += linha("Horas adquiridas:", f"{horas}h")
    linhas += linha("Valor pago:", f"R$ {valor_txt}")
    linhas += linha("Forma de pagamento:", _esc(forma_pagamento))
    if codigo_pagamento:
        linhas += linha("Código do pagamento:", _esc(str(codigo_pagamento)))
    assunto = "Recibo de pagamento — Lifemax"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Recibo de pagamento</h2>
        <p>Olá, {_esc(nome)}! Confirmamos o recebimento do seu pagamento. Segue o recibo:</p>
        <table style="width: 100%; border-collapse: collapse;">{linhas}</table>
        <p style="color: #555; font-size: 13px; margin-top: 14px;">As horas já estão disponíveis no seu saldo.</p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def _bloco_saldos_html(saldo_horas: float | None) -> str:
    """Bloco com o saldo atual de horas do médico -- pedido do
    Paulo em 22/09/2026: todo e-mail de agendamento/cancelamento passou a
    mostrar o saldo atualizado, pra ele não precisar entrar no
    painel só pra conferir. `None` (chamador não conseguiu buscar o
    saldo por algum motivo) simplesmente omite a linha correspondente,
    em vez de mostrar "None" ou quebrar o e-mail."""
    linhas = ""
    if saldo_horas is not None:
        linhas += (f'<tr><td style="padding:6px 0; color:#555;">Saldo de horas:</td>'
                   f'<td style="padding:6px 0; font-weight:bold;">{saldo_horas}h</td></tr>')
    if not linhas:
        return ""
    return f"""
        <table style="width: 100%; border-collapse: collapse; margin-top: 14px; border-top: 1px solid #e3ebef; padding-top: 6px;">
            {linhas}
        </table>
    """


def notificar_agendamento_medico(nome_medico: str, consultorio_nome: str, data: str, horario: str,
                                  destinatario: str, saldo_horas: float | None = None) -> bool:
    """Item 5 (lado do médico): confirma que uma reserva foi feita --
    mandado direto pro e-mail do PRÓPRIO médico (diferente de
    notificar_turno_escolhido, que avisa a recepção/funcionários).
    `saldo_horas` (pedido do Paulo em 22/09/2026) mostram o
    saldo JÁ ATUALIZADO depois dessa reserva -- opcionais pra não quebrar
    quem já chamava essa função sem eles."""
    assunto = f"Agendamento confirmado — {data}"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Agendamento confirmado</h2>
        <p>Olá, {_esc(nome_medico)}! Sua reserva foi confirmada:</p>
        <table style="width: 100%; border-collapse: collapse;">
            <tr><td style="padding:6px 0; color:#555;">Consultório:</td>
                <td style="padding:6px 0; font-weight:bold;">{_esc(consultorio_nome)}</td></tr>
            <tr><td style="padding:6px 0; color:#555;">Data:</td>
                <td style="padding:6px 0; font-weight:bold;">{data}</td></tr>
            <tr><td style="padding:6px 0; color:#555;">Horário:</td>
                <td style="padding:6px 0; font-weight:bold;">{_esc(horario)}</td></tr>
        </table>
        {_bloco_saldos_html(saldo_horas)}
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Sistema Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_cancelamento_medico(nome_medico: str, consultorio_nome: str, data: str, horario: str,
                                   destinatario: str, saldo_horas: float | None = None) -> bool:
    """Item 5 (lado do médico): confirma que uma reserva foi cancelada.
    `saldo_horas` (pedido do Paulo em 22/09/2026) mostram o
    saldo JÁ ATUALIZADO depois desse cancelamento (com o reembolso de
    horas já aplicado, se houve) -- opcionais pra não quebrar quem já
    chamava essa função sem eles."""
    assunto = f"Agendamento cancelado — {data}"
    corpo_html = f"""
    <div style="font-family: Arial, sans-serif; max-width: 480px;">
        <h2 style="color: #1a3c5e;">Agendamento cancelado</h2>
        <p>Olá, {_esc(nome_medico)}! A reserva abaixo foi cancelada:</p>
        <table style="width: 100%; border-collapse: collapse;">
            <tr><td style="padding:6px 0; color:#555;">Consultório:</td>
                <td style="padding:6px 0; font-weight:bold;">{_esc(consultorio_nome)}</td></tr>
            <tr><td style="padding:6px 0; color:#555;">Data:</td>
                <td style="padding:6px 0; font-weight:bold;">{data}</td></tr>
            <tr><td style="padding:6px 0; color:#555;">Horário:</td>
                <td style="padding:6px 0; font-weight:bold;">{_esc(horario)}</td></tr>
        </table>
        {_bloco_saldos_html(saldo_horas)}
        <p style="color: #888; font-size: 12px; margin-top: 20px;">
            Notificação automática — Sistema Lifemax
        </p>
    </div>
    """
    return enviar_email([destinatario], assunto, corpo_html)


def notificar_confirmacao_consulta(destinatario: str, assunto: str, mensagem: str) -> bool:
    """E-mail de confirmação de consulta pro paciente (botão "Enviar e-mail
    de confirmação" em Minha agenda). `mensagem` é o texto padrão montado
    por reserva_service.montar_confirmacao_consulta."""
    corpo_html = (
        '<div style="font-family: Arial, sans-serif; max-width: 480px;">'
        '<h2 style="color: #1a3c5e;">Confirmação de consulta</h2>'
        f'<p style="line-height:1.6;">{_esc(mensagem).replace(chr(10), "<br>")}</p>'
        '<p style="color: #888; font-size: 12px; margin-top: 20px;">Lifemax Consultórios</p>'
        '</div>'
    )
    # paciente fala com o médico (dados dele estão na mensagem), não com a Lifemax
    return enviar_email([destinatario], assunto, corpo_html, rodape_automatico=False)
