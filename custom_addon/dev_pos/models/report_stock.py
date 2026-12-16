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
    # Lokasi internal pemilik baris ini (saldo dihitung per produk + lokasi ini).
    # Transfer internal A -> B jadi 2 baris: Stock Out di A dan Stock In di B.
    stock_location_id = fields.Many2one('stock.location', string="Location", index=True)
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
        self.flush_model(['product_id', 'stock_location_id', 'date_stock', 'stock_in', 'stock_out'])
        self.env.cr.execute(f"""
            SELECT id, num, saldo FROM (
                SELECT id,
                       ROW_NUMBER() OVER w AS num,
                       SUM(COALESCE(stock_in, 0) - COALESCE(stock_out, 0)) OVER w AS saldo
                FROM balance_stock
                WHERE id IN ({ids_sql})
                WINDOW w AS (PARTITION BY product_id, stock_location_id ORDER BY date_stock, id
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

        # Ledger per lokasi internal: setiap move line done menghasilkan
        #   - baris Stock Out untuk lokasi asal (kalau internal), dan
        #   - baris Stock In untuk lokasi tujuan (kalau internal).
        # Jadi transfer STKOKAS/Stock -> TRANS/Stock mengurangi saldo STKOKAS/Stock dan menambah
        # saldo TRANS/Stock (sebelumnya dihitung In + Out pada satu baris sehingga net 0).
        cr.execute("""
            WITH sml AS (
                -- Tanggal transaksi = Date Done (Effective Date) dokumen; move line tanpa picking
                -- (mis. inventory adjustment) pakai tanggal move line.
                SELECT sml.product_id, COALESCE(sp.date_done, sml.date) AS date, sml.reference,
                       sml.location_id, sml.location_dest_id,
                       sml.quantity, src.usage AS src_usage, dest.usage AS dest_usage
                FROM stock_move_line sml
                LEFT JOIN stock_picking sp ON sp.id = sml.picking_id
                JOIN stock_location src ON src.id = sml.location_id
                JOIN stock_location dest ON dest.id = sml.location_dest_id
                WHERE sml.state = 'done' AND sml.location_id <> sml.location_dest_id
            ), entries AS (
                SELECT product_id, date, reference, location_id, location_dest_id,
                       location_id AS stock_location_id, 0.0 AS qty_in, quantity AS qty_out
                FROM sml WHERE src_usage = 'internal'
                UNION ALL
                SELECT product_id, date, reference, location_id, location_dest_id,
                       location_dest_id AS stock_location_id, quantity AS qty_in, 0.0 AS qty_out
                FROM sml WHERE dest_usage = 'internal'
            )
            SELECT product_id, stock_location_id, date AS date_stock, reference,
                   location_id, location_dest_id,
                   COALESCE(SUM(qty_out), 0) AS stock_out,
                   COALESCE(SUM(qty_in), 0) AS stock_in
            FROM entries
            GROUP BY product_id, stock_location_id, date, reference, location_id, location_dest_id
            ORDER BY product_id, stock_location_id, date_stock, reference;
        """)

        rows = cr.fetchall()

        # Hitung cumulative stock per (produk, lokasi) & bulk insert
        last_stock = {}
        numbering = {}
        bulk_data = []

        for (product_id, stock_location_id, date_stock, reference, location_id, location_dest_id,
             stock_out, stock_in) in rows:
            key = (product_id, stock_location_id)
            stock_akhir = last_stock.get(key, 0.0) + stock_in - stock_out
            last_stock[key] = stock_akhir
            numbering[key] = numbering.get(key, 0) + 1

            bulk_data.append({
                'numbering': str(numbering[key]),
                'date_stock': date_stock,
                'reference': reference,
                'product_id': product_id,
                'stock_location_id': stock_location_id,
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