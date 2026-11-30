from datetime import datetime, timedelta
from odoo import models, fields, api
from collections import defaultdict
from odoo.exceptions import UserError, AccessError

class WizardGenerateStockLedger(models.TransientModel):
    _name = 'wizard.generate.stock.ledger'
    _description = 'Wizard to Generate Stock Ledger Report'

    @api.model
    def default_get(self, fields):
        res = super().default_get(fields)
        return res

    def action_generate(self):
        self.env['balance.stock'].get_report_stock_akhir()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Stock Ledger',
            'res_model': 'balance.stock',
            'view_mode': 'tree',
            'target': 'current',
            'search_view_id': self.env.ref('dev_pos.view_balance_stock_search').id,
            'context': {},
        }

class ReportStockAkhir(models.Model):
    _name = 'balance.stock'
    _description = 'Report Stock Akhir Real'

    numbering = fields.Char(string="Nomor", tracking=True)
    date_stock = fields.Datetime(string='Date', tracking=True)
    reference = fields.Char(string='Reference', tracking=True)
    product_id = fields.Many2one('product.product', string='Product', tracking=True)
    location_id = fields.Many2one('stock.location', string="From", tracking=True)
    location_dest_id = fields.Many2one('stock.location', string="To", tracking=True)
    stock_in = fields.Float(string="Stock In", tracking=True, digits=(16,3))
    stock_out = fields.Float(string="Stock Out", tracking=True, digits=(16,3))
    # group_operator=False: jumlah Stock Akhir per grup tidak bermakna (itu saldo berjalan, bukan mutasi)
    stock_akhir = fields.Float(string="Stock Akhir", tracking=True, digits=(16,3), group_operator=False)

    # ------------------------------------------------------------------
    # Stock Akhir & Nomor dihitung ulang mengikuti filter user.
    # Nilai tersimpan (hasil Generate) dihitung dari SELURUH data; saat list difilter
    # (custom filter, search, group by) saldo berjalan dihitung ulang hanya dari baris
    # yang cocok dengan filter, per produk, urut tanggal lalu id (urutan Generate).
    # ------------------------------------------------------------------
    _RUNNING_FIELDS = ('stock_akhir', 'numbering')

    def _running_balance(self, ids_sql, ids_params, wanted_ids):
        """{id: (nomor, stock_akhir)} untuk `wanted_ids`, dihitung dari baris pada subquery `ids_sql`."""
        if not wanted_ids:
            return {}
        self.flush_model(['product_id', 'date_stock', 'stock_in', 'stock_out'])
        self.env.cr.execute(f"""
            SELECT id, num, saldo FROM (
                SELECT id,
                       ROW_NUMBER() OVER w AS num,
                       SUM(COALESCE(stock_in, 0) - COALESCE(stock_out, 0)) OVER w AS saldo
                FROM balance_stock
                WHERE id IN ({ids_sql})
                WINDOW w AS (PARTITION BY product_id ORDER BY date_stock, id
                             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
            ) t
            WHERE t.id = ANY(%s)
        """, list(ids_params) + [list(wanted_ids)])
        return {rid: (str(num), saldo or 0.0) for rid, num, saldo in self.env.cr.fetchall()}

    def _domain_subquery(self, domain):
        """Subquery SELECT id untuk domain (ikut record rules). Kompatibel tuple/SQL (Odoo 17.x)."""
        sub = self._search(domain or []).subselect()
        if isinstance(sub, tuple):
            return sub[0], list(sub[1])
        return sub.code, list(sub.params)

    @api.model
    def web_search_read(self, domain, specification, offset=0, limit=None, order=None, count_limit=None):
        result = super().web_search_read(domain, specification, offset=offset, limit=limit,
                                         order=order, count_limit=count_limit)
        fields_needed = [f for f in self._RUNNING_FIELDS if f in specification]
        records = result.get('records') or []
        if fields_needed and records:
            ids_sql, ids_params = self._domain_subquery(domain)
            running = self._running_balance(ids_sql, ids_params, [r['id'] for r in records])
            for rec in records:
                num, saldo = running.get(rec['id'], (rec.get('numbering'), rec.get('stock_akhir')))
                if 'numbering' in fields_needed:
                    rec['numbering'] = num
                if 'stock_akhir' in fields_needed:
                    rec['stock_akhir'] = saldo
        return result

    def export_data(self, fields_to_export):
        """Export ikut saldo yang dihitung ulang dari record yang diekspor (= hasil filter)."""
        result = super().export_data(fields_to_export)
        datas = result.get('datas') or []
        idx = {name: fields_to_export.index(name) for name in self._RUNNING_FIELDS if name in fields_to_export}
        if idx and self and len(datas) == len(self):
            running = self._running_balance('SELECT unnest(%s::int[])', [self.ids], self.ids)
            for record, row in zip(self, datas):
                num, saldo = running.get(record.id, (None, None))
                if num is None:
                    continue
                if 'numbering' in idx:
                    row[idx['numbering']] = num
                if 'stock_akhir' in idx:
                    row[idx['stock_akhir']] = saldo
        return result

    def get_report_stock_akhir(self):
        cr = self.env.cr

        # Hapus data lama
        cr.execute("TRUNCATE balance_stock RESTART IDENTITY CASCADE;")

        # Query yang mencakup semua pergerakan stock termasuk transfer internal
        cr.execute("""
            WITH stock_moves AS (
                SELECT
                    sml.id,
                    sml.product_id,
                    sml.date,
                    sml.reference,
                    sml.location_id,
                    sml.location_dest_id,
                    sml.quantity,
                    src.usage as src_usage,
                    src.complete_name as src_name,
                    dest.usage as dest_usage,
                    dest.complete_name as dest_name
                FROM stock_move_line sml
                JOIN stock_location src ON src.id = sml.location_id
                JOIN stock_location dest ON dest.id = sml.location_dest_id
                WHERE sml.state = 'done'
            )
            SELECT
                product_id,
                DATE(date) AS date_stock,
                reference,
                location_id,
                location_dest_id,
                -- Stock OUT: keluar dari internal (baik ke internal lain maupun non-internal)
                COALESCE(SUM(
                    CASE 
                        WHEN src_usage = 'internal' 
                        THEN quantity 
                        ELSE 0 
                    END
                ), 0) AS stock_out,
                -- Stock IN: masuk ke internal (baik dari internal lain maupun non-internal)
                COALESCE(SUM(
                    CASE 
                        WHEN dest_usage = 'internal'
                        THEN quantity 
                        ELSE 0 
                    END
                ), 0) AS stock_in
            FROM stock_moves
            GROUP BY product_id, DATE(date), reference, location_id, location_dest_id
            ORDER BY product_id, date_stock, reference;
        """)

        rows = cr.fetchall()

        # Hitung cumulative stock & bulk insert
        last_stock_per_product = {}
        numbering_per_product = {}
        bulk_data = []

        for product_id, date_stock, reference, location_id, location_dest_id, stock_out, stock_in in rows:
            last_stock = last_stock_per_product.get(product_id, 0.0)
            stock_akhir = last_stock + stock_in - stock_out
            last_stock_per_product[product_id] = stock_akhir

            numbering_per_product[product_id] = numbering_per_product.get(product_id, 0) + 1

            bulk_data.append({
                'numbering': str(numbering_per_product[product_id]),
                'date_stock': date_stock,
                'reference': reference,
                'product_id': product_id,
                'stock_in': stock_in,
                'stock_out': stock_out,
                'stock_akhir': stock_akhir,
                'location_id': location_id,
                'location_dest_id': location_dest_id
            })

        if bulk_data:
            self.env['balance.stock'].create(bulk_data)

    @api.model
    def _scheduler_generate_stock_report(self):
        self.get_report_stock_akhir()