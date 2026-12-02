"""
v139 (pedido do Paulo em 02/12/2026): a Dora passa a ser GRATUITA. Em vez de assinatura paga, o médico lê o
"Termo de Adesão e Autorização de Uso da Secretária Virtual Dora", rola até o fim, gera uma senha INDIVIDUAL
daquele termo, copia, cola no campo e clica em "Iniciar o uso da Dora". O texto exato que ele leu, o nome, o CPF,
a data/hora do aceite (horário de Brasília), o IP e o aparelho ficam gravados em `dora_contratos`.
A senha só existe em claro na tela do médico; no banco fica só o hash.
"""
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from app.services import supabase_client as db

VERSAO_TERMO = "1.0 (dezembro/2026)"
_ARQ_TERMO = Path(__file__).resolve().parent.parent / "data" / "dora_termo_v1.txt"
_ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sem 0/O/1/I para não confundir na hora de colar
LIMITE_CANCELAMENTOS_MES = 8


class ContratoErro(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.msg, self.status = msg, status


def agora_brt() -> datetime:
    return datetime.utcnow() - timedelta(hours=3)


def _fmt_data_hora(dt: datetime) -> str:
    return dt.strftime("%d/%m/%Y às %H:%M")


def para_brt(v) -> datetime | None:
    """Valor do banco (datetime ou texto ISO, normalmente em UTC) -> horário de Brasília sem fuso."""
    if not v:
        return None
    try:
        dt = v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt - timedelta(hours=3)


def _agora_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def texto_base() -> str:
    return _ARQ_TERMO.read_text(encoding="utf-8")


def _cpf_formatado(cpf: str | None) -> str:
    d = re.sub(r"\D", "", cpf or "")
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return (cpf or "").strip()


def montar_texto(medico: dict, aceito_em: datetime | None = None) -> str:
    """Texto integral do termo com a identificação do profissional. Sem `aceito_em` a data fica "a preencher no aceite"."""
    cpf = _cpf_formatado(medico.get("cpf_cnpj")) or "(não informado em Meus dados)"
    data = _fmt_data_hora(aceito_em) if aceito_em else "(preenchida automaticamente no aceite)"
    assin = ("Assinatura digital: aceite eletrônico confirmado com a senha individual deste termo."
             if aceito_em else "Assinatura digital: (será registrada quando você informar a senha do termo)")
    return (texto_base().rstrip() + "\n\nLIFEMAX CONSULTÓRIOS\n\nIdentificação do profissional:\n\n"
            f"Nome: {(medico.get('nome') or '').strip()}\nCPF: {cpf}\nData: {data}\n{assin}\n")


def blocos(texto: str) -> list[dict]:
    """Transforma o texto em blocos para a tela: título, subtítulo (1., 2. ...), item (*), parágrafo."""
    saida, linhas = [], [l.rstrip() for l in texto.split("\n")]
    for i, l in enumerate(linhas):
        if not l.strip():
            continue
        if i == 0:
            saida.append({"t": "h1", "x": l})
        elif i == 2 and l.strip() == "LIFEMAX CONSULTÓRIOS":
            saida.append({"t": "h2", "x": l})
        elif re.match(r"^\d+\.\s", l) and len(l) < 80:
            saida.append({"t": "sec", "x": l})
        elif l.startswith("* "):
            saida.append({"t": "li", "x": l[2:]})
        elif l.strip() in ("LIFEMAX CONSULTÓRIOS", "Identificação do profissional:"):
            saida.append({"t": "sec", "x": l})
        elif re.match(r"^(Nome|CPF|Data|Assinatura digital):", l):
            saida.append({"t": "ass", "x": l})
        else:
            saida.append({"t": "p", "x": l})
    return saida


def _normalizar_senha(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _nova_senha() -> str:
    cru = "".join(secrets.choice(_ALFABETO) for _ in range(8))
    return f"{cru[:4]}-{cru[4:]}"


def _ultimo(medico_id: str, status: str) -> dict | None:
    r = (db.get_client().table("dora_contratos").select("*").eq("medico_id", medico_id).eq("status", status)
         .order("criado_em", desc=True).limit(1).execute().data)
    return r[0] if r else None


def contrato_aceito(medico_id: str) -> dict | None:
    return _ultimo(medico_id, "aceito")


def gerar_senha(medico: dict) -> dict:
    """Cria um termo novo (pendente) com senha individual. Termos pendentes anteriores deixam de valer."""
    if medico.get("dora_contrato_aceito_em"):
        raise ContratoErro("Você já aceitou o termo da Dora.")
    c = db.get_client()
    try:
        c.table("dora_contratos").update({"status": "substituido"}).eq("medico_id", medico["id"]).eq("status", "pendente").execute()
        senha = _nova_senha()
        c.table("dora_contratos").insert({
            "medico_id": medico["id"], "versao": VERSAO_TERMO, "texto": montar_texto(medico), "nome": medico.get("nome"),
            "cpf": _cpf_formatado(medico.get("cpf_cnpj")), "senha_hash": generate_password_hash(senha),
            "senha_gerada_em": _agora_utc_iso(), "status": "pendente"}).execute()
    except Exception as e:
        print(f"[dora_contrato] gerar_senha falhou: {e}", flush=True)
        raise ContratoErro("Não consegui gerar a senha agora. Tente de novo em instantes ou fale com a Lifemax.", 503)
    return {"senha": senha}


def aceitar(medico: dict, senha: str, ip: str = "", agente: str = "") -> dict:
    """Confere a senha do termo pendente, grava o aceite (texto final + data/hora) e liga a Dora do médico."""
    if medico.get("dora_contrato_aceito_em"):
        raise ContratoErro("Você já aceitou o termo da Dora.")
    pend = _ultimo(medico["id"], "pendente")
    if not pend or not pend.get("senha_hash"):
        raise ContratoErro("Primeiro clique em “Gerar a senha do termo”, copie a senha e cole aqui.")
    if not _normalizar_senha(senha) or not check_password_hash(pend["senha_hash"], f"{_normalizar_senha(senha)[:4]}-{_normalizar_senha(senha)[4:]}"):
        raise ContratoErro("A senha não confere. Use o botão “Copiar” e cole a senha aqui.", 400)
    agora, agora_utc = agora_brt(), _agora_utc_iso()
    c = db.get_client()
    texto = montar_texto(medico, agora)
    c.table("dora_contratos").update({"status": "aceito", "aceito_em": agora_utc, "texto": texto,
                                      "aceito_ip": (ip or "")[:60], "aceito_agente": (agente or "")[:300]}).eq("id", pend["id"]).execute()
    c.table("medicos").update({"dora_contrato_id": pend["id"], "dora_contrato_aceito_em": agora_utc,
                               "dora_liberada": True, "dora_ativa": True}).eq("id", medico["id"]).execute()
    return {"aceito_em": _fmt_data_hora(agora)}


def resumo(medico: dict) -> dict:
    aceito = medico.get("dora_contrato_aceito_em")
    b = para_brt(aceito)
    return {"aceito": bool(aceito), "aceito_em": _fmt_data_hora(b) if b else None, "versao": VERSAO_TERMO}


# ---------- limite de cancelamentos por mês (cláusula 5 do termo) ----------

def _inicio_do_mes_utc(agora_b: datetime) -> str:
    """Primeiro instante do mês (Brasília) convertido p/ UTC (o banco guarda timestamptz em UTC)."""
    return (agora_b.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=3)).replace(tzinfo=timezone.utc).isoformat()


def cancelamentos_no_mes(medico: dict) -> int:
    """Cancelamentos de reservas feitos PELO MÉDICO neste mês (Brasília), contados só depois do aceite do termo."""
    if not medico.get("dora_contrato_aceito_em"):
        return 0
    desde = _inicio_do_mes_utc(agora_brt())
    try:
        b = para_brt(medico["dora_contrato_aceito_em"])
        aceite_utc = (b + timedelta(hours=3)).replace(tzinfo=timezone.utc).isoformat() if b else desde
        if aceite_utc > desde:
            desde = aceite_utc
        r = (db.get_client().table("reservas").select("id").eq("medico_id", medico["id"]).eq("status", "cancelada")
             .eq("cancelado_por_admin", False).gte("cancelado_em", desde).execute().data)
        return len(r)
    except Exception as e:
        print(f"[dora_contrato] contagem de cancelamentos falhou: {e}", flush=True)
        return 0


def situacao_cancelamentos(medico: dict) -> dict | None:
    """None para quem não usa a Dora (nada muda para essas pessoas)."""
    if not medico or not medico.get("dora_contrato_aceito_em"):
        return None
    usados = cancelamentos_no_mes(medico)
    return {"usados": usados, "limite": LIMITE_CANCELAMENTOS_MES, "restantes": max(0, LIMITE_CANCELAMENTOS_MES - usados)}


def cancelamento_perde_hora(medico: dict) -> bool:
    """True se este novo cancelamento será o 9º (ou mais) do mês de quem usa a Dora: a hora é perdida, sem reembolso."""
    s = situacao_cancelamentos(medico)
    return bool(s and s["usados"] >= s["limite"])
