# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class VitReportToPendingWizard(models.TransientModel):
    _name = 'vit.report.to.pending.wizard'
    _description = 'Wizard Report TO Pending'

    date_from = fields.Date(string='Date From', required=True, default=fields.Date.context_today)
    date_to = fields.Date(string='Date To', required=True, default=fields.Date.context_today)
    status = fields.Selection([
        ('all', 'ALL'),
        ('not_sent', 'Belum dikirim'),
        ('sent', 'Sudah dikirim'),
        ('received', 'Sudah diterima'),
    ], string='Status', required=True, default='all',
        help='ALL: semua status tanpa filter. Status lain hanya menampilkan TS Out dengan status tersebut.')

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for wizard in self:
            if wizard.date_from and wizard.date_to and wizard.date_from > wizard.date_to:
                raise ValidationError('Date From tidak boleh lebih besar dari Date To.')

    def action_print_xlsx(self):
        self.ensure_one()
        data = {
            'date_from': fields.Date.to_string(self.date_from),
            'date_to': fields.Date.to_string(self.date_to),
            'status': self.status or 'all',
        }
        return self.env.ref('vit_report_to_pending.action_report_to_pending_xlsx').report_action(self, data=data)
