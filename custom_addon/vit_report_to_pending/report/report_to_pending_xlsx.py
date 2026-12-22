from datetime import datetime, time, timedelta

import pytz

from odoo import fields, models
from odoo.tools import html2plaintext

TS_OUT_NAME = 'TS Out'

HEADERS = [
    'Kode Pengirim', 'Lokasi Pengirim', 'Kode Penerima', 'Lokasi Penerima',
    'Tanggal TO', 'TR NO', 'TO NO', 'TI NO', 'Status', 'Jenis Dokumen',
    'Tanggal Terima', 'Qty TS Out', 'Qty TS In', 'NOTE',
]
COLUMN_WIDTHS = [30, 28, 30, 28, 14, 20, 27, 27, 24, 15, 15, 12, 12, 40]

STATUS_NOT_SENT = 'Belum proses TS Out'
STATUS_SENT = 'Belum proses TS In'
STATUS_RECEIVED = 'Done'

# Pilihan filter status di wizard (key) -> nama status di report. 'all' = tanpa filter.
STATUS_FILTER = {
    'not_sent': STATUS_NOT_SENT,
    'sent': STATUS_SENT,
    'received': STATUS_RECEIVED,
}


class ReportToPendingXlsx(models.AbstractModel):
    _name = 'report.vit_report_to_pending.report_to_pending_xlsx'
    _inherit = 'report.report_xlsx.abstract'
    _description = 'Report TO Pending XLSX'

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    def _get_user_tz(self):
        return pytz.timezone(self.env.user.tz or 'Asia/Jakarta')

    def _local_date(self, value):
        """Datetime UTC dari database -> tanggal (date) di timezone user."""
        if not value:
            return False
        return pytz.utc.localize(value).astimezone(self._get_user_tz()).date()

    def _get_ts_out_pickings(self, date_from, date_to):
        """TS Out (bukan cancel) yang Scheduled Date-nya jatuh di date_from..date_to (tanggal lokal user)."""
        tz = self._get_user_tz()
        start = tz.localize(datetime.combine(date_from, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end = tz.localize(datetime.combine(date_to + timedelta(days=1), time.min)).astimezone(pytz.utc).replace(tzinfo=None)

        # vit_is_ts_out tidak disimpan di database, jadi operation type TS Out dicari lewat
        # fungsi yang sama dengan yang dipakai field itu (toleran huruf besar/kecil & spasi).
        picking = self.env['stock.picking']
        types = self.env['stock.picking.type'].with_context(active_test=False).search([]).filtered(
            lambda t: picking._vit_type_matches(t, TS_OUT_NAME))
        if not types:
            return picking
        return picking.search([
            ('picking_type_id', 'in', types.ids),
            ('state', '!=', 'cancel'),
            ('scheduled_date', '>=', start),
            ('scheduled_date', '<', end),
        ], order='scheduled_date, name')

    @staticmethod
    def _get_status(out, ts_in_done):
        """Status TO Pending.

        - Done                : TS In sudah di-validate (done).
        - Belum proses TS In  : TS Out sudah di-validate (done), TS In belum di-validate
                                (TS In Draft / Ready, atau belum terbentuk).
        - Belum proses TS Out : TS Out belum di-validate (draft; juga waiting/ready).
        """
        if ts_in_done:
            return STATUS_RECEIVED
        if out.state == 'done':
            return STATUS_SENT
        return STATUS_NOT_SENT

    @staticmethod
    def _wanted_statuses(status):
        """Kode filter dari wizard (list kode, atau satu kode) -> set nama status yang ditampilkan.
        Mengembalikan None (tanpa filter) kalau kosong atau memuat 'all'."""
        codes = [status] if isinstance(status, str) else list(status or [])
        if not codes or 'all' in codes:
            return None
        wanted = {STATUS_FILTER[c] for c in codes if c in STATUS_FILTER}
        return wanted or None  # semua kode tidak dikenal -> jangan menghasilkan laporan kosong

    def _get_rows(self, date_from, date_to, status='all', warehouse_ids=None):
        wanted = self._wanted_statuses(status)  # None = semua status
        stores = set(warehouse_ids or [])      # kosong = semua store
        rows = []
        for out in self._get_ts_out_pickings(date_from, date_to):
            # TS In dianggap diterima hanya kalau sudah di-validate (state done).
            ts_in_done = out.ts_in_ids.filtered(lambda r: r.state == 'done').sorted('scheduled_date')
            row_status = self._get_status(out, ts_in_done)
            if wanted and row_status not in wanted:
                continue
            sender_wh = out.vit_warehouse_id or out.location_id.warehouse_id
            receiver_wh = out.vit_warehouse_dest_id or out.location_dest_id.warehouse_id
            # Filter Store: tampilkan kalau store pengirim ATAU penerima termasuk yang dipilih
            if stores and sender_wh.id not in stores and receiver_wh.id not in stores:
                continue
            moves = out.move_ids_without_package
            # Qty TS In = total qty semua TS In (bukan cancel) dari TS Out ini. Yang sudah done memakai
            # quantity yang diterima; yang belum done (Draft / Ready) memakai Demand, karena quantity
            # baru terisi setelah user mengisi qty di TS In.
            ts_in_all = out.ts_in_ids.filtered(lambda r: r.state != 'cancel')
            qty_ts_in = sum(
                sum(ti.move_ids_without_package.mapped('quantity' if ti.state == 'done' else 'product_uom_qty'))
                for ti in ts_in_all)
            rows.append({
                'kode_pengirim': out.location_id.complete_name or '',
                'lokasi_pengirim': sender_wh.name or '',
                'kode_penerima': out.location_dest_id.complete_name or '',
                'lokasi_penerima': receiver_wh.name or '',
                'tanggal_to': self._local_date(out.scheduled_date),
                'tr_no': out.vit_transfer_request_id.doc_num or '',
                'to_no': out.name or '',
                'ti_no': ', '.join(ts_in_done.mapped('name')),
                'status': row_status,
                'jenis_dokumen': 'Transfer Out',
                # Tanggal Terima = Scheduled Date dokumen TS In (yang sudah done).
                'tanggal_terima': self._local_date(ts_in_done[:1].scheduled_date) if ts_in_done else False,
                'qty_ts_out': sum(moves.mapped('quantity' if out.state in ('assigned', 'done') else 'product_uom_qty')),
                'qty_ts_in': qty_ts_in,
                # Tab Note di TS Out (field Html) -> teks biasa.
                'note': (html2plaintext(out.note or '') or '').strip(),
            })
        return rows

    # ------------------------------------------------------------------
    # XLSX
    # ------------------------------------------------------------------
    def generate_xlsx_report(self, workbook, data, objs):
        data = data or {}
        date_from = fields.Date.to_date(data.get('date_from'))
        date_to = fields.Date.to_date(data.get('date_to'))
        rows = self._get_rows(date_from, date_to, data.get('status') or ['all'], data.get('warehouse_ids'))

        sheet = workbook.add_worksheet('TOPending')
        font = {'font_name': 'Calibri', 'font_size': 11}
        header_fmt = workbook.add_format(dict(font, bold=True, align='center', valign='vcenter',
                                              bg_color='#4472C4', font_color='#FFFFFF', border=1))
        text_fmt = workbook.add_format(dict(font, border=1))
        date_fmt = workbook.add_format(dict(font, border=1, num_format='yyyy-mm-dd', align='center'))
        num_fmt = workbook.add_format(dict(font, border=1, num_format='#,##0'))

        for col, (title, width) in enumerate(zip(HEADERS, COLUMN_WIDTHS)):
            sheet.write(0, col, title, header_fmt)
            sheet.set_column(col, col, width)
        sheet.freeze_panes(1, 0)

        for idx, r in enumerate(rows, start=1):
            sheet.write(idx, 0, r['kode_pengirim'], text_fmt)
            sheet.write(idx, 1, r['lokasi_pengirim'], text_fmt)
            sheet.write(idx, 2, r['kode_penerima'], text_fmt)
            sheet.write(idx, 3, r['lokasi_penerima'], text_fmt)
            self._write_date(sheet, idx, 4, r['tanggal_to'], date_fmt)
            sheet.write(idx, 5, r['tr_no'], text_fmt)
            sheet.write(idx, 6, r['to_no'], text_fmt)
            sheet.write(idx, 7, r['ti_no'], text_fmt)
            sheet.write(idx, 8, r['status'], text_fmt)
            sheet.write(idx, 9, r['jenis_dokumen'], text_fmt)
            self._write_date(sheet, idx, 10, r['tanggal_terima'], date_fmt)
            sheet.write_number(idx, 11, r['qty_ts_out'], num_fmt)
            sheet.write_number(idx, 12, r['qty_ts_in'], num_fmt)
            sheet.write(idx, 13, r['note'], text_fmt)

    @staticmethod
    def _write_date(sheet, row, col, value, fmt):
        if value:
            sheet.write_datetime(row, col, datetime.combine(value, time.min), fmt)
        else:
            sheet.write_blank(row, col, None, fmt)
