from odoo import api, models

# Context: tampilkan warehouse sebagai "KODE - Nama" (dipakai filter Store di wizard).
SHOW_CODE_CONTEXT_KEY = 'vit_show_warehouse_code'


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    # Filter Store: cari berdasarkan nama ATAU kode gudang
    _rec_names_search = ['name', 'code']

    @api.depends_context(SHOW_CODE_CONTEXT_KEY)
    def _compute_display_name(self):
        super()._compute_display_name()
        if self.env.context.get(SHOW_CODE_CONTEXT_KEY):
            for warehouse in self:
                if warehouse.code:
                    warehouse.display_name = f"{warehouse.code} - {warehouse.name}"
