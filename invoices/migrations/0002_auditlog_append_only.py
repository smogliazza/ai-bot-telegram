from django.db import migrations

FORWARD = """
CREATE FUNCTION invoices_auditlog_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'invoices_auditlog is append-only';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER invoices_auditlog_append_only
BEFORE UPDATE OR DELETE ON invoices_auditlog
FOR EACH ROW EXECUTE FUNCTION invoices_auditlog_append_only();
"""

BACKWARD = """
DROP TRIGGER invoices_auditlog_append_only ON invoices_auditlog;
DROP FUNCTION invoices_auditlog_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [("invoices", "0001_initial")]

    operations = [migrations.RunSQL(FORWARD, BACKWARD)]
