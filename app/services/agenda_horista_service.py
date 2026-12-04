"""
AGENDA SIMPLES do médico horista (v130, pedido do Paulo em 26/11/2026).

- Só existe para médicos com Dora LIBERADA pelo admin (dora_liberada) E ATIVADA pelo próprio médico (dora_ativa).
- A Dora só marca consulta DENTRO das horas de consultório que o médico já reservou (reservas não canceladas, de hoje em
  diante). Cada hora é dividida em janelas de `horista_duracao_consulta_min` (padrão 30 min).
- A Dora NÃO lista médicos por especialidade: só acha um médico quando o paciente diz o nome (busca com mínimo de 4 letras,
  no máximo 3 resultados). Quem oferece médicos por especialidade continua sendo o Lifedoctor.
- Todo agendamento/cancelamento/remarcação gera e-mail ao médico.
- Se a reserva do consultório é cancelada, as consultas dela são canceladas e ficam "aviso pendente" para a Dora avisar o paciente.
"""
from datetime import datetime, timedelta, timezone, date as _date
import psycopg2.errors
from app.services import supabase_client as db
from app.services import telefone_utils, template_service

MAX_DIAS_A_FRENTE = 60
MAX_CONSULTAS_FUTURAS_POR_TELEFONE = 3


class AgendaErro(Exception):
    def __init__(self, msg, status=400, extra=None):
        super().__init__(msg)
        self.msg, self.status, self.extra = msg, status, extra or {}


def agora_brt() -> datetime:
    return datetime.utcnow() - timedelta(hours=3)


def _s(v, n=None):
    t = str(v) if v is not None else ""
    return t[:n] if n else t


def medico_disponivel(medico_id: str) -> dict:
    """Médico com Dora liberada pelo admin, ativada por ele, PAGA (ou cortesia) e com cadastro apto (especialidade + forma de
    atendimento); senão, erro genérico (não revela o motivo nem cita o médico)."""
    from app.services import dora_assinatura_service as ass
    m = db.get_medico_by_id(medico_id) if medico_id else None
    if not m or not ass.dora_pode_agendar(m):
        raise AgendaErro("Este médico não tem agenda disponível por aqui.", 404, {"codigo": "indisponivel"})
    return m


def endereco_do_consultorio(nome_sala: str | None) -> str:
    """Salas com número acima de 1200 ficam na Av. Barão Homem de Melo, 4500; as demais na Rua Gonçalves Dias, 82."""
    import re
    from app.config import Config
    digitos = re.sub(r"\D", "", nome_sala or "")
    if digitos and int(digitos) > 1200:
        return Config.ENDERECO_BARAO_HOMEM_DE_MELO
    return Config.ENDERECO_GONCALVES_DIAS


def info_atendimento(m: dict) -> dict:
    """O que a Dora já informa hoje ao paciente sobre como o médico atende."""
    return {"especialidade": m.get("especialidade"), "convenios": m.get("convenios") or [],
            "formas_pagamento": m.get("formas_pagamento"), "valor_consulta": m.get("valor_consulta"),
            "retorno_particular": m.get("retorno_particular"), "retorno_convenio": m.get("retorno_convenio"),
            "tempo_consulta": m.get("tempo_consulta"), "idade_minima": m.get("idade_minima"),
            "politica_cancelamento": m.get("politica_cancelamento"), "observacoes": m.get("observacoes_atendimento")}


def buscar_por_nome(nome: str) -> list[dict]:
    nome = " ".join((nome or "").split())
    if len(nome) < 4:
        raise AgendaErro("Informe pelo menos 4 letras do nome do médico.")
    from app.services import dora_assinatura_service as ass
    achados = (db.get_client().table("medicos").select("*").ilike("nome", f"%{nome}%")
               .eq("dora_liberada", True).eq("dora_ativa", True).limit(10).execute().data)
    saida = []
    for m in achados:
        if not ass.dora_pode_agendar(m):
            continue
        try:
            tem = bool(horarios_livres(m["id"], limite=1))
        except Exception:
            tem = False
        saida.append({"id": m["id"], "nome": m["nome"], "tem_horarios": tem, "atendimento": info_atendimento(m)})
        if len(saida) == 3:
            break
    return saida


def diagnostico_nome(nome: str) -> list[dict]:
    """v134 (SÓ ADMIN): para cada médico cujo nome bate, mostra o que está impedindo (ou não) a Dora de achá-lo."""
    from app.services import dora_assinatura_service as ass
    nome = " ".join((nome or "").split())
    if not nome:
        return []
    saida = []
    for m in db.get_client().table("medicos").select("*").ilike("nome", f"%{nome}%").limit(15).execute().data:
        checks = [("Termo de adesão da Dora aceito pelo médico (Meus dados)", bool(m.get("dora_contrato_aceito_em"))),
                  ("Dora ON no admin (lista de clientes)", bool(m.get("dora_liberada"))),
                  ("Caixa 'permitir que a Dora agende' marcada pelo médico (Meus dados)", bool(m.get("dora_ativa"))),
                  ("Cadastro autorizado (não bloqueado)", m.get("autorizado") is not False),
                  ("Especialidade preenchida (só alerta o médico; não bloqueia)", bool((m.get("especialidade") or "").strip())),
                  ("Forma de atendimento (só alerta o médico; não bloqueia)", bool(m.get("convenios") or (m.get("formas_pagamento") or "").strip())),
                  ("Valor da consulta particular (só alerta o médico; não bloqueia)", "valor da consulta particular" not in ass.faltando_para_dora(m))]
        checks = [(r, v) for r, v in checks]
        try:
            tem = bool(horarios_livres(m["id"], limite=1))
        except Exception as e:
            tem = False
        saida.append({"nome": m["nome"], "checks": checks, "acha": ass.dora_pode_agendar(m),
                      "horarios": tem, "aviso_horarios": "" if tem else "Sem horários livres: o médico precisa ter consultório RESERVADO em dia futuro (a Dora só marca dentro das horas reservadas). Ele ainda é encontrado pelo nome."})
    return saida


def _horas_da_reserva(r: dict) -> list[str]:
    if r.get("tipo_reserva") == "hora" and r.get("hora_inicio"):
        return template_service.horas_da_reserva_por_hora(_s(r["hora_inicio"], 5), r.get("quantidade_horas") or 1)
    if r.get("periodo"):
        return list(template_service.HORARIOS_POR_PERIODO.get(r["periodo"], []))
    return []


def duracao_consulta_min(m: dict | None) -> int:
    """v153: lista 20/30/60 min em Meus dados (antes texto livre). v139: tempo da consulta informado em Meus dados ("30 minutos", "45", "1h", "1h30"). Sem informação válida = 30 min."""
    import re
    m = m or {}
    t = str(m.get("tempo_consulta") or "").lower().strip()
    v = None
    if t:
        h = re.search(r"(\d+)\s*(?:h|hora)", t)
        mi = re.search(r"(\d+)\s*(?:m|min)", t)
        if h:
            v = int(h.group(1)) * 60 + (int(mi.group(1)) if mi else (int(re.search(r"h\s*(\d{1,2})\b", t).group(1)) if re.search(r"h\s*(\d{1,2})\b", t) else 0))
        else:
            n = re.search(r"\d+", t)
            v = int(n.group(0)) if n else None
    if not v:
        v = m.get("horista_duracao_consulta_min") or 30
    return _snap_duracao(v)


DURACOES_PERMITIDAS = (20, 30, 60)


def _snap_duracao(v) -> int:
    """v153: o tempo de consulta é sempre 20, 30 ou 60 minutos (valores antigos digitados à mão viram o mais próximo)."""
    try:
        v = int(v)
    except Exception:
        return 30
    return 20 if v <= 25 else (30 if v <= 45 else 60)


def tempo_consulta_escolhido(m: dict | None) -> str:
    """Valor para a lista em Meus dados: '' (não informado = padrão 30), '20', '30' ou '60'."""
    m = m or {}
    if not str(m.get("tempo_consulta") or "").strip():
        return ""
    return str(duracao_consulta_min(m))


def janelas_da_hora(hora: str, duracao: int) -> list[str]:
    return _janelas(hora, duracao)


def _janelas(hora: str, duracao: int) -> list[str]:
    h, m = int(hora[:2]), int(hora[3:5])
    base = h * 60 + m
    return [f"{(base + k) // 60:02d}:{(base + k) % 60:02d}" for k in range(0, 60, duracao) if k + duracao <= 60]


def horarios_livres(medico_id: str, de: str | None = None, ate: str | None = None, limite: int | None = None) -> list[dict]:
    """Janelas livres dentro das reservas de consultório do médico (ordenadas). Não valida dora_ativa (quem chama valida)."""
    agora = agora_brt()
    hoje = agora.date()
    d0 = max(_date.fromisoformat(de), hoje) if de else hoje
    d1 = min(_date.fromisoformat(ate), hoje + timedelta(days=MAX_DIAS_A_FRENTE)) if ate else hoje + timedelta(days=30)
    if d1 < d0:
        return []
    c = db.get_client()
    med = c.table("medicos").select("horista_duracao_consulta_min,tempo_consulta").eq("id", medico_id).execute().data
    dur = duracao_consulta_min(med[0] if med else None)
    reservas = (c.table("reservas").select("id,consultorio_id,data,periodo,tipo_reserva,hora_inicio,quantidade_horas,status")
                .eq("medico_id", medico_id).neq("status", "cancelada")
                .gte("data", d0.isoformat()).lte("data", d1.isoformat()).order("data").execute().data)
    if not reservas:
        return []
    ocupados = {(_s(x["data"], 10), _s(x["horario"], 5)) for x in
                c.table("consultas_horista").select("data,horario").eq("medico_id", medico_id).eq("status", "agendada")
                .gte("data", d0.isoformat()).lte("data", d1.isoformat()).execute().data}
    try:  # v139: janelas que o médico marcou como "já tenho paciente" (tabela nova; sem o SQL ela não existe e nada muda)
        ocupados |= {(_s(x["data"], 10), _s(x["horario"], 5)) for x in
                     c.table("horista_slots_ocupados").select("data,horario").eq("medico_id", medico_id)
                     .gte("data", d0.isoformat()).lte("data", d1.isoformat()).execute().data}
    except Exception as e:
        print(f"[agenda_horista] horários ocupados indisponíveis: {e}", flush=True)
    cons = {x["id"]: x for x in c.table("consultorios").select("id,nome,andar").execute().data}
    saida = []
    for r in reservas:
        dia = _s(r["data"], 10)
        for hora in _horas_da_reserva(r):
            for j in _janelas(hora, dur):
                if dia == hoje.isoformat() and j <= agora.strftime("%H:%M"):
                    continue
                if (dia, j) in ocupados:
                    continue
                co = cons.get(r["consultorio_id"], {})
                saida.append({"data": dia, "horario": j, "reserva_id": r["id"], "consultorio_id": r["consultorio_id"],
                              "sala": co.get("nome"), "andar": co.get("andar"), "duracao_min": dur,
                              "endereco": endereco_do_consultorio(co.get("nome"))})
    saida.sort(key=lambda x: (x["data"], x["horario"]))
    return saida[:limite] if limite else saida


def _validar_paciente(nome, telefone):
    nome = " ".join((nome or "").split())
    tel = telefone_utils.normalizar_telefone(telefone)
    if len(nome) < 3:
        raise AgendaErro("Informe o nome do paciente.")
    if not tel or len(tel) < 12:
        raise AgendaErro("Informe o telefone do paciente com DDD.")
    return nome, tel


def _enviar_email_medico(medico: dict, acao: str, paciente_nome: str, paciente_tel: str, data: str, horario: str, sala: str | None):
    try:
        if medico.get("email"):
            from app.services import email_service
            email_service.notificar_consulta_dora(medico["nome"], acao, paciente_nome, paciente_tel, data, horario, sala, medico["email"])
    except Exception as e:
        print(f"[agenda_horista] e-mail ao médico falhou: {e}", flush=True)


def agendar(medico_id: str, data: str, horario: str, paciente_nome: str, paciente_telefone: str,
            paciente_ciente: bool = False, endereco_confirmado: bool = False) -> dict:
    med = medico_disponivel(medico_id)
    if paciente_ciente is not True:
        raise AgendaErro("Antes de agendar, informe ao paciente como o médico atende (convênios/formas de pagamento, valor, regras) "
                         "e confirme que ele está ciente (paciente_ciente=true).", 400, {"codigo": "falta_ciencia"})
    if endereco_confirmado is not True:
        raise AgendaErro("Antes de agendar, confirme com o paciente o endereço do atendimento (endereco_confirmado=true).",
                         400, {"codigo": "falta_endereco"})
    nome, tel = _validar_paciente(paciente_nome, paciente_telefone)
    try:
        _date.fromisoformat(data)
    except ValueError:
        raise AgendaErro("data inválida, use AAAA-MM-DD.")
    horario = _s(horario, 5)
    futuras = (db.get_client().table("consultas_horista").select("id").eq("paciente_telefone", tel)
               .eq("status", "agendada").gte("data", agora_brt().date().isoformat()).execute().data)
    if len(futuras) >= MAX_CONSULTAS_FUTURAS_POR_TELEFONE:
        raise AgendaErro("Esse telefone já tem o máximo de consultas futuras marcadas.", 429, {"codigo": "limite_paciente"})
    livre = next((h for h in horarios_livres(medico_id, data, data) if h["horario"] == horario), None)
    if not livre:
        raise AgendaErro("Esse horário não está disponível na agenda do médico.", 409, {"codigo": "horario_indisponivel"})
    try:
        r = db.get_client().table("consultas_horista").insert({
            "medico_id": medico_id, "reserva_id": livre["reserva_id"], "consultorio_id": livre["consultorio_id"],
            "data": data, "horario": horario, "duracao_min": livre["duracao_min"],
            "paciente_nome": nome, "paciente_telefone": tel, "origem": "dora",
            "ciente_atendimento": True, "endereco": livre.get("endereco")}).execute().data[0]
    except psycopg2.errors.UniqueViolation:
        raise AgendaErro("Esse horário acabou de ser ocupado.", 409, {"codigo": "horario_indisponivel"})
    _enviar_email_medico(med, "agendada", nome, tel, data, horario, livre.get("sala"))
    return {"consulta": {**_fmt(r, med["nome"], livre.get("sala"), livre.get("andar")), "endereco": livre.get("endereco")},
            "atendimento": info_atendimento(med)}


def _fmt(r: dict, medico_nome: str, sala=None, andar=None) -> dict:
    return {"id": r["id"], "medico": medico_nome, "data": _s(r["data"], 10), "horario": _s(r["horario"], 5),
            "duracao_min": r.get("duracao_min"), "paciente_nome": r["paciente_nome"], "sala": sala, "andar": andar,
            "status": r["status"]}


def consultas_do_paciente(telefone: str) -> list[dict]:
    tel = telefone_utils.normalizar_telefone(telefone)
    if not tel:
        raise AgendaErro("Informe o telefone do paciente.")
    c = db.get_client()
    hoje = agora_brt().date().isoformat()
    linhas = (c.table("consultas_horista").select("*").eq("paciente_telefone", tel).eq("status", "agendada")
              .gte("data", hoje).order("data").order("horario").execute().data)
    saida = []
    for r in linhas:
        m = db.get_medico_by_id(r["medico_id"]) or {}
        co = c.table("consultorios").select("nome,andar").eq("id", r["consultorio_id"]).execute().data if r.get("consultorio_id") else []
        saida.append(_fmt(r, m.get("nome", ""), (co[0]["nome"] if co else None), (co[0]["andar"] if co else None)))
    return saida


def _consulta_do_paciente(consulta_id: str, telefone: str) -> dict:
    tel = telefone_utils.normalizar_telefone(telefone)
    r = db.get_client().table("consultas_horista").select("*").eq("id", consulta_id).execute().data
    if not r or not tel or telefone_utils.normalizar_telefone(r[0]["paciente_telefone"]) != tel or r[0]["status"] != "agendada":
        raise AgendaErro("Consulta não encontrada para este telefone.", 404)
    return r[0]


def cancelar(consulta_id: str, telefone: str) -> dict:
    r = _consulta_do_paciente(consulta_id, telefone)
    med = db.get_medico_by_id(r["medico_id"]) or {}
    db.get_client().table("consultas_horista").update(
        {"status": "cancelada", "cancelado_por": "paciente", "atualizado_em": datetime.utcnow().isoformat()}).eq("id", r["id"]).execute()
    _enviar_email_medico(med, "cancelada", r["paciente_nome"], r["paciente_telefone"], _s(r["data"], 10), _s(r["horario"], 5), None)
    return {"cancelada": True}


def remarcar(consulta_id: str, telefone: str, data: str, horario: str) -> dict:
    r = _consulta_do_paciente(consulta_id, telefone)
    med = medico_disponivel(r["medico_id"])
    horario = _s(horario, 5)
    livre = next((h for h in horarios_livres(r["medico_id"], data, data) if h["horario"] == horario), None)
    if not livre:
        raise AgendaErro("Esse horário não está disponível na agenda do médico.", 409, {"codigo": "horario_indisponivel"})
    try:
        db.get_client().table("consultas_horista").update({
            "data": data, "horario": horario, "reserva_id": livre["reserva_id"], "consultorio_id": livre["consultorio_id"],
            "duracao_min": livre["duracao_min"], "endereco": livre.get("endereco"),
            "visto_em": None, "atualizado_em": datetime.utcnow().isoformat()}).eq("id", r["id"]).execute()
    except psycopg2.errors.UniqueViolation:
        raise AgendaErro("Esse horário acabou de ser ocupado.", 409, {"codigo": "horario_indisponivel"})
    _enviar_email_medico(med, "remarcada", r["paciente_nome"], r["paciente_telefone"], data, horario, livre.get("sala"))
    _zerar_lembrete(r["id"])
    novo = db.get_client().table("consultas_horista").select("*").eq("id", r["id"]).execute().data[0]
    return {"consulta": {**_fmt(novo, med["nome"], livre.get("sala"), livre.get("andar")), "endereco": livre.get("endereco")}}


def cancelar_pelo_medico(consulta_id: str, medico_id: str) -> None:
    r = db.get_client().table("consultas_horista").select("*").eq("id", consulta_id).eq("medico_id", medico_id).execute().data
    if not r or r[0]["status"] != "agendada":
        raise AgendaErro("Consulta não encontrada.", 404)
    db.get_client().table("consultas_horista").update(
        {"status": "cancelada", "cancelado_por": "medico", "aviso_paciente_pendente": True,
         "atualizado_em": datetime.utcnow().isoformat()}).eq("id", consulta_id).execute()


def cancelar_por_reserva(reserva_id: str) -> int:
    """Chamado quando a reserva do consultório é cancelada: cancela as consultas dela e deixa o aviso ao paciente pendente."""
    c = db.get_client()
    linhas = c.table("consultas_horista").select("*").eq("reserva_id", reserva_id).eq("status", "agendada").execute().data
    for r in linhas:
        c.table("consultas_horista").update({"status": "cancelada", "cancelado_por": "sala", "aviso_paciente_pendente": True,
                                              "atualizado_em": datetime.utcnow().isoformat()}).eq("id", r["id"]).execute()
        med = db.get_medico_by_id(r["medico_id"]) or {}
        _enviar_email_medico(med, "cancelada_sala", r["paciente_nome"], r["paciente_telefone"], _s(r["data"], 10), _s(r["horario"], 5), None)
    return len(linhas)


def avisos_pendentes() -> list[dict]:
    c = db.get_client()
    linhas = c.table("consultas_horista").select("*").eq("aviso_paciente_pendente", True).order("atualizado_em").limit(50).execute().data
    saida = []
    for r in linhas:
        m = db.get_medico_by_id(r["medico_id"]) or {}
        saida.append({"id": r["id"], "paciente_nome": r["paciente_nome"], "paciente_telefone": r["paciente_telefone"],
                      "medico": m.get("nome", ""), "data": _s(r["data"], 10), "horario": _s(r["horario"], 5),
                      "motivo": ("O consultório do médico não está mais disponível nesse horário." if r.get("cancelado_por") == "sala"
                                 else "O médico cancelou a consulta." if r.get("status") == "cancelada"
                                 else "O médico alterou o horário da consulta.")})
    return saida


def aviso_feito(consulta_id: str) -> None:
    db.get_client().table("consultas_horista").update({"aviso_paciente_pendente": False}).eq("id", consulta_id).execute()


def listar_do_medico(medico_id: str) -> list[dict]:
    desde = (agora_brt().date() - timedelta(days=30)).isoformat()
    return (db.get_client().table("consultas_horista").select("*").eq("medico_id", medico_id)
            .gte("data", desde).order("data").order("horario").execute().data)


def consultas_futuras_do_medico(medico_id: str) -> list[dict]:
    hoje = agora_brt().date().isoformat()
    c = db.get_client()
    linhas = (c.table("consultas_horista").select("*").eq("medico_id", medico_id).eq("status", "agendada")
              .gte("data", hoje).order("data").order("horario").execute().data)
    cons = {x["id"]: x for x in c.table("consultorios").select("id,nome,andar").execute().data}
    for r in linhas:
        r["data_s"], r["hora_s"] = _s(r["data"], 10), _s(r["horario"], 5)
        r["sala"] = (cons.get(r.get("consultorio_id")) or {}).get("nome")
        r["nova"] = r.get("visto_em") is None
    return linhas


def marcar_vistas(medico_id: str) -> None:
    db.get_client().table("consultas_horista").update({"visto_em": datetime.utcnow().isoformat()}).eq(
        "medico_id", medico_id).is_("visto_em", "null").execute()


def alterar_horario_pelo_medico(consulta_id: str, medico_id: str, data: str, horario: str) -> dict:
    """O médico muda o horário; o sistema mostra o telefone do paciente para ele avisar por ligação."""
    r = db.get_client().table("consultas_horista").select("*").eq("id", consulta_id).eq("medico_id", medico_id).execute().data
    if not r or r[0]["status"] != "agendada":
        raise AgendaErro("Consulta não encontrada.", 404)
    horario = _s(horario, 5)
    livre = next((h for h in horarios_livres(medico_id, data, data) if h["horario"] == horario), None)
    if not livre:
        raise AgendaErro("Esse horário não está livre nas horas que você reservou.", 409)
    try:
        db.get_client().table("consultas_horista").update({
            "data": data, "horario": horario, "reserva_id": livre["reserva_id"], "consultorio_id": livre["consultorio_id"],
            "duracao_min": livre["duracao_min"], "endereco": livre.get("endereco"), "aviso_paciente_pendente": True,
            "atualizado_em": datetime.utcnow().isoformat()}).eq("id", consulta_id).execute()
    except psycopg2.errors.UniqueViolation:
        raise AgendaErro("Esse horário acabou de ser ocupado.", 409)
    _zerar_lembrete(consulta_id)
    return {"paciente_nome": r[0]["paciente_nome"], "paciente_telefone": r[0]["paciente_telefone"]}


# ---------- v139: "tem algum paciente agendado?" (só para quem aceitou o termo da Dora) ----------

def _fim(horario: str, dur: int) -> str:
    h, m = int(horario[:2]), int(horario[3:5])
    t = h * 60 + m + dur
    return f"{t // 60:02d}:{t % 60:02d}"


def janelas_da_reserva(medico_id: str, reserva_id: str) -> dict:
    """Janelas de consulta (conforme o tempo de consulta do médico) dentro de UMA reserva dele, marcando as que já têm paciente
    (marcadas por ele ou já agendadas pela Dora)."""
    c = db.get_client()
    r = db.get_reserva_by_id(reserva_id)
    if not r or str(r.get("medico_id")) != str(medico_id) or r.get("status") == "cancelada":
        raise AgendaErro("Reserva não encontrada.", 404)
    med = db.get_medico_by_id(medico_id) or {}
    dur = duracao_consulta_min(med)
    dia = _s(r["data"], 10)
    marcadas = set()
    try:
        marcadas = {_s(x["horario"], 5) for x in c.table("horista_slots_ocupados").select("horario").eq("medico_id", medico_id).eq("data", dia).execute().data}
    except Exception as e:
        print(f"[agenda_horista] horários ocupados indisponíveis: {e}", flush=True)
    dora = {_s(x["horario"], 5) for x in c.table("consultas_horista").select("horario").eq("medico_id", medico_id).eq("data", dia).eq("status", "agendada").execute().data}
    janelas = []
    for hora in _horas_da_reserva(r):
        for j in _janelas(hora, dur):
            janelas.append({"horario": j, "fim": _fim(j, dur), "ocupada": j in marcadas, "da_dora": j in dora})
    janelas.sort(key=lambda x: x["horario"])
    return {"reserva_id": reserva_id, "data": dia, "duracao_min": dur, "janelas": janelas}


def salvar_ocupadas(medico_id: str, reserva_id: str, ocupadas: list[str]) -> dict:
    info = janelas_da_reserva(medico_id, reserva_id)
    validas = {j["horario"] for j in info["janelas"] if not j["da_dora"]}
    quer = {_s(h, 5) for h in (ocupadas or [])} & validas
    c = db.get_client()
    antes = {}
    try:  # v140: quem já tinha paciente anexado continua com ele
        antes = {_s(x["horario"], 5): x.get("paciente_id") for x in c.table("horista_slots_ocupados").select("horario,paciente_id")
                 .eq("medico_id", medico_id).eq("data", info["data"]).execute().data}
    except Exception:
        antes = {}
    for h in validas:
        c.table("horista_slots_ocupados").delete().eq("medico_id", medico_id).eq("data", info["data"]).eq("horario", h).execute()
    for h in sorted(quer):
        try:
            linha = {"medico_id": medico_id, "data": info["data"], "horario": h}
            if antes.get(h):
                linha["paciente_id"] = antes[h]
            c.table("horista_slots_ocupados").insert(linha).execute()
        except psycopg2.errors.UniqueViolation:
            pass
    return {"ocupadas": sorted(quer)}


def liberar_slots_da_reserva(reserva: dict) -> None:
    """Reserva cancelada: as marcações de "já tenho paciente" daquelas horas deixam de valer."""
    try:
        horas = sorted(_horas_da_reserva(reserva))
        if not horas:
            return
        c = db.get_client()
        c.table("horista_slots_ocupados").delete().eq("medico_id", reserva["medico_id"]).eq("data", _s(reserva["data"], 10)) \
            .gte("horario", horas[0]).lt("horario", _fim(horas[-1], 60)).execute()
    except Exception as e:
        print(f"[agenda_horista] liberar horários da reserva falhou: {e}", flush=True)


def reservas_futuras_com_janelas(medico_id: str) -> list[dict]:
    agora = agora_brt()
    c = db.get_client()
    rs = (c.table("reservas").select("id,consultorio_id,data,periodo,tipo_reserva,hora_inicio,quantidade_horas,status")
          .eq("medico_id", medico_id).neq("status", "cancelada").gte("data", agora.date().isoformat()).order("data").execute().data)
    cons = {x["id"]: x for x in c.table("consultorios").select("id,nome,andar").execute().data}
    saida = []
    for r in rs:
        try:
            info = janelas_da_reserva(medico_id, r["id"])
        except AgendaErro:
            continue
        if info["data"] == agora.date().isoformat():
            info["janelas"] = [j for j in info["janelas"] if j["horario"] > agora.strftime("%H:%M")]
        if info["janelas"]:
            co = cons.get(r["consultorio_id"], {})
            saida.append({**info, "sala": co.get("nome"), "andar": co.get("andar")})
    return saida


# ---------- v140: agenda do médico por janela de consulta + paciente anexado ----------

def agenda_janelas(medico: dict, reservas: list[dict]) -> dict[str, list[dict]]:
    """Para cada reserva ativa: as janelas de consulta (tempo de consulta do médico) com o estado de cada uma:
    'livre', 'paciente' (paciente do médico anexado), 'ocupado' (marcado "tenho paciente", sem nome) ou 'dora' (marcada pela Dora)."""
    ativas = [r for r in reservas if r.get("status") != "cancelada"]
    if not ativas:
        return {}
    c = db.get_client()
    mid = medico["id"]
    dur = duracao_consulta_min(medico)
    datas = sorted({_s(r["data"], 10) for r in ativas})
    d0, d1 = datas[0], datas[-1]
    slots = {}
    try:
        for x in c.table("horista_slots_ocupados").select("*").eq("medico_id", mid).gte("data", d0).lte("data", d1).execute().data:
            slots[(_s(x["data"], 10), _s(x["horario"], 5))] = x.get("paciente_id")
    except Exception as e:
        print(f"[agenda_horista] janelas: horários ocupados indisponíveis: {e}", flush=True)
    dora = {}
    try:
        for x in c.table("consultas_horista").select("*").eq("medico_id", mid).eq("status", "agendada").gte("data", d0).lte("data", d1).execute().data:
            dora[(_s(x["data"], 10), _s(x["horario"], 5))] = x
    except Exception as e:
        print(f"[agenda_horista] janelas: consultas da Dora indisponíveis: {e}", flush=True)
    pacs = {}
    ids = [pid for pid in slots.values() if pid]
    if ids:
        try:
            for p in c.table("pacientes").select("id,nome_completo,telefone,email").eq("medico_id", mid).execute().data:
                pacs[str(p["id"])] = p
        except Exception as e:
            print(f"[agenda_horista] janelas: pacientes indisponíveis: {e}", flush=True)
    saida = {}
    for r in ativas:
        dia = _s(r["data"], 10)
        lista = []
        for hora in _horas_da_reserva(r):
            for j in _janelas(hora, dur):
                item = {"horario": j, "fim": _fim(j, dur), "estado": "livre", "nome": "", "telefone": "", "paciente_id": None, "email": ""}
                if (dia, j) in dora:
                    d = dora[(dia, j)]
                    item.update(estado="dora", nome=d.get("paciente_nome") or "", telefone=d.get("paciente_telefone") or "")
                elif (dia, j) in slots:
                    pid = slots[(dia, j)]
                    p = pacs.get(str(pid)) if pid else None
                    if p:
                        item.update(estado="paciente", nome=p["nome_completo"], telefone=p.get("telefone") or "", email=p.get("email") or "", paciente_id=str(pid))
                    else:
                        item["estado"] = "ocupado"
                lista.append(item)
        lista.sort(key=lambda x: x["horario"])
        saida[str(r["id"])] = lista
    return saida


def janelas_livres_do_medico(medico_id: str, limite: int = 60) -> list[dict]:
    """Janelas SEM paciente das reservas futuras do médico (lista do "Cadastrar paciente")."""
    out = []
    for r in reservas_futuras_com_janelas(medico_id):
        for j in r["janelas"]:
            if not j["ocupada"] and not j["da_dora"]:
                out.append({"reserva_id": r["reserva_id"], "data": r["data"], "horario": j["horario"], "fim": j["fim"], "sala": r.get("sala")})
    out.sort(key=lambda x: (x["data"], x["horario"]))
    return out[:limite]


def anexar_paciente(medico_id: str, reserva_id: str, horario: str, paciente_id: str) -> dict:
    """Coloca um paciente cadastrado do médico numa janela livre (ou troca o paciente de uma janela dele). A Dora deixa de oferecer a janela."""
    info = janelas_da_reserva(medico_id, reserva_id)
    horario = _s(horario, 5)
    jan = next((j for j in info["janelas"] if j["horario"] == horario), None)
    if not jan:
        raise AgendaErro("Esse horário não existe nessa reserva.", 400)
    if jan["da_dora"]:
        raise AgendaErro("Esse horário já tem uma consulta marcada pela Dora.", 409)
    c = db.get_client()
    p = c.table("pacientes").select("id,medico_id").eq("id", paciente_id).execute().data
    if not p or str(p[0]["medico_id"]) != str(medico_id):
        raise AgendaErro("Paciente não encontrado.", 404)
    c.table("horista_slots_ocupados").delete().eq("medico_id", medico_id).eq("data", info["data"]).eq("horario", horario).execute()
    try:
        c.table("horista_slots_ocupados").insert({"medico_id": medico_id, "data": info["data"], "horario": horario, "paciente_id": paciente_id}).execute()
    except Exception as e:
        # coluna paciente_id ainda não existe (SQL da v140 não rodado): marca o horário como ocupado, sem ligar o paciente
        print(f"[agenda_horista] anexar sem paciente_id: {e}", flush=True)
        c.table("horista_slots_ocupados").insert({"medico_id": medico_id, "data": info["data"], "horario": horario}).execute()
        raise AgendaErro("O horário foi marcado como ocupado, mas para ligar o paciente é preciso rodar o SQL novo (v140) no Neon.", 503)
    try:  # entra também na lista de pacientes da reserva (e-mail de confirmação)
        c.table("reserva_pacientes").insert({"reserva_id": reserva_id, "paciente_id": paciente_id}).execute()
    except Exception:
        pass
    return {"data": info["data"], "horario": horario}


def soltar_janela(medico_id: str, reserva_id: str, horario: str) -> dict:
    info = janelas_da_reserva(medico_id, reserva_id)
    horario = _s(horario, 5)
    jan = next((j for j in info["janelas"] if j["horario"] == horario), None)
    if not jan:
        raise AgendaErro("Esse horário não existe nessa reserva.", 400)
    if jan["da_dora"]:
        raise AgendaErro("Esse horário tem uma consulta da Dora: altere ou cancele em Consultas da Dora.", 409)
    db.get_client().table("horista_slots_ocupados").delete().eq("medico_id", medico_id).eq("data", info["data"]).eq("horario", horario).execute()
    return {"data": info["data"], "horario": horario}


# ---------- v140: a Dora indica médicos horistas também por ESPECIALIDADE ----------

def _norm_txt(t: str) -> str:
    import unicodedata
    return "".join(ch for ch in unicodedata.normalize("NFD", (t or "").lower()) if unicodedata.category(ch) != "Mn").strip()


def especialidade_bate(do_medico: str, pedida: str) -> bool:
    """Cardiologia = Cardiologista = cardiologia clínica: compara sem acento e pelo começo da palavra (mín. 6 letras)."""
    a, b = _norm_txt(do_medico), _norm_txt(pedida)
    if not a or not b:
        return False
    if b in a or a in b:
        return True
    pa = [w for w in a.replace("/", " ").replace("-", " ").split() if len(w) >= 6]
    pb = [w for w in b.replace("/", " ").replace("-", " ").split() if len(w) >= 6]
    for x in pa:
        for y in pb:
            n = 0
            while n < min(len(x), len(y)) and x[n] == y[n]:
                n += 1
            if n >= 6:
                return True
    return False


def buscar_por_especialidade(especialidade: str) -> list[dict]:
    """v140: médicos horistas que USAM a Dora (termo aceito, ON, permitido) com especialidade igual à pedida e pelo menos um horário em aberto."""
    esp = " ".join((especialidade or "").split())
    if len(esp) < 4:
        raise AgendaErro("Informe a especialidade (mínimo 4 letras).")
    from app.services import dora_assinatura_service as ass
    achados = db.get_client().table("medicos").select("*").eq("dora_liberada", True).eq("dora_ativa", True).limit(300).execute().data
    saida = []
    for m in achados:
        if not ass.dora_pode_agendar(m) or not especialidade_bate(m.get("especialidade"), esp):
            continue
        try:
            h = horarios_livres(m["id"], limite=1)
        except Exception:
            h = []
        if not h:
            continue  # só entra quem tem horário em aberto
        saida.append({"id": m["id"], "nome": m["nome"], "especialidade": m.get("especialidade"), "tem_horarios": True,
                      "proximo_horario": {"data": h[0]["data"], "horario": h[0]["horario"]}, "atendimento": info_atendimento(m)})
        if len(saida) == 5:
            break
    return saida


# ---------- v154: lembrete de confirmação 24 h antes (a Dora manda o WhatsApp) ----------

_MSG_SQL_LEMBRETE = "Falta rodar no Neon o arquivo migration_lembretes_dora.sql (colunas do lembrete)."


def _iso_utc(v) -> str:
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return v
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc).isoformat()
    return str(v)


def _zerar_lembrete(consulta_id: str) -> None:
    """Consulta remarcada: o lembrete e a confirmação do horário antigo não valem mais. Sem o SQL novo, não faz nada."""
    try:
        db.get_client().table("consultas_horista").update({"lembrete_enviado_em": None, "confirmada_paciente_em": None}).eq("id", consulta_id).execute()
    except Exception as e:
        print(f"[agenda_horista] zerar lembrete ignorado (SQL do lembrete não rodado?): {e}", flush=True)


def _num(v, padrao, minimo, maximo):
    try:
        x = float(v) if v not in (None, "") else padrao
    except (TypeError, ValueError):
        raise AgendaErro("Parâmetro numérico inválido.", 400)
    if not (minimo <= x <= maximo):
        raise AgendaErro(f"Valor fora do intervalo ({minimo} a {maximo}).", 400)
    return x


def lembretes_pendentes(horas_antes=None, tolerancia=None) -> list[dict]:
    """Consultas ativas (agendada/confirmada), COM telefone do paciente, que acontecem daqui a `horas_antes` (±`tolerancia`, padrão 24 h ±1 h,
    horário de Brasília) e ainda sem lembrete enviado. Só traz o necessário para o lembrete."""
    horas = _num(horas_antes, 24, 1, 168)
    tol = _num(tolerancia, 1, 0, 12)
    agora = agora_brt()
    ini, fim = agora + timedelta(hours=horas - tol), agora + timedelta(hours=horas + tol)
    c = db.get_client()
    try:
        linhas = (c.table("consultas_horista").select("*").eq("status", "agendada").is_("lembrete_enviado_em", "null")
                  .gte("data", ini.date().isoformat()).lte("data", fim.date().isoformat()).order("data").order("horario").execute().data)
    except Exception as e:
        print(f"[agenda_horista] lembretes-pendentes: {e}", flush=True)
        raise AgendaErro(_MSG_SQL_LEMBRETE, 503, {"codigo": "sql_pendente"})
    cons, meds, saida = {}, {}, []
    for r in linhas:
        quando = datetime.fromisoformat(f"{_s(r['data'], 10)}T{_s(r['horario'], 5)}:00")
        if not (ini <= quando <= fim):
            continue
        tel = telefone_utils.normalizar_telefone(r.get("paciente_telefone"))
        if not tel or len(tel) < 12:   # sem telefone utilizável: a Dora não consegue falar com o paciente
            continue
        mid = r["medico_id"]
        if mid not in meds:
            meds[mid] = db.get_medico_by_id(mid) or {}
        cid = r.get("consultorio_id")
        if cid and cid not in cons:
            co = c.table("consultorios").select("nome").eq("id", cid).execute().data
            cons[cid] = co[0]["nome"] if co else None
        sala = cons.get(cid) if cid else None
        saida.append({"consulta_id": r["id"], "paciente_nome": r["paciente_nome"], "paciente_telefone": tel,
                      "medico_nome": meds[mid].get("nome", ""), "especialidade": meds[mid].get("especialidade"),
                      "data": _s(r["data"], 10), "horario": _s(r["horario"], 5),
                      "endereco": r.get("endereco") or endereco_do_consultorio(sala), "sala": sala,
                      "status": "confirmada" if r.get("confirmada_paciente_em") else "agendada"})
    return saida


def lembrete_enviado(consulta_id: str) -> dict:
    """Marca o lembrete como enviado (idempotente). Guarda a data/hora do primeiro envio."""
    c = db.get_client()
    try:
        r = c.table("consultas_horista").select("id,lembrete_enviado_em").eq("id", consulta_id).execute().data
    except psycopg2.errors.InvalidTextRepresentation:
        r = []
    except Exception as e:
        if "lembrete_enviado_em" in str(e):
            raise AgendaErro(_MSG_SQL_LEMBRETE, 503, {"codigo": "sql_pendente"})
        r = []
    if not r:
        raise AgendaErro("Consulta não encontrada.", 404)
    em = r[0].get("lembrete_enviado_em")
    if not em:
        em = datetime.now(timezone.utc)
        c.table("consultas_horista").update({"lembrete_enviado_em": em.isoformat()}).eq("id", consulta_id).execute()
    return {"ok": True, "consulta_id": consulta_id, "lembrete_enviado_em": _iso_utc(em)}


def confirmar(consulta_id: str, telefone: str) -> dict:
    """O paciente confirmou pelo botão do WhatsApp. Só vale se o telefone for o da consulta (senão, a mesma recusa de 'não encontrada')."""
    r = _consulta_do_paciente(consulta_id, telefone)
    c = db.get_client()
    try:
        em = r.get("confirmada_paciente_em") or datetime.now(timezone.utc)
        if not r.get("confirmada_paciente_em"):
            c.table("consultas_horista").update({"confirmada_paciente_em": em.isoformat(), "atualizado_em": datetime.utcnow().isoformat()}).eq("id", r["id"]).execute()
    except Exception as e:
        print(f"[agenda_horista] confirmar: {e}", flush=True)
        raise AgendaErro(_MSG_SQL_LEMBRETE, 503, {"codigo": "sql_pendente"})
    m = db.get_medico_by_id(r["medico_id"]) or {}
    return {"ok": True, "consulta": {**_fmt(r, m.get("nome", "")), "status": "confirmada", "confirmada_em": _iso_utc(em)}}
