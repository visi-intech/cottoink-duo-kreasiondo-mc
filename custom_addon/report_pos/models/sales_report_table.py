"""Data tabel report yang dipakai bersama oleh Excel (Print) dan Preview,
supaya isi keduanya selalu sama."""
import base64
import io
from datetime import datetime

import xlsxwriter

from odoo import fields, models
from odoo.exceptions import UserError

class Money(float):
    """Penanda nilai nominal di data tabel: Excel menulisnya sebagai angka berformat
    #,##0.00, Preview menampilkannya 1.234.567,00. Angka biasa (int/float) = qty/jumlah."""


# key preview -> (method builder, nama file Excel)
REPORT_TABLES = {
    'hourly': ('_table_hourly', 'Sales_Report_Hourly.xlsx'),
    'loyalty_customer': ('_table_loyalty_customer', 'Report_Loyalty_Customer.xlsx'),
    'history_loyalty_customer': ('_table_history_loyalty_customer', 'Report_History_Loyalty_Customer.xlsx'),
    'cashier_transaction': ('_table_cashier_transaction', 'Sales_Report_Cashier_Transaction.xlsx'),
    'settlement_end_of_day': ('_table_settlement_end_of_day', 'Sales_Report_Settlement_End_of_Day.xlsx'),
    'stock_counting': ('_table_stock_counting', 'Sales_Report_Stock_Counting.xlsx'),
    'sales_staff': ('_table_sales_staff', 'Sales_Report_Sales_Staff.xlsx'),  # sales_report_sales_staff.py
}


class SalesReportTable(models.TransientModel):
    _inherit = 'sales.report'

    # Filter store untuk semua Sales Report (kosong = semua store).
    # Nama tabel relasi dipertahankan dari versi Basket Analysis.
    vit_pos_config_ids = fields.Many2many(
        'pos.config', 'sales_report_basket_pos_config_rel', 'report_id', 'config_id',
        string='Store', help='Kosongkan untuk semua store.')

    def _store_domain(self, field='config_id'):
        return [(field, 'in', self.vit_pos_config_ids.ids)] if self.vit_pos_config_ids else []

    def _store_url_param(self):
        """Parameter URL untuk preview lama yang dibangun dari query string."""
        if not self.vit_pos_config_ids:
            return ''
        return '&config_ids=' + ','.join(str(i) for i in self.vit_pos_config_ids.ids)

    # ------------------------------------------------------------------ umum
    def _get_report_table(self, key):
        """Return dict: title, subtitle, header (list), rows (list of list)."""
        self.ensure_one()
        if key not in REPORT_TABLES:
            raise UserError("Report tidak dikenal: %s" % key)
        return getattr(self, REPORT_TABLES[key][0])()

    def _period_text(self, fmt="[ {} - {} ]"):
        return fmt.format(
            self.vit_date_from.strftime("%d/%m/%Y") if self.vit_date_from else '',
            self.vit_date_to.strftime("%d/%m/%Y") if self.vit_date_to else '')

    def _pos_order_domain(self, with_refs=True):
        domain = []
        if self.vit_date_from:
            domain.append(('date_order', '>=', self.vit_date_from))
        if self.vit_date_to:
            domain.append(('date_order', '<=', self.vit_date_to))
        if with_refs:
            account_move = self.env['account.move'].search([('name', '=', self.vit_invoice_no or False)], limit=1)
            if account_move:
                domain.append(('account_move', '=', account_move.id))
            if self.vit_pos_order_ref:
                domain.append(('name', '=', self.vit_pos_order_ref))
        return domain + self._store_domain()

    def _export_table_xlsx(self, key):
        table = self._get_report_table(key)
        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output)
        worksheet = workbook.add_worksheet()
        header_format = self.get_header_format(workbook)
        num_format = self.get_number_format(workbook)

        worksheet.write(0, 0, table['title'])
        worksheet.write(1, 0, table['subtitle'])
        worksheet.write(2, 0, "Dicetak Tanggal {}".format(fields.Date.today().strftime("%d %b %Y")))
        for col, title in enumerate(table['header']):
            worksheet.write(4, col, title, header_format)
        for row, values in enumerate(table['rows'], start=5):
            for col, value in enumerate(values):
                # angka/nominal ditulis sebagai Value (bukan teks) supaya bisa diolah di Excel
                if isinstance(value, Money):
                    worksheet.write_number(row, col, value, num_format)
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    worksheet.write_number(row, col, value)
                else:
                    worksheet.write(row, col, value)

        workbook.close()
        xlsx_data = output.getvalue()
        output.close()
        attachment = self.env['ir.attachment'].create({
            'name': REPORT_TABLES[key][1],
            'type': 'binary',
            'datas': base64.b64encode(xlsx_data),
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        })
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=true' % attachment.id,
            'target': 'new',
        }

    def _get_report_table_preview(self, key):
        """Data tabel untuk Preview: angka diformat jadi teks (tampilan sama seperti sebelumnya)."""
        table = dict(self._get_report_table(key))

        def cell(value):
            if isinstance(value, Money):
                return self.format_number(value)
            if isinstance(value, float) and not isinstance(value, bool):
                return ('%f' % value).rstrip('0').rstrip('.')
            return value
        table['rows'] = [[cell(v) for v in row] for row in table['rows']]
        return table

    def action_preview_report_table(self):
        """Tombol Preview generik; key report dari context 'report_preview_key'."""
        self.ensure_one()
        key = self.env.context.get('report_preview_key')
        if key == 'basket_analysis':
            self._basket_collect()  # validasi dulu di backend
        else:
            self._get_report_table(key)
        return {
            'type': 'ir.actions.act_url',
            'target': 'self',
            'url': '/sales/report/preview/%s/%s' % (key, self.id),
        }

    # -------------------------------------------------------------- builders
    def _table_hourly(self):
        if not self.vit_date_from or not self.vit_date_to:
            raise UserError("Tidak dapat menampilkan report. Mohon pilih Date From dan Date To")
        orders = self.env['pos.order'].search(self._pos_order_domain(with_refs=False))
        if not orders:
            raise UserError("Tidak ada data POS di periode tersebut.")

        local = {o.id: fields.Datetime.context_timestamp(self, o.date_order) for o in orders}
        tanggal_list = sorted({dt.date() for dt in local.values()})
        header = ["Jam"]
        for tgl in tanggal_list:
            tgl_str = tgl.strftime('%d/%m/%Y')
            header += [f"Qty-{tgl_str}", f"Trx-{tgl_str}", f"Sales-{tgl_str}"]

        rows = []
        for hour in range(24):
            values = [f"{hour:02d}"]
            for tgl in tanggal_list:
                order_filtered = orders.filtered(
                    lambda o: local[o.id].date() == tgl and local[o.id].hour == hour)
                total_qty = sum(order_filtered.mapped(lambda o: sum(o.lines.mapped('qty'))))
                total_trx = len(order_filtered)
                total_sales = sum(order_filtered.mapped('amount_total'))
                values += [total_qty or 0, total_trx, Money(total_sales or 0)]
            rows.append(values)
        return {'title': "Laporan History Penjualan", 'subtitle': self._period_text("[{} - {}]"),
                'header': header, 'rows': rows}

    def _table_loyalty_customer(self):
        customer = self.vit_customer_name_id
        domain = [('program_type', '=', 'loyalty')]
        if customer:
            domain.append(('partner_id', 'in', customer.ids))
        loyalty_card = self.env['loyalty.card'].search(domain)
        if not loyalty_card:
            raise UserError("Tidak ada data Loyalty pada customer tersebut.")
        loyalty_card = loyalty_card.sorted(key=lambda c: c.partner_id.name or '')

        rows = [[
            card.partner_id.customer_code or '',
            card.partner_id.name or '',
            card.partner_id.mobile or '',
            card.partner_id.name or '',
            Money(card.points or 0),
        ] for card in loyalty_card]
        subtitle = f"[{customer.customer_code} - {customer.name}]" if customer else 'All'
        return {'title': "Laporan Loyalty Customer", 'subtitle': subtitle,
                'header': ['Kode', 'Nama', 'Telepon', 'Program Name', 'Point Akhir'], 'rows': rows}

    def _table_history_loyalty_customer(self):
        customer = self.vit_customer_name_id
        if not customer:
            raise UserError("Tidak ada Customer yang dipilih.")
        loyalty = self.env['loyalty.card'].search([('partner_id', 'in', customer.ids), ('program_type', '=', 'loyalty')])
        loyalty_history = self.env['loyalty.history'].search([('card_id', 'in', loyalty.ids)], order='id desc')

        if self.vit_pos_config_ids:
            loyalty_history = loyalty_history.filtered(
                lambda h: h.pos_order_id.config_id in self.vit_pos_config_ids)
        rows = []
        for history in loyalty_history:
            date_order = history.pos_order_id.date_order
            local_date_order = ''
            if date_order:
                if isinstance(date_order, str):
                    date_order = fields.Datetime.from_string(date_order)
                if isinstance(date_order, datetime):
                    local_date_order = date_order.strftime('%d/%m/%Y %H:%M:%S')

            points_before = history.points_before
            points_after = history.points_after
            points_in = max(points_after - points_before, 0)
            points_out = max(points_before - points_after, 0)
            if not points_in and not points_out:
                continue
            rows.append([
                history.card_id.partner_id.customer_code or '',
                history.card_id.partner_id.name or '',
                history.card_id.display_name or '',
                local_date_order or '',
                history.pos_order_id.account_move.name or '',
                history.pos_order_id.name or '',
                history.pos_order_id.session_id.name or '',
                history.pos_order_id.config_id.name or '',
                Money(points_in or 0),
                Money(points_out or 0),
                Money(points_after or 0),
            ])
        subtitle = f"[{customer.customer_code or ''} - {customer.name or ''} - {customer.mobile or ''}]"
        return {'title': "Laporan History Loyalty Customer", 'subtitle': subtitle,
                'header': ['Kode', 'Nama', 'Program Name', 'Tanggal', 'Invoice No.', 'Order No.', 'Session',
                           'Kode Store', 'Masuk', 'Keluar', 'Akhir'],
                'rows': rows}

    def _table_cashier_transaction(self):
        orders = self.env['pos.order'].search(self._pos_order_domain())
        if not orders:
            raise UserError("Tidak ada data POS di periode tersebut.")
        if not self.vit_date_from or not self.vit_date_to:
            raise UserError("Tidak dapat menampilkan report. Mohon pilih Date From dan Date To")

        rows = []
        for order in orders:
            local_date_order = fields.Datetime.context_timestamp(self, order.date_order)
            for payment in order.payment_ids:
                rows.append([
                    order.user_id.name or '',
                    order.employee_id.name or '',
                    order.account_move.name or '',
                    order.name or '',
                    order.session_id.name or '',
                    local_date_order.strftime('%d/%m/%Y %H:%M:%S'),
                    order.config_id.name or '',
                    order.config_id.name or '',
                    payment.payment_method_id.name or '',
                    Money(payment.amount or 0),
                    payment.payment_date.strftime('%Y-%m-%d %H:%M:%S') if payment.payment_date else '',
                ])
        return {'title': "Laporan Transaksi Kasir", 'subtitle': self._period_text(),
                'header': ['User', 'Kasir', 'Invoice No.', 'Order No.', 'Session', 'Tanggal', 'Kode Store',
                           'Nama Store', 'Payment Method', 'Nominal', 'Tanggal Payment'],
                'rows': rows}

    def _table_settlement_end_of_day(self):
        domain = []
        if self.vit_date_from:
            domain.append(('start_date', '>=', self.vit_date_from))
        if self.vit_date_to:
            domain.append(('start_date', '<=', self.vit_date_to))
        end_shift = self.env['end.shift'].search(domain + self._store_domain('session_id.config_id'), order='id desc')
        if not end_shift:
            raise UserError("Tidak ada data Shift POS di periode tersebut.")
        if not self.vit_date_from or not self.vit_date_to:
            raise UserError("Tidak dapat menampilkan report. Mohon pilih Date From dan Date To")

        rows = []
        for shift in end_shift:
            for line in shift.line_ids:
                local_date = fields.Datetime.context_timestamp(self, line.payment_date) if line.payment_date else False
                rows.append([
                    shift.session_id.user_id.name or '',
                    local_date.strftime('%Y-%m-%d %H:%M:%S') if local_date else '',
                    shift.session_id.config_id.name or '',
                    shift.session_id.config_id.name or '',
                    line.payment_method_id.name or '',
                    Money(line.amount or 0),
                    Money(line.expected_amount or 0),
                    Money(line.amount_difference or 0),
                    shift.doc_num or '',
                    shift.session_id.name or '',
                ])
        return {'title': "Laporan Settlement", 'subtitle': self._period_text(),
                'header': ['User', 'Tanggal', 'Kode Store', 'Nama Store', 'Payment Method', 'Amount',
                           'Expected Amount', 'Amount Difference', 'Shift Number', 'Session'],
                'rows': rows}

    def _table_stock_counting(self):
        domain = [('state', '=', 'counted')]
        if self.vit_date_from:
            domain.append(('start_date', '>=', self.vit_date_from))
        if self.vit_date_to:
            domain.append(('start_date', '<=', self.vit_date_to))
        if self.vit_counting_no:
            domain.append(('doc_num', '=', self.vit_counting_no))
        if self.vit_pos_config_ids:
            domain.append(('warehouse_id', 'in', self.vit_pos_config_ids.mapped('picking_type_id.warehouse_id').ids))
        stock_counting = self.env['inventory.stock'].search(domain)
        if not stock_counting:
            raise UserError("Tidak ada data stock counting di periode tersebut.")
        if not self.vit_date_from or not self.vit_date_to:
            raise UserError("Tidak dapat menampilkan report. Mohon pilih Date From dan Date To")

        rows = []
        for stock in stock_counting:
            local_inventory_date = (fields.Datetime.context_timestamp(self, stock.inventory_date)
                                    if stock.inventory_date else False)
            for line in stock.inventory_counting_ids:
                rows.append([
                    stock.doc_num or '',
                    stock.warehouse_id.name or '',
                    stock.location_id.display_name or '',
                    local_inventory_date.strftime('%Y-%m-%d %H:%M:%S') if local_inventory_date else '',
                    line.product_id.name or '',
                    line.lot_id.name or '',
                    line.qty_hand or 0,
                    line.counted_qty or 0,
                    line.difference_qty or 0,
                    line.uom_id.name or '',
                ])
        return {'title': "Laporan Stock Counting", 'subtitle': self._period_text(),
                'header': ['Counting No.', 'Warehouse', 'Lokasi', 'Inventory Date', 'Product',
                           'Lot/Serial Number', 'On Hand', 'Counted', 'Difference', 'UOM'],
                'rows': rows}
