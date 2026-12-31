"""Scheduled action (cron) untuk sync MC <-> Store.

Setiap job menjalankan langkah yang sama dengan menu Manual Sync, ke semua store
yang Linked Server. Semua job memakai satu kunci global (advisory lock PostgreSQL)
sehingga dua sync tidak pernah berjalan bersamaan; kalau kunci sedang dipakai,
job dijadwalkan ulang beberapa menit kemudian.
"""
import logging
from datetime import timedelta

from odoo import fields, models

_logger = logging.getLogger(__name__)

# Kunci advisory PostgreSQL bersama untuk semua job sync (angka bebas, asal unik).
SYNC_LOCK_KEY = 7810_2026
RETRY_MINUTES = 2

# job -> (judul, [method setting.config berurutan]); urutan sama dengan Manual Sync.
SYNC_JOBS = {
    # ---------------- Master Console -> Store Server ----------------
    'master_employee': ('Master Employee', ['create_master_employee']),
    'master_item': ('Master Item', ['create_master_item_utility', 'create_master_items']),
    'master_pricelist': ('Master Pricelist', ['create_master_pricelist']),
    'master_warehouse_location': ('Master Warehouse & Location',
                                  ['create_location', 'create_master_operation_type', 'create_list_warehouse']),
    'discount_promo': ('Discount & Promo', ['create_master_discount', 'update_master_discount']),
    'master_pos_config': ('Master PoS Config', ['create_payment_method_pos_config_journal_invoicing']),
    # tarik poin Store -> MC dulu sebelum update MC -> Store (sama dengan Manual Sync)
    'voucher_loyalty': ('Voucher & Loyalty',
                        ['create_voucher_loyalty', 'update_voucher_loyalty_store_to_mc',
                         'update_voucher_loyalty_mc_to_store']),
    'goods_issue': ('Goods Issue', ['transfer_goods_issue_from_mc_to_store']),
    'goods_receipts': ('Goods Receipts', ['transfer_goods_receipt_from_mc_to_store']),
    'ts_in': ('TS In', ['transfer_ts_in']),
    # Customer: tag dulu, lalu customer (sama dengan Manual Sync 'Master Customer & Tag')
    'customer_mc_to_store': ('Master Customer & Tag (MC to Store)',
                             ['create_master_tags', 'create_master_customers_from_mc_to_store']),
    # ---------------- Store Server -> Master Console ----------------
    'customer_to_mc': ('Master Customer (Store to MC)', ['create_master_customers_from_ss_to_mc']),
    'shift': ('Shift', ['create_end_of_shift']),
    # session dulu (order mengacu ke session), lalu order + validasi invoice
    'session_pos_order': ('Session & PoS Order', ['create_update_session_pos', 'transfer_pos_order_invoice']),
    'ts_out': ('TS Out', ['transfer_ts_out']),
    'validate_ts_in': ('Validate TS In', ['validate_transfer_ts_in']),
}


class SettingConfigScheduler(models.Model):
    _inherit = 'setting.config'

    def cron_sync(self, job):
        """Dipanggil scheduled action: model.cron_sync('<job>')."""
        title, methods = SYNC_JOBS[job]
        cr = self.env.cr
        # Lock level transaksi: otomatis lepas saat cron commit/rollback.
        cr.execute("SELECT pg_try_advisory_xact_lock(%s)", (SYNC_LOCK_KEY,))
        if not cr.fetchone()[0]:
            cron = self.env.ref(f'dev_pos.ir_cron_sync_{job}', raise_if_not_found=False)
            if cron:
                cron._trigger(fields.Datetime.now() + timedelta(minutes=RETRY_MINUTES))
            _logger.info("Sync %s di-skip: sync lain masih berjalan, dicoba lagi %s menit lagi.",
                         title, RETRY_MINUTES)
            return

        try:
            mc_client, ss_clients = self.get_config(False)
        except Exception as e:  # mis. konfigurasi MC / store belum diisi
            _logger.warning("Sync %s di-skip: %s", title, e)
            return
        if not mc_client or not ss_clients:
            _logger.info("Sync %s di-skip: MC atau store belum terkonfigurasi / tidak terhubung.", title)
            return

        _logger.info("Sync %s mulai (%s store).", title, len(ss_clients))
        for method in methods:
            try:
                with cr.savepoint():
                    getattr(self, method)(mc_client, ss_clients, False, False)
            except Exception as e:
                # satu langkah gagal tidak menghentikan langkah berikutnya
                _logger.exception("Sync %s / %s gagal", title, method)
                self._log_scheduler_failed(title, method, e)
        _logger.info("Sync %s selesai.", title)

    def _log_scheduler_failed(self, title, method, error):
        try:
            now = fields.Datetime.now()
            with self.env.cr.savepoint():
                self.env['log.note'].sudo().create({
                    'vit_doc_type': f'Scheduler {title}',
                    'vit_trx_key': method,
                    'vit_trx_date': now,
                    'vit_sync_date': now,
                    'vit_sync_status': 'Failed',
                    'vit_sync_desc': f"[Scheduler {title}] langkah {method} gagal: {error}",
                })
        except Exception:
            _logger.exception("Gagal membuat log note scheduler %s", title)
