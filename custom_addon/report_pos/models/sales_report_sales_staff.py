"""Daily Sales Summary By Date & Sales Staff.

Sales staff diambil dari pos.order.line.user_id (Salesperson, hr.employee) yang
ditambahkan modul dev_pos (di store: salesperson_pos_order_line / integrasi_pos). report_pos tidak
depend ke modul itu, jadi keberadaan field dicek saat runtime.
"""
import base64
import io
from collections import defaultdict

import xlsxwriter

from odoo import fields, models
from odoo.exceptions import UserError

NO_STAFF = '-No Sales Staff-'
KEYS = ('qty', 'gross', 'disc', 'net')


class SalesReportSalesStaff(models.TransientModel):
    _inherit = 'sales.report'

    # ------------------------------------------------------------------ data
    @staticmethod
    def _staff_line_amounts(line):
        """Return (gross, disc, net) satu baris order, semuanya termasuk pajak.

        Net = price_subtotal_incl. Gross = harga sebelum diskon baris,
        Disc = Gross - Net.
        """
        net = line.price_subtotal_incl
        discount = line.discount or 0.0
        if discount and discount < 100:
            gross = net / (1 - discount / 100.0)
        elif discount >= 100:
            # diskon 100%: net 0, gross pakai harga jual x qty
            gross = line.price_unit * line.qty
        else:
            gross = net
        return gross, gross - net, net

    @staticmethod
    def _staff_store_code(config):
        """'STKKS - Store Kota Kasablanka' -> 'STKKS'."""
        return (config.name or '').split(' - ')[0].strip()

    def _staff_collect(self):
        """Data report, dipakai Excel (Print) dan Preview."""
        self.ensure_one()
        if not self.vit_date_from or not self.vit_date_to:
            raise UserError("Tidak dapat menampilkan report. Mohon pilih Date From dan Date To")
        if self.vit_date_from > self.vit_date_to:
            raise UserError("Date From tidak boleh lebih besar dari Date To")

        line_model = self.env['pos.order.line']
        if 'user_id' not in line_model._fields:
            raise UserError("Field Salesperson di POS Order Line tidak ada. "
                            "Pastikan modul dev_pos terinstall.")

        utc_from, utc_to = self._basket_utc_range()
        domain = [
            ('order_id.date_order', '>=', utc_from),
            ('order_id.date_order', '<', utc_to),
            ('order_id.state', 'in', ('paid', 'done', 'invoiced')),
        ]
        if self.vit_pos_config_ids:
            domain.append(('order_id.config_id', 'in', self.vit_pos_config_ids.ids))
        lines = line_model.search(domain)
        if not lines:
            raise UserError("Tidak ada data POS di periode tersebut.")

        # data[config][tanggal][employee_id] = {qty, gross, disc, net}
        data = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: defaultdict(float))))
        local_day = {}
        for line in lines:
            order = line.order_id
            if order.id not in local_day:
                local_day[order.id] = fields.Datetime.context_timestamp(self, order.date_order).date()
            # .id saja: tidak membaca record hr.employee (hindari AccessError user non-HR)
            vals = data[order.config_id][local_day[order.id]][line.user_id.id or False]
            gross, disc, net = self._staff_line_amounts(line)
            vals['qty'] += line.qty
            vals['gross'] += gross
            vals['disc'] += disc
            vals['net'] += net

        emp_ids = {emp for days in data.values() for staff in days.values() for emp in staff if emp}
        names = {e.id: e.name for e in self.env['hr.employee'].sudo().browse(list(emp_ids))}

        stores, grand = [], defaultdict(float)
        for config in sorted(data, key=lambda c: c.name or ''):
            _store, location = self._basket_store_label(config)
            code = self._staff_store_code(config)
            days, store_total = [], defaultdict(float)
            for day in sorted(data[config]):
                staff_rows, day_total = [], defaultdict(float)
                for emp_id, vals in data[config][day].items():
                    staff_rows.append(dict(vals, name=names.get(emp_id, NO_STAFF) if emp_id else NO_STAFF))
                    for key in KEYS:
                        day_total[key] += vals[key]
                staff_rows.sort(key=lambda r: (r['name'] == NO_STAFF, r['name'].lower()))
                days.append({
                    'date': day.strftime('%d-%b-%y'),
                    'total_label': 'Total %s' % day.strftime('%d-%b-%Y'),
                    'staff': staff_rows,
                    'total': day_total,
                })
                for key in KEYS:
                    store_total[key] += day_total[key]
            stores.append({
                'label': "Store : %s, Location : %s" % (config.name, location),
                'total_label': "Total %s - %s" % (code, location) if location else "Total %s" % code,
                'days': days,
                'total': store_total,
            })
            for key in KEYS:
                grand[key] += store_total[key]

        configs = sorted(data, key=lambda c: c.name or '')
        if len(configs) == 1:
            title = configs[0].name
        else:
            title = self.env.company.name
        return {
            'title': title,
            'period': '%s  -  %s' % (self.vit_date_from.strftime('%d-%b-%Y'),
                                     self.vit_date_to.strftime('%d-%b-%Y')),
            'stores': stores,
            'grand': grand,
            'printed_by': self.env.user.name,
            'printed_at': fields.Datetime.context_timestamp(
                self, fields.Datetime.now()).strftime('%d/%m/%Y %I:%M %p'),
        }

    # --------------------------------------------------------------- preview
    def _table_sales_staff(self):
        report = self._staff_collect()
        fmt = self.format_number

        def nums(vals):
            return [fmt(vals['qty']), fmt(vals['gross']), fmt(vals['disc']), fmt(vals['net'])]

        rows = []
        for store in report['stores']:
            for day in store['days']:
                for staff in day['staff']:
                    rows.append([store['label'], day['date'], staff['name']] + nums(staff))
                rows.append(['', '', day['total_label']] + nums(day['total']))
            rows.append(['', '', store['total_label']] + nums(store['total']))
        rows.append(['', '', 'Grand Total'] + nums(report['grand']))
        return {
            'title': "Daily Sales Summary By Date & Sales Staff - %s" % report['title'],
            'subtitle': "Period : %s" % report['period'],
            'header': ['Store', 'Sales Date', 'Sales Staff', 'Qty', 'Gross', 'Disc', 'Net'],
            'rows': rows,
        }

    # ----------------------------------------------------------------- excel
    def action_generate_sales_report_sales_staff(self):
        report = self._staff_collect()

        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output)
        ws = workbook.add_worksheet('Sales Staff')
        f = self._basket_formats(workbook)
        f['date'] = workbook.add_format({'bold': True, 'italic': True})
        f['staff'] = workbook.add_format({'align': 'left', 'indent': 1})

        ws.set_column(0, 0, 38)
        ws.set_column(1, 4, 16)

        ws.write(0, 0, report['title'], f['title'])
        ws.set_row(2, 6)
        for col in range(5):
            ws.write_blank(2, col, None, f['line'])
        ws.write(4, 0, 'Daily Sales Summary By Date & Sales Staff', f['report_title'])
        ws.write(5, 0, 'Period : %s' % report['period'], f['period'])

        headers = ['Sales Staff', 'Qty', 'Gross', 'Disc', 'Net']
        for col, title_col in enumerate(headers):
            ws.write(7, col, title_col, f['header_left'] if col == 0 else f['header'])

        def write_nums(row, vals, fmt):
            for col, key in enumerate(KEYS, start=1):
                ws.write_number(row, col, vals[key], fmt)

        row = 9
        for store in report['stores']:
            ws.merge_range(row, 0, row, 4, store['label'], f['store'])
            row += 2
            for day in store['days']:
                ws.write(row, 0, 'Sales Date: %s' % day['date'], f['date'])
                row += 1
                for staff in day['staff']:
                    ws.write(row, 0, staff['name'], f['staff'])
                    write_nums(row, staff, f['num'])
                    row += 1
                ws.write(row, 0, day['total_label'], f['total_label'])
                write_nums(row, day['total'], f['total'])
                row += 2
            ws.write(row, 0, store['total_label'], f['total_label'])
            write_nums(row, store['total'], f['grand'])
            row += 1
            for col in range(5):
                ws.write_blank(row, col, None, f['line'])
            row += 2

        if len(report['stores']) > 1:
            ws.write(row, 0, 'Grand Total', f['total_label'])
            write_nums(row, report['grand'], f['grand'])
            row += 2
        row += 1
        ws.write(row, 0, 'Printed By : %s' % report['printed_by'])
        ws.write(row, 2, report['printed_at'])

        workbook.close()
        attachment = self.env['ir.attachment'].create({
            'name': 'Sales_Report_Sales_Staff.xlsx',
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
