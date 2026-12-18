from odoo import fields, models


class MasterStockType(models.Model):
    _name = 'master.type'
    _rec_name = 'type_code'

    type_name = fields.Char(string="Name", tracking=True)
    type_code = fields.Char(string="Code", tracking=True)
