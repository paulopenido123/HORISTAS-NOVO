"""
API da LANA (assistente de WhatsApp que atende médicos) -- v129, pedido do Paulo em 26/11/2026.
Servidor -> servidor: header X-API-Key == LANA_API_KEY (sem a variável no Render, tudo é recusado).
Rotas que mexem com a conta do médico exigem o token de /identificar (senha da Lana conferida), no header
X-Medico-Token. Fotos dos consultórios são públicas (já estão no site) e não exigem token.
"""
import hmac
from datetime import date
from functools import wraps
from flask import Blueprint, request, jsonify
from app.config import Config
from app.extensions import limiter
from app.services import supabase_client as db
from app.services import creditos_service as creditos_db
from app.services import reserva_service, lana_service, telefone_utils
from app.services.lana_service import LanaErro

api_lana_bp = Blueprint("api_lana", __name__, url_prefix="/api/lana")


def _chave(view):
    @wraps(view)
    def w(*a, **k):
        if not Config.LANA_HABILITADA:  # v131: Lana suspensa
            return jsonify({"erro": "A Lana está suspensa no momento.", "codigo": "lana_suspensa"}), 503
        esperada = Config.LANA_API_KEY or ""
        recebida = request.headers.get("X-API-Key", "")
        if not esperada or not hmac.compare_digest(recebida.encode(), esperada.encode()):
            return jsonify({"erro": "API key ausente ou inválida."}), 401
        try:
            return view(*a, **k)
        except LanaErro as e:
            return jsonify({"erro": e.msg, **e.extra}), e.status
    return w


def _medico_logado():
    return lana_service.medico_do_token(request.headers.get("X-Medico-Token", ""))


def _json():
    return request.get_json(silent=True) or {}


def _resumo_medico(m):
    return {"id": m["id"], "nome": m["nome"], "saldo_horas": creditos_db.saldo_em_horas_medico(m["id"]),
            "cortesia_restante": creditos_db.tryout_restante(m["id"])}


@api_lana_bp.route("/identificar", methods=["POST"])
@limiter.limit("30 per minute")
@_chave
def identificar():
    b = _json()
    r = lana_service.identificar(b.get("telefone", ""), b.get("senha", ""))
    return jsonify({"ok": True, "token": r["token"], "expira_em_min": r["expira_em_min"], "medico": _resumo_medico(r["medico"])})


@api_lana_bp.route("/esqueci-senha", methods=["POST"])
@limiter.limit("10 per minute")
@_chave
def esqueci_senha():
    """A Lana pergunta ao médico se quer receber o código; só então chama esta rota. Vai SÓ para o e-mail cadastrado."""
    b = _json()
    if b.get("medico_aceitou") is not True:
        return jsonify({"erro": "Pergunte ao médico se ele quer receber o código por e-mail e envie medico_aceitou=true."}), 400
    return jsonify(lana_service.pedir_codigo_por_email(b.get("telefone", "")))


@api_lana_bp.route("/redefinir-senha", methods=["POST"])
@limiter.limit("10 per minute")
@_chave
def redefinir_senha():
    b = _json()
    return jsonify(lana_service.redefinir_senha(b.get("telefone", ""), b.get("codigo", ""), b.get("nova_senha", "")))


@api_lana_bp.route("/consultorios", methods=["GET"])
@_chave
def consultorios():
    lista = db.ordenar_consultorios(
        db.get_client().table("consultorios").select("id,nome,fotos,andar").eq("ativo", True).execute().data)
    return jsonify({"consultorios": lista})


@api_lana_bp.route("/disponibilidade", methods=["GET"])
@_chave
def disponibilidade():
    _medico_logado()
    consultorio_id, data_str = request.args.get("consultorio_id"), request.args.get("data")
    if not consultorio_id or not data_str:
        return jsonify({"erro": "consultorio_id e data (AAAA-MM-DD) são obrigatórios."}), 400
    try:
        date.fromisoformat(data_str)
    except ValueError:
        return jsonify({"erro": "data inválida, use AAAA-MM-DD."}), 400
    return jsonify({"data": data_str, "consultorio_id": consultorio_id,
                    "horarios_livres": reserva_service.horarios_livres(consultorio_id, data_str)})


def _params_reserva(b):
    try:
        qtd = int(b.get("quantidade_horas", 1))
    except (TypeError, ValueError):
        raise LanaErro("quantidade_horas inválida.")
    cons, data, hora = b.get("consultorio_id"), b.get("data"), b.get("hora_inicio")
    if not (cons and data and hora) or qtd <= 0:
        raise LanaErro("Campos obrigatórios: consultorio_id, data, hora_inicio, quantidade_horas.")
    try:
        date.fromisoformat(data)
    except ValueError:
        raise LanaErro("data inválida, use AAAA-MM-DD.")
    return cons, data, str(hora)[:5], qtd


@api_lana_bp.route("/previa", methods=["POST"])
@_chave
def previa():
    """Resumo para a Lana mostrar ao médico e pedir o 'SIM'. NÃO reserva nem debita."""
    m = _medico_logado()
    cons, data, hora, qtd = _params_reserva(_json())
    return jsonify(lana_service.previa_reserva(m, cons, data, hora, qtd))


@api_lana_bp.route("/reservar", methods=["POST"])
@limiter.limit("20 per minute")
@_chave
def reservar():
    """Reserva e debita as horas (mesma regra do site). Só com confirmado_pelo_medico=true (médico respondeu SIM)."""
    m = _medico_logado()
    b = _json()
    if b.get("confirmado_pelo_medico") is not True:
        return jsonify({"erro": "Mostre o resumo (/previa) ao médico e só reserve depois do SIM (confirmado_pelo_medico=true)."}), 400
    cons, data, hora, qtd = _params_reserva(b)
    try:
        r = reserva_service.reservar_por_hora(m["id"], cons, data, hora, qtd)
    except reserva_service.SaldoInsuficienteError as e:
        return jsonify({"erro": str(e), "codigo": "saldo_insuficiente"}), 402
    except reserva_service.ConflitoDeReservaError as e:
        return jsonify({"erro": str(e), "codigo": "indisponivel"}), 409
    except (reserva_service.NaoAutorizadoError, reserva_service.ContratoPendenteError, reserva_service.MatrizNaoGeradaError) as e:
        return jsonify({"erro": str(e)}), 403
    except reserva_service.DadosPessoaisIncompletosError as e:
        return jsonify({"erro": str(e), "campos_faltando": e.campos_faltando}), 403
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    lana_service._log(m["id"], "reserva", f"{r['reserva']['id']} {data} {hora} {qtd}h")
    return jsonify({"reserva": r["reserva"], "cortesia": r.get("tryout", False), "preco": r["preco"],
                    "saldo_horas": r["saldo_horas"], "medico_nome": m["nome"]}), 201
