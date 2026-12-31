from odoo import fields, models


class HREmployeeInherit(models.Model):
    _inherit = 'hr.employee'

    is_integrated = fields.Boolean(string="Integrated", default=False, readonly=True, tracking=True)
    index_store = fields.Many2many('setting.config', string="Index Store", readonly=True)
    is_sales = fields.Boolean(string="Sales", default=False)
    is_cashier = fields.Boolean(string="Cashier", default=False)
    is_pic = fields.Boolean(string="PIC", default=False)
    vit_employee_code = fields.Char(string="Employee Code", default=False, tracking=True)

    # Field yang dikirim sync Master Employee ke store (master_configuration.create_master_employee).
    VIT_SYNC_FIELDS = {'name', 'mobile_phone', 'work_phone', 'work_email',
                       'is_sales', 'is_cashier', 'is_pic', 'pin'}

    def write(self, vals):
        # Field sync diubah di MC -> kirim ulang ke SEMUA store (index_store dikosongkan).
        # Penulisan dari integrator / API SAP (sudah membawa is_integrated / index_store) tidak diubah.
        if (self.VIT_SYNC_FIELDS.intersection(vals)
                and 'is_integrated' not in vals and 'index_store' not in vals):
            vals = dict(vals, is_integrated=False, index_store=[(5, 0, 0)])
        return super().write(vals)
