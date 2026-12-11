-- Diagnóstico "Horas na praça" (SOMENTE LEITURA -- não altera nada).
-- Neon > SQL Editor: cole e rode UMA consulta por vez (selecione só ela e clique Run).
-- Objetivo: somar as horas que os horistas têm HOJE e comparar com o que o relatório
-- (Admin > Horas > "Horas na praça") mostra.

-- 1) Preço da hora avulsa usado em todas as contas (menor pacote ativo)
select horas, valor_hora from pacotes_horas_avulsas where ativo order by horas;

-- 2) RESUMO: o número que o relatório mostra x a soma "exata" das horas dos clientes
with p as (select (select valor_hora from pacotes_horas_avulsas where ativo order by horas limit 1)::numeric as preco)
select
  (select preco from p)                                                         as preco_hora,
  count(*)                                                                      as clientes_total,
  count(*) filter (where m.saldo_creditos > 0)                                  as clientes_com_saldo,
  count(*) filter (where m.saldo_creditos < 0)                                  as clientes_saldo_negativo,
  round(sum(m.saldo_creditos),2)                                                as saldo_total_reais,
  sum(floor(m.saldo_creditos / (select preco from p)))::int                     as horas_no_relatorio,   -- conta feita pelo sistema (cada cliente arredondado pra baixo)
  round(sum(m.saldo_creditos) / (select preco from p), 2)                       as horas_soma_exata
from medicos m;

-- 3) Por cliente: saldo em R$, horas que o relatório conta e conferência com as movimentações
--    (diferenca_reais deve ser 0,00; se não for, o saldo gravado não bate com o extrato)
with p as (select (select valor_hora from pacotes_horas_avulsas where ativo order by horas limit 1)::numeric as preco),
mov as (
  select medico_id,
         coalesce(sum(valor),0)                                           as soma_movimentos_reais,
         coalesce(sum(quantidade_horas) filter (where tipo='compra'),0)   as horas_compradas,
         coalesce(sum(quantidade_horas) filter (where tipo='consumo'),0)  as horas_consumidas
  from creditos_transacoes where carteira='salas' group by medico_id
)
select m.nome, m.saldo_creditos as saldo_reais,
       floor(m.saldo_creditos / (select preco from p))::int               as horas_no_relatorio,
       round(m.saldo_creditos / (select preco from p), 2)                 as horas_exatas,
       coalesce(x.horas_compradas,0) as horas_compradas, coalesce(x.horas_consumidas,0) as horas_consumidas,
       round(m.saldo_creditos - coalesce(x.soma_movimentos_reais,0),2)    as diferenca_reais
from medicos m left join mov x on x.medico_id = m.id
where m.saldo_creditos <> 0 or coalesce(x.soma_movimentos_reais,0) <> 0
order by m.saldo_creditos desc;

-- 4) Os números do mês e do acumulado que o relatório mostra (contagem desde 22/10/2026)
select to_char(date_trunc('month', criado_em at time zone 'America/Sao_Paulo'),'YYYY-MM') as mes,
       coalesce(sum(quantidade_horas) filter (where tipo='compra'),0)  as vendidas,
       coalesce(sum(quantidade_horas) filter (where tipo='consumo'),0) as utilizadas,
       coalesce(sum(quantidade_horas) filter (where tipo='ajuste' and descricao ilike 'Reembolso por cancelamento%'),0) as reembolsadas
from creditos_transacoes
where carteira='salas' and criado_em >= '2026-10-22'
group by 1 order by 1;

-- 5) Últimas 30 movimentações (para ver se as compras/consumos mais novos estão entrando)
select to_char(t.criado_em at time zone 'America/Sao_Paulo','DD/MM HH24:MI') as quando, m.nome, t.tipo,
       t.quantidade_horas as horas, t.valor as reais, t.saldo_apos, t.descricao
from creditos_transacoes t join medicos m on m.id = t.medico_id
where t.carteira='salas' order by t.criado_em desc limit 30;
