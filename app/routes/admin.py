from datetime import date, datetime, timedelta, timezone
from functools import wraps
from flask import Blueprint, render_template, request, redirect, url_for, session, flash, Response, jsonify
from app.config import Config
from app.services import supabase_client as db
from app.services import auth_service
from app.services import neon_storage
from app.services import creditos_service as creditos_db
from app.services import relatorios_service
from app.services import recuperacao_senha_service as rec_senha
from app.services import nfe_service
from app.services import template_service
from app.services import reserva_service
from app.extensions import csrf, limiter
from app.services import usuarios_admin_service as usuarios_admin
import secrets

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


def _admin(view):
    return auth_service.requer_admin(view)


def _nome_usuario_admin_logado() -> str:
    """Nome do usuário do admin logado (para registrar quem fez uma alteração)."""
    uid = session.get('admin_usuario_id')
    if uid:
        u = usuarios_admin.buscar_por_id(uid)
        if u and u.get('nome'):
            return u['nome']
    return 'Administrador'


def _admin_perfil_total() -> bool:
    return auth_service.admin_perfil() == 'admin'


def _admin_total(view):
    """Só perfil Administrador (a secretária não acessa Horas, Relatórios, Usuários nem altera saldo)."""
    return auth_service.requer_admin_total(view)


@admin_bp.context_processor
def _perfil_admin_nos_templates():
    """Menus/atalhos escondem o que a secretária não pode usar."""
    perfil = auth_service.admin_perfil()
    return {'admin_perfil': perfil, 'admin_total': perfil == 'admin'}


@admin_bp.route('/login', methods=['GET','POST'])
@limiter.limit("10 per minute", methods=["POST"])
def admin_login():
    erro = None
    transicao = False
    if request.method == 'POST':
        ident = request.form.get('identificador', '').strip()
        senha = request.form.get('senha', '')
        try:
            usuario = usuarios_admin.autenticar(ident, senha) if ident else None
            if usuario:
                auth_service.login_admin(usuario['id'])
                return redirect(request.args.get('next') or url_for('admin.dashboard'))
            # Transição: senha única antiga (ADMIN_PASSWORD) só vale enquanto não há usuário ativo cadastrado.
            from app.config import Config
            if (not ident and senha and Config.ADMIN_PASSWORD and secrets.compare_digest(senha, Config.ADMIN_PASSWORD)
                    and usuarios_admin.contar_ativos() == 0):
                auth_service.login_admin()
                return redirect(request.args.get('next') or url_for('admin.dashboard'))
            erro = 'E-mail/telefone ou senha incorretos, ou usuário bloqueado.'
        except Exception as e:
            # v128: falha de banco NUNCA vira "senha incorreta" (nem libera a senha antiga): mostra o problema real.
            if not auth_service.eh_erro_de_banco(e):
                raise
            print(f'[admin_login] falha de banco no login: {type(e).__name__}: {e}', flush=True)
            erro = auth_service.MSG_PROBLEMA_CONEXAO
    try:
        transicao = usuarios_admin.contar_ativos() == 0
    except Exception as e:
        if not auth_service.eh_erro_de_banco(e):
            raise
        transicao = False
        erro = erro or auth_service.MSG_PROBLEMA_CONEXAO
    return render_template('admin_login.html', erro=erro, transicao=transicao)


@admin_bp.route('/esqueci-senha', methods=['GET', 'POST'])
@limiter.limit("5 per minute", methods=["POST"])
def admin_esqueci_senha():
    """Recuperação de senha do acesso administrativo: reenvia o link de acesso ao e-mail cadastrado.
    A resposta é sempre a mesma, exista o e-mail ou não."""
    enviado = False
    if request.method == 'POST':
        usuarios_admin.solicitar_recuperacao(request.form.get('email', ''))
        enviado = True
    return render_template('admin_esqueci_senha.html', enviado=enviado)


@admin_bp.route('/logout')
def admin_logout():
    auth_service.logout_admin()
    return redirect(url_for('admin.admin_login'))


@admin_bp.route('')
@_admin
def dashboard():
    consultorios = db.listar_todos_consultorios()
    medicos = db.listar_medicos_ativos()
    reservas = db.get_client().table('reservas').select('id,status,data,consultorio_id,medico_id,criado_em,consultorios(nome),medicos(nome)').order('data', desc=True).limit(30).execute().data
    # Aviso vermelho no topo do dashboard quando tem cliente esperando
    # liberação -- pedido do Paulo em 10/09/2026: antes só dava pra saber
    # entrando em /admin/clientes; agora aparece já na primeira tela.
    medicos_pendentes = (
        db.get_client().table('medicos').select('id, nome')
        .eq('ativo', True).eq('autorizado', False).order('nome').execute().data
    )
    # v121: aviso em vermelho dos médicos que entraram nos últimos 30 dias
    from datetime import datetime, timedelta
    corte = datetime.utcnow() - timedelta(days=30)
    novos_30 = []
    for m in medicos:
        d = _como_data(m.get('criado_em'))
        if d and d >= corte:
            novos_30.append({'id': m['id'], 'nome': m.get('nome'), 'entrou_em': d})
    novos_30.sort(key=lambda x: x['entrou_em'], reverse=True)
    return render_template('admin_dashboard.html', consultorios=consultorios, medicos=medicos, reservas=reservas,
                            medicos_pendentes=medicos_pendentes, novos_30=novos_30)


_NOMES_MESES = [
    None, 'janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho',
    'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro',
]


@admin_bp.route('/horas')
@_admin_total
def horas():
    """Painel "Horas" do admin -- pedido do Paulo em 10/09/2026 (mandou
    print de uma tela parecida do sistema maior original): horas
    vendidas e horas utilizadas num mês escolhido, mais o saldo total de
    horas "na praça" (soma do saldo de todo mundo, sem filtro de mês --
    ver creditos_service.estatisticas_horas)."""
    hoje = date.today()
    mes_valor = request.args.get('mes') or f"{hoje.year:04d}-{hoje.month:02d}"
    try:
        ano, mes = (int(p) for p in mes_valor.split('-', 1))
        if not (1 <= mes <= 12):
            raise ValueError
    except ValueError:
        ano, mes = hoje.year, hoje.month
        mes_valor = f"{ano:04d}-{mes:02d}"

    # Visão "Saldo de horas mensal": horas na praça no fim de cada mês do ano escolhido.
    visao = 'saldo_mensal' if request.args.get('visao') == 'saldo_mensal' else 'mes'
    ano_sel = hoje.year
    saldos_mensais = []
    if visao == 'saldo_mensal':
        try:
            ano_sel = int(request.args.get('ano') or hoje.year)
            if not (2000 <= ano_sel <= 2100):
                raise ValueError
        except ValueError:
            ano_sel = hoje.year
        saldos_mensais = [dict(r, nome=_NOMES_MESES[r['mes']]) for r in creditos_db.horas_na_praca_por_mes(ano_sel)]

    stats = creditos_db.estatisticas_horas(mes, ano)
    endereco = creditos_db.obter_endereco_padrao()
    return render_template(
        'admin_horas.html', stats=stats, mes=mes, ano=ano,
        visao=visao, ano_sel=ano_sel, saldos_mensais=saldos_mensais, anos_opcoes=list(range(2026, max(hoje.year, 2026) + 2)),
        mes_valor=mes_valor, mes_nome=_NOMES_MESES[mes], endereco=endereco,
        inicio_contagem='/'.join(reversed(creditos_db.DATA_INICIO_CONTAGEM_HORAS.split('-'))),
    )


@admin_bp.route('/horas/endereco-padrao', methods=['POST'])
@_admin_total
def atualizar_endereco_padrao():
    """Salva o endereço padrão da Lifemax (usado no e-mail de agendamento
    pro paciente -- ver reserva_service.enviar_confirmacao_consulta)
    -- pedido do Paulo em 11/09/2026."""
    creditos_db.atualizar_endereco_padrao(
        rua=(request.form.get('rua') or '').strip(),
        numero=(request.form.get('numero') or '').strip(),
        complemento=(request.form.get('complemento') or '').strip(),
        bairro=(request.form.get('bairro') or '').strip(),
        cidade=(request.form.get('cidade') or '').strip(),
        estado=(request.form.get('estado') or '').strip()[:2].upper(),
        cep=(request.form.get('cep') or '').strip(),
    )
    flash('Endereço padrão atualizado.', 'ok')
    return redirect(url_for('admin.horas'))


def _voltar_clientes() -> str:
    """v119: volta para a lista de clientes mantendo os filtros e a busca que estavam na tela (campo `volta` = query string)."""
    volta = (request.form.get('volta') or '')[:300]
    if not volta and request.form.get('busca'):
        from urllib.parse import urlencode
        volta = urlencode({'busca': request.form.get('busca')})
    return url_for('admin.clientes') + ('?' + volta if volta else '')


def _como_data(v):
    """Converte o valor de data/hora do banco (texto ISO ou datetime) em datetime sem fuso; None se não der."""
    from datetime import datetime
    if not v:
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(v).replace('Z', '+00:00')[:26]).replace(tzinfo=None)
    except ValueError:
        return None


def _ultimas_atividades():
    """v113: {medico_id: {'compra': datetime|None, 'reserva': datetime|None}} -- última compra de horas/créditos e última
    reserva (não cancelada) de cada cliente. Cada fonte é lida à parte e, se a tabela não existir, é ignorada."""
    fontes = [
        ('compra', 'pagamentos_pix', 'medico_id,criado_em,pago_em', lambda q: q.eq('status', 'pago')),
        ('compra', 'horas_transacoes', 'medico_id,criado_em', lambda q: q.eq('tipo', 'credito')),
        ('compra', 'creditos_transacoes', 'medico_id,criado_em', lambda q: q.eq('tipo', 'compra')),
        ('reserva', 'reservas', 'medico_id,criado_em', lambda q: q.neq('status', 'cancelada')),
    ]
    res = {}
    for chave, tabela, cols, filtro in fontes:
        try:
            linhas = filtro(db.get_client().table(tabela).select(cols)).execute().data or []
        except Exception as e:
            print(f'[ultimas_atividades] {tabela} ignorada: {e}')
            continue
        for l in linhas:
            d = _como_data(l.get('pago_em')) or _como_data(l.get('criado_em'))
            if not d or not l.get('medico_id'):
                continue
            atual = res.setdefault(l['medico_id'], {}).get(chave)
            if atual is None or d > atual:
                res[l['medico_id']][chave] = d
    return res


@admin_bp.route('/clientes')
@_admin
def clientes():
    """Lista de médicos cadastrados pra uso administrativo -- pedido do
    Paulo em 10/09/2026, junto com o botão "Alterar saldo" (ver rota
    abaixo) pra creditar/debitar saldo manualmente sem precisar mexer
    direto no banco (ex: crédito de teste, cortesia, correção de erro).
    """
    busca = (request.args.get('busca') or '').strip().lower()
    lista = db.get_client().table('medicos').select('*').order('nome').execute().data
    if busca:
        # v115: busca sem acento e sem diferenciar maiúsculas ("camara" acha "Câmara"); telefone só pelos dígitos
        import unicodedata

        def _sem_acento(t):
            return ''.join(c for c in unicodedata.normalize('NFD', (t or '').lower()) if unicodedata.category(c) != 'Mn')
        b = _sem_acento(busca)
        b_dig = ''.join(c for c in b if c.isdigit())
        lista = [
            m for m in lista
            if b in _sem_acento(m.get('nome'))
            or b in _sem_acento(m.get('email'))
            or b in (m.get('telefone') or '')
            or (b_dig and b_dig in ''.join(c for c in (m.get('telefone') or '') if c.isdigit()))
        ]
    # Saldo de horas de cada um, pra mostrar na lista.
    #
    # ⚠️ Corrigido em 11/09/2026 (a tela estava demorando muito pra abrir
    # depois da migração dos ~130 médicos horistas do Life Max): antes,
    # esse loop chamava creditos_db.saldo_em_horas_medico(m['id']) PRA CADA MÉDICO -- e
    # saldo_em_horas_medico, por baixo dos panos, ainda rebuscava a lista
    # de pacotes de hora (listar_pacotes_horas()) do zero a cada chamada.
    # Isso dava 3 consultas SEPARADAS ao banco por médico (~390 no total
    # com 130 médicos) só pra abrir essa tela -- e o "*" do select acima
    # já tinha trazido saldo_creditos de todo mundo de uma vez!
    # Agora: busca os pacotes de hora UMA única vez (fora do loop) e
    # calcula o saldo em horas direto dos dados que já vieram no
    # select("*"), sem nenhuma consulta extra por médico.
    pacotes_horas = creditos_db.listar_pacotes_horas()
    # v132: o botão "Dora ON/OFF" mostra, no balãozinho, o que ainda impede a Dora de agendar para o médico.
    from app.services import dora_assinatura_service as _ass
    for _m in lista:
        if _m.get('dora_liberada'):
            _f = []
            if not _m.get('dora_contrato_aceito_em'):
                _f.append('o médico ainda não aceitou o termo da Dora (Meus dados)')
            if not _m.get('dora_ativa'):
                _f.append('o médico não marcou "permitir que a Dora agende" em Meus dados')
            _m['dora_falta'] = '; '.join(_f)
    # v119: filtros combináveis -- aguardando liberação / sem comprar há N dias / sem reservar há N dias / com ou sem saldo.
    # Os dias são digitados pelo admin (v113 tinha só 30 fixo). Quem nunca comprou/reservou conta desde o cadastro.
    from datetime import datetime, timedelta
    filtro = 'pendentes' if (request.args.get('filtro') or '').strip() == 'pendentes' else ''

    def _dias(nome, antigo=None):
        v = (request.args.get(nome) or '').strip()
        if not v and antigo and (request.args.get('filtro') or '') == antigo:
            return 30  # links antigos (v113)
        return int(v) if v.isdigit() and 0 < int(v) <= 3650 else None
    sem_compra = _dias('sem_compra', 'sem_compra_30')
    sem_reserva = _dias('sem_reserva', 'sem_reserva_30')
    novos = _dias('novos')
    saldo = (request.args.get('saldo') or '').strip()
    saldo = saldo if saldo in ('com', 'sem') else ''
    dora = (request.args.get('dora') or '').strip().lower()   # v143: filtro "Dora ON" / "Dora OFF" (o mesmo botão da lista)
    dora = dora if dora in ('on', 'off') else ''
    mkt = 'bloqueados' if (request.args.get('marketing') or '').strip() == 'bloqueados' else ''   # v147
    atividades = _ultimas_atividades()
    agora = datetime.utcnow()
    for m in lista:
        a = atividades.get(m['id'], {})
        m['ultima_compra'], m['ultima_reserva'] = a.get('compra'), a.get('reserva')
        m['saldo_horas'] = creditos_db.estimar_horas_compraveis(m.get('saldo_creditos') or 0, pacotes_horas)

    def _parado(m, chave, dias):
        # quem nunca teve a atividade conta desde o cadastro (cliente novo de poucos dias não entra)
        ref = m.get(chave) or _como_data(m.get('criado_em'))
        return bool(m.get('ativo')) and ref is not None and ref < agora - timedelta(days=dias)
    if filtro == 'pendentes':
        lista = [m for m in lista if m.get('ativo') and not m.get('autorizado')]
    if novos:  # v121: entraram no sistema nos últimos N dias
        lista = [m for m in lista if m.get('ativo') and (_como_data(m.get('criado_em')) or datetime.min) >= agora - timedelta(days=novos)]
    if sem_compra:
        lista = [m for m in lista if _parado(m, 'ultima_compra', sem_compra)]
    if sem_reserva:
        lista = [m for m in lista if _parado(m, 'ultima_reserva', sem_reserva)]
    if saldo == 'com':
        lista = [m for m in lista if (m.get('saldo_horas') or 0) > 0]
    elif saldo == 'sem':
        lista = [m for m in lista if not (m.get('saldo_horas') or 0) > 0]
    if mkt:
        lista = [m for m in lista if m.get('nao_receber_marketing')]
    if dora == 'on':
        lista = [m for m in lista if m.get('dora_liberada')]
    elif dora == 'off':
        lista = [m for m in lista if not m.get('dora_liberada')]
    for m in lista:
        db.ajustar_contrato_sandbox(m)
    filtros_ativos = {'filtro': filtro, 'sem_compra': sem_compra, 'sem_reserva': sem_reserva, 'saldo': saldo, 'novos': novos, 'dora': dora, 'marketing': mkt}
    from urllib.parse import urlencode
    volta = urlencode({k: v for k, v in {**filtros_ativos, 'busca': busca}.items() if v})
    if (request.args.get('exportar') or '') == '1':
        return _exportar_clientes_xlsx(lista, pacotes_horas)
    from app.services import documentos_medico_service as docs_medico
    from app.services import autentique_service
    from app.config import Config
    try:
        from app.services import autentique_service as _aut
        vagas = {'usadas': _aut.vagas_usadas_no_mes(), 'limite': Config.AUTENTIQUE_LIMITE_MES}
    except Exception as e:
        print(f'[clientes] vagas do mês indisponíveis: {e}')
        vagas = None
    return render_template('admin_clientes.html', medicos=lista, busca=request.args.get('busca') or '', vagas=vagas,
                           filtro=filtro, f=filtros_ativos, volta=volta,
                           docs=docs_medico.info_de_todos(),
                           autentique_teste=autentique_service.configurado() and Config.AUTENTIQUE_SANDBOX)


def _exportar_clientes_xlsx(lista, pacotes_horas):
    """v157: planilha Excel da lista de Clientes (respeita busca e filtros da tela) com o saldo de horas de cada um.
    Saldo em horas = o mesmo cálculo de Admin > Horas > "Horas na praça" (saldo em R$ / preço da hora avulsa, sem teto)."""
    import io
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
    except ImportError:
        flash('A exportação para Excel ainda está sendo instalada no servidor. Tente de novo em alguns minutos.', 'erro')
        return redirect(url_for('admin.clientes'))
    preco = creditos_db.preco_hora_avulsa(pacotes_horas)

    def _txt(v):
        v = '' if v is None else str(v)
        return "'" + v if v[:1] in ('=', '+', '-', '@') else v   # evita fórmula vinda de texto digitado

    def _data(v):
        d = _como_data(v) if v else None
        return d.strftime('%d/%m/%Y') if d else ''

    wb = Workbook()
    ws = wb.active
    ws.title = 'Clientes'
    cab = ['Nome', 'E-mail', 'Telefone', 'Especialidade', 'Saldo (R$)', 'Saldo em horas (inteiras)', 'Saldo em horas (exato)',
           'Acesso', 'Ativo', 'Dora', 'Última compra', 'Última reserva', 'Cadastro em']
    ws.append(cab)
    for c in ws[1]:
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='0EA5A0')
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    total_reais = 0.0
    total_horas = 0
    for m in sorted(lista, key=lambda x: (x.get('nome') or '').lower()):
        reais = float(m.get('saldo_creditos') or 0)
        horas_int = int(reais // preco) if preco > 0 else 0
        horas_exatas = round(reais / preco, 2) if preco > 0 else 0
        total_reais += reais
        total_horas += horas_int
        ws.append([_txt(m.get('nome')), _txt(m.get('email')), _txt(m.get('telefone')), _txt(m.get('especialidade')),
                   reais, horas_int, horas_exatas,
                   'Liberado' if m.get('autorizado') else 'Aguardando liberação',
                   'Sim' if m.get('ativo') else 'Não',
                   'ON' if m.get('dora_liberada') else 'OFF',
                   _data(m.get('ultima_compra')), _data(m.get('ultima_reserva')), _data(m.get('criado_em'))])
    n = ws.max_row
    ws.append(['TOTAL (%d clientes)' % (n - 1), '', '', '', round(total_reais, 2), total_horas, round(total_reais / preco, 2) if preco > 0 else 0])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for linha in ws.iter_rows(min_row=2, min_col=5, max_col=5):
        for c in linha:
            c.number_format = 'R$ #,##0.00'
    for letra, largura in zip('ABCDEFGHIJKLM', (34, 32, 18, 24, 14, 16, 16, 20, 8, 8, 14, 14, 14)):
        ws.column_dimensions[letra].width = largura
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = f"A1:M{n}"
    buf = io.BytesIO()
    wb.save(buf)
    nome = 'clientes_saldo_horas_%s.xlsx' % (datetime.utcnow() - timedelta(hours=3)).strftime('%Y-%m-%d')
    return Response(buf.getvalue(), mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition': f'attachment; filename={nome}'})


@admin_bp.route('/dora-diagnostico')
@_admin_total
def dora_diagnostico():
    """v134: por que a Dora não acha um médico pelo nome? Mostra cada condição, a configuração e as últimas chamadas da Dora."""
    from flask import render_template_string
    from app.services import agenda_horista_service as ag, dora_assinatura_service as ass
    from app.routes import api_dora
    nome = (request.args.get('nome') or '').strip()
    achados = ag.diagnostico_nome(nome) if nome else []
    return render_template_string(_DIAG_HTML, nome=nome, achados=achados, versao=Config.VERSAO_SISTEMA,
                                  chave_ok=bool(Config.DORA_API_KEY), chamadas=list(reversed(api_dora._ULTIMAS_CHAMADAS)))


_DIAG_HTML = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Diagnóstico da Dora</title><style>body{font-family:Arial;max-width:820px;margin:20px auto;padding:0 14px;color:#102A43}
.ok{color:#0B7B45;font-weight:700}.no{color:#C62828;font-weight:700}.box{border:1px solid #d5e0e6;border-radius:10px;padding:12px 14px;margin:12px 0}
input{padding:9px;font-size:15px;width:60%}button{padding:9px 14px;font-size:15px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border-bottom:1px solid #e3ebef;padding:5px;text-align:left}</style></head><body>
<p><a href="/admin/clientes">← Clientes</a></p><h2>Diagnóstico da Dora (horistas)</h2>
<div class="box"><strong>Sistema:</strong> {{ versao }} · <strong>Chave da API (DORA_API_KEY) configurada aqui:</strong>
{% if chave_ok %}<span class="ok">sim</span>{% else %}<span class="no">NÃO — a Dora recebe erro 401 em tudo. Configure DORA_API_KEY no Render deste sistema.</span>{% endif %}</div>
<form method="get"><input name="nome" value="{{ nome }}" placeholder="Nome do médico (ex.: Paulo)"> <button>Verificar</button></form>
{% for a in achados %}<div class="box"><strong>{{ a.nome }}</strong> — {% if a.acha %}<span class="ok">a Dora ACHA este médico pelo nome</span>{% else %}<span class="no">a Dora NÃO acha</span>{% endif %}
<ul>{% for rot, v in a.checks %}<li>{{ '✅' if v else '❌' }} {{ rot }}</li>{% endfor %}</ul>{% if a.aviso_horarios %}<div style="font-size:13px;color:#7A4B00">{{ a.aviso_horarios }}</div>{% endif %}</div>
{% else %}{% if nome %}<div class="box no">Nenhum médico com esse nome neste sistema.</div>{% endif %}{% endfor %}
<h3>Últimas chamadas da Dora a este sistema</h3>
{% if chamadas %}<table><tr><th>Quando (BRT)</th><th>Rota</th><th>Resposta</th><th>Chave enviada</th></tr>
{% for c in chamadas %}<tr><td>{{ c.quando }}</td><td>{{ c.rota }}</td><td class="{{ 'ok' if c.status < 400 else 'no' }}">{{ c.status }}</td><td>{{ 'sim' if c.chave_enviada else 'NÃO' }}</td></tr>{% endfor %}</table>
<p style="font-size:12px">200 = ok · 401 = chave errada/ausente · 404 = médico sem agenda · 500 = erro no sistema. (A lista zera quando o Render reinicia.)</p>
{% else %}<p class="no">Nenhuma chamada da Dora chegou aqui desde que o sistema ligou. Se a Dora já tentou buscar, o problema está <strong>no sistema da Dora</strong> (variável HORISTAS_API_KEY, texto do prompt salvo em Admin → WhatsApp, ou a versão 1.90.1 não publicada).</p>{% endif %}
</body></html>"""


@admin_bp.route('/clientes/<medico_id>/marketing', methods=['POST'])
@_admin
def marketing_cliente(medico_id):
    """v147: o admin marca/desmarca "não quer receber marketing" (ex.: o cliente respondeu NÃO QUERO RECEBER ao e-mail)."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    bloquear = request.form.get('bloquear') == '1'
    try:
        mk.definir(medico_id, bloquear, origem='marcado pelo admin')
        flash(f'{medico["nome"]}: ' + ('não receberá mais mensagens de marketing.' if bloquear else 'voltou a poder receber mensagens de marketing.'), 'ok')
    except mk.DescadastroErro as e:
        flash(str(e), 'erro')
    return redirect(_voltar_clientes())


@admin_bp.route('/clientes/<medico_id>/autorizacao', methods=['POST'])
@_admin
def autorizacao_cliente(medico_id):
    """Liga/desliga o toggle "Usuário autorizado no sistema" -- pedido do
    Paulo em 10/09/2026 (print da tela do sistema maior original). Quem se
    autocadastra pelo site (/primeiro-acesso) nasce NÃO autorizado e o
    nome aparece em vermelho na lista de Clientes até o admin clicar em
    "Liberar acesso" aqui; enquanto não liberado, o médico consegue logar
    e comprar horas normalmente mas fica bloqueado de RESERVAR consultório
    (ver reserva_service.NaoAutorizadoError)."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    novo_valor = request.form.get('autorizado') == '1'
    db.definir_autorizacao_medico(medico_id, novo_valor)
    if novo_valor:
        # v112: se o admin libera mesmo sem contrato assinado, o contrato deixa de ser exigido (ele reserva normalmente)
        if medico.get('exige_contrato') and not medico.get('contrato_assinado_em'):
            try:
                db.get_client().table('medicos').update({'exige_contrato': False}).eq('id', medico_id).execute()
            except Exception as e:
                print(f'[autorizacao] não consegui dispensar o contrato: {e}')
        flash(f'Acesso de {medico["nome"]} liberado -- já pode reservar consultório.', 'ok')
        # Item 3 (pedido do Paulo em 11/09/2026): avisa o médico por
        # e-mail que ele já está apto a usar o sistema/comprar horas --
        # só quando ele TEM e-mail cadastrado; sem SMTP configurado só
        # não manda (padrão de sempre).
        if medico.get('email'):
            from app.services import email_service
            email_service.notificar_acesso_liberado(medico['nome'], medico['email'])
    else:
        flash(f'Acesso de {medico["nome"]} bloqueado -- não vai conseguir reservar consultório até ser liberado de novo.', 'ok')
    return redirect(_voltar_clientes())


@admin_bp.route('/clientes/<medico_id>/enviar-link', methods=['POST'])
@_admin
def enviar_link_cliente(medico_id):
    """Manda por e-mail um link de primeiro acesso pra um médico JÁ
    CADASTRADO -- pedido do Paulo em 11/09/2026, pra reaproveitar clientes
    importados do sistema antigo (Life Max): em vez de pedir pra cada um
    se cadastrar do zero (nome, telefone etc., que já temos), o admin só
    confere/digita o e-mail aqui e manda o link. O médico clica, cria uma
    senha (única etapa que falta) e já entra direto no painel dele --
    ver auth.redefinir_senha, que agora loga automaticamente quando o
    token é desse tipo (contexto='primeiro_acesso').

    Exige que EMAIL_FROM/SMTP_* estejam configurados (ver .env.example,
    seção "Email") -- sem isso, `email_service.enviar_email` levanta erro
    e a página mostra a mensagem pro admin, sem quebrar o resto da tela."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))

    email = (request.form.get('email') or '').strip()
    try:
        resultado = rec_senha.enviar_link_primeiro_acesso(medico_id, email)
    except ValueError as e:
        flash(str(e), 'erro')
        return redirect(_voltar_clientes())
    except Exception as e:
        flash(
            f'Não consegui enviar o e-mail agora (erro técnico: {type(e).__name__}). '
            'Confira se o envio de e-mail (SMTP_*/EMAIL_FROM) está configurado no sistema.',
            'erro',
        )
        return redirect(_voltar_clientes())

    if resultado['enviado']:
        flash(f'Link de acesso enviado para {email} ({medico["nome"]}) -- o link não expira.', 'ok')
    else:
        # O token já foi criado e o link é válido -- só o envio automático
        # por e-mail falhou (SMTP ainda não configurado). Mostra o link pra
        # o admin poder mandar na mão (WhatsApp, etc.) enquanto isso.
        flash(
            'O envio automático de e-mail ainda não está configurado neste sistema '
            '(SMTP_HOST/SMTP_USER/SMTP_PASSWORD/EMAIL_FROM em .env -- veja .env.example, seção "Email"). '
            f'O link já foi gerado mesmo assim (não expira), copie e mande na mão: {resultado["link"]}',
            'erro',
        )
    return redirect(_voltar_clientes())


@admin_bp.route('/clientes/<medico_id>/ajustar-saldo', methods=['POST'])
@_admin_total
def ajustar_saldo_cliente(medico_id):
    """Credita (valor positivo) ou debita (valor negativo) saldo de um
    médico direto pelo painel admin -- vira uma
    transação tipo 'ajuste' em creditos_transacoes, igual qualquer outro
    lançamento (fica no histórico do médico, não é uma mudança
    "invisível" direto no banco).

    Pedido do Paulo em 10/09/2026: a carteira de Salas/Horas é sempre
    medida em HORAS (não em dinheiro) em qualquer lugar do sistema, então
    esse ajuste também é feito em horas quando a carteira é 'salas' -- o
    admin digita "15" (horas), e aqui a gente converte pro valor em R$
    equivalente (preço da hora avulsa) só pra manter o mesmo mecanismo
    interno de saldo que o resto do sistema usa.

    ⚠️ Em 11/09/2026 o botão "Alterar saldo" saiu da lista de clientes e
    foi pra dentro da tela "Visualizar" de cada cliente (pedido do Paulo)
    -- por isso todo redirect aqui agora volta pra
    admin.visualizar_cliente (não mais admin.clientes)."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))

    try:
        quantidade = float((request.form.get('quantidade') or '0').replace(',', '.'))
    except ValueError:
        flash('Quantidade inválida -- use só números (horas, ex: 15 ou -5).', 'erro')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))

    if quantidade == 0:
        flash('Informe uma quantidade diferente de zero (positivo credita, negativo debita).', 'erro')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))

    descricao = (request.form.get('descricao') or '').strip() or 'Ajuste manual pelo admin'

    horas = round(quantidade)  # carteira de horas trabalha sempre em números inteiros de hora
    if horas == 0:
        flash('Informe uma quantidade de horas diferente de zero.', 'erro')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))
    valor = round(horas * creditos_db.preco_hora_avulsa(), 2)
    quantidade_horas_param = abs(horas)

    try:
        creditos_db.registrar_transacao(
            medico_id, tipo='ajuste', valor=valor, descricao=descricao, carteira='salas',
            quantidade_horas=quantidade_horas_param, criado_por=_nome_usuario_admin_logado(),
        )
    except Exception as e:
        flash(f'Não foi possível ajustar o saldo: {e}', 'erro')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))

    acao = 'creditado' if quantidade > 0 else 'debitado'
    flash(f'Saldo de Salas/Horas de {medico["nome"]} {acao} em {abs(horas)}h.', 'ok')
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/api/clientes/enviar-email-lote', methods=['POST'])
@_admin
def api_clientes_enviar_email_lote():
    """Pedido do Paulo em 23/09/2026 (item 2) e 28/10/2026: botão "Configurar
    e-mail" (topo da lista e em cada linha) -- o admin seleciona uma lista de médicos (checkbox na tela
    de Clientes), escreve uma mensagem e, opcionalmente, anexa uma
    imagem promocional (mostrada embutida no corpo do e-mail, não como
    anexo pra baixar), e manda um e-mail PRA CADA médico selecionado que
    tenha e-mail cadastrado.

    Manda um e-mail por vez (em vez de um e-mail só com todo mundo no
    "Para:") de propósito -- pra não expor o e-mail de um cliente pros
    outros (LGPD, ver contrato_service cláusula 7ª)."""
    from app.services import email_service

    medico_ids = request.form.getlist('medico_ids')
    assunto = (request.form.get('assunto') or '').strip() or 'Aviso Lifemax'
    mensagem = (request.form.get('mensagem') or '').strip()
    arquivos = [a for a in request.files.getlist('imagens') if a and a.filename]
    legado = request.files.get('imagem')  # compatibilidade com o formulário antigo
    if legado and legado.filename:
        arquivos.append(legado)

    if not medico_ids:
        return {'erro': 'Selecione pelo menos um cliente.'}, 400
    if not mensagem:
        return {'erro': 'Escreva uma mensagem.'}, 400

    if len(arquivos) > 5:
        return {'erro': 'Anexe no máximo 5 fotos.'}, 400
    fotos = []  # [(cid, bytes, mimetype)]
    for i, arquivo in enumerate(arquivos):
        if not (arquivo.mimetype or '').startswith('image/'):
            return {'erro': 'Os arquivos anexados precisam ser imagens.'}, 400
        dados = arquivo.read()
        if len(dados) > 5 * 1024 * 1024:
            return {'erro': f'A foto "{arquivo.filename}" passa de 5 MB.'}, 400
        fotos.append((f"promo{i}", dados, arquivo.mimetype))

    # Corpo do e-mail: a mensagem digitada pelo admin (uma linha por
    # parágrafo) + a imagem embutida no topo, se tiver.
    from app.services.email_service import _esc
    paragrafos = "".join(f"<p>{_esc(linha)}</p>" for linha in mensagem.splitlines() if linha.strip())
    corpo_imagem = "".join(
        f'<p><img src="cid:{cid}" style="max-width:100%; border-radius:8px;"></p>' for cid, _, _ in fotos)
    corpo_html = f"""
    <div style="font-family:Arial,sans-serif; color:#102A43; max-width:560px;">
      {corpo_imagem}
      {paragrafos}
      <p style="margin-top:24px; color:#62788A; font-size:12px;">Lifemax Coworking</p>
    </div>
    """

    enviados = []
    sem_email = []
    falhas = []
    for medico_id in medico_ids:
        medico = db.get_medico_by_id(medico_id)
        if not medico:
            continue
        if not medico.get('email'):
            sem_email.append(medico['nome'])
            continue
        imagens_inline = fotos or None
        try:
            ok = email_service.enviar_email([medico['email']], assunto, corpo_html, imagens_inline=imagens_inline)
        except Exception:
            ok = False
        if ok:
            enviados.append(medico['nome'])
        else:
            falhas.append(medico['nome'])

    return {'enviados': enviados, 'sem_email': sem_email, 'falhas': falhas}


@admin_bp.route('/api/clientes/enviar-link-lote', methods=['POST'])
@_admin
def api_clientes_enviar_link_lote():
    """Pedido do Paulo em 23/09/2026 (item 3): botão "Enviar link de
    acesso" em lote -- mesma coisa que o "Enviar link por e-mail" que já
    existia por cliente (ver enviar_link_cliente acima e
    rec_senha.enviar_link_primeiro_acesso), só que aplicado de uma vez
    pra uma lista de médicos selecionados. Só manda pra quem já tem
    e-mail cadastrado (sem um campo novo pra digitar e-mail um por um,
    já que é uma ação em massa)."""
    medico_ids = request.form.getlist('medico_ids')
    if not medico_ids:
        return {'erro': 'Selecione pelo menos um cliente.'}, 400

    enviados = []
    sem_email = []
    falhas = []
    for medico_id in medico_ids:
        medico = db.get_medico_by_id(medico_id)
        if not medico:
            continue
        if not medico.get('email'):
            sem_email.append(medico['nome'])
            continue
        try:
            resultado = rec_senha.enviar_link_primeiro_acesso(medico_id, medico['email'])
        except Exception:
            falhas.append(medico['nome'])
            continue
        if resultado['enviado']:
            enviados.append(medico['nome'])
        else:
            falhas.append(medico['nome'])

    return {'enviados': enviados, 'sem_email': sem_email, 'falhas': falhas}


@admin_bp.route('/clientes/novo', methods=['GET', 'POST'])
@_admin
def novo_cliente():
    """"Inserir novo" -- pedido do Paulo em 11/09/2026: cadastra um cliente
    (médico) manualmente pelo admin, com os mesmos campos padrão que o
    sistema já usa em qualquer outro cadastro de médico (ver
    supabase_client.criar_medico)."""
    if request.method == 'POST':
        nome = (request.form.get('nome') or '').strip()
        telefone = (request.form.get('telefone') or '').strip()
        if not nome or not telefone:
            flash('Nome e telefone são obrigatórios.', 'erro')
            return redirect(url_for('admin.novo_cliente'))
        if db.get_medico_by_telefone(telefone) is not None:
            flash('Já existe um cliente cadastrado com esse telefone.', 'erro')
            return redirect(url_for('admin.novo_cliente'))

        convenios = [c.strip() for c in (request.form.get('convenios') or '').split(',') if c.strip()]
        medico = db.criar_medico(
            nome=nome,
            telefone=telefone,
            especialidade=(request.form.get('especialidade') or '').strip(),
            # Pedido do Paulo em 30/09/2026: todo médico cadastrado é
            # "avulso" -- não existe mais escolha de tipo de vínculo no
            # formulário (a tela "Agenda Horistas" e a Agenda Fixos foram
            # removidas do sistema).
            tipo_vinculo='avulso',
            email=(request.form.get('email') or '').strip(),
            crm=(request.form.get('crm') or '').strip(),
            cpf_cnpj=(request.form.get('cpf_cnpj') or '').strip(),
            endereco_cep=(request.form.get('endereco_cep') or '').strip(),
            endereco_rua=(request.form.get('endereco_rua') or '').strip(),
            endereco_numero=(request.form.get('endereco_numero') or '').strip(),
            endereco_complemento=(request.form.get('endereco_complemento') or '').strip(),
            endereco_bairro=(request.form.get('endereco_bairro') or '').strip(),
            endereco_cidade=(request.form.get('endereco_cidade') or '').strip(),
            endereco_estado=(request.form.get('endereco_estado') or '').strip()[:2].upper(),
            convenios=convenios,
            autorizado=True,
        )
        # Cadastrado manualmente pelo admin (mesma lógica de sempre pra
        # importações/cadastros feitos por quem já confere os dados antes
        # -- ver comentário em scripts_migracao/importar_horistas_lifemax.py):
        # já nasce com termo aceito, não precisa passar pela tela de termo.
        db.get_client().table('medicos').update({'termo_aceito': True}).eq('id', medico['id']).execute()

        # Item 1 (pedido do Paulo em 11/09/2026): se já nasceu com
        # e-mail, manda o link de confirmação -- a ⭐ aparece do lado do
        # e-mail na lista de Clientes assim que ele confirmar.
        if medico.get('email'):
            rec_senha.enviar_confirmacao_email(medico['id'], medico['email'])

        flash(f'Cliente "{nome}" cadastrado com sucesso.', 'ok')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico['id']))

    return render_template('admin_cliente_form.html', medico=None, modo='novo')


@admin_bp.route('/clientes/<medico_id>/dora-termo', methods=['GET'])
@_admin
def dora_termo_cliente(medico_id):
    """v139: o termo da Dora que o médico aceitou (texto, data/hora, IP e aparelho do aceite)."""
    from flask import abort
    from app.services import dora_contrato_service as ct
    medico = db.get_medico_by_id(medico_id)
    c = ct.contrato_aceito(medico_id) if medico else None
    if not c:
        abort(404)
    b = ct.para_brt(c.get('aceito_em'))
    return render_template('dora_termo.html', blocos=ct.blocos(c['texto']), aceito_em=ct._fmt_data_hora(b) if b else '', versao=c.get('versao'),
                           voltar=url_for('admin.visualizar_cliente', medico_id=medico_id),
                           titulo_extra=f" · IP {c.get('aceito_ip') or '—'} · {(c.get('aceito_agente') or '')[:80]}")


@admin_bp.route('/clientes/<medico_id>', methods=['GET'])
@_admin
def visualizar_cliente(medico_id):
    """Tela "Visualizar" de um cliente -- pedido do Paulo em 11/09/2026:
    mostra todos os dados cadastrados (telefone, e-mail etc.) numa tela
    separada, com os botões "Editar dados" e "Alterar saldo" (esse último
    tirado da lista de clientes e trazido pra cá) e o histórico de
    transações + saldo de horas (mesma listagem/formatação usada no
    "Histórico" do painel do próprio médico -- ver
    creditos_service.listar_transacoes_medico)."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    medico['saldo_horas'] = creditos_db.saldo_em_horas_medico(medico_id)
    transacoes = creditos_db.listar_transacoes_medico(medico_id, limite=200)
    from app.services import documentos_medico_service as docs_medico
    from app.config import Config
    return render_template('admin_cliente_visualizar.html', medico=medico, transacoes=transacoes,
                           documento=docs_medico.obter_info(medico_id), autentique_modo_teste=Config.AUTENTIQUE_SANDBOX)


@admin_bp.route('/clientes/<medico_id>/historico', methods=['GET'])
@_admin
def historico_cliente(medico_id):
    """Botão "Histórico" na lista de Clientes (pedido do Paulo em 30/10/2026):
    TODAS as operações do médico até hoje -- compras, agendamentos,
    cancelamentos, reembolsos e acréscimos/subtrações feitas pelo admin.
    Usa o mesmo extrato do Relatório > Transações (relatorios_service.
    listar_transacoes), só que travado no médico e sem limite de período."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    ordenar = 'asc' if request.args.get('ordem') == 'asc' else 'desc'
    linhas = relatorios_service.historico_medico(medico_id, ordenar)
    resumo = {}
    for l in linhas:
        resumo[l['tipo']] = resumo.get(l['tipo'], 0) + 1
    medico['saldo_horas'] = creditos_db.saldo_em_horas_medico(medico_id)
    return render_template('admin_cliente_historico.html', medico=medico, linhas=linhas,
                           resumo=resumo, ordem=ordenar)


@admin_bp.route('/clientes/<medico_id>/contrato/verificar', methods=['POST'])
@_admin
def verificar_contrato_cliente(medico_id):
    """v101: confere na Autentique se o médico já assinou o contrato digital."""
    from app.services import autentique_service
    try:
        r = autentique_service.atualizar_status(medico_id)
        flash('Contrato assinado pelo médico.' if r['assinado'] else
              ('O médico RECUSOU o contrato.' if r['recusado'] else 'Ainda não assinou.'), 'ok' if r['assinado'] else 'erro')
    except autentique_service.AutentiqueErro as e:
        flash(str(e), 'erro')
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/clientes/<medico_id>/contrato/reenviar', methods=['POST'])
@_admin
def reenviar_contrato_cliente(medico_id):
    """v108: reenvia o e-mail "Assinar contrato" ao médico (quantas vezes for preciso)."""
    from app.services import autentique_service
    try:
        r = autentique_service.reenviar_contrato(medico_id)
        if r['enviado_sistema'] or r['enviado_autentique']:
            flash(f"E-mail \"Assinar contrato\" enviado para {r['email']}.", 'ok')
        else:
            flash(('O envio de e-mails do sistema (SMTP) NÃO está configurado no Render' if not r.get('smtp_configurado') else 'Não consegui enviar o e-mail agora (' + (r.get('erro_autentique') or 'erro no envio') + ')') + '. Link de assinatura para passar ao médico: ' + (r['link'] or '—'), 'erro')
    except (ValueError, autentique_service.AutentiqueErro) as e:
        flash(str(e), 'erro')
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/clientes/<medico_id>/contrato/novo', methods=['POST'])
@_admin
def novo_contrato_cliente(medico_id):
    """v109: descarta o documento atual (ex.: criado em modo teste) e gera um contrato NOVO para o médico assinar."""
    from app.services import autentique_service
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cadastro não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    if medico.get('contrato_assinado_em'):
        flash('Este médico já assinou o contrato. Não é preciso gerar outro.', 'erro')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))
    db.get_client().table('medicos').update({'contrato_autentique_id': None, 'contrato_link': None, 'contrato_enviado_em': None}).eq('id', medico_id).execute()
    try:
        r = autentique_service.enviar_contrato(medico_id)
        flash(f"Novo contrato gerado e enviado para {medico.get('email')}." + (' (MODO TESTE: sem valor jurídico)' if autentique_service.modo_teste() else ''), 'ok')
    except (ValueError, autentique_service.AutentiqueErro) as e:
        flash(str(e), 'erro')
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/especialidades')
@_admin
def especialidades():
    """v118: quantos médicos há em cada especialidade e o total de homens e mulheres."""
    from app.services import especialidades_service as esp
    medicos = db.listar_medicos_ativos()
    return render_template('admin_especialidades.html', r=esp.resumo(medicos))


@admin_bp.route('/clientes/<medico_id>/genero', methods=['POST'])
@_admin
def definir_genero_cliente(medico_id):
    """v118: corrige o gênero (M/F) de um médico no quadro de especialidades; vazio = voltar a deduzir pelo nome."""
    valor = (request.form.get('genero') or '').strip().upper()
    if valor not in ('M', 'F', ''):
        flash('Valor de gênero inválido.', 'erro')
        return redirect(url_for('admin.especialidades'))
    try:
        db.get_client().table('medicos').update({'genero': valor or None}).eq('id', medico_id).execute()
        flash('Gênero atualizado.', 'ok')
    except Exception as e:
        if getattr(e, 'pgcode', None) == '42703':
            flash('Para corrigir o gênero, rode no Neon o arquivo migration_genero_medico.sql (uma vez).', 'erro')
        else:
            raise
    return redirect(url_for('admin.especialidades') + '#m' + medico_id)


# ---------- v121: aba "Mensagens" (e-mail do sistema para os clientes) ----------
_GRUPOS_MENSAGEM = [
    ('todos', 'Todos os clientes ativos'),
    ('com_saldo', 'Clientes com saldo de horas'),
    ('sem_saldo', 'Clientes sem saldo de horas'),
    ('pendentes', 'Aguardando liberação de acesso'),
    ('novos', 'Entraram nos últimos N dias'),
    ('sem_compra', 'Sem comprar há N dias'),
    ('sem_reserva', 'Sem reservar há N dias'),
    ('sem_ambos', 'Sem comprar E sem reservar há N dias'),
    ('manual', 'Escolher clientes manualmente'),
]


def _clientes_para_mensagem(grupo: str, dias: int | None = None, ids: list[str] | None = None) -> list[dict]:
    """v121: médicos ativos que se encaixam no grupo escolhido em Admin > Mensagens (mesmas regras dos filtros da lista)."""
    from datetime import datetime, timedelta
    lista = [m for m in db.get_client().table('medicos').select('*').order('nome').execute().data if m.get('ativo')]
    agora = datetime.utcnow()
    if grupo == 'manual':
        escolhidos = set(ids or [])
        return [m for m in lista if m['id'] in escolhidos]
    if grupo == 'pendentes':
        return [m for m in lista if not m.get('autorizado')]
    if grupo in ('com_saldo', 'sem_saldo'):
        pacotes = creditos_db.listar_pacotes_horas()
        com = {m['id'] for m in lista if (creditos_db.estimar_horas_compraveis(m.get('saldo_creditos') or 0, pacotes) or 0) > 0}
        return [m for m in lista if (m['id'] in com) == (grupo == 'com_saldo')]
    if grupo == 'novos':
        corte = agora - timedelta(days=dias or 30)
        return [m for m in lista if (_como_data(m.get('criado_em')) or datetime.min) >= corte]
    if grupo in ('sem_compra', 'sem_reserva', 'sem_ambos'):
        if not dias:
            return []
        chaves = ('compra', 'reserva') if grupo == 'sem_ambos' else (('compra',) if grupo == 'sem_compra' else ('reserva',))
        atividades = _ultimas_atividades()
        corte = agora - timedelta(days=dias)
        saida = []
        for m in lista:
            # v145: "sem_ambos" = parado nas DUAS coisas (nem comprou nem reservou desde o corte; quem nunca fez conta desde o cadastro)
            paradas = [(atividades.get(m['id'], {}).get(ch) or _como_data(m.get('criado_em'))) for ch in chaves]
            if all(ref is not None and ref < corte for ref in paradas):
                saida.append(m)
        return saida
    return lista  # 'todos'


# v145: um médico por vez (a tela mantém a fila enquanto estiver aberta). v150: padrão 80 s = 45 e-mails/hora, abaixo do limite de 50/hora
# do e-mail Titan/HostGator da Lifemax (limite real lido no erro de 03/12/2026: 50 por hora). Dá para mudar no Render com a variável INTERVALO_ENVIO_SEG.
import os as _os
INTERVALO_ENVIO_SEG = max(5, int(_os.getenv('INTERVALO_ENVIO_SEG', '80') or 80))

# v145: modelos de campanha (texto + arte em static/campanhas). Cada linha vira um parágrafo; a saudação
# "Prezado(a) Dr(a). Nome" é colocada pelo sistema.
_MODELOS_CAMPANHA = [
    {'k': '1', 'nome': 'Modelo 1 — Dora + consultórios novos', 'assunto': 'Conheça a Dora, a secretária virtual gratuita, e os novos consultórios da Lifemax',
     'texto': ('Sentimos a sua falta aqui na Lifemax Consultórios e temos duas novidades para você.\n'
               'A primeira é a Dora, a nossa secretária virtual de WhatsApp: ela agenda as consultas dos seus pacientes online, 24 horas por dia, e o serviço é totalmente gratuito. Para começar, basta entrar no seu painel, abrir "Meus dados", aceitar o termo de uso e ligar a Dora. Leva poucos minutos.\n'
               'A segunda: ampliamos a Lifemax com consultórios novos, com mais horários disponíveis para você atender.\n'
               'Será um prazer receber você.')},
    {'k': '2', 'nome': 'Modelo 2 — Consultórios novos + Dora', 'assunto': 'Novos consultórios Lifemax, e a Dora agendando os seus pacientes',
     'texto': ('Temos novidades na Lifemax Consultórios: novos consultórios, com mais horários disponíveis para você atender os seus pacientes. Reserve por hora, direto pelo sistema, no dia e no horário que forem melhores para a sua agenda.\n'
               'E tem mais: a Dora, a nossa secretária virtual de WhatsApp, agenda as consultas dos seus pacientes 24 horas por dia, sem nenhum custo para você.\n'
               'Entre no sistema, confira os horários livres e conheça a Dora em "Meus dados". Estamos à disposição para ajudar.')},
    {'k': '3', 'nome': 'Modelo 3 — Pacientes agendam sozinhos + consultórios novos', 'assunto': 'Seus pacientes agendando sozinhos pelo WhatsApp, e mais consultórios para você',
     'texto': ('Faz um tempo que não nos vemos por aqui, e queremos muito ter você de volta à Lifemax Consultórios.\n'
               'Conheça a Dora, a nossa secretária virtual: os seus pacientes conversam com ela pelo WhatsApp e agendam a consulta sozinhos, a qualquer hora do dia ou da noite, sem nenhum custo para você.\n'
               'Além disso, ampliamos os nossos consultórios e agora há mais horários disponíveis para você atender.\n'
               'Se precisar de qualquer coisa, fale com a Lana, no WhatsApp 31-99004-3853. Esperamos você!')},
]


def _nome_sem_titulo(nome: str) -> str:
    """"Dra. Maria Silva" -> "Maria Silva" (a saudação já leva "Dr(a).")."""
    import re
    return re.sub(r'^\s*(dr\.?|dra\.?|doutor(a)?\.?)\s+', '', (nome or '').strip(), flags=re.I).strip()


from app.services import marketing_service as mk


def _smtp_configurado() -> bool:
    return all([Config.SMTP_HOST, Config.SMTP_USER, Config.SMTP_PASSWORD, Config.EMAIL_FROM])


@admin_bp.route('/mensagens', methods=['GET', 'POST'])
@_admin
def mensagens():
    """v121: aba Mensagens -- escreve um e-mail e envia (um a um) para um grupo de clientes, pelo e-mail da Lifemax."""
    try:
        historico = db.get_client().table('emails_enviados').select('*').order('criado_em', desc=True).limit(40).execute().data
        historico_ok = True
    except Exception as e:
        print(f'[mensagens] histórico indisponível: {e}')
        historico, historico_ok = [], False
    clientes = [{'id': m['id'], 'nome': m.get('nome'), 'email': m.get('email') or '', 'sem_marketing': bool(m.get('nao_receber_marketing'))}
                for m in db.get_client().table('medicos').select('*').order('nome').execute().data if m.get('ativo')]
    # v145: vindo de Clientes ("Enviar mensagem para clientes marcados"), os marcados já entram selecionados em
    # "Escolher clientes manualmente" e o envio sai UM A UM, a cada 15 segundos (sem cópia oculta).
    pre_ids = request.form.getlist('ids')[:2000] if request.method == 'POST' else []
    return render_template('admin_mensagens.html', grupos=_GRUPOS_MENSAGEM, clientes=clientes, historico=historico,
                           historico_ok=historico_ok, smtp_ok=_smtp_configurado(), remetente=Config.EMAIL_FROM,
                           resposta=Config.EMAIL_RESPOSTA, pre_ids=pre_ids, modelos=_MODELOS_CAMPANHA, intervalo=INTERVALO_ENVIO_SEG)


@admin_bp.route('/mensagens/testar-smtp', methods=['POST'])
@_admin
def mensagens_testar_smtp():
    """v124: envia um e-mail de teste e devolve o erro exato (etapa + mensagem) para o admin ver na tela."""
    from app.services import email_service
    destino = (request.form.get('destino') or '').strip()
    if '@' not in destino or ' ' in destino:
        return jsonify({'ok': False, 'etapa': 'endereço', 'erro': 'Digite um e-mail válido para receber o teste.', 'dica': ''}), 400
    r = email_service.testar_smtp(destino)
    r['remetente'] = Config.EMAIL_FROM or ''
    r['servidor'] = f"{Config.SMTP_HOST}:{Config.SMTP_PORT}" if Config.SMTP_HOST else ''
    return jsonify(r)


@admin_bp.route('/mensagens/previa')
@_admin
def mensagens_previa():
    grupo = request.args.get('grupo') or 'todos'
    dias = request.args.get('dias') or ''
    dias = int(dias) if dias.isdigit() and 0 < int(dias) <= 3650 else None
    sel = _clientes_para_mensagem(grupo, dias, request.args.getlist('ids'))
    bloqueados = [m for m in sel if mk.nao_quer(m)]   # v147: pediram para não receber marketing
    com_email = [m for m in sel if (m.get('email') or '').strip() and not mk.nao_quer(m)]
    return jsonify({'total': len(sel), 'com_email': len(com_email), 'bloqueados': [m['nome'] for m in bloqueados][:30], 'n_bloqueados': len(bloqueados), 'sem_email': [m['nome'] for m in sel if not (m.get('email') or '').strip() and not mk.nao_quer(m)][:30],
                    'ids': [m['id'] for m in com_email], 'precisa_dias': grupo in ('sem_compra', 'sem_reserva', 'sem_ambos') and not dias})


def _liberado_em(msg: str) -> str:
    """v150: o servidor diz 'will not be allowed to send emails till [time=2026-12-03 13:15:14 UTC]' -> horário de Brasília."""
    import re
    from datetime import datetime, timedelta
    m = re.search(r'till \[time=(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC\]', msg or '')
    if not m:
        return ''
    try:
        return (datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S') - timedelta(hours=3)).strftime('%d/%m às %H:%M')
    except Exception:
        return ''


@admin_bp.route('/mensagens/enviar', methods=['POST'])
@_admin
def mensagens_enviar():
    """Envia a mensagem para um LOTE pequeno de clientes (a tela manda vários lotes seguidos, para não estourar o tempo
    do servidor). Um e-mail por cliente, para não expor o endereço de um aos outros (LGPD)."""
    from app.services import email_service
    if not _smtp_configurado():
        return jsonify({'erro': 'O envio de e-mails ainda não está configurado no Render (SMTP).'}), 400
    ids = request.form.getlist('ids')[:20]
    assunto = (request.form.get('assunto') or '').strip()
    mensagem = (request.form.get('mensagem') or '').strip()
    if not assunto or not mensagem:
        return jsonify({'erro': 'Preencha o assunto e a mensagem.'}), 400
    foto = request.files.get('imagem')
    imagens = None
    arte = (request.form.get('arte') or '').strip()
    if foto and foto.filename:
        if not (foto.mimetype or '').startswith('image/'):
            return jsonify({'erro': 'O arquivo anexado precisa ser uma imagem.'}), 400
        dados = foto.read()
        if len(dados) > 3 * 1024 * 1024:
            return jsonify({'erro': 'A imagem passa de 3 MB.'}), 400
        imagens = [('msg0', dados, foto.mimetype)]
    elif arte in ('1', '2', '3'):   # v145: arte pronta do modelo de campanha
        import os
        caminho = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static', 'campanhas', f'modelo{arte}.png')
        if os.path.exists(caminho):
            with open(caminho, 'rb') as fh:
                imagens = [('msg0', fh.read(), 'image/png')]
    esc = email_service._esc
    formal = (request.form.get('saudacao') or 'formal') != 'ola'
    descadastro = request.form.get('descadastro', '1') != '0'
    paragrafos = ''.join(f'<p style="margin:0 0 12px">{esc(l)}</p>' for l in mensagem.splitlines() if l.strip())
    img_html = '<p><img src="cid:msg0" style="max-width:100%;border-radius:8px"></p>' if imagens else ''
    enviados, falhas, sem_email, bloqueados = [], [], [], []
    for mid in ids:
        m = db.get_medico_by_id(mid)
        if not m:
            continue
        if mk.nao_quer(m):   # v147: pediu para não receber marketing -> nunca entra nos envios de Mensagens
            bloqueados.append(m['nome'])
            continue
        email = (m.get('email') or '').strip()
        if not email:
            sem_email.append(m['nome'])
            continue
        completo = _nome_sem_titulo(m.get('nome'))
        primeiro = completo.split(' ')[0] if completo else ''
        if formal:   # v145: "Prezado(a) Dr(a). Nome Completo" (neutro, serve para homem e mulher)
            saud = f'Prezado(a) Dr(a). {esc(completo)},' if completo else 'Prezado(a) Doutor(a),'
        else:
            saud = f'Olá{", " + esc(primeiro) if primeiro else ""}!'
        link_desc = mk.gerar_link(m['id']) if descadastro else None
        rodape_desc = (f'<br><span style="color:#8497A3;font-size:12px">Se não quiser mais receber mensagens de divulgação da Lifemax, '
                       f'<a href="{esc(link_desc)}" style="color:#0C8B87">clique aqui</a>.</span>') if descadastro else ''
        corpo = (f'<div style="font-family:Arial,sans-serif;color:#102A43;max-width:560px;font-size:15px;line-height:1.55">'
                 f'<p style="margin:0 0 12px">{saud}</p>{img_html}{paragrafos}'
                 f'<p style="margin:22px 0 0;color:#33566a">Equipe Lifemax Consultórios<br>'
                 f'{rodape_desc}</p></div>')
        try:
            ok = email_service.enviar_email([email], assunto, corpo, imagens_inline=imagens, rodape_automatico=False,
                                            descadastro_url=link_desc)
        except Exception:
            ok = False
        (enviados if ok else falhas).append(m['nome'])
    return jsonify({'enviados': enviados, 'falhas': falhas, 'sem_email': sem_email, 'bloqueados': bloqueados,
                    'erro_smtp': email_service.ULTIMO_ERRO_ENVIO.get('msg', '') if falhas else '',
                    'liberado_em': _liberado_em(email_service.ULTIMO_ERRO_ENVIO.get('msg', '')) if falhas else ''})


@admin_bp.route('/clientes/<medico_id>/contrato/pdf')
@_admin
def contrato_pdf_cliente(medico_id):
    """v117: PDF do contrato (modelo com linhas de assinatura) para IMPRIMIR e deixar no escritório."""
    from flask import send_file
    from app.services import pdf_service
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    pdf = pdf_service.gerar_pdf_contrato(medico, assinatura_externa=True)
    pdf.seek(0)
    return send_file(pdf, mimetype='application/pdf', as_attachment=True,
                     download_name='contrato-' + (medico.get('nome') or 'medico').replace(' ', '_') + '.pdf')


@admin_bp.route('/clientes/<medico_id>/contrato/assinado-no-escritorio', methods=['POST'])
@_admin
def contrato_assinado_escritorio(medico_id):
    """v117: registra que o médico assinou o contrato em papel no escritório."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    db.get_client().table('medicos').update({'contrato_assinado_em': db.agora_iso()}).eq('id', medico_id).execute()
    flash(f'Registrado: {medico["nome"]} assinou o contrato no escritório.', 'ok')
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/clientes/<medico_id>/contrato/dispensar', methods=['POST'])
@_admin_total
def dispensar_contrato_cliente(medico_id):
    """v101: dispensa o médico de assinar o contrato digital (ex.: não consegue assinar; já é cliente antigo)."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    db.get_client().table('medicos').update({'exige_contrato': False}).eq('id', medico_id).execute()
    flash(f'{medico["nome"]} foi dispensado de assinar o contrato digital.', 'ok')
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/clientes/<medico_id>/documento', methods=['GET'])
@_admin_total
def ver_documento_cliente(medico_id):
    """v100: abre o documento enviado pelo médico. Só perfil Administrador; nunca fica em cache."""
    from app.services import documentos_medico_service as docs_medico
    doc = docs_medico.obter(medico_id)
    if not doc:
        flash('Este cliente ainda não enviou documento.', 'erro')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))
    resposta = Response(doc['conteudo'], mimetype=doc['content_type'])
    resposta.headers['Content-Disposition'] = f'inline; filename="{doc["nome_arquivo"]}"'
    resposta.headers['Cache-Control'] = 'no-store, private'
    resposta.headers['X-Content-Type-Options'] = 'nosniff'
    return resposta


@admin_bp.route('/clientes/<medico_id>/assistentes', methods=['POST'])
@_admin_total
def assistentes_cliente(medico_id):
    """v129: o administrador libera/bloqueia a Lana e a Dora para um médico (todos começam bloqueados)."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    quem = request.form.get('quem')
    if quem not in ('lana', 'dora'):
        flash('Opção inválida.', 'erro')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))
    liberar = request.form.get('liberar') == '1'
    upd = {f'{quem}_liberada': liberar}
    if quem == 'dora' and not liberar:
        upd['dora_ativa'] = False
    db.get_client().table('medicos').update(upd).eq('id', medico_id).execute()
    print(f"[admin] {quem.upper()} {'liberada' if liberar else 'bloqueada'} para {medico_id} por admin_usuario_id={session.get('admin_usuario_id')}", flush=True)
    flash(f"{quem.capitalize()} {'LIGADA (ON)' if liberar else 'DESLIGADA (OFF)'} para {medico['nome']}.", 'ok')
    if request.form.get('volta') == 'lista':
        return redirect(url_for('admin.clientes'))
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/clientes/<medico_id>/documento/excluir', methods=['POST'])
@_admin_total
def excluir_documento_cliente(medico_id):
    """v100: apaga o documento do médico (ele pode enviar outro depois)."""
    from app.services import documentos_medico_service as docs_medico
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    docs_medico.excluir(medico_id)
    flash(f'Documento de {medico["nome"]} excluído.', 'ok')
    return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))


@admin_bp.route('/clientes/<medico_id>/historico-contato', methods=['GET'])
@_admin
def historico_contato_cliente(medico_id):
    """Botão "Histórico contato" na lista de Clientes (v99): confirma quando foi o último
    e-mail enviado e para qual endereço, mais a lista dos envios registrados para o e-mail
    atual do cliente (tabela emails_enviados, alimentada por email_service.enviar_email).
    "Enviado" = o servidor de e-mail aceitou; não garante que caiu na caixa de entrada."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    from app.services import email_service
    from zoneinfo import ZoneInfo
    resultado = email_service.historico_envios_para(medico.get('email') or '')
    fuso = ZoneInfo('America/Sao_Paulo')
    linhas = []
    for l in resultado['linhas']:
        quando = l.get('criado_em')
        if isinstance(quando, str):
            quando = datetime.fromisoformat(quando.replace('Z', '+00:00'))
        if quando is not None:
            if quando.tzinfo is None:
                quando = quando.replace(tzinfo=timezone.utc)
            quando = quando.astimezone(fuso).strftime('%d/%m/%Y %H:%M')
        linhas.append(dict(l, quando=quando or '-'))
    return render_template('admin_cliente_contato.html', medico=medico, linhas=linhas,
                           tabela_ok=resultado['tabela_ok'])


@admin_bp.route('/clientes/<medico_id>/excluir', methods=['POST'])
@_admin_total
def excluir_cliente(medico_id):
    """Botão "Excluir cliente" na tela Editar (v99). Só perfil Administrador; exige digitar o
    nome do cliente; só apaga se o cliente não tiver saldo nem histórico (ver db.excluir_medico)."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))
    if (request.form.get('confirmar_nome') or '').strip() != (medico.get('nome') or '').strip():
        flash('O nome digitado não confere. Nada foi excluído.', 'erro')
        return redirect(url_for('admin.clientes') if request.form.get('voltar') == 'lista' else url_for('admin.editar_cliente', medico_id=medico_id))
    try:
        db.excluir_medico(medico_id)
    except ValueError as e:
        flash(str(e), 'erro')
        return redirect(url_for('admin.clientes') if request.form.get('voltar') == 'lista' else url_for('admin.editar_cliente', medico_id=medico_id))
    flash(f'Cliente "{medico["nome"]}" excluído.', 'ok')
    return redirect(url_for('admin.clientes'))


@admin_bp.route('/clientes/<medico_id>/editar', methods=['GET', 'POST'])
@_admin
def editar_cliente(medico_id):
    """Botão "Editar" dentro da tela "Visualizar" -- pedido do Paulo em
    11/09/2026."""
    medico = db.get_medico_by_id(medico_id)
    if not medico:
        flash('Cliente não encontrado.', 'erro')
        return redirect(url_for('admin.clientes'))

    if request.method == 'POST':
        nome = (request.form.get('nome') or '').strip()
        telefone = (request.form.get('telefone') or '').strip()
        if not nome or not telefone:
            flash('Nome e telefone são obrigatórios.', 'erro')
            return redirect(url_for('admin.editar_cliente', medico_id=medico_id))
        outro = db.get_medico_by_telefone(telefone)
        if outro and outro['id'] != medico_id:
            flash('Já existe OUTRO cliente cadastrado com esse telefone.', 'erro')
            return redirect(url_for('admin.editar_cliente', medico_id=medico_id))

        convenios = [c.strip() for c in (request.form.get('convenios') or '').split(',') if c.strip()]
        email_antigo = medico.get('email') or ''
        email_novo = (request.form.get('email') or '').strip()
        db.atualizar_medico(
            medico_id=medico_id,
            nome=nome,
            telefone=telefone,
            especialidade=(request.form.get('especialidade') or '').strip(),
            cpf_cnpj=(request.form.get('cpf_cnpj') or '').strip(),
            email=email_novo,
            crm=(request.form.get('crm') or '').strip(),
            endereco_cep=(request.form.get('endereco_cep') or '').strip(),
            endereco_rua=(request.form.get('endereco_rua') or '').strip(),
            endereco_numero=(request.form.get('endereco_numero') or '').strip(),
            endereco_complemento=(request.form.get('endereco_complemento') or '').strip(),
            endereco_bairro=(request.form.get('endereco_bairro') or '').strip(),
            endereco_cidade=(request.form.get('endereco_cidade') or '').strip(),
            endereco_estado=(request.form.get('endereco_estado') or '').strip()[:2].upper(),
            convenios=convenios,
        )

        # Item 1 (pedido do Paulo em 11/09/2026): se o e-mail mudou (ou
        # nasceu agora), a confirmação anterior não vale mais pro e-mail
        # novo -- tira a ⭐ e manda um novo link de confirmação.
        if email_novo and email_novo != email_antigo:
            db.definir_email_confirmado(medico_id, False)
            rec_senha.enviar_confirmacao_email(medico_id, email_novo)

        flash(f'Dados de "{nome}" atualizados.', 'ok')
        return redirect(url_for('admin.visualizar_cliente', medico_id=medico_id))

    return render_template('admin_cliente_form.html', medico=medico, modo='editar')


@admin_bp.route('/relatorios')
@_admin_total
def relatorios():
    """Aba "Relatórios" -- pedido do Paulo em 10/09/2026, print de tela do
    sistema maior original: 2 relatórios (Agendamentos e Transações),
    cada um com seus próprios filtros. Ver relatorios_service.py pra
    entender como cada um é montado a partir do que esse pacote reduzido
    realmente guarda.

    "Transações ainda não faturadas" / "Transações faturadas" foram
    adicionados em 11/09/2026 (junto com o botão "Emitir NF") -- ao
    contrário de "Transações" (extrato em horas, creditos_transacoes),
    esses dois leem pagamentos_pix (os pagamentos em R$ recebidos de
    verdade) e separam pelo status da nota fiscal."""
    tipo = request.args.get('tipo', 'agendamentos')
    if tipo not in ('agendamentos', 'transacoes', 'nao_faturadas', 'receitas', 'horas_consultorio'):
        tipo = 'agendamentos'

    consultorios = db.listar_todos_consultorios()
    medicos = db.listar_medicos_ativos()

    filtros = {
        'data_inicio': request.args.get('data_inicio', '').strip(),
        'data_fim': request.args.get('data_fim', '').strip(),
        'consultorio_id': request.args.get('consultorio_id', '').strip(),
        'medico_id': request.args.get('medico_id', '').strip(),
        'cliente': request.args.get('cliente', '').strip(),
        'operacao': request.args.get('operacao', '').strip(),
        'usuario': request.args.get('usuario', '').strip(),
        'ordenar': request.args.get('ordenar', 'desc').strip() or 'desc',
        'mes_ocorrencia': request.args.get('mes_ocorrencia', '').strip(),
        'ordem_hc': 'crescente' if request.args.get('ordem_hc') == 'crescente' else 'consultorio',
    }
    # v141: "mês de ocorrência" -- só as operações dentro do mês escolhido (vale no lugar de início/fim)
    if tipo in ('agendamentos', 'transacoes', 'nao_faturadas') and filtros['mes_ocorrencia']:
        _pm = relatorios_service.periodo_do_mes(filtros['mes_ocorrencia'])
        if _pm:
            filtros['data_inicio'], filtros['data_fim'] = _pm
        else:
            filtros['mes_ocorrencia'] = ''

    total_horas = None
    total_valor = None
    resumo_dias = []
    ranking = []
    visao_receitas = 'pagamentos'
    mes_receitas = request.args.get('mes', '').strip()
    mes_anterior = mes_proximo = ''
    if tipo == 'receitas':
        # "Receitas" (22/10/2026): tudo que entrou de dinheiro, por data de pagamento.
        # Sempre por mês (ver abaixo).
        # Atualização de 25/10/2026: Receitas é SEMPRE por mês -- sem "mes" válido na
        # URL, abre o mês atual; de/até antigos são ignorados.
        _hoje_sp = datetime.now(timezone(timedelta(hours=-3))).date()
        try:
            _a, _m = (int(x) for x in mes_receitas.split('-', 1)); date(_a, _m, 1)
        except (ValueError, TypeError):
            _a, _m = _hoje_sp.year, _hoje_sp.month
        mes_receitas = f"{_a:04d}-{_m:02d}"
        _ant = date(_a - (_m == 1), 12 if _m == 1 else _m - 1, 1)
        _prox = date(_a + (_m == 12), 1 if _m == 12 else _m + 1, 1)
        mes_anterior, mes_proximo = _ant.strftime('%Y-%m'), _prox.strftime('%Y-%m')
        ini, fim = relatorios_service.periodo_receitas('', '', mes_receitas)
        filtros['data_inicio'], filtros['data_fim'] = ini, fim
        linhas, resumo_dias, total_valor = relatorios_service.listar_receitas(
            ini, fim, medico_id=filtros['medico_id'] or None, cliente_busca=filtros['cliente'])
        visao_receitas = 'profissionais' if request.args.get('visao') == 'profissionais' else 'pagamentos'
        ranking = relatorios_service.ranking_profissionais(linhas) if visao_receitas == 'profissionais' else []
        if request.args.get('formato') == 'csv':
            import csv, io
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=';')
            if visao_receitas == 'profissionais':
                w.writerow(['Profissional', 'Compras', 'Total (R$)'])
                for d in ranking:
                    w.writerow([d['nome'], d['compras'], f"{d['total']:.2f}".replace('.', ',')])
            else:
                w.writerow(['Data', 'Hora', 'Profissional', 'Forma', 'Descrição', 'Valor (R$)'])
                for l in linhas:
                    w.writerow([f"{l['data'][8:10]}/{l['data'][5:7]}/{l['data'][:4]}", l['hora'], l['cliente'], l['forma'],
                                l['descricao'], f"{l['valor']:.2f}".replace('.', ',')])
            w.writerow([]); w.writerow(['TOTAL', len(linhas), f"{total_valor:.2f}".replace('.', ',')])
            from flask import Response
            return Response('\ufeff' + buf.getvalue(), mimetype='text/csv; charset=utf-8',
                            headers={'Content-Disposition': f'attachment; filename=receitas_{ini}_a_{fim}.csv'})
    elif tipo == 'transacoes':
        linhas, total_horas = relatorios_service.listar_transacoes(
            data_inicio=filtros['data_inicio'] or None, data_fim=filtros['data_fim'] or None,
            medico_id=filtros['medico_id'] or None, cliente_busca=filtros['cliente'],
            ordenar=filtros['ordenar'], consultorio_id=filtros['consultorio_id'] or None,
            usuario=filtros['usuario'] or None, operacao=filtros['operacao'] or None,
        )
    elif tipo == 'horas_consultorio':
        # sempre por mês; sem "mes" válido na URL, abre o mês atual
        _hoje_hc = datetime.now(timezone(timedelta(hours=-3))).date()
        try:
            _a, _m = (int(x) for x in mes_receitas.split('-', 1)); date(_a, _m, 1)
        except (ValueError, TypeError):
            _a, _m = _hoje_hc.year, _hoje_hc.month
        mes_receitas = f"{_a:04d}-{_m:02d}"
        linhas, total_horas = relatorios_service.horas_por_consultorio(mes_receitas, filtros['ordem_hc'])
    elif tipo == 'nao_faturadas':
        linhas, total_valor = relatorios_service.listar_faturamento(
            data_inicio=filtros['data_inicio'] or None, data_fim=filtros['data_fim'] or None,
            medico_id=filtros['medico_id'] or None, cliente_busca=filtros['cliente'],
            ordenar=filtros['ordenar'],
        )
    else:
        linhas = relatorios_service.listar_agendamentos(
            data_inicio=filtros['data_inicio'] or None, data_fim=filtros['data_fim'] or None,
            consultorio_id=filtros['consultorio_id'] or None, medico_id=filtros['medico_id'] or None,
            cliente_busca=filtros['cliente'], operacao=filtros['operacao'] or None,
            ordenar=filtros['ordenar'],
        )

    return render_template(
        'admin_relatorios.html', tipo=tipo, consultorios=consultorios, medicos=medicos,
        linhas=linhas, total_horas=total_horas, total_valor=total_valor, filtros=filtros,
        resumo_dias=resumo_dias, mes_receitas=mes_receitas, mes_anterior=mes_anterior, mes_proximo=mes_proximo, ranking=ranking, visao_receitas=visao_receitas,
        operacoes=relatorios_service.OPERACOES_AGENDAMENTOS,
        operacoes_transacoes=relatorios_service.OPERACOES_TRANSACOES,
        usuarios_filtro=(sorted({u['nome'] for u in usuarios_admin.listar()} | {relatorios_service.USUARIO_ADMIN_SEM_NOME}) if tipo == 'transacoes' else []),
        nfe_configurado=nfe_service.configurado(),
    )


# ---------------------------------------------------------------------------
# v141 (pedido do Paulo em 02/12/2026): aba "Faturamento" -- o admin gera um LINK de cobrança no Asaas, de um valor
# e de uma quantidade de horas à escolha, para um cliente já cadastrado (Pix ou cartão, o cliente escolhe no link).
# Ao pagar, o webhook do Asaas credita as horas e o valor entra nas Receitas como qualquer outro pagamento.
# ---------------------------------------------------------------------------
def _brl(v) -> str:
    return f"{float(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


@admin_bp.route('/faturamento')
@_admin_total
def faturamento():
    clientes = [{'id': m['id'], 'nome': m.get('nome') or '', 'email': m.get('email') or '', 'tel': m.get('telefone') or '',
                 'doc': bool("".join(c for c in (m.get('cpf_cnpj') or '') if c.isdigit()))}
                for m in db.listar_medicos_ativos()]
    cobrancas = []
    for p in creditos_db.listar_cobrancas_avulsas():
        med = p.get('medicos') or {}
        cobrancas.append({'id': p['id'], 'nome': med.get('nome') or '—', 'email': med.get('email') or '', 'medico_id': p.get('medico_id'),
                          'valor': _brl(p.get('valor')), 'horas': p.get('horas_pacote'), 'status': p.get('status'),
                          'link': p.get('invoice_url') or '', 'criado_em': (lambda d: f"{d[8:10]}/{d[5:7]}/{d[:4]}" if d else '')(relatorios_service._data_local(p.get('criado_em'))),
                          'por': p.get('criado_por') or ''})
    return render_template('admin_faturamento.html', clientes=clientes, cobrancas=cobrancas,
                           preco_hora=creditos_db.preco_hora_avulsa(), asaas_ok=bool(Config.ASAAS_API_KEY))


@admin_bp.route('/api/faturamento/cobranca', methods=['POST'])
@_admin_total
def api_faturamento_gerar_cobranca():
    """Gera o link de cobrança no Asaas. Corpo: {medico_id, valor, horas}."""
    from app.services import asaas_client
    body = request.get_json(force=True, silent=True) or {}
    medico = db.get_medico_by_id(str(body.get('medico_id') or '')) if body.get('medico_id') else None
    if not medico:
        return {'erro': 'Escolha um cliente já cadastrado.'}, 400
    try:
        valor = round(float(str(body.get('valor')).replace('.', '').replace(',', '.') if isinstance(body.get('valor'), str) else body.get('valor')), 2)
        horas = int(body.get('horas'))
    except (TypeError, ValueError):
        return {'erro': 'Informe um valor (R$) e uma quantidade de horas válidos.'}, 400
    if valor < 5:
        return {'erro': 'O valor mínimo da cobrança é R$ 5,00.'}, 400
    if valor > 50000:
        return {'erro': 'Valor acima do limite de R$ 50.000,00 por cobrança. Confira se digitou certo.'}, 400
    if horas < 1 or horas > 500:
        return {'erro': 'A quantidade de horas deve ser um número inteiro de 1 a 500.'}, 400
    if not Config.ASAAS_API_KEY:
        return {'erro': 'O Asaas ainda não está configurado neste sistema (ASAAS_API_KEY no Render).'}, 503
    try:
        customer_id = asaas_client.criar_ou_obter_cliente(medico['nome'], medico.get('telefone') or '', medico['id'], medico.get('cpf_cnpj'))
        cobranca = asaas_client.criar_cobranca_link(customer_id, valor, f"Horas Lifemax ({horas}h) — {medico['nome']}", referencia=f"avulsa-{medico['id']}")
    except asaas_client.CpfCnpjObrigatorioError:
        return {'erro': f"{medico['nome']} ainda não tem CPF/CNPJ cadastrado. Preencha em Clientes (ou peça ao cliente em “Meus dados”) — o Asaas exige para gerar a cobrança."}, 400
    except Exception as e:
        print(f"[faturamento] falha ao gerar cobrança: {type(e).__name__}: {e}", flush=True)
        return {'erro': f'Não consegui gerar a cobrança no Asaas agora: {e}'}, 502
    link = cobranca.get('invoiceUrl') or ''
    if not link:
        return {'erro': 'O Asaas não devolveu o link da cobrança. Tente novamente em instantes.'}, 502
    reg = creditos_db.criar_registro_cobranca_avulsa(medico['id'], cobranca['id'], customer_id, valor, link, horas, _nome_usuario_admin_logado())
    return {'status': 'ok', 'pagamento_id': reg['id'], 'link': link, 'valor': valor, 'horas': horas,
            'cliente': {'id': medico['id'], 'nome': medico['nome'], 'email': medico.get('email') or ''}}, 201


@admin_bp.route('/api/faturamento/email', methods=['POST'])
@_admin_total
def api_faturamento_email():
    """Envia o link de uma cobrança avulsa por e-mail ao cliente escolhido na lista. Corpo: {pagamento_id, medico_id}."""
    from app.services import email_service
    body = request.get_json(force=True, silent=True) or {}
    pg = creditos_db.obter_pagamento_por_id(str(body.get('pagamento_id') or ''))
    if not pg or not pg.get('invoice_url') or pg.get('origem') not in ('cobranca_avulsa', None):
        return {'erro': 'Cobrança não encontrada.'}, 404
    medico = db.get_medico_by_id(str(body.get('medico_id') or '')) if body.get('medico_id') else None
    if not medico or not (medico.get('email') or '').strip():
        return {'erro': 'Este cliente não tem e-mail cadastrado.'}, 400
    esc = email_service._esc
    horas = pg.get('horas_pacote')
    corpo = (f"<div style='font-family:Arial,sans-serif;max-width:520px'><h2 style='color:#0B3A57'>Link de pagamento — Lifemax</h2>"
             f"<p>Olá, {esc(medico['nome'])}! Segue o link para o pagamento"
             f"{f' das <strong>{horas}h</strong> de consultório' if horas else ''}, no valor de <strong>R$ {_brl(pg.get('valor'))}</strong>.</p>"
             f"<p>Na página você escolhe pagar por <strong>Pix</strong> ou <strong>cartão</strong>. As horas entram no seu saldo assim que o pagamento é confirmado.</p>"
             f"<p style='margin:22px 0'><a href='{esc(pg['invoice_url'])}' style='background:#0EA5A0;color:#fff;padding:13px 22px;border-radius:10px;text-decoration:none;font-weight:bold'>Pagar agora</a></p>"
             f"<p style='color:#555;font-size:13px'>Se o botão não abrir, copie este endereço no navegador:<br>{esc(pg['invoice_url'])}</p></div>")
    try:
        ok = email_service.enviar_email([medico['email'].strip()], 'Link de pagamento — Lifemax', corpo)
    except Exception as e:
        return {'erro': f'Não consegui enviar o e-mail agora: {e}'}, 502
    if not ok:
        return {'erro': 'O envio de e-mail ainda não está configurado (SMTP). Use “Copiar link”.'}, 503
    return {'status': 'ok', 'enviado_para': medico['email'].strip()}


@admin_bp.route('/pagamentos/<pagamento_id>/emitir-nf', methods=['POST'])
@_admin_total
def emitir_nf_pagamento(pagamento_id):
    """Botão "Emitir NF" em Relatórios > Transações ainda não faturadas --
    pedido do Paulo em 11/09/2026. Enquanto o certificado A1/CNPJ da
    Lifemax não estiverem configurados (NFE_* no .env), nfe_service.emitir_nf
    sempre levanta NfeNaoConfiguradaError e a tela mostra esse aviso, sem
    quebrar o resto (mesmo padrão do envio de e-mail/SMTP)."""
    pagamento = creditos_db.obter_pagamento_por_id(pagamento_id)
    if not pagamento:
        flash('Pagamento não encontrado.', 'erro')
        return redirect(url_for('admin.relatorios', tipo='nao_faturadas'))

    try:
        resultado = nfe_service.emitir_nf(pagamento)
    except nfe_service.NfeNaoConfiguradaError as e:
        flash(str(e), 'erro')
        return redirect(url_for('admin.relatorios', tipo='nao_faturadas'))
    except Exception as e:
        flash(
            f'Não consegui emitir a nota fiscal agora (erro técnico: {type(e).__name__}). '
            'Confira a configuração do certificado A1 (NFE_* no .env).',
            'erro',
        )
        return redirect(url_for('admin.relatorios', tipo='nao_faturadas'))

    creditos_db.marcar_nota_fiscal_emitida(pagamento_id, resultado['numero'], resultado['url'])
    flash(f'Nota fiscal {resultado["numero"]} emitida com sucesso.', 'ok')
    return redirect(url_for('admin.relatorios', tipo='nao_faturadas'))


@admin_bp.route('/consultorios', methods=['GET','POST'])
@_admin
def consultorios():
    erro = None
    if request.method == 'POST':
        nome = request.form.get('nome','').strip()
        descricao = request.form.get('descricao','').strip()
        if not nome:
            erro = 'Informe o nome do consultório.'
        else:
            # "Preço base" (preco_periodo) não é mais pedido no cadastro --
            # pedido do Paulo em 10/09/2026: consultório não tem preço
            # próprio, a reserva é sempre cobrada em HORAS, no preço
            # único da hora avulsa (ver creditos_service.preco_hora_avulsa,
            # vem de pacotes_horas_avulsas -- é o mesmo pra qualquer
            # consultório). A coluna continua existindo no banco só por
            # compatibilidade (nada mais lê ela), então passa 0.
            #
            # "Andar" também não é mais digitado aqui -- pedido do Paulo
            # em 10/09/2026: o andar já é o começo do número da sala (ex:
            # "402" -> andar 4, "1101" -> andar 11), então criar_consultorio
            # calcula sozinho (ver db.andar_a_partir_do_nome).
            unidades_validas = {u['id'] for u in db.listar_unidades()}
            unidade_id = request.form.get('unidade_id') or None
            if unidades_validas and unidade_id not in unidades_validas:
                erro = 'Escolha a unidade (endereço) do consultório.'
            else:
                db.criar_consultorio(nome, descricao, 0, unidade_id=unidade_id)
                flash('Consultório criado.', 'ok')
                return redirect(url_for('admin.consultorios', unidade=unidade_id or ''))
    unidades = db.listar_unidades()
    filtro_unidade = request.args.get('unidade') or ''
    lista = db.ordenar_consultorios(db.get_client().table('consultorios').select('*').order('nome').execute().data)
    if filtro_unidade:
        lista = [c for c in lista if c.get('unidade_id') == filtro_unidade]
    # v120: agrupa por unidade (endereço) para o admin não confundir salas de endereços diferentes
    grupos = []
    for u in unidades:
        itens = [c for c in lista if c.get('unidade_id') == u['id']]
        if itens:
            grupos.append({'unidade': u, 'itens': itens})
    ids_unidades = {u['id'] for u in unidades}
    sem_unidade = [c for c in lista if c.get('unidade_id') not in ids_unidades]
    if sem_unidade:
        grupos.append({'unidade': None, 'itens': sem_unidade})
    return render_template('admin_consultorios.html', consultorios=lista, grupos=grupos, erro=erro,
                           unidades=unidades, filtro_unidade=filtro_unidade,
                           nome_unidade={u['id']: u['nome'] for u in unidades})


@admin_bp.route('/consultorios/<consultorio_id>/editar', methods=['POST'])
@_admin
def editar_consultorio(consultorio_id):
    # "Preço base" (preco_periodo) não faz mais parte desse formulário
    # (ver comentário no POST de /consultorios acima) -- não mexe nesse
    # campo aqui, só no que a tela realmente edita.
    nome = request.form.get('nome','').strip()
    dados = {
        'nome': nome,
        'descricao': request.form.get('descricao','').strip(),
        # Andar recalculado a partir do nome a cada edição -- não é mais
        # um campo do formulário (pedido do Paulo em 10/09/2026): se o
        # admin renomear a sala, o andar acompanha automaticamente.
        'andar': db.andar_a_partir_do_nome(nome),
        'ativo': request.form.get('ativo') == 'on',
    }
    if request.form.get('unidade_id') in {u['id'] for u in db.listar_unidades()}:
        dados['unidade_id'] = request.form.get('unidade_id')  # v102: mover o consultório de unidade
    db.get_client().table('consultorios').update(dados).eq('id', consultorio_id).execute()
    flash('Consultório atualizado.', 'ok')
    return redirect(url_for('admin.consultorios'))


@admin_bp.route('/consultorios/<consultorio_id>/excluir', methods=['POST'])
@_admin
def excluir_consultorio(consultorio_id):
    resultado = db.excluir_consultorio(consultorio_id)
    flash('Consultório excluído.' if resultado == 'apagado' else 'Consultório desativado para preservar o histórico.', 'ok')
    return redirect(url_for('admin.consultorios'))


@admin_bp.route('/consultorios/<consultorio_id>/fotos', methods=['GET','POST'])
@_admin
def fotos_consultorio(consultorio_id):
    consultorio = db.get_consultorio_by_id(consultorio_id)
    if not consultorio:
        flash('Consultório não encontrado.', 'erro')
        return redirect(url_for('admin.consultorios'))
    if request.method == 'POST':
        # getlist (não .get) -- o campo "foto" no formulário aceita
        # selecionar VÁRIOS arquivos de uma vez (input multiple, ver
        # admin_fotos.html) desde 10/09/2026, pedido do Paulo: antes só
        # dava pra mandar 1 foto por envio, obrigando a repetir o
        # formulário uma vez pra cada foto do consultório.
        arquivos = [a for a in request.files.getlist('foto') if a and a.filename]
        if not arquivos:
            flash('Selecione ao menos uma foto.', 'erro')
        else:
            urls_ok = []
            erros = []
            for arquivo in arquivos:
                ext = arquivo.filename.rsplit('.',1)[-1].lower() if '.' in arquivo.filename else 'jpg'
                if ext not in {'jpg','jpeg','png','webp'}:
                    erros.append(f'{arquivo.filename}: use JPG, PNG ou WEBP.')
                    continue
                # Prefixo "consultorios/" dentro do bucket compartilhado
                # (lifemax-reserva-horas) -- o Neon Object Storage usa um
                # bucket só, então separamos por pasta/prefixo em vez de
                # um bucket por finalidade como era no Supabase.
                caminho = f"consultorios/{consultorio_id}/{date.today().isoformat()}-{arquivo.filename.rsplit('/',1)[-1]}"
                try:
                    data = arquivo.read()
                    url = neon_storage.upload_arquivo(caminho, data, arquivo.mimetype or 'image/jpeg')
                    urls_ok.append(url)
                except Exception as e:
                    erros.append(f'{arquivo.filename}: {e}')
            if urls_ok:
                # Um update só com TODAS as fotos novas de uma vez (em vez
                # de um update por foto) -- evita qualquer race condition
                # se o navegador mandasse envios paralelos, e é mais rápido.
                db.adicionar_fotos_consultorio(consultorio_id, urls_ok)
                flash(f'{len(urls_ok)} foto(s) adicionada(s).' if len(urls_ok) > 1 else 'Foto adicionada.', 'ok')
            for msg in erros:
                flash(f'Não foi possível enviar {msg}', 'erro')
        return redirect(url_for('admin.fotos_consultorio', consultorio_id=consultorio_id))
    consultorio = db.get_consultorio_by_id(consultorio_id)
    return render_template('admin_fotos.html', consultorio=consultorio)


@admin_bp.route('/consultorios/<consultorio_id>/fotos/excluir', methods=['POST'])
@_admin
def excluir_foto(consultorio_id):
    url = request.form.get('url','')
    if url:
        db.remover_foto_consultorio(consultorio_id, url)
    return redirect(url_for('admin.fotos_consultorio', consultorio_id=consultorio_id))


@admin_bp.route('/unidades/<unidade_id>/fotos', methods=['GET', 'POST'])
@_admin
def fotos_unidade(unidade_id):
    """v104: fotos da recepção de cada endereço (aparecem abaixo do endereço na tela de escolha e na página pública)."""
    unidade = next((u for u in db.listar_unidades() if u['id'] == unidade_id), None)
    if not unidade:
        flash('Unidade não encontrada.', 'erro')
        return redirect(url_for('admin.consultorios'))
    if request.method == 'POST':
        arquivos = [a for a in request.files.getlist('foto') if a and a.filename]
        if not arquivos:
            flash('Selecione ao menos uma foto.', 'erro')
        else:
            urls_ok, erros = [], []
            for arquivo in arquivos:
                ext = arquivo.filename.rsplit('.', 1)[-1].lower() if '.' in arquivo.filename else 'jpg'
                if ext not in {'jpg', 'jpeg', 'png', 'webp'}:
                    erros.append(f'{arquivo.filename}: use JPG, PNG ou WEBP.')
                    continue
                caminho = f"unidades/{unidade_id}/{date.today().isoformat()}-{arquivo.filename.rsplit('/', 1)[-1]}"
                try:
                    urls_ok.append(neon_storage.upload_arquivo(caminho, arquivo.read(), arquivo.mimetype or 'image/jpeg'))
                except Exception as e:
                    erros.append(f'{arquivo.filename}: {e}')
            if urls_ok:
                try:
                    db.adicionar_fotos_unidade(unidade_id, urls_ok)
                    flash(f'{len(urls_ok)} foto(s) adicionada(s).' if len(urls_ok) > 1 else 'Foto adicionada.', 'ok')
                except Exception as e:
                    flash('Não foi possível salvar as fotos. Rode no Neon o arquivo sql/migration_unidades.sql (ele cria a coluna de fotos).', 'erro')
            for msg in erros:
                flash(f'Não foi possível enviar {msg}', 'erro')
        return redirect(url_for('admin.fotos_unidade', unidade_id=unidade_id))
    return render_template('admin_unidade_fotos.html', unidade=unidade)


@admin_bp.route('/unidades/<unidade_id>/fotos/excluir', methods=['POST'])
@_admin
def excluir_foto_unidade(unidade_id):
    url = request.form.get('url', '')
    if url:
        db.remover_foto_unidade(unidade_id, url)
    return redirect(url_for('admin.fotos_unidade', unidade_id=unidade_id))


@admin_bp.route('/matriz')
@_admin_total
def matriz():
    # Pedido do Paulo em 21/09/2026: deixou de ser uma grade por semana
    # (setas "<" ">") e virou um padrão semanal único, sem data -- a tela
    # busca tudo via /admin/api/matriz/template (ver api_matriz_template
    # abaixo), então não precisa montar nada aqui.
    return render_template('admin_matriz.html')


@admin_bp.route('/matriz/visualizar-agenda')
@_admin
def matriz_visualizar_agenda():
    """Botão "Visualizar agenda" na tela da Matriz -- pedido do Paulo em
    24/09/2026 (item 2), no lugar do antigo botão "Relatório": mostra a
    agenda completa (somente leitura) com TODOS os dias que já têm matriz
    replicada de verdade (matriz_reservas_admin), com rolagem horizontal
    E vertical, sem setas de avançar/voltar -- ver
    admin_matriz_visualizar_agenda.html."""
    return render_template('admin_matriz_visualizar_agenda.html', unidades=db.listar_unidades())


@admin_bp.route('/api/matriz/grade', methods=['GET'])
@_admin
def api_matriz_grade():
    """Grade completa (todos os consultórios, todos os horários da semana,
    com o nome do médico em cada reserva) -- usada pela tela "Visualizar
    agenda" da Matriz. Morava em /api/agenda-horistas/grade (pedido do
    Paulo em 14/09/2026) até a tela "Agenda Horistas" ser removida do
    sistema em 30/09/2026 (todos os médicos viraram "avulso"); essa rota
    continuou porque "Visualizar agenda" ainda depende dela."""
    data_inicio_str = request.args.get('data_inicio', date.today().isoformat())
    dias = int(request.args.get('dias', 7))

    data_inicio = date.fromisoformat(data_inicio_str)
    data_fim = data_inicio + timedelta(days=dias - 1)

    # grade_de_turnos já retorna o nome de cada médico (join com
    # medicos(nome)) -- diferente da rota do médico em /api/turnos/grade,
    # aqui NÃO precisamos ocultar nomes: é a visão do administrador.
    grade = db.grade_de_turnos(data_inicio.isoformat(), data_fim.isoformat(), unidade_id=request.args.get('unidade') or None)
    grade['data_inicio'] = data_inicio.isoformat()
    grade['data_fim'] = data_fim.isoformat()
    grade['dias'] = dias
    # A tela do admin não usa as fotos dos consultórios (listas de URLs
    # que engordavam a resposta à toa) -- 21/10/2026, velocidade.
    for c in grade.get('consultorios', []):
        c.pop('fotos', None)
    grade['bloqueios_template'] = template_service.listar_bloqueios()
    grade['sabado_tarde_liberado_em'] = template_service.sabado_tarde_liberado_em()
    inicio = data_inicio.isoformat(); fim = data_fim.isoformat()
    client = db.get_client()
    grade['reservas_admin'] = (client.table('matriz_reservas_admin')
        .select('id,consultorio_id,data,horario,descricao,criado_por')
        .gte('data', inicio).lte('data', fim).execute().data)
    grade['dias_ocultos'] = template_service.listar_dias_ocultos(inicio, fim)
    # Nomes pra sugestão ao dar nome a um horário (botão direito) -- só
    # nome, texto livre continua permitido.
    grade['medicos_nomes'] = sorted({m['nome'] for m in db.listar_medicos_ativos() if m.get('nome')})
    return grade


def _data_str(v):
    """'data'/'horario' voltam como datetime.date/time (RealDictCursor do
    psycopg2, ver pg_query.py) -- não são strings, então normaliza antes
    de comparar/montar chave."""
    return v.isoformat() if hasattr(v, "isoformat") else str(v)[:10]


def _hora_str(v):
    return v.strftime("%H:%M") if hasattr(v, "strftime") else str(v)[:5]


def _dia_semana(d: date) -> int:
    """0=domingo...6=sábado -- mesma convenção de template_service.dia_semana_de."""
    return (d.weekday() + 1) % 7


@admin_bp.route('/api/matriz/template', methods=['GET'])
@_admin_total
def api_matriz_template():
    """Pedido do Paulo em 21/09/2026: a Matriz deixou de ser editada
    semana a semana (setas "<" ">") e passou a ser um ÚNICO padrão
    semanal (sem data), igual à Semana Padrão -- só que aqui marca
    "reservado" em vez de "bloqueado". Esse padrão depois é REPLICADO em
    cima de datas reais pelos botões "Replicar por período"/"por mês"."""
    client = db.get_client()
    consultorios = db.ordenar_consultorios(client.table('consultorios').select('id,nome,andar').execute().data)
    template = client.table('matriz_template').select('consultorio_id,dia_semana,horario').execute().data
    # Mesmos bloqueios da Semana Padrão (inclui a regra fixa de fim de
    # semana) -- pra Matriz não deixar marcar como "reservado" um
    # horário que já está bloqueado pra reserva em qualquer consultório.
    bloqueios = template_service.listar_bloqueios()
    return {'consultorios': consultorios, 'template': template, 'bloqueios': bloqueios}


@admin_bp.route('/api/matriz/template/toggle', methods=['POST'])
@_admin_total
def api_matriz_template_toggle():
    body = request.get_json(force=True)
    consultorio_id = body.get('consultorio_id')
    dia_semana = body.get('dia_semana')
    horario = body.get('horario')
    if consultorio_id is None or dia_semana is None or not horario:
        return {'erro': 'consultorio_id, dia_semana e horario são obrigatórios'}, 400
    client = db.get_client()
    # Uma ida ao banco no caso de "liberar" (DELETE ... RETURNING) e duas
    # só no de "marcar" -- antes eram sempre duas (SELECT + DELETE/INSERT).
    removidos = (client.table('matriz_template').delete()
                 .eq('consultorio_id', consultorio_id).eq('dia_semana', dia_semana).eq('horario', horario)
                 .execute().data)
    if removidos:
        return {'status': 'removido'}
    client.table('matriz_template').insert(
        {'consultorio_id': consultorio_id, 'dia_semana': dia_semana, 'horario': horario}
    ).execute()
    return {'status': 'adicionado'}


def _aplicar_template_no_periodo(data_inicio: date, data_fim: date, tipo: str, confirmar: bool):
    """Lógica comum aos botões "Replicar matriz por período" e "Replicar
    matriz por mês".

    Reescrita em 24/09/2026 (pedido do Paulo): a matriz nova precisa
    SOBREPOR a antiga no período escolhido, nos dois sentidos --
      1) todo horário que o padrão semanal ATUAL marca fica reservado
         nesse período (cria o que falta);
      2) todo horário que tinha sido marcado por uma replicação
         ANTERIOR mas não faz mais parte do padrão atual é LIBERADO
         (removido de matriz_reservas_admin) -- antes isso nunca
         acontecia (só inserção, nunca remoção), então tirar um horário
         do padrão semanal e replicar de novo não tinha efeito nenhum
         nas datas já aplicadas.
    As reservas de VERDADE de médico (tabela `reservas`) NUNCA são
    tocadas sem confirmação explícita: se uma célula que o padrão atual
    quer reservar já tem uma reserva de médico em cima, a função para e
    devolve `precisa_confirmar` com a lista de conflitos (sala/dia/
    horário/médico) pra tela mostrar em vermelho e pedir "Confirmar
    sobreposição" -- só quando `confirmar=True` (o admin já viu e
    confirmou) é que a reserva do médico é CANCELADA de verdade (mesma
    regra de reembolso/aviso de sempre, ver reserva_service.
    cancelar_reserva_admin) antes de aplicar o bloqueio administrativo
    por cima dela. Liberar um horário (passo 2 acima) nunca gera
    conflito -- só cria/mantém um bloqueio administrativo pode colidir
    com uma reserva de médico."""
    client = db.get_client()
    template = client.table('matriz_template').select('*').execute().data
    if not template:
        return {'erro': 'A matriz ainda não tem nenhum horário marcado no padrão semanal. '
                         'Marque os horários na tela antes de replicar.'}, 400

    consultorios_nome = {c['id']: c['nome'] for c in client.table('consultorios').select('id,nome').execute().data}

    # Todas as células-alvo (consultorio, data, horario) que o padrão
    # ATUAL gera dentro do período pedido -- set, não lista: cada célula
    # entra uma vez só, e dá pra comparar direto com o que já existe.
    alvo = set()
    d = data_inicio
    while d <= data_fim:
        dw = _dia_semana(d)
        for t in template:
            if t['dia_semana'] == dw:
                alvo.add((t['consultorio_id'], d.isoformat(), t['horario']))
        d += timedelta(days=1)

    if not alvo:
        return {'erro': 'Nenhum dia do período escolhido cai nos dias da semana marcados na matriz.'}, 400

    # Reservas de VERDADE (médico) dentro do período -- essas geram
    # conflito e precisam de confirmação; guarda o id da reserva também,
    # pra poder cancelá-la de verdade se o admin confirmar a sobreposição.
    reservas_reais = (
        # medico_id PRECISA estar na lista (mesmo sem ser usado direto
        # aqui) -- é a FK que o embed "medicos(nome)" usa pra buscar o
        # nome; sem ela no select, o embutido não acha o médico e o nome
        # vem sempre vazio (bug encontrado e corrigido em 24/09/2026,
        # pedido do Paulo: a mensagem de sobreposição mostrava só a
        # palavra genérica "Médico" em vez do nome de verdade -- ver
        # pg_query.py._attach_embeds, que resolve o embed a partir da
        # coluna FK já selecionada na linha, não busca ela de novo).
        client.table('reservas').select('id,consultorio_id,data,hora_inicio,medico_id,medicos(nome)')
        .gte('data', data_inicio.isoformat()).lte('data', data_fim.isoformat())
        .neq('status', 'cancelada').execute().data
    )
    reserva_por_chave = {}
    for r in reservas_reais:
        if not r.get('hora_inicio'):
            continue
        chave = (r['consultorio_id'], _data_str(r['data']), _hora_str(r['hora_inicio']))
        reserva_por_chave[chave] = r

    conflitos = [
        {
            'reserva_id': reserva_por_chave[(c, dt, h)]['id'],
            'consultorio_nome': consultorios_nome.get(c, '—'),
            'data': dt, 'horario': h,
            'medico_nome': (reserva_por_chave[(c, dt, h)].get('medicos') or {}).get('nome') or 'Médico',
        }
        for (c, dt, h) in alvo if (c, dt, h) in reserva_por_chave
    ]

    if conflitos and not confirmar:
        return {'precisa_confirmar': True, 'conflitos': conflitos, 'total_alvo': len(alvo)}

    # O admin já confirmou (ou não havia conflito nenhum): cancela de
    # verdade a reserva de cada médico em conflito -- mesma regra de
    # reembolso (12h) e mesmo e-mail de aviso que qualquer outro
    # cancelamento feito pelo admin -- antes de aplicar o bloqueio da
    # matriz por cima daquela célula.
    canceladas = 0
    for cf in conflitos:
        try:
            reserva_service.cancelar_reserva_admin(cf['reserva_id'])
            canceladas += 1
        except ValueError:
            pass  # já cancelada nesse meio-tempo -- segue aplicando o resto

    # Estado atual da Matriz nesse período.
    existentes_rows = (
        client.table('matriz_reservas_admin').select('id,consultorio_id,data,horario,descricao,criado_por')
        .gte('data', data_inicio.isoformat()).lte('data', data_fim.isoformat()).execute().data
    )
    existentes = {
        (h['consultorio_id'], _data_str(h['data']), _hora_str(h['horario'])): h
        for h in existentes_rows
    }

    # Libera (remove) o que uma replicação anterior tinha marcado e que
    # não faz mais parte do padrão semanal atual -- é a "sobreposição"
    # no sentido de liberar horários, pedido do Paulo em 24/09/2026.
    # 21/10/2026: só mexe no que a PRÓPRIA matriz criou (criado_por='admin');
    # bloqueio feito/nomeado à mão em Visualizar agenda ('admin-manual')
    # nunca é liberado por uma replicação.
    a_remover = [h for chave, h in existentes.items()
                 if chave not in alvo and (h.get('criado_por') or 'admin') == 'admin']

    # Cria o que o padrão atual quer reservar e ainda não existe (as
    # células em conflito já foram liberadas acima ao cancelar a reserva
    # do médico, então entram aqui normalmente).
    novos = [
        {'consultorio_id': c, 'data': dt, 'horario': h, 'descricao': '', 'criado_por': 'admin'}
        for (c, dt, h) in alvo if (c, dt, h) not in existentes
    ]

    # Registro da replicação ANTES de mexer nos bloqueios, com o detalhe
    # item a item (matriz_replicacao_itens) -- é o que permite "Desfazer a
    # matriz" depois (pedido do Paulo em 21/10/2026).
    base_registro = {'tipo': tipo, 'data_inicio': data_inicio.isoformat(), 'data_fim': data_fim.isoformat(),
                     'aplicados': len(novos), 'conflitos': len(conflitos)}
    try:
        replicacao = client.table('matriz_replicacoes').insert({
            **base_registro, 'liberados': len(a_remover),
            'canceladas_medico': canceladas, 'com_registro': True,
        }).execute().data[0]
    except Exception as e:
        # Migração sql/migration_matriz_desfazer_e_ocultar_dias.sql ainda não
        # rodada: replica do jeito antigo (sem poder desfazer) em vez de quebrar.
        print(f'[matriz] colunas novas ausentes em matriz_replicacoes ({e}); registrando no formato antigo.')
        replicacao = client.table('matriz_replicacoes').insert(base_registro).execute().data[0]
        itens_ok = False
    else:
        itens_ok = True

    itens = (
        [{'replicacao_id': replicacao['id'], 'acao': 'liberou', 'consultorio_id': h['consultorio_id'],
          'data': _data_str(h['data']), 'horario': _hora_str(h['horario']), 'descricao': h.get('descricao') or ''}
         for h in a_remover]
        + [{'replicacao_id': replicacao['id'], 'acao': 'criou', 'consultorio_id': n['consultorio_id'],
            'data': n['data'], 'horario': n['horario'], 'descricao': ''} for n in novos]
    )
    if itens and itens_ok:
        try:
            client.table('matriz_replicacao_itens').insert(itens).execute()
        except Exception as e:
            print(f'[matriz] não consegui gravar o detalhe da replicação ({e}); não poderá ser desfeita.')
            try:
                client.table('matriz_replicacoes').update({'com_registro': False}).eq('id', replicacao['id']).execute()
            except Exception:
                pass

    # Operações em LOTE (uma ida ao banco cada) -- antes o "liberar" apagava
    # um por um, o que deixava a replicação lenta.
    if a_remover:
        client.table('matriz_reservas_admin').delete().in_('id', [h['id'] for h in a_remover]).execute()
    if novos:
        client.table('matriz_reservas_admin').insert(novos).execute()

    return {'aplicados': len(novos), 'liberados': len(a_remover), 'conflitos': len(conflitos),
            'canceladas_medico': canceladas,
            'data_inicio': data_inicio.isoformat(), 'data_fim': data_fim.isoformat()}


@admin_bp.route('/api/matriz/replicar-periodo', methods=['POST'])
@_admin_total
def api_matriz_replicar_periodo():
    """Botão "Replicar matriz por período" -- pedido do Paulo em
    21/09/2026: admin escolhe data de início e fim, o sistema aplica o
    padrão semanal da matriz em cima de todas as datas do período
    (respeitando o dia da semana de cada horário marcado)."""
    body = request.get_json(force=True)
    try:
        data_inicio = date.fromisoformat(body.get('data_inicio', ''))
        data_fim = date.fromisoformat(body.get('data_fim', ''))
    except ValueError:
        return {'erro': 'Datas inválidas.'}, 400
    if data_fim < data_inicio:
        return {'erro': 'A data final não pode ser antes da data inicial.'}, 400
    resultado = _aplicar_template_no_periodo(data_inicio, data_fim, 'periodo', bool(body.get('confirmar')))
    return resultado


@admin_bp.route('/api/matriz/replicar-mes', methods=['POST'])
@_admin_total
def api_matriz_replicar_mes():
    """Botão "Replicar matriz por mês" -- pedido do Paulo em 21/09/2026:
    admin escolhe um mês/ano, o sistema aplica o padrão semanal da
    matriz em todas as datas daquele mês."""
    import calendar
    body = request.get_json(force=True)
    try:
        mes = int(body.get('mes'))
        ano = int(body.get('ano'))
    except (TypeError, ValueError):
        return {'erro': 'Mês/ano inválidos.'}, 400
    if not (1 <= mes <= 12):
        return {'erro': 'Mês inválido.'}, 400
    data_inicio = date(ano, mes, 1)
    data_fim = date(ano, mes, calendar.monthrange(ano, mes)[1])
    resultado = _aplicar_template_no_periodo(data_inicio, data_fim, 'mes', bool(body.get('confirmar')))
    return resultado


@admin_bp.route('/api/matriz/relatorio', methods=['GET'])
@_admin_total
def api_matriz_relatorio():
    """Botão "Relatório" -- histórico de todas as vezes que a matriz foi
    replicada, mais recente primeiro."""
    resp = (db.get_client().table('matriz_replicacoes').select('*')
            .order('criado_em', desc=True).limit(200).execute())
    return {'replicacoes': resp.data}


DIAS_PASSADOS_VISUALIZAR_AGENDA = 5


@admin_bp.route('/api/matriz/intervalo-criado', methods=['GET'])
@_admin
def api_matriz_intervalo_criado():
    """Usado pela tela "Visualizar agenda" (item 2, pedido do Paulo em
    24/09/2026; janela de dias passados ajustada em 24/09/2026, item 1):
    descobre o intervalo de datas a mostrar -- só os últimos
    DIAS_PASSADOS_VISUALIZAR_AGENDA dias passados, mais hoje, mais todo o
    futuro que já tem matriz replicada de verdade (matriz_reservas_admin
    -- é o que "Replicar matriz por período/mês" cria).

    Também é AQUI que a limpeza automática acontece: bloqueio
    administrativo (matriz_reservas_admin) com mais de
    DIAS_PASSADOS_VISUALIZAR_AGENDA dias de passado é apagado do banco
    direto, sem arquivar em lugar nenhum -- pedido explícito do Paulo.
    Isso NUNCA toca a reserva de verdade do médico (tabela `reservas`)
    nem o extrato financeiro (`creditos_transacoes`): essas continuam
    intactas e aparecem normalmente em Relatórios/Histórico, que não
    dependem de matriz_reservas_admin pra nada -- só o registro de "esse
    horário foi bloqueado pela matriz" é descartado, porque essa tela é
    a única que usa esse dado, e ele deixou de fazer sentido reter pra
    trás de 5 dias."""
    cliente = db.get_client()
    hoje = date.today()
    limite_antigo = (hoje - timedelta(days=DIAS_PASSADOS_VISUALIZAR_AGENDA)).isoformat()
    cliente.table('matriz_reservas_admin').delete().lt('data', limite_antigo).execute()
    try:
        cliente.table('matriz_replicacao_itens').delete().lt('data', limite_antigo).execute()
    except Exception as e:  # migração ainda não rodada: tabela não existe
        print(f'[matriz] matriz_replicacao_itens indisponível: {e}')

    ultima = cliente.table('matriz_reservas_admin').select('data').order('data', desc=True).limit(1).execute().data
    if not ultima:
        return {'data_inicio': None, 'data_fim': None, 'dias': 0}
    data_fim = date.fromisoformat(ultima[0]['data'])
    data_inicio = hoje - timedelta(days=DIAS_PASSADOS_VISUALIZAR_AGENDA)
    if data_fim < data_inicio:
        return {'data_inicio': None, 'data_fim': None, 'dias': 0}
    dias = (data_fim - data_inicio).days + 1
    return {'data_inicio': data_inicio.isoformat(), 'data_fim': data_fim.isoformat(), 'dias': dias,
            'hoje': hoje.isoformat()}


# =====================================================================
# Matriz v2 (pedido do Paulo em 21/10/2026)
#   - Matrizes geradas / Desfazer a matriz
#   - Visualizar agenda: bloquear/desbloquear célula, nome do médico na
#     célula (botão direito) e ocultar/exibir um dia para os médicos
# =====================================================================

_FUSO_BRASILIA = timezone(timedelta(hours=-3))


def _data_hora_br(v):
    """criado_em/desfeita_em -> 'dd/mm/aaaa hh:mm' no horário de Brasília."""
    if not v:
        return ''
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v.replace('Z', '+00:00'))
        except ValueError:
            return v
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.astimezone(_FUSO_BRASILIA).strftime('%d/%m/%Y %H:%M')


def _data_br(v):
    s = _data_str(v)
    return f'{s[8:10]}/{s[5:7]}/{s[0:4]}'


@admin_bp.route('/api/matriz/replicacoes', methods=['GET'])
@_admin_total
def api_matriz_replicacoes():
    """Botão "Matrizes geradas": as 5 últimas replicações (mais recente
    primeiro), com data/hora de geração em horário de Brasília."""
    linhas = (db.get_client().table('matriz_replicacoes').select('*')
              .order('criado_em', desc=True).limit(5).execute().data)
    saida = []
    for r in linhas:
        desfeita = bool(r.get('desfeita_em'))
        com_registro = bool(r.get('com_registro'))
        saida.append({
            'id': r['id'],
            'gerada_em': _data_hora_br(r.get('criado_em')),
            'tipo': r.get('tipo'),
            'periodo': f"{_data_br(r['data_inicio'])} a {_data_br(r['data_fim'])}",
            'aplicados': r.get('aplicados') or 0,
            'liberados': r.get('liberados') or 0,
            'canceladas_medico': r.get('canceladas_medico') or 0,
            'desfeita': desfeita,
            'desfeita_em': _data_hora_br(r.get('desfeita_em')) if desfeita else '',
            'pode_desfazer': com_registro and not desfeita,
            'motivo_sem_desfazer': ('Já foi desfeita.' if desfeita else
                                    'Gerada antes desta função existir: não há registro do que ela mudou.'
                                    if not com_registro else ''),
        })
    return {'replicacoes': saida}


@admin_bp.route('/api/matriz/replicacoes/<replicacao_id>/desfazer', methods=['POST'])
@_admin_total
def api_matriz_desfazer_replicacao(replicacao_id):
    """"Desfazer a matriz": devolve matriz_reservas_admin ao estado de ANTES
    daquela replicação -- apaga o que ela criou e recria o que ela liberou.
    Não mexe em bloqueios feitos/nomeados à mão (criado_por='admin-manual')
    nem em reservas de médicos (as que a replicação cancelou NÃO voltam:
    o médico já foi avisado e reembolsado conforme a regra das 12h)."""
    client = db.get_client()
    achadas = client.table('matriz_replicacoes').select('*').eq('id', replicacao_id).limit(1).execute().data
    if not achadas:
        return {'erro': 'Matriz gerada não encontrada.'}, 404
    rep = achadas[0]
    if rep.get('desfeita_em'):
        return {'erro': 'Essa matriz já foi desfeita.'}, 400
    if not rep.get('com_registro'):
        return {'erro': 'Essa matriz foi gerada antes desta função existir; não há registro do que ela mudou, '
                        'então não dá pra desfazer com segurança.'}, 400

    itens = client.table('matriz_replicacao_itens').select('*').eq('replicacao_id', replicacao_id).execute().data
    criados = [i for i in itens if i['acao'] == 'criou']
    liberados = [i for i in itens if i['acao'] == 'liberou']

    # 1) apaga o que a replicação criou (só se continua "da matriz", ou seja,
    #    sem ter sido nomeado/editado à mão depois)
    removidos = 0
    if criados:
        chaves = {(i['consultorio_id'], _data_str(i['data']), _hora_str(i['horario'])) for i in criados}
        datas = sorted({k[1] for k in chaves})
        atuais = (client.table('matriz_reservas_admin').select('id,consultorio_id,data,horario,criado_por')
                  .gte('data', datas[0]).lte('data', datas[-1]).execute().data)
        ids = [a['id'] for a in atuais
               if (a['consultorio_id'], _data_str(a['data']), _hora_str(a['horario'])) in chaves
               and (a.get('criado_por') or 'admin') == 'admin']
        if ids:
            client.table('matriz_reservas_admin').delete().in_('id', ids).execute()
        removidos = len(ids)

    # 2) recria o que a replicação liberou (se a célula já não estiver ocupada)
    recriados = 0
    if liberados:
        datas = sorted({_data_str(i['data']) for i in liberados})
        atuais = (client.table('matriz_reservas_admin').select('consultorio_id,data,horario')
                  .gte('data', datas[0]).lte('data', datas[-1]).execute().data)
        ocupadas = {(a['consultorio_id'], _data_str(a['data']), _hora_str(a['horario'])) for a in atuais}
        a_criar = [
            {'consultorio_id': i['consultorio_id'], 'data': _data_str(i['data']), 'horario': _hora_str(i['horario']),
             'descricao': i.get('descricao') or '', 'criado_por': 'admin'}
            for i in liberados
            if (i['consultorio_id'], _data_str(i['data']), _hora_str(i['horario'])) not in ocupadas
        ]
        if a_criar:
            client.table('matriz_reservas_admin').insert(a_criar).execute()
        recriados = len(a_criar)

    client.table('matriz_replicacoes').update(
        {'desfeita_em': db.agora_iso()}
    ).eq('id', replicacao_id).execute()
    return {'desfeita': True, 'removidos': removidos, 'recriados': recriados,
            'canceladas_medico_nao_restauradas': rep.get('canceladas_medico') or 0}


# ---------- Visualizar agenda: células ----------

def _horarios_cobertos_pela_reserva(r: dict) -> list[str]:
    if r.get('tipo_reserva') == 'hora' and r.get('hora_inicio'):
        return template_service.horas_da_reserva_por_hora(_hora_str(r['hora_inicio']), r.get('quantidade_horas') or 1)
    return template_service.HORARIOS_POR_PERIODO.get(r.get('periodo'), [])


def _validar_celula(body):
    """Valida consultorio_id/data/horario do corpo; devolve (dados, erro)."""
    consultorio_id = body.get('consultorio_id')
    data_iso = body.get('data')
    horario = (body.get('horario') or '')[:5]
    if not consultorio_id or not data_iso or horario not in template_service.HORARIOS_DO_DIA:
        return None, ({'erro': 'consultorio_id, data e horario (um dos horários da grade) são obrigatórios.'}, 400)
    try:
        date.fromisoformat(data_iso)
    except ValueError:
        return None, ({'erro': 'Data inválida.'}, 400)
    return (consultorio_id, data_iso, horario), None


def _reserva_de_medico_na_celula(client, consultorio_id, data_iso, horario):
    """Nome do médico se há reserva REAL (não cancelada) cobrindo essa célula; senão None."""
    reservas = (client.table('reservas')
                .select('id,consultorio_id,data,tipo_reserva,hora_inicio,quantidade_horas,periodo,medico_id,medicos(nome)')
                .eq('consultorio_id', consultorio_id).eq('data', data_iso).neq('status', 'cancelada').execute().data)
    for r in reservas:
        if horario in _horarios_cobertos_pela_reserva(r):
            return (r.get('medicos') or {}).get('nome') or 'um médico'
    return None


def _celula_indisponivel_semana_padrao(consultorio_id, data_iso, horario):
    return template_service.esta_bloqueado(
        template_service.listar_bloqueios(), consultorio_id, template_service.dia_chave(data_iso), horario)


@admin_bp.route('/api/matriz/medicos', methods=['GET'])
@_admin
def api_matriz_medicos():
    """Lista de médicos para a tela "Reservar" da Visualizar agenda (04/11/2026):
    id, nome e saldo em horas (calculado do saldo em R$ já trazido, sem consulta
    extra por médico). A busca por nome é feita na própria tela."""
    preco_h = creditos_db.preco_hora_avulsa()
    lista = []
    for m in db.listar_medicos_ativos():
        if not m.get('nome'):
            continue
        saldo = float(m.get('saldo_creditos') or 0)
        lista.append({'id': m['id'], 'nome': m['nome'],
                      'saldo_horas': int(saldo // preco_h) if preco_h > 0 else 0})
    return {'medicos': lista}


@admin_bp.route('/api/matriz/reservar', methods=['POST'])
@_admin
def api_matriz_reservar():
    """Botão "Reservar" da Visualizar agenda (04/11/2026): o admin reserva 1 hora
    em nome de um médico. `debitar` (padrão verdadeiro) liga/desliga o débito no
    saldo de horas do cliente. Mesmas regras de conflito/data da reserva do
    médico (reserva_service.reservar_por_hora com criado_por_admin=True)."""
    body = request.get_json(force=True) or {}
    medico_id, consultorio_id = body.get('medico_id'), body.get('consultorio_id')
    data_reserva, horario = body.get('data'), body.get('horario')
    debitar = body.get('debitar', True) is not False
    # v161: agendar num horário que a Matriz deixou bloqueado/marcado: o bloqueio sai e a reserva real entra no lugar
    liberar_bloqueio = body.get('liberar_bloqueio') is True
    if not all([medico_id, consultorio_id, data_reserva, horario]):
        return {'erro': 'Escolha o médico, o consultório, o dia e o horário.'}, 400
    client = db.get_client()
    bloqueio_removido = []
    if liberar_bloqueio and _admin_perfil_total():
        bloqueio_removido = (client.table('matriz_reservas_admin').delete()
                             .eq('consultorio_id', consultorio_id).eq('data', data_reserva)
                             .eq('horario', str(horario)[:5]).execute().data) or []

    def _devolver_bloqueio():
        for b in bloqueio_removido:
            client.table('matriz_reservas_admin').insert({
                'consultorio_id': b['consultorio_id'], 'data': str(b['data'])[:10], 'horario': str(b['horario'])[:5],
                'descricao': b.get('descricao') or '', 'criado_por': b.get('criado_por') or 'admin-manual'}).execute()

    try:
        r = reserva_service.reservar_por_hora(medico_id, consultorio_id, data_reserva, str(horario)[:5], 1,
                                              criado_por_admin=True, debitar=debitar)
    except reserva_service.SaldoInsuficienteError as e:
        _devolver_bloqueio()
        return {'erro': f'Saldo insuficiente: o médico tem {e.horas_disponiveis}h e esta reserva precisa de '
                        f'{e.horas_necessarias}h. Desmarque "Debitar no saldo de horas do cliente" para reservar sem debitar.'}, 402
    except reserva_service.ConflitoDeReservaError as e:
        _devolver_bloqueio()
        return {'erro': str(e)}, 409
    except ValueError as e:
        _devolver_bloqueio()
        return {'erro': str(e)}, 400
    except Exception:
        _devolver_bloqueio()
        raise
    reserva = r['reserva']
    return {'status': 'reservado', 'reserva_id': reserva['id'], 'debitado': debitar,
            'saldo_horas': r['saldo_horas'], 'bloqueio_liberado': bool(bloqueio_removido)}, 201


@admin_bp.route('/api/matriz/remarcar', methods=['POST'])
@_admin_total
def api_matriz_remarcar():
    """v161 (17/12/2026) -- só perfil Administrador. Remarca UMA coisa da Visualizar agenda, de um jeito pontual (sem gerar
    matriz nova): (a) uma reserva de médico por hora -> vai para outra sala/dia/horário, mantendo horas e saldo
    (`reserva_id` + `destino`); ou (b) um horário que a Matriz deixou marcado/bloqueado (com ou sem nome) -> o bloqueio e o
    nome passam para a célula de destino (`origem` + `destino`)."""
    body = request.get_json(force=True) or {}
    destino, erro = _validar_celula(body.get('destino') or {})
    if erro:
        return erro
    cons_d, data_d, hora_d = destino
    reserva_id = body.get('reserva_id')
    if reserva_id:
        try:
            r = reserva_service.remarcar_reserva_admin(reserva_id, cons_d, data_d, hora_d,
                                                       avisar_medico=body.get('avisar_medico', True) is not False)
        except reserva_service.ConflitoDeReservaError as e:
            return {'erro': str(e)}, 409
        except ValueError as e:
            return {'erro': str(e)}, 400
        return {'status': 'remarcada', **r}
    origem, erro = _validar_celula(body.get('origem') or {})
    if erro:
        return erro
    cons_o, data_o, hora_o = origem
    if (cons_o, data_o, hora_o) == (cons_d, data_d, hora_d):
        return {'erro': 'O destino é o mesmo horário de origem.'}, 400
    client = db.get_client()
    bloqueio = (client.table('matriz_reservas_admin').select('id,descricao')
                .eq('consultorio_id', cons_o).eq('data', data_o).eq('horario', hora_o).execute().data)
    if not bloqueio:
        return {'erro': 'O horário de origem não está bloqueado nem marcado pela Matriz.'}, 404
    try:
        reserva_service._checar_data_nao_passada(data_d, hora_d)
    except ValueError as e:
        return {'erro': str(e)}, 400
    if _celula_indisponivel_semana_padrao(cons_d, data_d, hora_d):
        return {'erro': 'O destino é indisponível pela regra fixa (fim de semana/semana padrão).'}, 400
    if client.table('matriz_reservas_admin').select('id').eq('consultorio_id', cons_d).eq('data', data_d).eq('horario', hora_d).execute().data:
        return {'erro': 'O destino já está bloqueado pelo administrador.'}, 409
    medico = _reserva_de_medico_na_celula(client, cons_d, data_d, hora_d)
    if medico:
        return {'erro': f'O destino já tem reserva de {medico}.'}, 409
    nome = bloqueio[0].get('descricao') or ''
    client.table('matriz_reservas_admin').insert({'consultorio_id': cons_d, 'data': data_d, 'horario': hora_d,
                                                  'descricao': nome, 'criado_por': 'admin-manual'}).execute()
    client.table('matriz_reservas_admin').delete().eq('id', bloqueio[0]['id']).execute()
    return {'status': 'bloqueio_movido', 'descricao': nome}


@admin_bp.route('/api/matriz/reserva/<reserva_id>', methods=['GET'])
@_admin
def api_matriz_reserva_info(reserva_id):
    """Dados da reserva para a tela "Cancelar" da Visualizar agenda: médico,
    consultório, dia/horário e se o cancelamento ainda dá direito a reembolso
    (faltando 12h ou mais e tendo havido débito)."""
    reserva = db.get_reserva_by_id(reserva_id)
    if not reserva or reserva.get('status') == 'cancelada':
        return {'erro': 'Reserva não encontrada ou já cancelada.'}, 404
    medico = db.get_medico_by_id(reserva['medico_id']) or {}
    cons = db.get_client().table('consultorios').select('nome').eq('id', reserva['consultorio_id']).execute().data
    inicio = reserva_service._hora_inicio_da_reserva(reserva)
    qtd = reserva_service._quantidade_horas_da_reserva(reserva) or 1
    consumo = db.obter_transacao_consumo_da_reserva(reserva_id)
    houve_debito = bool(consumo) and abs(float(consumo.get('valor') or 0)) > 0
    return {
        'reserva_id': reserva_id, 'medico': medico.get('nome') or '—',
        'consultorio': cons[0]['nome'] if cons else '—',
        'data': _data_str(reserva['data']), 'hora_inicio': inicio,
        'hora_fim': db.somar_horas(inicio, qtd) if reserva.get('tipo_reserva') == 'hora' else None,
        'horas': qtd,
        'dentro_de_12h': reserva_service.reserva_dentro_de_12h(reserva),
        'houve_debito': houve_debito,
    }


@admin_bp.route('/api/matriz/reserva/cancelar', methods=['POST'])
@_admin
def api_matriz_reserva_cancelar():
    """Botão "Cancelar" da Visualizar agenda (04/11/2026). `reembolsar` (padrão
    verdadeiro): devolve as horas ao médico, exceto se faltar menos de 12h."""
    body = request.get_json(force=True) or {}
    reserva_id = body.get('reserva_id')
    if not reserva_id:
        return {'erro': 'Reserva não informada.'}, 400
    try:
        r = reserva_service.cancelar_reserva_admin(reserva_id, reembolsar=body.get('reembolsar', True) is not False)
    except ValueError as e:
        return {'erro': str(e)}, 400
    return {'status': 'cancelada', 'reembolsado': r['reembolsado'],
            'horas_reembolsadas': r['horas_reembolsadas'], 'dentro_de_12h': r['dentro_de_12h']}


@admin_bp.route('/api/matriz/celula/bloquear', methods=['POST'])
@_admin
def api_matriz_celula_bloquear():
    """Botão "Bloquear/desbloquear horários" (Visualizar agenda): se a célula
    está livre, bloqueia; se já está bloqueada pelo administrador, desbloqueia."""
    dados, erro = _validar_celula(request.get_json(force=True))
    if erro:
        return erro
    consultorio_id, data_iso, horario = dados
    client = db.get_client()

    removidos = (client.table('matriz_reservas_admin').delete()
                 .eq('consultorio_id', consultorio_id).eq('data', data_iso).eq('horario', horario)
                 .execute().data)
    if removidos:
        return {'status': 'liberado'}

    if _celula_indisponivel_semana_padrao(consultorio_id, data_iso, horario):
        return {'erro': 'Esse horário é indisponível pela regra fixa (fim de semana/semana padrão).'}, 400
    medico = _reserva_de_medico_na_celula(client, consultorio_id, data_iso, horario)
    if medico:
        return {'erro': f'Esse horário tem reserva de {medico}. Cancele a reserva antes de bloquear.'}, 409
    client.table('matriz_reservas_admin').insert({
        'consultorio_id': consultorio_id, 'data': data_iso, 'horario': horario,
        'descricao': '', 'criado_por': 'admin-manual',
    }).execute()
    return {'status': 'bloqueado', 'descricao': ''}


@admin_bp.route('/api/matriz/celula/nome', methods=['POST'])
@_admin
def api_matriz_celula_nome():
    """Botão direito numa célula: define (ou apaga) o nome do médico que vai
    usar o horário. Se a célula estava livre, ela passa a ficar bloqueada com
    esse nome. Nome vazio mantém o bloqueio e só apaga o nome."""
    body = request.get_json(force=True)
    dados, erro = _validar_celula(body)
    if erro:
        return erro
    consultorio_id, data_iso, horario = dados
    nome = (body.get('nome') or '').strip()[:80]
    client = db.get_client()

    atualizados = (client.table('matriz_reservas_admin')
                   .update({'descricao': nome, 'criado_por': 'admin-manual'})
                   .eq('consultorio_id', consultorio_id).eq('data', data_iso).eq('horario', horario)
                   .execute().data)
    if atualizados:
        return {'status': 'nome_salvo', 'descricao': nome}

    if _celula_indisponivel_semana_padrao(consultorio_id, data_iso, horario):
        return {'erro': 'Esse horário é indisponível pela regra fixa (fim de semana/semana padrão).'}, 400
    medico = _reserva_de_medico_na_celula(client, consultorio_id, data_iso, horario)
    if medico:
        return {'erro': f'Esse horário já tem reserva de {medico}.'}, 409
    if not nome:
        return {'status': 'sem_alteracao', 'descricao': ''}
    client.table('matriz_reservas_admin').insert({
        'consultorio_id': consultorio_id, 'data': data_iso, 'horario': horario,
        'descricao': nome, 'criado_por': 'admin-manual',
    }).execute()
    return {'status': 'bloqueado_com_nome', 'descricao': nome}


@admin_bp.route('/api/matriz/dia/ocultar', methods=['POST'])
@_admin
def api_matriz_dia_ocultar():
    """Botão "o" verde sobre cada dia: oculta/exibe o dia inteiro para os
    médicos (alterna). Devolve o novo estado."""
    data_iso = (request.get_json(force=True).get('data') or '')[:10]
    try:
        date.fromisoformat(data_iso)
    except ValueError:
        return {'erro': 'Data inválida.'}, 400
    client = db.get_client()
    removidos = client.table('dias_ocultos').delete().eq('data', data_iso).execute().data
    if removidos:
        return {'oculto': False, 'data': data_iso}
    client.table('dias_ocultos').insert({'data': data_iso}).execute()
    return {'oculto': True, 'data': data_iso}


# ---------------- Usuários do admin (22/10/2026) ----------------
_MASTER_MINUTOS = 15


def _master_liberado() -> bool:
    return session.get('admin_master_ate', 0) > datetime.now(timezone.utc).timestamp()


@admin_bp.route('/usuarios', methods=['GET', 'POST'])
@_admin_total
@limiter.limit("6 per minute", methods=["POST"])
def usuarios():
    """Lista de usuários -- só abre depois da senha master."""
    if not _master_liberado():
        erro = None
        if request.method == 'POST':
            from app.config import Config
            senha = request.form.get('master', '')
            if senha and secrets.compare_digest(senha, Config.ADMIN_MASTER_PASSWORD or ''):
                session['admin_master_ate'] = datetime.now(timezone.utc).timestamp() + _MASTER_MINUTOS * 60
                return redirect(url_for('admin.usuarios'))
            erro = 'Senha master incorreta.'
        return render_template('admin_usuarios_master.html', erro=erro)
    return render_template('admin_usuarios.html', usuarios=usuarios_admin.listar(),
                           meu_id=session.get('admin_usuario_id'), tabela_ok=usuarios_admin.tabela_ok())


def _gate_master(titulo):
    """Tela da senha master (mesma de Usuários, vale 15 min). Devolve a
    resposta a exibir enquanto não liberado, ou None se já liberado."""
    if _master_liberado():
        return None
    erro = None
    if request.method == 'POST' and request.form.get('master') is not None:
        from app.config import Config
        senha = request.form.get('master', '')
        if senha and secrets.compare_digest(senha, Config.ADMIN_MASTER_PASSWORD or ''):
            session['admin_master_ate'] = datetime.now(timezone.utc).timestamp() + _MASTER_MINUTOS * 60
            return redirect(request.path)
        erro = 'Senha master incorreta.'
    return render_template('admin_usuarios_master.html', erro=erro, titulo_gate=titulo)


@admin_bp.route('/backup', methods=['GET', 'POST'])
@_admin_total
@limiter.limit("6 per minute", methods=["POST"])
def backup():
    """Painel de Backup (pedido do Paulo em 25/10/2026): baixar um arquivo com
    TODOS os dados e restaurar a partir de um arquivo. Protegido pela senha master."""
    gate = _gate_master('Backup')
    if gate is not None:
        return gate
    from app.services import historico_service
    historico, hist_ok, hist_erro = [], True, None
    try:
        hist_ok = historico_service.tabela_ok()
        if hist_ok:
            historico = historico_service.listar()
    except Exception as e:
        hist_ok, hist_erro = False, str(e)[:200]
    return render_template('admin_backup.html', historico=historico, hist_ok=hist_ok, hist_erro=hist_erro, fuso_br=timezone(timedelta(hours=-3)))


@admin_bp.route('/backup/historico/guardar', methods=['POST'])
@_admin_total
@limiter.limit("6 per minute")
def backup_historico_guardar():
    from app.services import historico_service
    if not _master_liberado():
        return redirect(url_for('admin.backup'))
    try:
        r = historico_service.guardar_copia('manual', ignorar_trava=True)
        flash('Cópia guardada no histórico.' if r.get('ok') else f"Não guardou: {r.get('motivo')}", 'ok' if r.get('ok') else 'erro')
    except Exception as e:
        flash(f'Não foi possível guardar a cópia: {e}', 'erro')
    return redirect(url_for('admin.backup'))


@admin_bp.route('/backup/historico/<int:versao_id>/baixar', methods=['POST'])
@_admin_total
@limiter.limit("12 per minute")
def backup_historico_baixar(versao_id):
    from app.services import historico_service
    from flask import Response
    if not _master_liberado():
        return redirect(url_for('admin.backup'))
    achado = historico_service.obter_arquivo(versao_id)
    if not achado:
        flash('Versão não encontrada.', 'erro')
        return redirect(url_for('admin.backup'))
    arquivo, meta = achado
    nome = f"historico_lifemax_{meta['criado_em'].astimezone(timezone(timedelta(hours=-3))).strftime('%Y-%m-%d_%H-%M')}.json.gz"
    return Response(arquivo, mimetype='application/gzip', headers={'Content-Disposition': f'attachment; filename={nome}'})


@admin_bp.route('/backup/historico/<int:versao_id>/restaurar', methods=['POST'])
@_admin_total
@limiter.limit("3 per minute")
def backup_historico_restaurar(versao_id):
    from app.services import historico_service
    if not _master_liberado():
        return redirect(url_for('admin.backup'))
    if (request.form.get('confirmacao') or '').strip().upper() != 'RESTAURAR':
        flash('Para restaurar, digite RESTAURAR no campo de confirmação.', 'erro')
        return redirect(url_for('admin.backup'))
    try:
        r = historico_service.restaurar_versao(versao_id)
        print(f"[admin] histórico #{versao_id} RESTAURADO por admin_usuario_id={session.get('admin_usuario_id')}", flush=True)
        flash(f"Versão restaurada: {sum(r['gravadas'].values())} registros. Antes disso, a versão que estava no ar foi guardada "
              f"no histórico (#{r['copia_de_seguranca_id']}, origem 'antes_restaurar').", 'ok')
    except ValueError as e:
        flash(str(e), 'erro')
    return redirect(url_for('admin.backup'))


@admin_bp.route('/backup/baixar', methods=['POST'])
@_admin_total
@limiter.limit("6 per minute")
def backup_baixar():
    from app.services import backup_service
    if not _master_liberado():
        return redirect(url_for('admin.backup'))
    try:
        arquivo, resumo = backup_service.gerar_backup()
    except Exception as e:
        flash(f'Não foi possível gerar o backup: {e}', 'erro')
        return redirect(url_for('admin.backup'))
    from flask import Response
    nome = f"backup_lifemax_{datetime.now(timezone(timedelta(hours=-3))).strftime('%Y-%m-%d_%H-%M')}.json.gz"
    print(f"[admin] backup gerado por admin_usuario_id={session.get('admin_usuario_id')}: {sum(resumo.values())} linhas em {len(resumo)} tabelas")
    return Response(arquivo, mimetype='application/gzip',
                    headers={'Content-Disposition': f'attachment; filename={nome}'})


@admin_bp.route('/backup/restaurar', methods=['POST'])
@_admin_total
@limiter.limit("3 per minute")
def backup_restaurar():
    from app.services import backup_service
    if not _master_liberado():
        return redirect(url_for('admin.backup'))
    if (request.form.get('confirmacao') or '').strip().upper() != 'RESTAURAR':
        flash('Para restaurar, digite RESTAURAR no campo de confirmação.', 'erro')
        return redirect(url_for('admin.backup'))
    arq = request.files.get('arquivo')
    if not arq or not arq.filename:
        flash('Escolha o arquivo de backup.', 'erro')
        return redirect(url_for('admin.backup'))
    try:
        pacote = backup_service.ler_arquivo(arq.read())
        try:  # v128: guarda a versão atual antes de substituir (se o histórico existir)
            from app.services import historico_service
            if historico_service.tabela_ok():
                historico_service.guardar_copia('antes_restaurar', ignorar_trava=True)
        except Exception as e:
            print(f"[admin] cópia antes de restaurar falhou: {e}", flush=True)
        gravadas = backup_service.restaurar_backup(pacote)
        print(f"[admin] backup RESTAURADO por admin_usuario_id={session.get('admin_usuario_id')}: {sum(gravadas.values())} linhas")
        flash(f"Backup restaurado: {sum(gravadas.values())} registros em {len([t for t, n in gravadas.items() if n])} tabelas "
              f"(arquivo gerado em {str(pacote.get('gerado_em', ''))[:16].replace('T', ' ')} UTC).", 'ok')
    except ValueError as e:
        flash(str(e), 'erro')
    return redirect(url_for('admin.backup'))


@admin_bp.route('/valores', methods=['GET', 'POST'])
@_admin_total
def valores():
    """"Alterar valores" (pedido do Paulo em 25/10/2026): o admin edita o
    valor/hora de cada opção do quadro "Opções para contratação" do painel
    do médico (tabela pacotes_horas_avulsas) e publica."""
    pacotes = creditos_db.listar_pacotes_horas()
    digitados = {}
    if request.method == 'POST':
        novos = {}
        for p in pacotes:
            bruto = (request.form.get(f"valor_{p['horas']}") or '').strip().replace('R$', '').replace(' ', '')
            if ',' in bruto:
                bruto = bruto.replace('.', '').replace(',', '.')
            try:
                novos[int(p['horas'])] = float(bruto)
            except ValueError:
                novos[int(p['horas'])] = None
            digitados[int(p['horas'])] = request.form.get(f"valor_{p['horas']}") or ''
        validos, erro = creditos_db.validar_novos_valores_pacotes(pacotes, novos)
        if erro:
            flash(erro, 'erro')
        else:
            creditos_db.atualizar_valores_pacotes(validos)
            print(f"[admin] valores dos pacotes alterados por admin_usuario_id={session.get('admin_usuario_id')}: {validos}")
            flash('Novos valores publicados! Já aparecem no painel dos médicos.', 'ok')
            return redirect(url_for('admin.valores'))
    return render_template('admin_valores.html', pacotes=pacotes, digitados=digitados)


@admin_bp.route('/usuarios/novo', methods=['POST'])
@_admin_total
def usuarios_novo():
    if not _master_liberado():
        return redirect(url_for('admin.usuarios'))
    try:
        u = usuarios_admin.criar(request.form.get('nome'), request.form.get('email'), request.form.get('telefone'),
                                 request.form.get('perfil') or 'admin')
        r = usuarios_admin.enviar_link(u['id'])
        flash(f"Usuário cadastrado. " + (f"Link de acesso enviado para {r['email']}." if r['enviado']
              else f"Não foi possível enviar o e-mail (SMTP não configurado). Link para copiar: {r['link']}"), 'ok')
    except ValueError as e:
        flash(str(e), 'erro')
    return redirect(url_for('admin.usuarios'))


@admin_bp.route('/usuarios/<usuario_id>/link', methods=['POST'])
@_admin_total
def usuarios_link(usuario_id):
    if not _master_liberado():
        return redirect(url_for('admin.usuarios'))
    try:
        r = usuarios_admin.enviar_link(usuario_id)
        flash((f"Link de acesso enviado para {r['email']}." if r['enviado']
               else f"Não foi possível enviar o e-mail (SMTP não configurado). Link para copiar: {r['link']}"), 'ok')
    except ValueError as e:
        flash(str(e), 'erro')
    return redirect(url_for('admin.usuarios'))


@admin_bp.route('/usuarios/<usuario_id>/ativo', methods=['POST'])
@_admin_total
def usuarios_ativo(usuario_id):
    if not _master_liberado():
        return redirect(url_for('admin.usuarios'))
    if usuario_id == session.get('admin_usuario_id'):
        flash('Você não pode bloquear o próprio usuário.', 'erro')
    else:
        u = usuarios_admin.buscar_por_id(usuario_id)
        if u:
            usuarios_admin.definir_ativo(usuario_id, not u.get('ativo'))
            flash(f"Usuário {'ativado' if not u.get('ativo') else 'bloqueado'}.", 'ok')
    return redirect(url_for('admin.usuarios'))


@admin_bp.route('/definir-senha', methods=['GET', 'POST'])
@limiter.limit("8 per minute", methods=["POST"])
def definir_senha():
    token = request.args.get('token', '') or request.form.get('token', '')
    erro, sucesso = None, False
    reg = usuarios_admin.validar_token(token)
    if reg is None:
        erro = 'Esse link é inválido. Peça um novo ao administrador.'
    elif request.method == 'POST':
        senha, conf = request.form.get('senha', ''), request.form.get('confirmar_senha', '')
        if len(senha) < 6:
            erro = 'A senha precisa ter pelo menos 6 caracteres.'
        elif senha != conf:
            erro = 'As senhas não coincidem.'
        elif usuarios_admin.definir_senha(token, senha):
            sucesso = True
        else:
            erro = 'Esse link é inválido.'
    return render_template('admin_definir_senha.html', token=token, erro=erro, sucesso=sucesso, link_valido=reg is not None)
