from odoo import api, fields, models
from odoo.exceptions import ValidationError


class VitReportToPendingWizard(models.TransientModel):
    _name = 'vit.report.to.pending.wizard'
    _description = 'Wizard Report TO Pending'

    date_from = fields.Date(string='Date From', required=True, default=fields.Date.context_today)
    date_to = fields.Date(string='Date To', required=True, default=fields.Date.context_today)
    # Nama tabel relasi dipendekkan (batas nama tabel PostgreSQL 63 karakter)
    status_ids = fields.Many2many(
        'vit.report.to.pending.status', 'vit_to_pending_wiz_status_rel', 'wizard_id', 'status_id',
        string='Status', default=lambda self: self._default_status_ids(),
        help='Bisa pilih lebih dari satu. ALL (atau dikosongkan) = semua status tanpa filter.')

    warehouse_ids = fields.Many2many(
        'stock.warehouse', 'vit_to_pending_wiz_wh_rel', 'wizard_id', 'warehouse_id',
        string='Store',
        help='Bisa pilih lebih dari satu. Kosongkan = semua store. TO ditampilkan kalau '
             'store pengirim atau penerimanya termasuk store yang dipilih.')

    @api.model
    def _default_status_ids(self):
        return self.env['vit.report.to.pending.status'].search([('code', '=', 'all')], limit=1)

    @api.onchange('status_ids')
    def _onchange_status_ids(self):
        """ALL dan status lain tidak boleh campur: pilih ALL -> status lain dibersihkan;
        pilih status lain -> ALL dilepas."""
        codes = self.status_ids.mapped('code')
        if 'all' in codes and len(codes) > 1:
            previous = self._origin.status_ids if self._origin else self.env['vit.report.to.pending.status']
            if 'all' in previous.mapped('code'):
                # ALL sudah terpilih sebelumnya lalu user menambah status lain -> lepas ALL
                self.status_ids = self.status_ids.filtered(lambda s: s.code != 'all')
            else:
                # user baru memilih ALL -> sisakan ALL saja
                self.status_ids = self.status_ids.filtered(lambda s: s.code == 'all')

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
            # kosong atau ALL = semua status
            'status': self.status_ids.mapped('code') or ['all'],
            # kosong = semua store
            'warehouse_ids': self.warehouse_ids.ids,
        }
        return self.env.ref('vit_report_to_pending.action_report_to_pending_xlsx').report_action(self, data=data)
