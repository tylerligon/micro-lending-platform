-- Apply after 037_oversight_notes.sql with the existing trusted console account.
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_append_note TO 'console_operator'@'localhost';
GRANT EXECUTE ON PROCEDURE micro_lending_midterm_demo.sp_read_notes TO 'console_operator'@'localhost';
