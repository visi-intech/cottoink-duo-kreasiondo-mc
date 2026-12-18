from odoo import fields, models


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    vit_trxid = fields.Char(string="Transaction ID", default=False)
    is_store = fields.Many2one('setting.config', string="Send Store")
    is_integrated = fields.Boolean(string="Integrated", default=False)
