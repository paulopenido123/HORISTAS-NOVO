-- v141: cobrança avulsa gerada pelo admin (Faturamento > Gerar cobrança).
-- Guarda de onde veio o pagamento e quem gerou. O sistema funciona sem este SQL (só não mostra a lista
-- "Cobranças geradas" nem o rótulo "Cobrança avulsa" nas Receitas).
alter table pagamentos_pix add column if not exists origem text;
alter table pagamentos_pix add column if not exists criado_por text;
create index if not exists idx_pagamentos_pix_origem on pagamentos_pix (origem, criado_em desc);
