from odoo import fields, models


class ProductTagsInherit(models.Model):
    _inherit = 'product.tag'

    is_integrated = fields.Boolean(string="Integrated", default=False)
    vit_trxid = fields.Char(string="Transaction ID", default=False)
