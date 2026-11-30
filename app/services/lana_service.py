"""
LANA atende médicos neste sistema (v129, pedido do Paulo em 26/11/2026).

- O médico cria uma "senha da Lana" (diferente da senha do site) em Meus dados. Fica guardada só como hash.
- A Lana identifica o médico por telefone (WhatsApp) + senha da Lana. Errou 5 vezes: bloqueia 15 min e avisa os admins.
- Acertou: recebe um token de 30 min (assinado; deixa de valer se o médico trocar a senha da Lana).
- Esqueceu a senha: código de 6 dígitos (15 min, 5 tentativas) enviado SÓ para o e-mail já cadastrado. A senha em si não
  existe em texto (é hash) e nunca é enviada.
- Reserva: mesma regra do site (reserva_service.reservar_por_hora): saldo, conflito, contrato, matriz. Só com
  confirmado_pelo_medico=true (o médico respondeu SIM ao resumo).
"""
import re
import secrets
from datetime import datetime, timedelta, timezone
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from werkzeug.security import generate_password_hash, check_password_hash
from app.config import Config
from app.services import supabase_client as db
from app.services import telefone_utils

MAX_TENTATIVAS = 5
BLOQUEIO_MIN = 15
TOKEN_MIN = 30
CODIGO_MIN = 15
MAX_CODIGOS_POR_HORA = 3
SENHA_MIN = 6


class LanaErro(Exception):
    def __init__(self, msg, status=400, extra=None):
        super().__init__(msg)
        self.msg, self.status, self.extra = msg, status, extra or {}


def _agora():
    return datetime.now(timezone.utc)


def _log(medico_id, acao, detalhe=""):
    try:
        db.get_client().table("lana_acoes").insert({"medico_id": medico_id, "acao": acao, "detalhe": str(detalhe)[:500]}).execute()
    except Exception as e:
        print(f"[lana] log falhou: {e}", flush=True)


def validar_senha_nova(senha: str) -> None:
    senha = senha or ""
    if len(senha) < SENHA_MIN:
        raise LanaErro(f"A senha da Lana precisa ter pelo menos {SENHA_MIN} caracteres.")
    if len(set(senha)) < 3:
        raise LanaErro("Escolha uma senha menos óbvia (não repita o mesmo caractere).")


def definir_senha(medico_id: str, senha: str) -> None:
    validar_senha_nova(senha)
    agora = _agora()
    db.get_client().table("medicos").update({
        "lana_senha_hash": generate_password_hash(senha), "lana_senha_definida_em": agora.isoformat(),
        "lana_tentativas": 0, "lana_bloqueado_ate": None,
    }).eq("id", medico_id).execute()
    _log(medico_id, "senha_definida")


def _medico_por_telefone(telefone) -> dict | None:
    tel = telefone_utils.normalizar_telefone(telefone)
    return db.get_medico_by_telefone(tel) if tel else None


def _serializer():
    return URLSafeTimedSerializer(Config.FLASK_SECRET_KEY, salt="lana-token")


def _carimbo(m):
    return str(m.get("lana_senha_definida_em") or "")


def _exigir_liberada(m: dict) -> None:
    """v129: só médicos marcados pelo administrador usam a Lana (todos começam NÃO liberados)."""
    if not Config.LANA_HABILITADA:
        raise LanaErro("A Lana está suspensa no momento.", 503, {"codigo": "lana_suspensa"})
    if not m.get("lana_liberada"):
        raise LanaErro("Atendimento pela Lana não está liberado para este cadastro. Falar com a administração da Lifemax.",
                       403, {"codigo": "lana_nao_liberada"})


def identificar(telefone: str, senha: str) -> dict:
    m = _medico_por_telefone(telefone)
    if m is None:
        raise LanaErro("Não encontrei um cadastro com esse telefone.", 404, {"codigo": "nao_cadastrado"})
    _exigir_liberada(m)
    if m.get("autorizado") is False or m.get("ativo") is False:
        raise LanaErro("Cadastro sem acesso liberado. Falar com a administração da Lifemax.", 403, {"codigo": "sem_acesso"})
    if not m.get("lana_senha_hash"):
        raise LanaErro("Este médico ainda não cadastrou a senha da Lana. Peça para ele entrar em Meus dados no site e criar a senha.",
                       409, {"codigo": "sem_senha"})
    bloq = m.get("lana_bloqueado_ate")
    if bloq:
        bloq = datetime.fromisoformat(str(bloq).replace("Z", "+00:00")) if not isinstance(bloq, datetime) else bloq
        if bloq.tzinfo is None:
            bloq = bloq.replace(tzinfo=timezone.utc)
        if bloq > _agora():
            minutos = int((bloq - _agora()).total_seconds() // 60) + 1
            raise LanaErro(f"Muitas tentativas erradas. Tente de novo em {minutos} minuto(s).", 429, {"codigo": "bloqueado"})
    if not check_password_hash(m["lana_senha_hash"], senha or ""):
        tent = int(m.get("lana_tentativas") or 0) + 1
        upd = {"lana_tentativas": tent}
        if tent >= MAX_TENTATIVAS:
            upd = {"lana_tentativas": 0, "lana_bloqueado_ate": (_agora() + timedelta(minutes=BLOQUEIO_MIN)).isoformat()}
            _log(m["id"], "bloqueado", f"{MAX_TENTATIVAS} senhas erradas")
            try:
                from app.services import notificacoes_operacionais_service as n
                n.avisar_admins(f"⚠️ Lana: {MAX_TENTATIVAS} senhas erradas seguidas para o médico {m.get('nome')} "
                                f"(WhatsApp). Acesso da Lana bloqueado por {BLOQUEIO_MIN} min.")
            except Exception as e:
                print(f"[lana] aviso admin falhou: {e}", flush=True)
        db.get_client().table("medicos").update(upd).eq("id", m["id"]).execute()
        raise LanaErro("Senha incorreta.", 401, {"codigo": "senha_incorreta", "tentativas_restantes": max(0, MAX_TENTATIVAS - tent)})
    if m.get("lana_tentativas"):
        db.get_client().table("medicos").update({"lana_tentativas": 0}).eq("id", m["id"]).execute()
    token = _serializer().dumps({"m": m["id"], "c": _carimbo(m)})
    _log(m["id"], "identificado")
    return {"token": token, "expira_em_min": TOKEN_MIN, "medico": m}


def medico_do_token(token: str) -> dict:
    try:
        dados = _serializer().loads(token or "", max_age=TOKEN_MIN * 60)
    except SignatureExpired:
        raise LanaErro("A identificação expirou. Peça a senha da Lana de novo.", 401, {"codigo": "token_expirado"})
    except BadSignature:
        raise LanaErro("Identificação inválida. Peça a senha da Lana.", 401, {"codigo": "token_invalido"})
    m = db.get_medico_by_id(dados.get("m"))
    if not m or _carimbo(m) != dados.get("c") or not m.get("lana_senha_hash"):
        raise LanaErro("Identificação não vale mais. Peça a senha da Lana de novo.", 401, {"codigo": "token_invalido"})
    if m.get("autorizado") is False or m.get("ativo") is False:
        raise LanaErro("Cadastro sem acesso liberado.", 403, {"codigo": "sem_acesso"})
    _exigir_liberada(m)
    return m


def _mascarar_email(email: str) -> str:
    nome, _, dom = email.partition("@")
    return (nome[:1] + "***@" + dom) if nome else "***@" + dom


def pedir_codigo_por_email(telefone: str) -> dict:
    m = _medico_por_telefone(telefone)
    if m is None:
        raise LanaErro("Não encontrei um cadastro com esse telefone.", 404, {"codigo": "nao_cadastrado"})
    _exigir_liberada(m)
    email = (m.get("email") or "").strip()
    if not email or "@" not in email:
        raise LanaErro("Este cadastro não tem e-mail. Falar com a administração da Lifemax.", 409, {"codigo": "sem_email"})
    c = db.get_client()
    desde = (_agora() - timedelta(hours=1)).isoformat()
    recentes = c.table("lana_codigos_senha").select("id").eq("medico_id", m["id"]).gte("criado_em", desde).execute().data
    if len(recentes) >= MAX_CODIGOS_POR_HORA:
        raise LanaErro("Já foram enviados códigos demais na última hora. Tente mais tarde.", 429, {"codigo": "muitos_codigos"})
    codigo = f"{secrets.randbelow(10**6):06d}"
    c.table("lana_codigos_senha").insert({
        "medico_id": m["id"], "codigo_hash": generate_password_hash(codigo),
        "expira_em": (_agora() + timedelta(minutes=CODIGO_MIN)).isoformat(),
    }).execute()
    from app.services import email_service
    if not email_service.notificar_codigo_lana(m.get("nome", ""), codigo, email):
        raise LanaErro("Não consegui enviar o e-mail agora. Tente de novo em instantes.", 502, {"codigo": "email_falhou"})
    _log(m["id"], "codigo_enviado", _mascarar_email(email))
    return {"enviado": True, "email_mascarado": _mascarar_email(email), "valido_por_min": CODIGO_MIN}


def redefinir_senha(telefone: str, codigo: str, nova_senha: str) -> dict:
    m = _medico_por_telefone(telefone)
    if m is None:
        raise LanaErro("Não encontrei um cadastro com esse telefone.", 404, {"codigo": "nao_cadastrado"})
    _exigir_liberada(m)
    codigo = re.sub(r"\D", "", codigo or "")
    c = db.get_client()
    linhas = (c.table("lana_codigos_senha").select("*").eq("medico_id", m["id"]).is_("usado_em", "null")
              .order("criado_em", desc=True).limit(1).execute().data)
    if not linhas:
        raise LanaErro("Não há código pendente. Peça um novo código.", 400, {"codigo": "sem_codigo"})
    lin = linhas[0]
    exp = lin["expira_em"] if isinstance(lin["expira_em"], datetime) else datetime.fromisoformat(str(lin["expira_em"]).replace("Z", "+00:00"))
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if exp < _agora() or int(lin.get("tentativas") or 0) >= 5:
        raise LanaErro("Código vencido ou com tentativas esgotadas. Peça um novo código.", 400, {"codigo": "codigo_vencido"})
    if not check_password_hash(lin["codigo_hash"], codigo):
        c.table("lana_codigos_senha").update({"tentativas": int(lin.get("tentativas") or 0) + 1}).eq("id", lin["id"]).execute()
        raise LanaErro("Código incorreto.", 401, {"codigo": "codigo_incorreto"})
    validar_senha_nova(nova_senha)
    c.table("lana_codigos_senha").update({"usado_em": _agora().isoformat()}).eq("id", lin["id"]).execute()
    definir_senha(m["id"], nova_senha)
    _log(m["id"], "senha_redefinida_por_codigo")
    return {"ok": True}


def previa_reserva(medico: dict, consultorio_id: str, data: str, hora_inicio: str, quantidade_horas: int) -> dict:
    """Resumo para a Lana mostrar ao médico ANTES do 'SIM'. Não grava nada."""
    from app.services import creditos_service as cr, reserva_service as rs, template_service
    precos = cr.obter_precos()
    minimas = int(precos.get("horas_minimas", 1))
    if quantidade_horas < minimas:
        raise LanaErro(f"O mínimo é {minimas} hora(s) por reserva.")
    ocupados = template_service.horas_da_reserva_por_hora(hora_inicio, quantidade_horas)
    livres = set(rs.horarios_livres(consultorio_id, data))
    if not all(h in livres for h in ocupados):
        raise LanaErro("Esse horário não está mais livre.", 409, {"codigo": "indisponivel"})
    preco = cr.calcular_preco_horas(quantidade_horas, precos)
    tryout = cr.tryout_restante(medico["id"]) > 0
    saldo = cr.obter_saldo(medico["id"])
    cons = db.get_client().table("consultorios").select("nome,andar").eq("id", consultorio_id).execute().data
    return {"consultorio": (cons[0] if cons else {}), "data": data, "hora_inicio": hora_inicio, "quantidade_horas": quantidade_horas,
            "horarios": ocupados, "usa_cortesia": tryout, "preco_reais": 0.0 if tryout else preco,
            "saldo_horas_antes": cr.saldo_em_horas_medico(medico["id"]), "saldo_suficiente": tryout or saldo >= preco}
