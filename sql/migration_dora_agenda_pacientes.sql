-- v140: paciente do médico anexado a um horário da agenda ("Anexar paciente") -- só para quem usa a Dora.
-- Rode UMA vez no SQL Editor do Neon (depois de migration_dora_gratis.sql). Seguro rodar de novo.
-- Sem este SQL a agenda continua funcionando; só não dá para ligar um paciente cadastrado a um horário.
alter table horista_slots_ocupados add column if not exists paciente_id uuid references pacientes(id) on delete set null;
