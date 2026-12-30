from lxml import etree

from odoo import api, models

# Model master. User di grup "Sembunyikan Tombol New di Master"
# tidak melihat tombol New / Duplicate di list, form dan kanban model ini.
# Tambah / kurangi model di sini kalau perlu.
VIT_MASTER_MODELS = {
    'product.template',
    'product.product',
    'product.category',
    'product.tag',
    'product.pricelist',
    'pos.category',
    'pos.payment.method',
    'res.partner',
    'res.partner.category',
    'customer.group',
    'hr.employee',
    'loyalty.program',
    'account.tax',
    'account.journal',
    'account.account',
    'res.currency',
    'uom.uom',
    'uom.category',
    'stock.warehouse',
    'stock.location',
    'stock.picking.type',
    'master.warehouse',
    'vit.merchandise.category',
}

VIT_HIDE_CREATE_VIEW_TYPES = ('tree', 'form', 'kanban')


class BaseMasterHideCreate(models.AbstractModel):
    _inherit = 'base'

    @api.model
    def get_view(self, view_id=None, view_type='form', **options):
        result = super().get_view(view_id, view_type, **options)
        if (
            self._name in VIT_MASTER_MODELS
            and view_type in VIT_HIDE_CREATE_VIEW_TYPES
            and self.env.user.has_group('dev_pos.group_hide_master_create')
        ):
            # Hasil super() sudah disalin dari cache, jadi aman diubah per user
            node = etree.fromstring(result['arch'])
            node.set('create', '0')
            result['arch'] = etree.tostring(node, encoding='unicode')
        return result
