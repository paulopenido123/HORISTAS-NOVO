import os
import time
import traceback
from datetime import timedelta
from flask import Flask, session, request, jsonify
from werkzeug.exceptions import HTTPException
from app.config import Config
from app.extensions import socketio, limiter, csrf
from app.routes.turnos import turnos_bp
from app.routes.auth import auth_bp
from app.routes.medico_painel import medico_painel_bp
from app.routes.webhooks_asaas import webhooks_asaas_bp
from app.routes.admin import admin_bp
from app.routes.termos import termos_bp
from app.routes.api_dora import api_dora_bp
from app.routes.api_financeiro import api_financeiro_bp
from app.routes.recuperacao import recuperacao_bp
from app.routes.descadastro import descadastro_bp
from app.routes.api_lana import api_lana_bp


def create_app():
    Config.validate()

    app = Flask(__name__)
    app.secret_key = Config.FLASK_SECRET_KEY

    from app.services.telefone_utils import telefone_sem_ddi
    app.jinja_env.filters["telefone_sem_ddi"] = telefone_sem_ddi

    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = Config.FORCE_HTTPS_COOKIES
    # Cookie de sessão dura até 30 dias, mas só quem marcou "Lembrar dados no
    # próximo acesso" no login usa tudo isso; a sessão normal continua
    # expirando após 8h sem uso (ver _tornar_sessao_permanente).
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
    app.config["WTF_CSRF_TIME_LIMIT"] = 8 * 60 * 60

    @app.errorhandler(Exception)
    def _tratar_erro_nao_previsto(e):
        if isinstance(e, HTTPException):
            return e
        traceback.print_exc()
        # v128: falha de banco/conexão (ou trava de segurança) mostra o motivo real e deixa claro que nada foi perdido.
        from app.services import auth_service as _auth
        if _auth.eh_erro_de_banco(e):
            if request.path.startswith("/api/"):
                return jsonify({"erro": _auth.MSG_PROBLEMA_CONEXAO}), 503
            return ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    "<body style='font-family:Arial;max-width:520px;margin:12vh auto;padding:0 18px;color:#10222E'>"
                    "<h2>Problema de conexão</h2><p>" + _auth.MSG_PROBLEMA_CONEXAO + "</p>"
                    "<p><a href='javascript:location.reload()'>Tentar de novo</a></p></body>"), 503
        if request.path.startswith("/api/"):
            return jsonify({
                "erro": "Ocorreu um erro interno no servidor. Tente de novo em instantes; "
                        "se continuar acontecendo, avise o suporte técnico.",
            }), 500
        raise e

    @app.before_request
    def _tornar_sessao_permanente():
        session.permanent = True
        agora = time.time()
        if not session.get("lembrar"):
            ultimo = session.get("_ultimo_acesso")
            if ultimo and agora - ultimo > 8 * 3600:
                session.clear()
        session["_ultimo_acesso"] = agora

    app.register_blueprint(turnos_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(medico_painel_bp)
    app.register_blueprint(webhooks_asaas_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(termos_bp)
    app.register_blueprint(api_dora_bp)
    app.register_blueprint(api_financeiro_bp)
    app.register_blueprint(recuperacao_bp)
    app.register_blueprint(descadastro_bp)   # v147: link de descadastro de marketing (público)
    app.register_blueprint(api_lana_bp)

    app.jinja_env.globals["LANA_HABILITADA"] = Config.LANA_HABILITADA  # v131: Lana suspensa (some do admin e do painel)

    socketio.init_app(app)
    limiter.init_app(app)
    csrf.init_app(app)

    csrf.exempt(webhooks_asaas_bp)
    # A Dora (assistente de WhatsApp, projeto separado) chama esses
    # endpoints como servidor pra servidor, sem sessão de navegador --
    # quem autentica é a API key (X-API-Key), não o token CSRF (ver
    # app/routes/api_dora.py _exigir_api_key).
    csrf.exempt(api_dora_bp)
    csrf.exempt(descadastro_bp)  # v147: o link já é assinado e único por cliente; funciona mesmo sem cookie no celular
    csrf.exempt(api_lana_bp)  # v129: Lana (servidor->servidor, chave LANA_API_KEY)

    from flask import render_template

    @app.route("/")
    def home():
        return render_template("home_reserva_horas.html")

    # Unidades (pedido do Paulo em 20/10/2026): /consultorios virou a
    # escolha entre os dois endereços. Os consultórios de hoje (todos os
    # que estão cadastrados) ficam na Rua Gonçalves Dias; a Av. Barão Homem
    # de Melo ainda não tem consultórios -- página "em breve" por enquanto.
    @app.route("/consultorios")
    def consultorios_publicos():
        from app.services import supabase_client as db
        try:
            fotos_unidade = {u["nome"]: (u.get("fotos") or []) for u in db.listar_unidades()}
        except Exception:
            fotos_unidade = {}
        return render_template("consultorios_publicos.html", modo="unidades", fotos_unidade=fotos_unidade)

    def _fotos_da_unidade(nome_unidade):
        """Fotos dos consultórios ativos de uma unidade (v102). Sem a tabela de unidades,
        tudo é da Rua Gonçalves Dias (comportamento antigo)."""
        from app.services import supabase_client as db
        try:
            unidades = db.listar_unidades()
            if not unidades:
                cons = db.listar_todos_consultorios() if nome_unidade == "Funcionários" else []
            else:
                uid = next((u["id"] for u in unidades if u["nome"] == nome_unidade), None)
                cons = db.listar_todos_consultorios(unidade_id=uid) if uid else []
        except Exception:
            cons = []
        return [foto for c in cons for foto in (c.get("fotos") or [])]

    @app.route("/consultorios/rua-goncalves-dias")
    def consultorios_goncalves_dias():
        # Um carrossel só, com as fotos de todos os consultórios ativos da unidade.
        return render_template("consultorios_publicos.html", modo="goncalves", fotos=_fotos_da_unidade("Funcionários"))

    @app.route("/consultorios/av-barao-homem-de-melo")
    def consultorios_barao_homem_de_melo():
        return render_template("consultorios_publicos.html", modo="barao", fotos=_fotos_da_unidade("Estoril"))

    @app.route("/health")
    def health():
        return {"status": "ok"}

    # v128: aviso de versão nova -- injeta static/js/versao.js em toda página HTML (some em /recuperar)
    @app.after_request
    def _injetar_versao_js(resp):
        try:
            if (resp.status_code == 200 and resp.mimetype == "text/html" and not resp.direct_passthrough
                    and not request.path.startswith(("/recuperar", "/static"))):
                corpo = resp.get_data(as_text=True)
                if "</body>" in corpo and "versao.js" not in corpo:
                    tag = f'<script src="/static/js/versao.js?v={Config.VERSAO_SISTEMA}" data-versao="{Config.VERSAO_SISTEMA}" defer></script></body>'
                    resp.set_data(corpo.replace("</body>", tag, 1))
        except Exception:
            pass
        return resp

    # v128: histórico automático (cópia a cada hora). Desligado em teste (LIFEMAX_SEM_HISTORICO=1).
    if os.getenv("LIFEMAX_SEM_HISTORICO") != "1" and not os.getenv("PYTEST_CURRENT_TEST"):
        try:
            from app.services import historico_service
            historico_service.iniciar_agendador()
        except Exception as e:
            print(f"[historico] não iniciou: {e}", flush=True)

    return app
