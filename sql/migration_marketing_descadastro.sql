-- v147: cliente que pediu para NÃO receber mensagens de marketing (link "clique aqui" no e-mail ou marcado pelo admin em Clientes).
-- O sistema funciona sem este SQL, mas sem ele não consegue gravar o pedido de descadastro.
alter table medicos add column if not exists nao_receber_marketing boolean not null default false;
alter table medicos add column if not exists nao_receber_marketing_em timestamptz;
alter table medicos add column if not exists nao_receber_marketing_origem text;
