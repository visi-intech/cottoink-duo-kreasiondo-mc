import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class LogNote(models.Model):
    _name = "log.note"
    _description = "Log Note"

    vit_doc_type = fields.Char(string='Document Type')
    vit_trx_key = fields.Char(string='Transaction Key')
    vit_trx_date = fields.Datetime(string='Transaction Date')
    vit_sync_date = fields.Datetime(string='Sync Date')
    vit_sync_status = fields.Char(string='Sync Status')
    vit_sync_desc = fields.Text(string='Sync Description')
    vit_start_sync = fields.Datetime(string='Start Sync')
    vit_end_sync = fields.Datetime(string='End Sync')
    vit_duration = fields.Char(string='Duration')

    @api.autovacuum
    def _gc_old_log_notes(self):
        _logger.info("Running autovacuum for log.note...")

        # Ambil tanggal 2 bulan lalu
        try:
            limit_date = fields.Datetime.subtract(fields.Datetime.now(), months=2)
            domain = [('create_date', '<', fields.Datetime.to_string(limit_date))]
            records = self.sudo().search(domain)
            _logger.info(f"Found {len(records)} old log.note records to delete.")
            records.unlink()
        except Exception as e:
            _logger.error(f"Error during autovacuum for log.note: {e}")

    # Berapa hari log Success disimpan sebelum dihapus scheduler (bisa diubah lewat
    # System Parameter 'dev_pos.log_note_success_keep_days').
    SUCCESS_KEEP_DAYS_PARAM = 'dev_pos.log_note_success_keep_days'
    SUCCESS_KEEP_DAYS_DEFAULT = 1

    @api.model
    def _cron_delete_synced_log_notes(self):
        """Scheduler: hapus log yang datanya sudah berhasil ter-sync.
        1) Log Failed/Info yang sudah punya log Success lebih baru untuk dokumen yang
           sama (Document Type + Transaction Key sama) -> masalahnya sudah selesai.
        2) Log Success yang lebih lama dari N hari (default 1 hari).
        Log Failed yang belum pernah sukses TIDAK dihapus."""
        cr = self.env.cr
        cr.execute("""
            DELETE FROM log_note f
             USING log_note s
             WHERE f.vit_sync_status IS DISTINCT FROM 'Success'
               AND s.vit_sync_status = 'Success'
               AND s.vit_doc_type = f.vit_doc_type
               AND s.vit_trx_key = f.vit_trx_key
               AND s.id > f.id  -- Success dibuat SETELAH log gagal itu
        """)
        resolved = cr.rowcount

        try:
            keep_days = int(self.env['ir.config_parameter'].sudo().get_param(
                self.SUCCESS_KEEP_DAYS_PARAM, self.SUCCESS_KEEP_DAYS_DEFAULT))
        except (TypeError, ValueError):
            keep_days = self.SUCCESS_KEEP_DAYS_DEFAULT
        limit_date = fields.Datetime.subtract(fields.Datetime.now(), days=max(keep_days, 0))
        cr.execute("""
            DELETE FROM log_note
             WHERE vit_sync_status = 'Success'
               AND create_date < %s
        """, (limit_date,))
        success = cr.rowcount

        self.invalidate_model()
        _logger.info("Hapus log note ter-sync: %s Failed/Info yang sudah sukses, %s Success > %s hari.",
                     resolved, success, keep_days)
