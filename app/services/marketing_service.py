"""
v147: descadastro de mensagens de MARKETING (Admin > Mensagens). Cada e-mail de campanha leva um link único e assinado
(`/descadastro/<token>`); quem clica e confirma fica marcado em `medicos.nao_receber_marketing` e nunca mais entra nos
envios de Mensagens. O admin também pode marcar/desmarcar à mão em Clientes (ex.: o cliente respondeu "NÃO QUERO RECEBER").
Só vale para marketing: avisos do sistema (recibo, reserva, senha) continuam chegando normalmente.
"""
from itsdangerous import BadSignature, URLSafeSerializer
from flask import url_for

from app.config import Config
from app.services import supabase_client as db

_SAL = "descadastro-marketing-v1"


class DescadastroErro(Exception):
    pass


def _ser() -> URLSafeSerializer:
    return URLSafeSerializer(Config.FLASK_SECRET_KEY or "dev", salt=_SAL)


def gerar_link(medico_id: str) -> str:
    """Endereço completo (com https) do link de descadastro daquele médico. Precisa de contexto de requisição."""
    return url_for("descadastro.pagina", token=_ser().dumps(str(medico_id)), _external=True)


def ler_token(token: str) -> str | None:
    try:
        return str(_ser().loads(token))
    except (BadSignature, Exception):
        return None


def nao_quer(medico: dict | None) -> bool:
    return bool(medico and medico.get("nao_receber_marketing"))


def definir(medico_id: str, bloquear: bool, origem: str = "admin") -> None:
    """Liga/desliga o bloqueio de marketing. Levanta DescadastroErro se o SQL da v147 ainda não foi rodado."""
    try:
        db.get_client().table("medicos").update({
            "nao_receber_marketing": bool(bloquear),
            "nao_receber_marketing_em": db.agora_iso() if bloquear else None,
            "nao_receber_marketing_origem": origem if bloquear else None,
        }).eq("id", medico_id).execute()
    except Exception as e:
        print(f"[marketing] não consegui gravar o descadastro: {type(e).__name__}: {e}", flush=True)
        raise DescadastroErro("Para guardar este pedido, rode no Neon o arquivo migration_marketing_descadastro.sql.")
