"""
API pro assistente de WhatsApp "Dora" (pedido do Paulo em 21/09/2026).

A Dora roda num projeto Flask SEPARADO deste (o do Lifemax/Lifedoctor,
com `app/routes/webhook.py` e `app/services/recepcao_agent.py`) e usa
esses endpoints daqui pra atender médicos avulsos deste sistema de
horistas: identificar se quem está falando no WhatsApp é um médico
cadastrado aqui (por telefone), consultar saldo/cortesia de tryout,
listar consultórios e fotos, checar disponibilidade e reservar horário
em nome do médico -- tudo reaproveitando 100% a mesma lógica de negócio
que a Grade de Turnos usa (reserva_service), então o resultado é
idêntico ao de uma reserva feita pelo próprio médico direto no site:
mesmo débito de saldo (ou cortesia de tryout), mesma checagem de
conflito, mesmas notificações por e-mail/Google Agenda em segundo
plano.

Autenticação: toda chamada precisa do header "X-API-Key" batendo com
Config.DORA_API_KEY. Sem isso configurado no Render, TODAS as chamadas
são recusadas (nunca aceita um valor vazio nos dois lados). Esse
blueprint fica isento de CSRF (ver app/__init__.py, csrf.exempt) porque
quem chama é um servidor (a Dora), não um navegador com sessão -- é a
API key que garante que só a Dora consegue chamar.
"""
from functools import wraps
from datetime import date
from flask import Blueprint, request, jsonify
from app.config import Config
from app.services import supabase_client as db
from app.services import creditos_service as creditos_db
from app.services import reserva_service
from app.services import template_service
from app.services import telefone_utils

api_dora_bp = Blueprint("api_dora", __name__, url_prefix="/api/dora")


import time as _time
_ULTIMAS_CHAMADAS: list[dict] = []   # v134: últimas chamadas da Dora (só em memória; sem chave nem dados de paciente)


@api_dora_bp.after_request
def _registrar_chamada(resp):
    try:
        if request.path.startswith("/api/dora/horista"):
            _ULTIMAS_CHAMADAS.append({"quando": _time.strftime("%d/%m %H:%M:%S", _time.gmtime(_time.time() - 3 * 3600)),
                                      "rota": request.path.replace("/api/dora/", ""), "status": resp.status_code,
                                      "chave_enviada": bool(request.headers.get("X-API-Key")),
                                      "chave_configurada_aqui": bool(Config.DORA_API_KEY),
                                      "tem_nome": bool(request.args.get("nome"))})
            del _ULTIMAS_CHAMADAS[:-30]
            if resp.status_code == 401:
                print(f"[api_dora] 401 em {request.path}: chave enviada={bool(request.headers.get('X-API-Key'))}, "
                      f"chave configurada aqui={bool(Config.DORA_API_KEY)}", flush=True)
    except Exception:
        pass
    return resp


def _exigir_api_key(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        chave_esperada = Config.DORA_API_KEY
        chave_recebida = request.headers.get("X-API-Key", "")
        if not chave_esperada or chave_recebida != chave_esperada:
            return jsonify({"erro": "API key ausente ou inválida."}), 401
        return view(*args, **kwargs)
    return wrapper


def _medico_para_json(medico: dict) -> dict:
    saldo_horas = creditos_db.saldo_em_horas_medico(medico["id"])
    tryout_restante = creditos_db.tryout_restante(medico["id"])
    # Todo médico é "avulso" (pedido do Paulo em 30/09/2026: Agenda Fixos e
    # Agenda Horistas foram removidas do sistema) -- a Dora usa esse campo
    # pra saber se pode oferecer "reservar consultório" pra esse médico.
    from app.services import autentique_service as _aut
    pode_reservar_avulso = medico.get("autorizado", True) and not _aut.contrato_pendente(medico)
    return {
        "id": medico["id"],
        "nome": medico["nome"],
        "telefone": medico.get("telefone"),
        "tipo_vinculo": medico.get("tipo_vinculo") or "avulso",
        "autorizado": medico.get("autorizado", True),
        "pode_reservar_avulso": pode_reservar_avulso,
        "saldo_horas": saldo_horas,
        "tryout_restante": tryout_restante,
    }


@api_dora_bp.route("/medico", methods=["GET"])
@_exigir_api_key
def api_dora_medico():
    """Primeiro passo do fluxo da Dora: identificar se quem está
    escrevendo é um médico cadastrado aqui (por telefone) ou não --
    "encontrado": false significa que é paciente (ou não-cadastrado),
    e a Dora segue com o fluxo normal dela de paciente."""
    telefone = telefone_utils.normalizar_telefone(request.args.get("telefone", ""))
    if not telefone:
        return jsonify({"erro": "telefone é obrigatório."}), 400
    medico = db.get_medico_by_telefone(telefone)
    if medico is None:
        return jsonify({"encontrado": False})
    return jsonify({"encontrado": True, "medico": _medico_para_json(medico)})


@api_dora_bp.route("/consultorios", methods=["GET"])
@_exigir_api_key
def api_dora_consultorios():
    """Lista de consultórios (com fotos) pra Dora oferecer/enviar quando
    o médico pedir foto de um consultório específico."""
    consultorios = db.ordenar_consultorios(
        db.get_client().table("consultorios").select("id,nome,fotos,andar").eq("ativo", True).execute().data
    )
    return jsonify({"consultorios": consultorios})


@api_dora_bp.route("/disponibilidade", methods=["GET"])
@_exigir_api_key
def api_dora_disponibilidade():
    """Quais horários (dos 11 fixos do dia) estão livres num consultório
    numa data -- pra Dora saber o que oferecer ANTES de tentar reservar
    (evita ficar tentando às cegas e esbarrando em conflito)."""
    consultorio_id = request.args.get("consultorio_id")
    data_str = request.args.get("data")
    if not consultorio_id or not data_str:
        return jsonify({"erro": "consultorio_id e data são obrigatórios (data no formato YYYY-MM-DD)."}), 400
    try:
        date.fromisoformat(data_str)
    except ValueError:
        return jsonify({"erro": "data inválida, use o formato YYYY-MM-DD."}), 400

    livres = reserva_service.horarios_livres(consultorio_id, data_str)
    return jsonify({"data": data_str, "consultorio_id": consultorio_id, "horarios_livres": livres})


@api_dora_bp.route("/reservar", methods=["POST"])
@_exigir_api_key
def api_dora_reservar():
    """Reserva um horário de consultório EM NOME do médico identificado
    pelo telefone -- mesma lógica de reserva_service usada pelo site
    (débito de saldo ou cortesia de tryout, checagem de conflito,
    notificações em segundo plano)."""
    body = request.get_json(force=True)
    telefone = telefone_utils.normalizar_telefone(body.get("telefone", ""))
    consultorio_id = body.get("consultorio_id")
    data_reserva = body.get("data")
    hora_inicio = body.get("hora_inicio")
    try:
        quantidade_horas = int(body.get("quantidade_horas", 1))
    except (TypeError, ValueError):
        return jsonify({"erro": "quantidade_horas inválida."}), 400

    if not all([telefone, consultorio_id, data_reserva, hora_inicio]) or quantidade_horas <= 0:
        return jsonify({"erro": "Campos obrigatórios: telefone, consultorio_id, data, "
                                 "hora_inicio, quantidade_horas."}), 400

    medico = db.get_medico_by_telefone(telefone)
    if medico is None:
        return jsonify({"erro": "Nenhum médico cadastrado com esse telefone no sistema de horistas."}), 404

    try:
        resultado = reserva_service.reservar_por_hora(
            medico["id"], consultorio_id, data_reserva, hora_inicio, quantidade_horas
        )
    except reserva_service.SaldoInsuficienteError as e:
        return jsonify({"erro": str(e)}), 402
    except reserva_service.ConflitoDeReservaError as e:
        return jsonify({"erro": str(e)}), 409
    except (reserva_service.NaoAutorizadoError, reserva_service.ContratoPendenteError) as e:
        return jsonify({"erro": str(e)}), 403
    except reserva_service.DadosPessoaisIncompletosError as e:
        return jsonify({"erro": str(e), "campos_faltando": e.campos_faltando}), 403
    except reserva_service.MatrizNaoGeradaError as e:
        return jsonify({"erro": str(e)}), 403
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400

    return jsonify({
        "reserva": resultado["reserva"],
        "tryout": resultado.get("tryout", False),
        "preco": resultado["preco"],
        "saldo_horas": resultado["saldo_horas"],
        "medico_nome": medico["nome"],
    }), 201


# ---------------------------------------------------------------------------
# v130 -- Agenda simples de médicos horistas (Dora agenda PACIENTES dentro das horas de consultório que o médico reservou).
# Só vale para médicos que aceitaram o termo, com Dora ON e permitida. v140: além do nome (/horista/buscar), a Dora
# também indica horistas por ESPECIALIDADE (/horista/por-especialidade), só quem tem horário em aberto.
# ---------------------------------------------------------------------------
from app.services import agenda_horista_service as _ag
from app.services.agenda_horista_service import AgendaErro as _AgendaErro


def _ag_view(view):
    @wraps(view)
    def w(*a, **k):
        try:
            return view(*a, **k)
        except _AgendaErro as e:
            return jsonify({"erro": e.msg, **e.extra}), e.status
    return w


def _body():
    return request.get_json(silent=True) or {}


@api_dora_bp.route("/horista/buscar", methods=["GET"])
@_exigir_api_key
@_ag_view
def horista_buscar():
    """Paciente pediu um médico PELO NOME: devolve (no máximo 3) médicos horistas liberados que batem com o nome."""
    return jsonify({"medicos": _ag.buscar_por_nome(request.args.get("nome", ""))})


@api_dora_bp.route("/horista/por-especialidade", methods=["GET"])
@_exigir_api_key
@_ag_view
def horista_por_especialidade():
    """v140: paciente pediu uma ESPECIALIDADE: devolve (no máximo 5) médicos horistas que usam a Dora e têm horário em aberto."""
    return jsonify({"medicos": _ag.buscar_por_especialidade(request.args.get("especialidade", ""))})


@api_dora_bp.route("/horista/horarios", methods=["GET"])
@_exigir_api_key
@_ag_view
def horista_horarios():
    medico_id = request.args.get("medico_id")
    _ag.medico_disponivel(medico_id)
    de, ate = request.args.get("de"), request.args.get("ate")
    try:
        for v in (de, ate):
            if v:
                date.fromisoformat(v)
    except ValueError:
        return jsonify({"erro": "datas inválidas, use AAAA-MM-DD."}), 400
    h = _ag.horarios_livres(medico_id, de, ate)
    return jsonify({"horarios": [{k: x[k] for k in ("data", "horario", "sala", "andar", "duracao_min", "endereco")} for x in h[:60]]})


@api_dora_bp.route("/horista/agendar", methods=["POST"])
@_exigir_api_key
@_ag_view
def horista_agendar():
    b = _body()
    return jsonify(_ag.agendar(b.get("medico_id"), b.get("data", ""), b.get("horario", ""),
                               b.get("paciente_nome", ""), b.get("paciente_telefone", ""),
                               paciente_ciente=b.get("paciente_ciente"), endereco_confirmado=b.get("endereco_confirmado"))), 201


@api_dora_bp.route("/horista/consultas", methods=["GET"])
@_exigir_api_key
@_ag_view
def horista_consultas():
    return jsonify({"consultas": _ag.consultas_do_paciente(request.args.get("paciente_telefone", ""))})


@api_dora_bp.route("/horista/cancelar", methods=["POST"])
@_exigir_api_key
@_ag_view
def horista_cancelar():
    b = _body()
    return jsonify(_ag.cancelar(b.get("consulta_id", ""), b.get("paciente_telefone", "")))


@api_dora_bp.route("/horista/remarcar", methods=["POST"])
@_exigir_api_key
@_ag_view
def horista_remarcar():
    b = _body()
    return jsonify(_ag.remarcar(b.get("consulta_id", ""), b.get("paciente_telefone", ""), b.get("data", ""), b.get("horario", "")))


@api_dora_bp.route("/horista/avisos-pendentes", methods=["GET"])
@_exigir_api_key
@_ag_view
def horista_avisos():
    """Consultas canceladas pelo médico ou porque a reserva do consultório caiu: a Dora avisa o paciente e marca como feito."""
    return jsonify({"avisos": _ag.avisos_pendentes()})


@api_dora_bp.route("/horista/avisos/<consulta_id>/feito", methods=["POST"])
@_exigir_api_key
@_ag_view
def horista_aviso_feito(consulta_id):
    _ag.aviso_feito(consulta_id)
    return jsonify({"ok": True})


@api_dora_bp.route("/horista/lembretes-pendentes", methods=["GET"])
@_exigir_api_key
@_ag_view
def horista_lembretes_pendentes():
    """v154: consultas (com telefone do paciente) que acontecem daqui a ~24 h e ainda não receberam o lembrete de confirmação."""
    return jsonify({"lembretes": _ag.lembretes_pendentes(request.args.get("horas_antes"), request.args.get("tolerancia"))})


@api_dora_bp.route("/horista/lembrete-enviado", methods=["POST"])
@_exigir_api_key
@_ag_view
def horista_lembrete_enviado():
    return jsonify(_ag.lembrete_enviado(_body().get("consulta_id", "")))


@api_dora_bp.route("/horista/confirmar", methods=["POST"])
@_exigir_api_key
@_ag_view
def horista_confirmar():
    b = _body()
    return jsonify(_ag.confirmar(b.get("consulta_id", ""), b.get("paciente_telefone", "")))
