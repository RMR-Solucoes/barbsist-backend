-- Rollback APENAS apos backup dos dados do novo canal e autorizacao explicita.
BEGIN;
DROP TRIGGER IF EXISTS bs_push_agenda_capture ON agendamentos;
DROP FUNCTION IF EXISTS bs_push_registrar_agenda();
DROP TABLE IF EXISTS bs_push_entregas;
DROP TABLE IF EXISTS bs_push_avisos;
DROP TABLE IF EXISTS bs_push_agenda_estado;
DROP TABLE IF EXISTS bs_push_reservas;
DROP TABLE IF EXISTS bs_push_dispositivos;
DROP TABLE IF EXISTS bs_push_suporte;
DROP TABLE IF EXISTS bs_push_config;
COMMIT;
