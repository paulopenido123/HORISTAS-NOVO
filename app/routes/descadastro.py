"""v147: página pública de descadastro de marketing (link dentro dos e-mails de campanha). Não precisa de login."""
from flask import Blueprint, render_template_string, request

from app.services import marketing_service as mk
from app.services import supabase_client as db

descadastro_bp = Blueprint("descadastro", __name__)

_HTML = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Mensagens da Lifemax</title>
<style>body{margin:0;background:#F5F8FA;font-family:Inter,Arial,sans-serif;color:#102A43}.c{max-width:480px;margin:8vh auto;background:#fff;border-radius:18px;padding:28px;box-shadow:0 6px 24px rgba(11,58,87,.12);text-align:center}
h1{font-size:22px;color:#0B3A57;margin:0 0 10px}p{line-height:1.55;color:#33566a;margin:0 0 16px}button{padding:13px 26px;border:0;border-radius:999px;background:#0EA5A0;color:#fff;font-weight:800;font-size:16px;cursor:pointer}
.ok{color:#0B7B45;font-weight:700}.er{color:#B33;font-weight:700}small{color:#62788A}</style></head><body><div class="c">
<h1>Lifemax Consultórios</h1>
{% if estado == 'invalido' %}<p class="er">Este link não é válido ou expirou. Se quiser deixar de receber nossas mensagens, responda ao e-mail que recebeu escrevendo NÃO QUERO RECEBER.</p>
{% elif estado == 'feito' %}<p class="ok">✔ Pronto{{ ', ' + nome if nome else '' }}! Você não receberá mais mensagens de divulgação da Lifemax.</p><small>Avisos importantes da sua conta (reservas, pagamentos, senha) continuam chegando normalmente.</small>
{% elif estado == 'erro' %}<p class="er">Não conseguimos registrar agora. Responda ao e-mail que recebeu escrevendo NÃO QUERO RECEBER e retiraremos o seu endereço.</p>
{% else %}<p>{{ 'Olá, ' + nome + '! ' if nome else '' }}Quer deixar de receber mensagens de divulgação da Lifemax Consultórios?</p>
<form method="post"><button type="submit">Sim, não quero mais receber</button></form>
<p style="margin-top:16px"><small>Avisos da sua conta (reservas, pagamentos, senha) continuam chegando.</small></p>{% endif %}
</div></body></html>"""


@descadastro_bp.route("/descadastro/<token>", methods=["GET", "POST"])
def pagina(token):
    mid = mk.ler_token(token)
    medico = db.get_medico_by_id(mid) if mid else None
    if not medico:
        return render_template_string(_HTML, estado="invalido", nome=""), 404
    primeiro = (medico.get("nome") or "").split(" ")[0] if medico.get("nome") else ""
    if request.method == "POST":
        try:
            mk.definir(medico["id"], True, origem="link do e-mail")
        except mk.DescadastroErro:
            return render_template_string(_HTML, estado="erro", nome=primeiro), 503
        return render_template_string(_HTML, estado="feito", nome=primeiro)
    if mk.nao_quer(medico):
        return render_template_string(_HTML, estado="feito", nome=primeiro)
    return render_template_string(_HTML, estado="pergunta", nome=primeiro)
