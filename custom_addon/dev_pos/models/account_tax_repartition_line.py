from odoo import fields, models


class AccountTaxRepartitionLine(models.Model):
    _inherit = 'account.tax.repartition.line'

    is_integrated = fields.Boolean(string="Integrated", default=False, readonly=True, tracking=True)
