from odoo import fields, models


class PosConfigInherit(models.Model):
    _inherit = 'pos.config'

    default_partner_id = fields.Many2one('res.partner', string="Select Customer")
    id_mc = fields.Char(string="ID MC", default=False)
    is_integrated = fields.Boolean(string="Integrated", tracking=True)
    is_updated = fields.Boolean(string="Updated", tracking=True)
    is_store = fields.Many2one('setting.config', string="Send Store")
    vit_trxid = fields.Char(string="Transaction ID", default=False)

    # Field yang dikirim sync PoS Config ke store: kalau diubah di MC, kirim ulang.
    VIT_SYNC_FIELDS = {'name', 'module_pos_hr', 'basic_employee_ids', 'advanced_employee_ids'}

    def write(self, vals):
        # Penulisan dari integrator (is_integrated / vit_trxid) tidak di-reset.
        if (self.VIT_SYNC_FIELDS.intersection(vals)
                and 'is_integrated' not in vals and 'vit_trxid' not in vals):
            vals = dict(vals, is_integrated=False)
        return super().write(vals)
