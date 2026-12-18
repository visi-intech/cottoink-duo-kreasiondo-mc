from odoo import fields, models


class AccountAccount(models.Model):
    _inherit = 'account.account'

    is_integrated = fields.Boolean(string="Integrated", default=False, readonly=True, tracking=True)
    is_store = fields.Many2one('setting.config', string="Send Store")
