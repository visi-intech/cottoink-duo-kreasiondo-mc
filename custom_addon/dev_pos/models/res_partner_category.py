from odoo import fields, models


class ResPartnerCategory(models.Model):
    _inherit = 'res.partner.category'

    is_integrated = fields.Boolean(string="Integrated", default=False, readonly=True, tracking=True)
    index_store = fields.Many2many('setting.config', string="Index Store", readonly=True)
