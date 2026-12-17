"""
Lógica central de reserva de consultório — turno (fixo) ou hora avulsa.

Centralizado aqui porque tanto a Grade de Turnos (web) quanto o
assistente de WhatsApp precisam se comportar EXATAMENTE igual: mesma
checagem de saldo, mesmo débito de crédito, mesmo aviso de saldo baixo.
Ter essa lógica duplicada em dois lugares é como bugs de inconsistência
acontecem — por isso os dois canais chamam as mesmas funções abaixo.
"""
from datetime import datetime, timedelta
import threading

from app.services import supabase_client as db
from app.services import creditos_service as creditos_db
from app.services import email_service
from app.services import notificacao_saldo


def _rodar_em_segundo_plano(fn, *args, **kwargs):
    """Roda `fn` numa thread separada, sem travar a resposta pro médico --
    pedido do Paulo em 15/09/2026: reclamou que clicar em "Reservar" e
    depois na célula demorava muito pra responder. O gargalo real não
    era a grade (isso já foi resolvido no frontend, que agora atualiza a
    tela na hora sem recarregar tudo de novo) -- era esperar o envio dos
    e-mails de notificação (recepção + médico) e a checagem/criação de
    evento no Google Agenda ANTES de devolver a resposta HTTP. Essas
    ações continuam acontecendo normalmente, só que em background."""
    threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start()


# Janela mínima de aviso para cancelamento com reembolso -- pedido do
# Paulo em 10/09/2026: cancelar com MENOS de 12h de antecedência da
# data/hora da reserva ainda é permitido, mas não devolve as horas.
HORAS_MINIMAS_PARA_REEMBOLSO = 12


class SaldoInsuficienteError(Exception):
    """Mensagem em HORAS (não mais em R$) desde 10/09/2026, pedido do
    Paulo -- o médico compra e enxerga tudo em horas, então o aviso de
    bloqueio também precisa falar a mesma língua, com uma chamada clara
    pra ação ("compre mais horas") em vez de só reportar um valor em R$
    que ele nunca digitou."""
    def __init__(self, saldo_atual: float, preco: float, horas_disponiveis: int, horas_necessarias: int):
        self.saldo_atual = saldo_atual
        self.preco = preco
        self.horas_disponiveis = horas_disponiveis
        self.horas_necessarias = horas_necessarias
        super().__init__(
            f"Saldo insuficiente: você tem {horas_disponiveis}h disponíveis e essa reserva "
            f"precisa de {horas_necessarias}h. Compre mais horas para continuar."
        )


class ConflitoDeReservaError(Exception):
    pass


class DadosPessoaisIncompletosError(Exception):
    """Pedido do Paulo em 23/09/2026: substituiu a espera pela liberação
    manual do admin (NaoAutorizadoError, abaixo) como o requisito real
    pra um médico novo poder reservar -- agora o único requisito (além
    de ter saldo) é ter completado o cadastro. Lista os campos que
    faltam pra dar um aviso específico (não um genérico "complete seu
    cadastro"), e a rota devolve isso pro médico junto com um link pra
    "Meus dados"."""
    def __init__(self, campos_faltando: list[str]):
        self.campos_faltando = campos_faltando
        lista = ", ".join(campos_faltando)
        super().__init__(
            f"Complete seu cadastro em \"Meus dados\" antes de reservar um consultório -- "
            f"falta preencher: {lista}."
        )


class MatrizNaoGeradaError(Exception):
    """Pedido do Paulo em 23/09/2026: uma data que o admin nunca preparou
    (nunca "replicou" a Matriz pra ela -- ver
    template_service.data_tem_matriz_gerada) não pode ser reservada por
    um médico, mesmo que os horários apareçam "livres" na grade (a
    Matriz só BLOQUEIA o que foi marcado, não "abre" o resto -- sem essa
    checagem, qualquer data futura era reservável por padrão)."""
    def __init__(self):
        super().__init__(
            "Não há agenda disponível para esse período por enquanto -- favor entrar em "
            "contato com o administrador do sistema por telefone ou e-mail."
        )


class ContratoPendenteError(Exception):
    """v101: médico que se cadastrou sozinho ainda não assinou o contrato digital (Autentique). Pode comprar
    horas, mas só reserva depois de assinar. Não herda de NaoAutorizadoError de propósito: as rotas tratam
    os dois (ver turnos.py / api_dora.py)."""
    def __init__(self):
        super().__init__(
            "Para reservar um consultório você precisa assinar o contrato digital. "
            "Clique em \"Assinar contrato\" no aviso no topo da página."
        )


class NaoAutorizadoError(Exception):
    """Médico se cadastrou sozinho (auto-cadastro em /primeiro-acesso) mas
    o admin ainda não liberou o acesso dele -- pedido do Paulo em
    10/09/2026 (mandou print da tela do sistema maior original com o
    toggle "Usuário autorizado no sistema"). Ele consegue logar e comprar
    horas normalmente, só fica bloqueado de RESERVAR consultório até a
    liberação manual em /admin/clientes (coluna medicos.autorizado)."""
    def __init__(self):
        super().__init__(
            "Seu cadastro ainda está aguardando liberação do administrador. "
            "Você poderá reservar consultórios assim que seu acesso for autorizado."
        )


def _checar_data_nao_passada(data: str, hora_inicio: str | None = None):
    """Trava reserva de consultório numa data (ou horário, quando for por
    hora) que já passou -- pedido do Paulo em 11/09/2026: se o cliente
    escolher por engano uma data/horário do passado (a grade continua
    mostrando semanas anteriores pra consulta), a reserva não pode ir
    pra frente -- levanta ValueError, que a rota devolve como aviso pro
    médico em vez de criar a reserva.

    Mesmo fuso fixo de Brasília (-03:00) usado no resto deste arquivo (o
    sistema não guarda fuso por médico -- ver _para_iso_com_fuso)."""
    agora = datetime.utcnow() - timedelta(hours=3)
    try:
        limite = datetime.strptime(data, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ValueError("Data inválida.")
    if hora_inicio:
        try:
            hora_dt = datetime.strptime(hora_inicio, "%H:%M")
            limite = limite.replace(hour=hora_dt.hour, minute=hora_dt.minute)
        except ValueError:
            limite = limite.replace(hour=23, minute=59)
    else:
        limite = limite.replace(hour=23, minute=59)
    if limite < agora:
        raise ValueError("Não é possível reservar uma data/horário que já passou. Escolha um horário futuro.")


# Campos exigidos pra completar o cadastro antes de poder reservar --
# pedido do Paulo em 23/09/2026 (item 2): "endereço, telefone, e-mail,
# especialidade, cpf e data de nascimento". Endereço conta como completo
# com rua/número/bairro/cidade/estado/cep preenchidos (complemento
# continua opcional). (rótulo, campo no banco)
# Pedido do Paulo em 30/09/2026: "data de nascimento" não deve mais
# impedir o médico de reservar -- removida da lista de obrigatórios (o
# campo continua existindo em "Meus dados", só não bloqueia mais o
# agendamento se ficar vazio).
_CAMPOS_OBRIGATORIOS_PARA_RESERVAR = [
    ("telefone", "telefone"),
    ("e-mail", "email"),
    ("especialidade/campo de trabalho", "especialidade"),
    ("CPF", "cpf_cnpj"),
    ("CEP", "endereco_cep"),
    ("rua/avenida", "endereco_rua"),
    ("número do endereço", "endereco_numero"),
    ("bairro", "endereco_bairro"),
    ("cidade", "endereco_cidade"),
    ("estado (UF)", "endereco_estado"),
]


def exige_dados_pessoais(medico: dict | None) -> bool:
    """v116: quem JÁ foi liberado pelo admin (autorizado) é cliente: o sistema nunca exige dados novos dele nem barra a
    reserva por falta de cadastro. A exigência vale só para cadastro novo, ainda não liberado."""
    return not (medico or {}).get("autorizado")


def _campos_pessoais_faltando(medico: dict) -> list[str]:
    return [rotulo for rotulo, campo in _CAMPOS_OBRIGATORIOS_PARA_RESERVAR if not medico.get(campo)]


def _checar_pode_alugar_avulso(medico: dict | None, criado_por_admin: bool = False):
    """Recebe o médico JÁ carregado (pedido do Paulo em 23/09/2026, item 8:
    antes essa função buscava o médico no banco de novo, e quem chamava
    também buscava o médico de novo logo depois pra checagem do Google
    Agenda -- duas idas ao banco pra pegar o mesmo registro, em toda
    reserva. Agora busca-se o médico uma vez só, no início de
    reservar_turno/reservar_por_hora, e passa pra cá e pro resto da
    função reaproveitando o mesmo dict.)"""
    # Pedido do Paulo em 24/09/2026: o admin tem SEMPRE autonomia pra
    # agendar (e cancelar) horário pra qualquer médico, mesmo sem acesso
    # liberado ou cadastro completo -- essas checagens abaixo (autorização,
    # cadastro incompleto) existem pra proteger a RESERVA FEITA PELO
    # PRÓPRIO MÉDICO nesta tela, não uma ação manual do admin. Por isso
    # todas pulam quando criado_por_admin=True.
    # Pedido do Paulo em 30/09/2026: removida a checagem de
    # tipo_vinculo='fixo'/'horista' -- essas classificações e as agendas
    # (Agenda Fixos, Agenda Horistas) que dependiam delas foram removidas
    # do sistema; todo médico agora é 'avulso' e passa por este fluxo.
    if criado_por_admin:
        return
    if medico and not medico.get("autorizado", True):
        raise NaoAutorizadoError()
    if medico and medico.get("exige_contrato") and not medico.get("contrato_assinado_em"):
        # v101: confere na Autentique antes de barrar (ele pode ter assinado agora há pouco)
        from app.services import autentique_service
        try:
            if medico.get("contrato_autentique_id") and autentique_service.configurado():
                autentique_service.atualizar_status(medico["id"])
                medico = db.get_medico_by_id(medico["id"]) or medico
        except Exception as e:
            print(f"[reserva] não consegui conferir o contrato na Autentique: {e}")
        if autentique_service.contrato_pendente(medico):
            raise ContratoPendenteError()
    if medico and exige_dados_pessoais(medico):
        faltando = _campos_pessoais_faltando(medico)
        if faltando:
            raise DadosPessoaisIncompletosError(faltando)


def reservar_turno(medico_id: str, consultorio_id: str, data: str, periodo: str,
                    criado_por_admin: bool = False) -> dict:
    from app.services import template_service
    from app.services import google_calendar_service as gcal

    # Busca o médico uma vez só e reaproveita em tudo abaixo (checagem de
    # autorização/cadastro, e depois a checagem do Google Agenda) -- pedido
    # do Paulo em 23/09/2026 (item 8, acelerar a reserva): antes eram duas
    # idas ao banco pro mesmo registro.
    medico = db.get_medico_by_id(medico_id)
    _checar_pode_alugar_avulso(medico, criado_por_admin=criado_por_admin)
    _checar_data_nao_passada(data, db.PERIODOS_HORARIOS[periodo][0])
    if not criado_por_admin and not template_service.data_tem_matriz_gerada(data):
        raise MatrizNaoGeradaError()
    if not criado_por_admin and template_service.dia_esta_oculto(data):
        raise ConflitoDeReservaError("Esse dia não está disponível para reserva.")

    horarios_do_turno = template_service.HORARIOS_POR_PERIODO[periodo]
    if not template_service.verificar_disponibilidade(consultorio_id, data, horarios_do_turno):
        raise ConflitoDeReservaError(
            "Esse turno não está disponível para reserva nesse dia da semana "
            "(um ou mais horários estão bloqueados na Semana Padrão pelo administrador)."
        )

    # preço do turno = preço da hora avulsa (ver creditos_db.preco_hora_avulsa,
    # baseado em pacotes_horas) vezes a quantidade de horas que esse
    # período cobre -- desde 10/09/2026 não existe mais um preco_turno
    # fixo separado, é sempre derivado do mesmo preço-base de hora avulsa.
    preco = creditos_db.calcular_preco_horas(len(horarios_do_turno))

    # Pedido do Paulo em 21/09/2026: as 3 primeiras reservas do médico
    # (qualquer canal) são de graça (tryout) -- só exige saldo se a
    # cortesia já acabou.
    usa_tryout = creditos_db.tryout_restante(medico_id) > 0
    if not usa_tryout:
        saldo_atual = creditos_db.obter_saldo(medico_id)
        if saldo_atual < preco:
            raise SaldoInsuficienteError(
                saldo_atual, preco,
                horas_disponiveis=creditos_db.estimar_horas_compraveis(saldo_atual),
                horas_necessarias=len(horarios_do_turno),
            )

    hora_inicio_periodo, hora_fim_periodo = db.PERIODOS_HORARIOS[periodo]
    _checar_conflito_google(medico, data, hora_inicio_periodo, hora_fim_periodo)

    try:
        reserva = db.criar_reserva(consultorio_id, medico_id, data, periodo, tryout=usa_tryout)
    except Exception:
        raise ConflitoDeReservaError("Esse turno já foi reservado por outra pessoa. Atualize a página.")

    resultado = creditos_db.debitar_credito_por_reserva(
        medico_id, preco, reserva["id"], quantidade_horas=len(horarios_do_turno), tryout=usa_tryout
    )
    _rodar_em_segundo_plano(_finalizar_pos_reserva, medico, consultorio_id, reserva,
                             data, hora_inicio_periodo, hora_fim_periodo, medico_id)
    return {"reserva": reserva, "preco": preco, "tryout": usa_tryout, "saldo_atual": resultado["saldo_novo"],
            "saldo_horas": creditos_db.saldo_em_horas_medico(medico_id)}


def reservar_por_hora(medico_id: str, consultorio_id: str, data: str,
                       hora_inicio: str, quantidade_horas: int,
                       criado_por_admin: bool = False, debitar: bool = True) -> dict:
    """
    `criado_por_admin` -- pedido do Paulo em 21/09/2026, botão "Agendar
    para:" da Agenda Horistas: o administrador reserva EM NOME do
    médico, debitando o saldo dele exatamente como se ele mesmo tivesse
    reservado (mesmas checagens de saldo/conflito/autorização abaixo),
    só marcando na reserva que foi o admin quem fez (ver
    db.criar_reserva_por_hora).

    `debitar` -- pedido do Paulo em 04/11/2026 (Visualizar agenda >
    Reservar): o admin pode reservar SEM debitar o saldo do médico
    (caixa "Debitar no saldo de horas do cliente" desmarcada). Aí não
    exige saldo e grava uma transação de valor 0 (para o extrato mostrar
    o agendamento e para o cancelamento saber que não há o que
    reembolsar).
    """
    from app.services import template_service

    # Busca o médico uma vez só e reaproveita (ver comentário em
    # _checar_pode_alugar_avulso) -- pedido do Paulo em 23/09/2026 (item
    # 8, acelerar a reserva).
    medico = db.get_medico_by_id(medico_id)
    _checar_pode_alugar_avulso(medico, criado_por_admin=criado_por_admin)
    _checar_data_nao_passada(data, hora_inicio)
    if not criado_por_admin and not template_service.data_tem_matriz_gerada(data):
        raise MatrizNaoGeradaError()
    if not criado_por_admin and template_service.dia_esta_oculto(data):
        raise ConflitoDeReservaError("Esse dia não está disponível para reserva.")

    precos = creditos_db.obter_precos()
    horas_minimas = int(precos.get("horas_minimas", 1))
    if quantidade_horas < horas_minimas:
        raise ValueError(f"O mínimo é {horas_minimas} hora(s) por reserva.")

    horarios_ocupados = template_service.horas_da_reserva_por_hora(hora_inicio, quantidade_horas)
    if not template_service.verificar_disponibilidade(consultorio_id, data, horarios_ocupados):
        raise ConflitoDeReservaError(
            "Um ou mais desses horários está indisponível na Semana Padrão."
        )
    # Bloqueios/reservas manuais da Matriz do administrador -- pedido do
    # Paulo em 23/09/2026 (item 8, acelerar a reserva): antes era uma
    # query por horário ocupado (pra reserva de 1h só, sem diferença, mas
    # pra reservas de várias horas seguidas isso virava várias idas ao
    # banco em série); agora é uma query só, com "in".
    client = db.get_client()
    conflitos_admin = (client.table("matriz_reservas_admin").select("id,horario")
                        .eq("consultorio_id", consultorio_id).eq("data", data)
                        .in_("horario", horarios_ocupados).execute().data)
    if conflitos_admin:
        raise ConflitoDeReservaError("Um ou mais desses horários já foi reservado pelo administrador.")

    preco = creditos_db.calcular_preco_horas(quantidade_horas, precos)

    # Pedido do Paulo em 21/09/2026: as 3 primeiras reservas do médico
    # (qualquer canal -- site ou Dora) são de graça (tryout) -- só exige
    # saldo se a cortesia já acabou.
    usa_tryout = creditos_db.tryout_restante(medico_id) > 0
    if debitar and not usa_tryout:
        saldo_atual = creditos_db.obter_saldo(medico_id)
        if saldo_atual < preco:
            raise SaldoInsuficienteError(
                saldo_atual, preco,
                horas_disponiveis=creditos_db.estimar_horas_compraveis(saldo_atual),
                horas_necessarias=quantidade_horas,
            )

    hora_fim = db.somar_horas(hora_inicio, quantidade_horas)
    _checar_conflito_google(medico, data, hora_inicio, hora_fim)

    try:
        reserva = db.criar_reserva_por_hora(consultorio_id, medico_id, data, hora_inicio, quantidade_horas,
                                             criado_por_admin=criado_por_admin, tryout=usa_tryout)
    except ValueError as e:
        raise ConflitoDeReservaError(str(e))

    if debitar:
        resultado = creditos_db.debitar_credito_por_reserva(
            medico_id, preco, reserva["id"], quantidade_horas=quantidade_horas,
            criado_por_admin=criado_por_admin, tryout=usa_tryout,
        )
    else:
        resultado = creditos_db.registrar_transacao(
            medico_id, tipo="consumo", valor=0.0,
            descricao="Reserva sem débito de horas (agendada pelo administrador da Lifemax)",
            reserva_id=reserva["id"], quantidade_horas=0,
        )
    _rodar_em_segundo_plano(_finalizar_pos_reserva, medico, consultorio_id, reserva,
                             data, hora_inicio, hora_fim, medico_id)
    return {"reserva": reserva, "preco": preco if debitar else 0.0, "tryout": usa_tryout, "saldo_atual": resultado["saldo_novo"],
            "saldo_horas": creditos_db.saldo_em_horas_medico(medico_id)}


def _para_iso_com_fuso(data: str, hora: str) -> str:
    """
    Monta um horário no formato que o Google Agenda exige (RFC3339),
    assumindo fuso de Brasília (-03:00) — o sistema hoje não guarda
    fuso horário por médico, então essa é uma simplificação. Se no
    futuro você tiver médicos em outros fusos, isso precisa mudar.
    """
    return f"{data}T{hora}:00-03:00"


# Tempo máximo que a checagem no Google Agenda pode levar ANTES de
# devolver a resposta pro médico -- pedido do Paulo em 22/09/2026:
# reclamou que clicar em "Reservar" ainda demorava muito pra "marcar" a
# célula. O envio de e-mail e a criação do evento já rodavam em
# background desde 15/09/2026 (ver _rodar_em_segundo_plano), mas essa
# checagem de CONFLITO precisa de uma resposta antes de criar a reserva
# (senão não dá pra bloquear o conflito) -- então ela continuava
# travando a resposta inteira, às vezes por vários segundos, quando o
# Google demorava pra renovar o token/responder. Com o timeout abaixo,
# se o Google não responder rápido, a reserva segue em frente sem essa
# checagem extra (mesmo comportamento de "não bloquear por causa
# disso" que já existia pra qualquer outro erro do Google, só que agora
# também vale para "demorou demais", não só para "deu erro").
GOOGLE_CALENDAR_TIMEOUT_SEGUNDOS = 2.5


def _checar_conflito_google(medico: dict | None, data: str, hora_inicio: str, hora_fim: str):
    """
    Checagem EXTRA (além da trava própria do sistema): se o médico
    conectou o Google Agenda dele, também olha lá para evitar marcar
    um turno em cima de um compromisso pessoal. Se ele não conectou,
    essa checagem é pulada silenciosamente — não é obrigatória. Roda
    numa thread à parte com um teto de tempo (GOOGLE_CALENDAR_TIMEOUT_SEGUNDOS)
    -- se o Google não responder a tempo, seguimos sem bloquear a
    reserva por causa disso (é um bônus, não uma dependência crítica).
    """
    if not medico or not medico.get("google_calendar_conectado"):
        return
    from app.services import google_calendar_service as gcal

    inicio_iso = _para_iso_com_fuso(data, hora_inicio)
    fim_iso = _para_iso_com_fuso(data, hora_fim)
    resultado: dict = {}

    def _checar():
        try:
            resultado["tem_conflito"] = gcal.verificar_conflito(medico, inicio_iso, fim_iso)
        except Exception as e:
            resultado["erro"] = e

    thread = threading.Thread(target=_checar, daemon=True)
    thread.start()
    thread.join(timeout=GOOGLE_CALENDAR_TIMEOUT_SEGUNDOS)

    if thread.is_alive():
        # ainda rodando depois do teto de tempo -- não travamos a
        # reserva esperando, a thread termina sozinha em background
        # (não faz nada além de ler a agenda, então não tem efeito
        # colateral seguir sem o resultado dela)
        print(f"[reserva_service] Checagem do Google Agenda passou de {GOOGLE_CALENDAR_TIMEOUT_SEGUNDOS}s, "
              f"seguindo sem bloquear a reserva.")
        return

    if "erro" in resultado:
        # se a checagem no Google falhar por qualquer motivo (token
        # vencido, API fora do ar, etc), não travamos a reserva por
        # causa disso — é uma checagem extra, não uma dependência crítica
        print(f"[reserva_service] Não consegui checar conflito no Google Agenda: {resultado['erro']}")
        return

    if resultado.get("tem_conflito"):
        raise ConflitoDeReservaError(
            "Esse horário conflita com um compromisso na sua Google Agenda pessoal."
        )


def _criar_evento_google(medico: dict | None, consultorio_id: str, reserva: dict,
                          data: str, hora_inicio: str, hora_fim: str):
    """Cria o evento correspondente na Google Agenda do médico, se ele tiver conectado."""
    if not medico or not medico.get("google_calendar_conectado"):
        return
    from app.services import google_calendar_service as gcal

    try:
        consultorio = db.get_consultorio_by_id(consultorio_id)
        inicio_iso = _para_iso_com_fuso(data, hora_inicio)
        fim_iso = _para_iso_com_fuso(data, hora_fim)
        evento_id = gcal.criar_evento(
            medico,
            titulo=f"Lifemax — {consultorio['nome'] if consultorio else 'Consultório'}",
            inicio_iso=inicio_iso,
            fim_iso=fim_iso,
            descricao="Reserva feita pelo sistema Lifemax.",
        )
        if evento_id:
            db.get_client().table("reservas").update({"google_evento_id": evento_id}).eq("id", reserva["id"]).execute()
    except Exception as e:
        print(f"[reserva_service] Não consegui criar o evento na Google Agenda: {e}")


def _hora_inicio_da_reserva(reserva: dict) -> str:
    """Hora de início real da reserva -- pra reserva por hora, vem gravado
    direto (hora_inicio); pra turno, deriva do período (PERIODOS_HORARIOS)
    porque turno só guarda 'manha'/'tarde'/'noite', sem hora explícita."""
    if reserva.get("tipo_reserva") == "hora" and reserva.get("hora_inicio"):
        return str(reserva["hora_inicio"])[:5]
    periodo = reserva.get("periodo")
    return db.PERIODOS_HORARIOS.get(periodo, ("08:00",))[0]


def _quantidade_horas_da_reserva(reserva: dict) -> int:
    """Quantas horas essa reserva ocupa -- usado só como PLANO B pra
    calcular o reembolso, caso não exista (por algum motivo) a transação
    de consumo original ligada a essa reserva."""
    if reserva.get("tipo_reserva") == "hora":
        return int(reserva.get("quantidade_horas") or 0)
    from app.services import template_service
    periodo = reserva.get("periodo")
    return len(template_service.HORARIOS_POR_PERIODO.get(periodo, []))


def cancelar_reserva(reserva_id: str, medico_id: str) -> dict:
    """Cancela uma reserva do próprio médico logado (nunca de outro --
    conferido aqui mesmo, defesa em profundidade além do que a rota já
    faz)."""
    reserva = db.get_reserva_by_id(reserva_id)
    if not reserva:
        raise ValueError("Reserva não encontrada.")
    if reserva["medico_id"] != medico_id:
        raise ValueError("Essa reserva não é sua.")
    return _efetivar_cancelamento(reserva, cancelado_por_admin=False)


def cancelar_reserva_admin(reserva_id: str, reembolsar: bool = True) -> dict:
    """Pedido do Paulo em 21/09/2026: botão "Cancelar agendamento" da
    Agenda Horistas (admin) -- cancela a reserva de QUALQUER médico (sem
    checar dono, porque quem está cancelando aqui é o administrador),
    com a MESMA regra de reembolso (12h) e os mesmos avisos que valem
    pra um cancelamento feito pelo próprio médico."""
    reserva = db.get_reserva_by_id(reserva_id)
    if not reserva:
        raise ValueError("Reserva não encontrada.")
    return _efetivar_cancelamento(reserva, cancelado_por_admin=True, reembolsar=reembolsar)


def reserva_dentro_de_12h(reserva: dict) -> bool:
    """True se faltar menos de 12h para o início da reserva (sem direito a
    reembolso). Mesma conta usada em _efetivar_cancelamento; exposta para a
    tela de cancelamento do admin avisar ANTES de confirmar."""
    try:
        inicio_dt = datetime.strptime(f"{str(reserva['data'])[:10]} {_hora_inicio_da_reserva(reserva)}", "%Y-%m-%d %H:%M")
    except Exception:
        return False
    agora = datetime.utcnow() - timedelta(hours=3)
    return (inicio_dt - agora) < timedelta(hours=HORAS_MINIMAS_PARA_REEMBOLSO)


def _efetivar_cancelamento(reserva: dict, cancelado_por_admin: bool, reembolsar: bool = True) -> dict:
    """Lógica comum a cancelar_reserva e cancelar_reserva_admin -- extraída
    em 21/09/2026 pra não duplicar a regra de reembolso de 12h (pedido do
    Paulo em 10/09/2026) nem o e-mail de confirmação.

    Se faltar 12h ou mais para o início da reserva, devolve as horas
    gastas (reembolso, pro médico DONO da reserva, mesmo quando quem
    cancelou foi o admin); se faltar menos de 12h, o cancelamento ainda
    é permitido, mas SEM reembolso -- essa regra vale igual pros dois
    casos.

    O reembolso busca o valor EXATO da transação de consumo original
    (creditos_transacoes ligada a essa reserva) em vez de recalcular no
    preço atual -- protege contra o preço da hora ter mudado entre a
    reserva e o cancelamento."""
    reserva_id = reserva["id"]
    medico_id = reserva["medico_id"]

    if reserva["status"] == "cancelada":
        raise ValueError("Essa reserva já está cancelada.")

    hora_inicio = _hora_inicio_da_reserva(reserva)
    try:
        inicio_dt = datetime.strptime(f"{reserva['data']} {hora_inicio}", "%Y-%m-%d %H:%M")
    except Exception:
        inicio_dt = None

    # Fuso fixo de Brasília (-03:00), mesma simplificação já usada em
    # _para_iso_com_fuso pro Google Agenda (o sistema não guarda fuso
    # horário por médico).
    agora = datetime.utcnow() - timedelta(hours=3)
    dentro_de_12h = inicio_dt is not None and (inicio_dt - agora) < timedelta(hours=HORAS_MINIMAS_PARA_REEMBOLSO)

    # v139: quem usa a Dora (aceitou o termo) pode cancelar até 8 reservas por mês; do 9º em diante a hora é perdida (sem reembolso).
    perdeu_limite_dora, situacao_dora = False, None
    if not cancelado_por_admin:
        try:
            from app.services import dora_contrato_service as _ct
            _med = db.get_medico_by_id(medico_id) or {}
            situacao_dora = _ct.situacao_cancelamentos(_med)
            perdeu_limite_dora = bool(situacao_dora and situacao_dora["usados"] >= situacao_dora["limite"])
        except Exception as e:
            print(f"[reserva] limite de cancelamentos da Dora não conferido: {e}", flush=True)

    db.marcar_reserva_cancelada(reserva_id, cancelado_por_admin=cancelado_por_admin)
    try:  # v139: horários marcados como "já tenho paciente" nessa reserva deixam de valer
        from app.services import agenda_horista_service as _ag
        _ag.liberar_slots_da_reserva(reserva)
    except Exception as e:
        print(f"[reserva] horários ocupados não liberados: {e}", flush=True)
    try:  # v130: consultas de pacientes dentro dessa reserva caem junto (aviso ao paciente fica pendente p/ a Dora)
        from app.services import agenda_horista_service
        agenda_horista_service.cancelar_por_reserva(reserva_id)
    except Exception as e:
        print(f"[reserva] consultas da reserva {reserva_id} não foram canceladas: {e}", flush=True)

    reembolsado = False
    horas_reembolsadas = 0
    saldo_atual = creditos_db.obter_saldo(medico_id)

    # `reembolsar=False`: o admin desmarcou "Reembolsar hora para o médico"
    # (04/11/2026) -- cancela sem devolver o saldo.
    if reembolsar and not dentro_de_12h and not perdeu_limite_dora:
        transacao_original = db.obter_transacao_consumo_da_reserva(reserva_id)
        if transacao_original:
            valor_reembolso = abs(float(transacao_original["valor"]))
            horas_reembolsadas = int(transacao_original.get("quantidade_horas") or _quantidade_horas_da_reserva(reserva))
        else:
            horas_reembolsadas = _quantidade_horas_da_reserva(reserva)
            valor_reembolso = creditos_db.calcular_preco_horas(horas_reembolsadas) if horas_reembolsadas > 0 else 0.0

        if valor_reembolso > 0:
            descricao = "Reembolso por cancelamento de reserva" + (
                " (cancelada pelo administrador da Lifemax)" if cancelado_por_admin else ""
            )
            resultado = creditos_db.registrar_transacao(
                medico_id, tipo="ajuste", valor=valor_reembolso,
                descricao=descricao, reserva_id=reserva_id,
                quantidade_horas=horas_reembolsadas, carteira="salas",
            )
            saldo_atual = resultado["saldo_novo"]
            reembolsado = True

    # Item 5 (pedido do Paulo em 11/09/2026): confirma o cancelamento por
    # e-mail direto pro médico, se ele tiver e-mail cadastrado -- roda em
    # background (pedido do Paulo em 15/09/2026, mesmo motivo da reserva:
    # não travar a resposta esperando o envio do e-mail).
    _rodar_em_segundo_plano(_notificar_cancelamento_por_email, medico_id, reserva)

    return {
        "reembolsado": reembolsado,
        "horas_reembolsadas": horas_reembolsadas if reembolsado else 0,
        "saldo_atual": saldo_atual,
        "saldo_horas": creditos_db.saldo_em_horas_medico(medico_id),
        "dentro_de_12h": dentro_de_12h,
        "medico_id": medico_id,
        "perdeu_hora_limite_dora": perdeu_limite_dora,
        "cancelamentos_dora": ({"usados": situacao_dora["usados"] + 1, "limite": situacao_dora["limite"]} if situacao_dora else None),
    }


def remarcar_reserva_admin(reserva_id: str, consultorio_id: str, data: str, hora_inicio: str, avisar_medico: bool = True) -> dict:
    """v161 (pedido do Paulo, 17/12/2026): o ADMINISTRADOR muda de lugar (sala/dia/horário) uma reserva por hora já
    feita, sem mexer no saldo do médico (as horas e o valor cobrado continuam os mesmos) e sem gerar matriz nova.
    Só reservas por hora (turno inteiro: cancelar e reservar de novo). Recusa se o destino não comporta TODAS as horas
    seguidas, se já passou, se cai em regra fixa (domingo/sábado à noite/semana padrão), em bloqueio do admin ou em outra
    reserva, e se a reserva tem consulta de paciente (Dora) marcada, que ficaria com dia/horário errado."""
    from app.services import template_service
    reserva = db.get_reserva_by_id(reserva_id)
    if not reserva or reserva.get("status") == "cancelada":
        raise ValueError("Reserva não encontrada ou já cancelada.")
    if reserva.get("tipo_reserva") != "hora":
        raise ValueError("Só dá para remarcar reservas por hora. Para mudar um turno inteiro, cancele e reserve de novo.")
    qtd = int(reserva.get("quantidade_horas") or 1)
    inicio_atual = _hora_inicio_da_reserva(reserva)
    data_atual = str(reserva["data"])[:10]
    if (reserva["consultorio_id"], data_atual, inicio_atual) == (consultorio_id, data, hora_inicio):
        raise ValueError("O destino é o mesmo horário em que a reserva já está.")
    horarios = template_service.horas_da_reserva_por_hora(hora_inicio, qtd)
    if any(h not in template_service.HORARIOS_DO_DIA for h in horarios):
        raise ValueError(f"A reserva tem {qtd} hora(s) seguida(s) e não cabe a partir das {hora_inicio}.")
    _checar_data_nao_passada(data, hora_inicio)
    if not template_service.verificar_disponibilidade(consultorio_id, data, horarios):
        raise ConflitoDeReservaError("Um ou mais desses horários está indisponível pela regra fixa (fim de semana/semana padrão).")
    cli = db.get_client()
    if cli.table("matriz_reservas_admin").select("id").eq("consultorio_id", consultorio_id).eq("data", data) \
            .in_("horario", horarios).execute().data:
        raise ConflitoDeReservaError("Um ou mais desses horários está bloqueado pelo administrador. Desbloqueie antes.")
    novo_fim = db.somar_horas(hora_inicio, qtd)
    for o in cli.table("reservas").select("id,periodo,tipo_reserva,hora_inicio,hora_fim").eq("consultorio_id", consultorio_id) \
            .eq("data", data).neq("status", "cancelada").execute().data:
        if o["id"] == reserva_id:
            continue
        ini, fim = ((db.PERIODOS_HORARIOS[o["periodo"]]) if o["tipo_reserva"] == "turno" else (o.get("hora_inicio"), o.get("hora_fim")))
        if not ini or not fim:
            continue
        if db._minutos(hora_inicio) < db._minutos(str(fim)[:5]) and db._minutos(str(ini)[:5]) < db._minutos(novo_fim):
            raise ConflitoDeReservaError("Esse horário já tem outra reserva nesse consultório.")
    try:
        if cli.table("consultas_horista").select("id").eq("reserva_id", reserva_id).eq("status", "agendada").limit(1).execute().data:
            raise ValueError("Essa reserva tem consulta de paciente marcada pela Dora. Cancele ou remarque a consulta primeiro.")
    except ValueError:
        raise
    except Exception as e:  # tabela/coluna ausente: segue sem essa checagem
        print(f"[reserva_service] remarcar: checagem de consultas da Dora ignorada ({e})")
    try:
        cli.table("reservas").update({"consultorio_id": consultorio_id, "data": data, "hora_inicio": hora_inicio,
                                       "hora_fim": novo_fim}).eq("id", reserva_id).execute()
    except Exception as e:
        raise ConflitoDeReservaError(f"Não consegui mover para esse horário (conflito com outra reserva): {e}")
    antes = {"consultorio_id": reserva["consultorio_id"], "data": data_atual, "hora_inicio": inicio_atual}
    print(f"[remarcar] reserva {reserva_id}: {antes} -> {consultorio_id} {data} {hora_inicio} ({qtd}h)")
    if avisar_medico:
        _rodar_em_segundo_plano(_notificar_remarcacao_por_email, reserva["medico_id"], antes, consultorio_id, data, hora_inicio, novo_fim)
    return {"reserva_id": reserva_id, "horas": qtd, "hora_fim": novo_fim}


def _notificar_remarcacao_por_email(medico_id: str, antes: dict, consultorio_id: str, data: str, hora_inicio: str, hora_fim: str):
    """E-mail ao médico avisando que a reserva dele foi remarcada pelo administrador (em segundo plano)."""
    try:
        medico = db.get_medico_by_id(medico_id)
        if not (medico and medico.get("email")):
            return
        def _dia(d):
            return f"{d[8:10]}/{d[5:7]}/{d[:4]}"
        c_antes = db.get_consultorio_by_id(antes["consultorio_id"]) or {}
        c_novo = db.get_consultorio_by_id(consultorio_id) or {}
        corpo = (f"<p>Olá, {medico.get('nome') or ''}.</p>"
                 f"<p>A Lifemax <b>remarcou</b> a sua reserva de consultório. As horas e o valor continuam os mesmos.</p>"
                 f"<p><b>Antes:</b> {c_antes.get('nome', '')} — {_dia(antes['data'])} às {antes['hora_inicio']}<br>"
                 f"<b>Agora:</b> {c_novo.get('nome', '')} — {_dia(data)}, das {hora_inicio} às {hora_fim}</p>"
                 f"<p>Se esse novo horário não servir, fale com a Lifemax pelos canais de contato.</p>")
        email_service.enviar_email([medico["email"]], "Sua reserva na Lifemax foi remarcada", corpo)
    except Exception as e:
        print(f"[reserva_service] Erro ao avisar remarcação: {e}")


def _notificar_cancelamento_por_email(medico_id: str, reserva: dict):
    """E-mail de confirmação de cancelamento pro médico -- roda em
    background (ver _rodar_em_segundo_plano), não pode travar nem quebrar
    o cancelamento (que já foi efetivado antes de chamar isso)."""
    try:
        medico = db.get_medico_by_id(medico_id)
        if medico and medico.get("email"):
            consultorio = db.get_consultorio_by_id(reserva["consultorio_id"])
            descricao_periodo = reserva.get("periodo") or f"{reserva.get('quantidade_horas')}h avulsa " \
                                                            f"({reserva.get('hora_inicio', '')}-{reserva.get('hora_fim', '')})"
            email_service.notificar_cancelamento_medico(
                nome_medico=medico["nome"],
                consultorio_nome=consultorio["nome"] if consultorio else "Consultório",
                data=reserva["data"],
                horario=descricao_periodo,
                destinatario=medico["email"],
                saldo_horas=creditos_db.saldo_em_horas_medico(medico_id),
            )
    except Exception as e:
        print(f"[reserva_service] Erro ao mandar confirmação de cancelamento pro médico: {e}")


def _finalizar_pos_reserva(medico: dict | None, consultorio_id: str, reserva: dict,
                            data: str, hora_inicio: str, hora_fim: str, medico_id: str):
    """Agrupa as ações de pós-reserva que rodam em background (ver
    _rodar_em_segundo_plano acima): criar o evento no Google Agenda (se
    conectado) e mandar os e-mails de notificação. Nada aqui pode
    demorar a resposta que o médico já recebeu na tela."""
    _criar_evento_google(medico, consultorio_id, reserva, data, hora_inicio, hora_fim)
    _pos_reserva(medico_id, consultorio_id, reserva)


def _pos_reserva(medico_id: str, consultorio_id: str, reserva: dict):
    """Ações comuns depois de qualquer reserva bem-sucedida: avisa a
    recepção por email e checa se o médico precisa de alerta de saldo baixo.

    ⚠️ Tudo aqui roda DEPOIS que o crédito já foi debitado e a reserva já
    foi criada -- por isso cada passo tem seu próprio try/except: um erro
    ao mandar o email de aviso não pode virar um 500 pro médico que já
    pagou e já reservou o horário (achado em 10/09/2026, testando a troca
    de preços: a busca de `funcionarios` estava FORA do try/except e
    quebrava a reserva inteira sempre que essa tabela não existisse --
    ver migration_funcionarios.sql, que cria a tabela que faltava)."""
    medico = db.get_medico_by_id(medico_id)
    consultorio = db.get_consultorio_by_id(consultorio_id)

    descricao_periodo = reserva.get("periodo") or f"{reserva.get('quantidade_horas')}h avulsa " \
                                                    f"({reserva.get('hora_inicio', '')}-{reserva.get('hora_fim', '')})"
    try:
        destinatarios = [f["email"] for f in db.listar_funcionarios_ativos()]
        email_service.notificar_turno_escolhido(
            medico_nome=medico["nome"] if medico else "Médico",
            consultorio_nome=consultorio["nome"] if consultorio else "Consultório",
            data=reserva["data"],
            periodo=descricao_periodo,
            destinatarios=destinatarios,
        )
    except Exception as e:
        print(f"[reserva_service] Erro ao notificar funcionários: {e}")

    # Item 5 (pedido do Paulo em 11/09/2026): confirma o agendamento por
    # e-mail direto pro PRÓPRIO médico (diferente do aviso de
    # funcionários acima) -- só se ele tiver e-mail cadastrado.
    if medico and medico.get("email"):
        try:
            email_service.notificar_agendamento_medico(
                nome_medico=medico["nome"],
                consultorio_nome=consultorio["nome"] if consultorio else "Consultório",
                data=reserva["data"],
                horario=descricao_periodo,
                destinatario=medico["email"],
                saldo_horas=creditos_db.saldo_em_horas_medico(medico_id),
            )
        except Exception as e:
            print(f"[reserva_service] Erro ao mandar confirmação de agendamento pro médico: {e}")

    if medico:
        try:
            saldo_apos = creditos_db.obter_saldo(medico_id)
            notificacao_saldo.verificar_e_notificar_saldo_baixo(medico, saldo_apos)
            notificacao_saldo.verificar_e_notificar_saldo_baixo_fixo(medico, saldo_apos)
        except Exception as e:
            print(f"[reserva_service] Erro ao verificar alerta de saldo baixo: {e}")


# ---------- E-mail de confirmação da consulta (pedido do Paulo em 22/10/2026) ----------
#
# Botão "Enviar e-mail de confirmação" no fim de cada agendamento em "Minha
# agenda": mensagem padrão com endereço (Rua Gonçalves Dias, 82 + sala
# escolhida) e horário da consulta; o médico escolhe o paciente na lista dos
# cadastrados por ele e o e-mail do paciente é puxado do cadastro.

ENDERECO_CONFIRMACAO = "Rua Gonçalves Dias, 82"


def _reserva_do_medico(reserva_id: str, medico_id: str) -> dict:
    reserva = db.get_reserva_by_id(reserva_id)
    if not reserva:
        raise ValueError("Reserva não encontrada.")
    if reserva["medico_id"] != medico_id:
        raise ValueError("Essa reserva não é sua.")
    if reserva.get("status") == "cancelada":
        raise ValueError("Essa reserva foi cancelada.")
    return reserva


def _limpar_horario(horario: str | None) -> str:
    """Horário digitado pelo médico no e-mail de confirmação (campo opcional, texto livre)."""
    return " ".join((horario or "").split())[:40]


def montar_confirmacao_consulta(reserva_id: str, medico_id: str, nome_paciente: str | None = None,
                                horario: str | None = None) -> dict:
    """Devolve {assunto, mensagem} -- a MESMA mensagem que aparece na tela
    de prévia e que vai por e-mail (um lugar só, pra não divergir)."""
    reserva = _reserva_do_medico(reserva_id, medico_id)
    medico = db.get_medico_by_id(medico_id)
    consultorio = db.get_consultorio_by_id(reserva["consultorio_id"])
    sala = consultorio["nome"] if consultorio else "Consultório"
    if consultorio and not sala.strip().lower().startswith("sala"):
        sala = f"Sala {sala.strip()}"
    try:  # v102: endereço da unidade do consultório (sem a tabela unidades, mantém o endereço antigo)
        endereco = db.mapa_endereco_por_consultorio().get(reserva["consultorio_id"]) or ENDERECO_CONFIRMACAO
    except Exception:
        endereco = ENDERECO_CONFIRMACAO
    d = str(reserva["data"])[:10]
    data_br = f"{d[8:10]}/{d[5:7]}/{d[0:4]}"
    nome_medico = medico["nome"] if medico else ""
    horario = _limpar_horario(horario)
    saudacao = f"Olá, {nome_paciente}!" if nome_paciente else "Olá!"
    mensagem = (
        f"{saudacao}\n\n"
        f"Sua consulta com {nome_medico} está confirmada.\n\n"
        f"Data: {data_br}\n"
        + (f"Horário: {horario}\n" if horario else "") +
        f"Endereço: {endereco} — {sala}\n\n"
        f"Qualquer dúvida, fale com o seu médico."
    )
    return {"assunto": f"Confirmação de consulta — {data_br}", "mensagem": mensagem}


def enviar_confirmacao_consulta(reserva_id: str, medico_id: str, paciente_id: str, mensagem: str | None = None,
                                horario: str | None = None) -> dict:
    from app.services import pacientes_service
    if not paciente_id:
        raise ValueError("Escolha o paciente.")
    paciente = pacientes_service.get_paciente_by_id(paciente_id)
    if not paciente or paciente["medico_id"] != medico_id:
        raise ValueError("Paciente não encontrado.")
    if not paciente.get("email"):
        raise ValueError(f'O paciente "{paciente["nome_completo"]}" não tem e-mail cadastrado.')
    conteudo = montar_confirmacao_consulta(reserva_id, medico_id, paciente["nome_completo"], horario)
    # "Editar mensagem": o médico pode trocar o texto padrão.
    texto = (mensagem or "").strip() or conteudo["mensagem"]
    if len(texto) > 3000:
        raise ValueError("A mensagem está muito longa (máximo de 3000 caracteres).")
    enviado = email_service.notificar_confirmacao_consulta(
        destinatario=paciente["email"], assunto=conteudo["assunto"], mensagem=texto)
    return {"enviado": enviado, "email": paciente["email"]}


def horarios_livres(consultorio_id: str, data_str: str) -> list[str]:
    """Horários (dos fixos do dia) livres num consultório numa data -- usado pela Dora e pela Lana (v129)."""
    from app.services import template_service
    client = db.get_client()
    if template_service.dia_esta_oculto(data_str):
        return []
    dia_semana = template_service.dia_chave(data_str)
    bloqueios = template_service.listar_bloqueios()
    reservas = (client.table("reservas").select("hora_inicio,quantidade_horas,periodo,tipo_reserva")
                .eq("consultorio_id", consultorio_id).eq("data", data_str).neq("status", "cancelada").execute().data)
    holds = (client.table("matriz_reservas_admin").select("horario")
             .eq("consultorio_id", consultorio_id).eq("data", data_str).execute().data)
    ocupados = set()
    for r in reservas:
        if r.get("tipo_reserva") == "hora" and r.get("hora_inicio"):
            ocupados.update(template_service.horas_da_reserva_por_hora(str(r["hora_inicio"])[:5], r.get("quantidade_horas") or 1))
        elif r.get("periodo"):
            ocupados.update(template_service.HORARIOS_POR_PERIODO.get(r["periodo"], []))
    for h in holds:
        ocupados.add(str(h["horario"])[:5])
    return [h for h in template_service.HORARIOS_DO_DIA
            if h not in ocupados and not template_service.esta_bloqueado(bloqueios, consultorio_id, dia_semana, h)]
