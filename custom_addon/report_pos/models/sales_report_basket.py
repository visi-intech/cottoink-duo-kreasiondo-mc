import base64
import io
from collections import defaultdict
from datetime import datetime, time, timedelta

import pytz
import xlsxwriter

from odoo import fields, models
from odoo.exceptions import UserError


class SalesReportBasket(models.TransientModel):
    _inherit = 'sales.report'

    vit_pos_config_ids = fields.Many2many(
        'pos.config', 'sales_report_basket_pos_config_rel', 'report_id', 'config_id',
        string='Store', help='Kosongkan untuk semua store.')

    def _basket_utc_range(self):
        """Batas tanggal (lokal user) -> UTC naive untuk domain date_order."""
        tz = pytz.timezone(self.env.user.tz or 'Asia/Jakarta')
        start = tz.localize(datetime.combine(self.vit_date_from, time.min))
        end = tz.localize(datetime.combine(self.vit_date_to + timedelta(days=1), time.min))
        return (start.astimezone(pytz.utc).replace(tzinfo=None),
                end.astimezone(pytz.utc).replace(tzinfo=None))

    @staticmethod
    def _basket_store_label(config):
        warehouse = config.picking_type_id.warehouse_id
        # Location = kode gudang (warehouse) dari Operation Type POS
        return config.name, (warehouse.code or '')

    def _basket_collect(self):
        """Data Basket Analysis, dipakai Excel (Print) dan Preview."""
        self.ensure_one()
        if not self.vit_date_from or not self.vit_date_to:
            raise UserError("Tidak dapat menampilkan report. Mohon pilih Date From dan Date To")
        if self.vit_date_from > self.vit_date_to:
            raise UserError("Date From tidak boleh lebih besar dari Date To")

        utc_from, utc_to = self._basket_utc_range()
        domain = [
            ('date_order', '>=', utc_from),
            ('date_order', '<', utc_to),
            ('state', 'in', ('paid', 'done', 'invoiced')),
        ]
        if self.vit_pos_config_ids:
            domain.append(('config_id', 'in', self.vit_pos_config_ids.ids))
        orders = self.env['pos.order'].search(domain, order='date_order')
        if not orders:
            raise UserError("Tidak ada data POS di periode tersebut.")

        # data[config][tanggal] = {gross, disc, qty, net, basket}
        data = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
        for order in orders:
            day = fields.Datetime.context_timestamp(self, order.date_order).date()
            row = data[order.config_id][day]
            net = sum(order.lines.mapped('price_subtotal_incl'))
            row['net'] += net
            row['gross'] += net  # sementara Gross = Net, Disc = 0 (menunggu definisi disc)
            row['disc'] += 0.0
            row['qty'] += sum(order.lines.mapped('qty'))
            # Basket = jumlah transaksi (struk/invoice); order retur tidak dihitung sebagai basket
            if not order.lines.filtered('refunded_orderline_id') and net >= 0:
                row['basket'] += 1

        def with_ratio(vals):
            vals = dict(vals)
            basket = vals.get('basket', 0)
            vals['size'] = vals.get('net', 0) / basket if basket else 0.0
            vals['ratio'] = vals.get('qty', 0) / basket if basket else 0.0
            return vals

        configs = sorted(data.keys(), key=lambda c: c.name or '')
        stores = []
        grand = defaultdict(float)
        for config in configs:
            store, location = self._basket_store_label(config)
            days, total = [], defaultdict(float)
            for day in sorted(data[config]):
                vals = with_ratio(data[config][day])
                vals['date'] = day.strftime('%d/%m/%Y')
                days.append(vals)
                for key in ('gross', 'disc', 'qty', 'net', 'basket'):
                    total[key] += vals[key]
                    grand[key] += vals[key]
            stores.append({
                'label': f"Store : {store},  - Location : {location}",
                'code': location or config.name,
                'days': days,
                'total': with_ratio(total),
                'avg_ratio': sum(d['ratio'] for d in days) / len(days) if days else 0.0,
            })

        if len(configs) == 1:
            store, location = self._basket_store_label(configs[0])
            title = f"{configs[0].name}({location})" if location else configs[0].name
        else:
            title = self.env.company.name
        partner = self.env.company.partner_id
        return {
            'title': title,
            'city': partner.city or '',
            'country': partner.country_id.code or '',
            'period': '%s  -  %s' % (self.vit_date_from.strftime('%d-%b-%Y'),
                                     self.vit_date_to.strftime('%d-%b-%Y')),
            'stores': stores,
            'grand': with_ratio(grand),
            'printed_by': self.env.user.name,
            'printed_at': fields.Datetime.context_timestamp(
                self, fields.Datetime.now()).strftime('%d/%m/%Y %I:%M %p'),
        }

    def action_generate_sales_report_basket_analysis(self):
        report = self._basket_collect()

        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output)
        ws = workbook.add_worksheet('Basket Analysis')
        f = self._basket_formats(workbook)

        ws.set_column(0, 0, 22)
        ws.set_column(1, 7, 15)

        ws.write(0, 0, report['title'], f['title'])
        ws.write(2, 0, report['city'])
        ws.write(3, 0, report['country'])
        ws.set_row(4, 6)
        for col in range(8):
            ws.write_blank(4, col, None, f['line'])

        ws.write(6, 0, 'Basket Analysis', f['report_title'])
        ws.write(7, 0, 'Period', f['period'])
        ws.write(7, 1, report['period'], f['period'])

        headers = ['Date', 'Gross', 'Disc', 'Qty', 'Net', 'Basket', 'Basket Size', 'Ratio']
        for col, title_col in enumerate(headers):
            ws.write(9, col, title_col, f['header_left'] if col == 0 else f['header'])

        row = 11
        for store in report['stores']:
            ws.merge_range(row, 0, row, 7, store['label'], f['store'])
            row += 2
            for vals in store['days']:
                ws.write(row, 0, vals['date'], f['text'])
                ws.write(row, 1, vals['gross'], f['num'])
                ws.write(row, 2, vals['disc'], f['num'])
                ws.write(row, 3, vals['qty'], f['num'])
                ws.write(row, 4, vals['net'], f['num'])
                ws.write(row, 5, vals['basket'], f['num'])
                ws.write(row, 6, vals['size'], f['num'])
                ws.write(row, 7, vals['ratio'], f['dec'])
                row += 1

            row += 1
            ws.write(row, 0, f"Total {store['code']}", f['total_label'])
            self._basket_write_totals(ws, row, store['total'], f['total'])
            row += 1
            for col in range(8):
                ws.write_blank(row, col, None, f['line'])
            row += 2
            ws.write(row, 0, f"Daily AVG Ratio {store['code']}", f['total_label'])
            ws.write(row, 2, store['avg_ratio'], f['dec_bold'])
            row += 2

        for col in range(8):
            ws.write_blank(row, col, None, f['line'])
        row += 2
        ws.write(row, 0, 'Grand Total', f['grand_label'])
        self._basket_write_totals(ws, row, report['grand'], f['grand'])
        row += 3
        ws.write(row, 0, f"Printed By : {report['printed_by']}")
        ws.write(row, 3, report['printed_at'])

        workbook.close()
        attachment = self.env['ir.attachment'].create({
            'name': 'Sales_Report_Basket_Analysis.xlsx',
            'type': 'binary',
            'datas': base64.b64encode(output.getvalue()),
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        })
        output.close()
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=true' % attachment.id,
            'target': 'new',
        }

    @staticmethod
    def _basket_write_totals(ws, row, vals, fmt):
        basket = vals['basket']
        ws.write(row, 1, vals['gross'], fmt)
        ws.write(row, 2, vals['disc'], fmt)
        ws.write(row, 3, vals['qty'], fmt)
        ws.write(row, 4, vals['net'], fmt)
        ws.write(row, 5, basket, fmt)
        ws.write(row, 6, vals['net'] / basket if basket else 0.0, fmt)

    @staticmethod
    def _basket_formats(workbook):
        num = '#,##0'
        return {
            'title': workbook.add_format({'bold': True, 'font_size': 13}),
            'report_title': workbook.add_format({'bold': True, 'font_size': 18}),
            'period': workbook.add_format({'font_size': 13}),
            'line': workbook.add_format({'bottom': 2}),
            'header': workbook.add_format({'align': 'right', 'bottom': 2}),
            'header_left': workbook.add_format({'align': 'left', 'bottom': 2}),
            'store': workbook.add_format({'bold': True, 'font_size': 13, 'bg_color': '#FFFFCC'}),
            'text': workbook.add_format({'align': 'left'}),
            'num': workbook.add_format({'num_format': num}),
            'dec': workbook.add_format({'num_format': '0.00'}),
            'dec_bold': workbook.add_format({'num_format': '0.00', 'bold': True}),
            'total_label': workbook.add_format({'bold': True}),
            'total': workbook.add_format({'num_format': num}),
            'grand_label': workbook.add_format({'bold': True, 'align': 'center'}),
            'grand': workbook.add_format({'num_format': num, 'bold': True}),
        }
