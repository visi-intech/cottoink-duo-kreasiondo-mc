from odoo import fields, models


class ResPartnerTitle(models.Model):
    _inherit = 'res.partner.title'

    is_integrated = fields.Boolean(string="Integrated", default=False, readonly=True, tracking=True)
    index_store = fields.Many2many('setting.config', string="Index Store", readonly=True)
