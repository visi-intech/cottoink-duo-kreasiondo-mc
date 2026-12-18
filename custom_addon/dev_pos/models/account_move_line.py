from odoo import fields, models


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    user_id = fields.Many2one('hr.employee', string='Salesperson',
                              help="You can see salesperson here")
    vit_product_name = fields.Char(string='Product Name', related='product_id.name', readonly=True)
