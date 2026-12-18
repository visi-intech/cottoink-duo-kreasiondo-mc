from odoo import fields, models


class AccountPayment(models.Model):
    _inherit = 'account.payment'

    is_integrated = fields.Boolean(string="Integrated", default=False, readonly=True, tracking=True)
