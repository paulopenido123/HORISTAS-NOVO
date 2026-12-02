-- v132: guarda até que prazo pago já foi "desligado" (Dora OFF), para o admin poder religar à mão sem o sistema desligar de novo.
alter table medicos add column if not exists dora_expirado_ate date;
