from odoo import fields, models


class POSLineIntegration(models.Model):
    _inherit = 'pos.order.line'

    is_exchange = fields.Boolean(string='Is Exchange')
    user_id = fields.Many2one('hr.employee', string='Salesperson',
                              help="You can see salesperson here")
    vit_product_name = fields.Char(string='Product Name', related='product_id.name', readonly=True)


class PosPaymentLine(models.Model):
    _inherit = 'pos.payment'

    is_integrated = fields.Boolean(string='Is Integrated')
    vit_voucher_note = fields.Char(string='Keterangan Voucher',
                                   help="Keterangan voucher dari kasir di Store (payment method Is Voucher).")
