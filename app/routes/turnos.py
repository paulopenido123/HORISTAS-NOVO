"""
Sistema de grade de turnos: página web onde os médicos escolhem
consultório + data + turno (manhã/tarde/noite), e os funcionários
recebem email automático quando um turno é reservado.

Rotas:
  GET  /turnos                    -> página HTML da grade
  GET  /api/turnos/grade          -> JSON com disponibilidade (?data_inicio=&dias=)
  GET  /api/turnos/medicos        -> lista de médicos (para o seletor)
  POST /api/turnos/reservar       -> reserva um turno + dispara email
"""
from datetime import date, timedelta
from flask import Blueprint, request, jsonify, render_template
from app.services import supabase_client as db
from app.services import creditos_service as creditos_db
from app.services import reserva_service
from app.services import template_service
from app.services.auth_service import requer_login_medico, medico_logado_id

turnos_bp = Blueprint("turnos", __name__)


# ⚠️ Antes, essa tela (e as rotas de API abaixo) não exigiam login: quem
# tivesse o link escolhia QUALQUER médico num seletor e gastava o saldo
# dele. Agora a tela exige login (o mesmo telefone+senha de sempre) e,
# mais importante, as rotas de reserva NUNCA confiam no medico_id que
# vem do navegador -- usam sempre o médico da sessão logada. Isso
# resolve o problema mesmo que alguém tente forçar a chamada direto
# pela API, sem passar pela tela.
@turnos_bp.route("/turnos", methods=["GET"])
@requer_login_medico
def pagina_turnos():
    medico = db.get_medico_by_id(medico_logado_id())
    # Pedido do Paulo em 24/09/2026: o saldo de horas do médico precisa
    # aparecer no alto desta página também (não só no painel dele) --
    # mesma conversão em HORAS usada em todo o resto do sistema (ver
    # creditos_service.saldo_em_horas_medico, painel_medico.html).
    saldo_horas = creditos_db.saldo_em_horas_medico(medico["id"]) if medico else 0
    # v102: duas unidades -- primeiro o médico escolhe o endereço; depois vê os consultórios dele.
    unidades = db.listar_unidades()
    unidade_id = request.args.get("unidade")
    unidade = next((u for u in unidades if u["id"] == unidade_id), None)
    if unidades and unidade is None:
        todos = db.listar_todos_consultorios()
        contagem = {u["id"]: sum(1 for c in todos if c.get("unidade_id") == u["id"]) for u in unidades}
        return render_template("turnos_unidades.html", medico=medico, saldo_horas=saldo_horas,
                               unidades=unidades, contagem=contagem)
    # v139: só quem aceitou o termo da Dora vê a pergunta "tem paciente agendado?" e o aviso do limite de cancelamentos
    dora_ctx = None
    if medico and medico.get("dora_contrato_aceito_em"):
        try:
            from app.services import dora_contrato_service as _ct, agenda_horista_service as _ag
            dora_ctx = {**(_ct.situacao_cancelamentos(medico) or {}), "duracao": _ag.duracao_consulta_min(medico)}
        except Exception as e:
            print(f"[turnos] contexto da Dora indisponível: {e}", flush=True)
    return render_template("turnos.html", medico=medico, saldo_horas=saldo_horas, unidade=unidade, dora_ctx=dora_ctx)


@turnos_bp.route("/api/turnos/medicos", methods=["GET"])
@requer_login_medico
def api_medicos():
    # Essa lista só mostra o PRÓPRIO médico logado -- nunca todos os médicos.
    medico = db.get_medico_by_id(medico_logado_id())
    if medico is None:
        return jsonify([])
    return jsonify([medico])


@turnos_bp.route("/api/turnos/grade", methods=["GET"])
@requer_login_medico
def api_grade():
    data_inicio_str = request.args.get("data_inicio", date.today().isoformat())
    dias = int(request.args.get("dias", 7))

    data_inicio = date.fromisoformat(data_inicio_str)
    data_fim = data_inicio + timedelta(days=dias - 1)

    grade = db.grade_de_turnos(data_inicio.isoformat(), data_fim.isoformat(), unidade_id=request.args.get("unidade") or None)

    # Privacidade -- pedido do Paulo em 14/09/2026: o médico pode ver que
    # um horário está ocupado e ver só o primeiro nome de quem reservou
    # (nome completo só o dele mesmo). Quem vê todos os nomes é só o administrador, na
    # tela "Visualizar agenda" da Matriz (app/routes/admin.py api_matriz_grade).
    medico_id_atual = medico_logado_id()
    # Atualização de 23/10/2026: em vez de "Reservado" puro, a grade mostra
    # só o PRIMEIRO NOME de quem reservou (nunca sobrenome nem outros dados).
    for r in grade.get("reservas", []):
        if r.get("medico_id") != medico_id_atual:
            nome = ((r.get("medicos") or {}).get("nome") or "").strip()
            primeiro = nome.split()[0] if nome else ""
            r["medicos"] = {"nome": primeiro} if primeiro else None

    grade["data_inicio"] = data_inicio.isoformat()
    grade["data_fim"] = data_fim.isoformat()
    grade["dias"] = dias
    grade["bloqueios_template"] = template_service.listar_bloqueios()
    grade["sabado_tarde_liberado_em"] = template_service.sabado_tarde_liberado_em()
    # Reservas manuais feitas pelo administrador na Matriz: esses horários
    # aparecem em rosa e não podem ser escolhidos pelo médico.
    inicio = data_inicio.isoformat(); fim = data_fim.isoformat()
    grade["reservas_admin"] = (db.get_client().table("matriz_reservas_admin")
        .select("consultorio_id,data,horario").gte("data", inicio).lte("data", fim).execute().data)
    # (só consultorio/data/horario: o nome que o admin dá a um horário em
    # "Visualizar agenda" é só dele -- nunca vai pro navegador do médico.)
    # Dias que o admin ocultou: a tela do médico não desenha essas colunas
    # (como se o dia não existisse) -- 21/10/2026.
    grade["dias_ocultos"] = template_service.listar_dias_ocultos(inicio, fim)
    # Dias sem matriz gerada: não dá pra reservar (reserva_service recusa);
    # a tela avisa em vez de mostrar tudo "livre".
    grade["dias_sem_matriz"] = template_service.dias_sem_matriz(inicio, fim)
    return jsonify(grade)


@turnos_bp.route("/api/turnos/primeiro-dia-visivel", methods=["GET"])
@requer_login_medico
def api_primeiro_dia_visivel():
    """Primeiro dia, a partir de hoje, que o administrador NÃO ocultou. A
    Grade de Turnos abre nessa data (em vez de abrir numa semana inteira
    oculta) -- pedido do Paulo em 22/10/2026."""
    hoje = date.today()
    ocultos = set(template_service.listar_dias_ocultos(hoje.isoformat()))
    dia = hoje
    for _ in range(400):  # limite de segurança
        if dia.isoformat() not in ocultos:
            break
        dia += timedelta(days=1)
    return jsonify({"data": dia.isoformat()})


@turnos_bp.route("/api/turnos/reservar", methods=["POST"])
@requer_login_medico
def api_reservar():
    body = request.get_json(force=True)
    # medico_id NUNCA vem do navegador -- sempre o médico da sessão logada,
    # mesmo que o corpo da requisição tente mandar outro id.
    medico_id = medico_logado_id()
    consultorio_id = body.get("consultorio_id")
    data_reserva = body.get("data")
    periodo = body.get("periodo")

    if not all([consultorio_id, data_reserva, periodo]):
        return jsonify({"erro": "Campos obrigatórios: consultorio_id, data, periodo"}), 400

    try:
        resultado = reserva_service.reservar_turno(medico_id, consultorio_id, data_reserva, periodo)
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
        "preco": resultado["preco"],
        "tryout": resultado.get("tryout", False),
        "saldo_atual": resultado["saldo_atual"],
        "saldo_horas": resultado["saldo_horas"],
    }), 201


@turnos_bp.route("/api/turnos/reservar-horas", methods=["POST"])
@requer_login_medico
def api_reservar_horas():
    body = request.get_json(force=True)
    # medico_id NUNCA vem do navegador -- sempre o médico da sessão logada.
    medico_id = medico_logado_id()
    consultorio_id = body.get("consultorio_id")
    data_reserva = body.get("data")
    hora_inicio = body.get("hora_inicio")
    try:
        quantidade_horas = int(body.get("quantidade_horas", 0))
    except (TypeError, ValueError):
        return jsonify({"erro": "quantidade_horas inválida."}), 400

    if not all([consultorio_id, data_reserva, hora_inicio]) or quantidade_horas <= 0:
        return jsonify({"erro": "Campos obrigatórios: consultorio_id, data, "
                                 "hora_inicio, quantidade_horas"}), 400

    try:
        resultado = reserva_service.reservar_por_hora(
            medico_id, consultorio_id, data_reserva, hora_inicio, quantidade_horas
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
        "preco": resultado["preco"],
        "tryout": resultado.get("tryout", False),
        "saldo_atual": resultado["saldo_atual"],
        "saldo_horas": resultado["saldo_horas"],
    }), 201


@turnos_bp.route("/api/turnos/cancelar", methods=["POST"])
@requer_login_medico
def api_cancelar():
    body = request.get_json(force=True)
    # medico_id NUNCA vem do navegador -- sempre o médico da sessão
    # logada (reserva_service.cancelar_reserva confere de novo que a
    # reserva é realmente dele, como defesa em profundidade).
    medico_id = medico_logado_id()
    reserva_id = body.get("reserva_id")
    if not reserva_id:
        return jsonify({"erro": "Campo obrigatório: reserva_id"}), 400

    try:
        resultado = reserva_service.cancelar_reserva(reserva_id, medico_id)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400

    return jsonify(resultado), 200


@turnos_bp.route("/api/turnos/precos", methods=["GET"])
@requer_login_medico
def api_precos():
    precos = creditos_db.obter_precos()
    return jsonify({
        "horas_minimas": precos.get("horas_minimas", 1),
        "preco_hora_avulsa": creditos_db.preco_hora_avulsa(),
    })
