"""Menu Apps (ir.module.module) khusus POSVIT.

* Daftar Apps hanya berisi modul yang terinstall, ditambah modul yang diizinkan
  (POSVIT_ALLOWED_MODULES) walaupun belum / sudah tidak terinstall, supaya modul
  yang ter-uninstall masih bisa di-install ulang dari UI.
  Domain ada di action base.open_module_tree (data/posvit_apps_data.xml).
* Modul inti / penting ditandai application=True supaya tampil di filter "Apps".
  Ditulis ulang setiap daftar modul di-update, karena update_list() mengembalikan
  application sesuai __manifest__.py.
* Search panel "Apps" (Official Apps / Industries dari base_import_module) diganti
  "Status": All / Installed / Available (view di data/posvit_apps_data.xml).
* Search panel "Categories" hanya menampilkan kategori yang punya modul
  yang tampil di daftar.
"""
from odoo import api, fields, models
from odoo.osv import expression

INSTALLED_STATES = ('installed', 'to upgrade', 'to remove')

# Modul inti yang ditandai sebagai aplikasi (application=True)
POSVIT_CORE_APPS = (
    'sale',
    'point_of_sale',
    'stock',
    'purchase',
    'account',
    'mrp',
    'hr',
    'loyalty',
    'l10n_id_efaktur',
)

# Modul custom (custom_addon) yang ditandai sebagai aplikasi
POSVIT_CUSTOM_APPS = (
    'dev_pos',
    'vit_transfer_request',
    'report_pos',
)

# Modul custom lain (teknis, bukan aplikasi) yang tetap boleh tampil
POSVIT_CUSTOM_MODULES = POSVIT_CUSTOM_APPS + (
    'auto_database_backup',
    'pos_session_sequence',
    'query_deluxe',
    'report_xlsx',
    'stock_no_negative',
    'vit_report_to_pending',
    'web_responsive',
)

POSVIT_APP_MODULES = POSVIT_CORE_APPS + POSVIT_CUSTOM_APPS

POSVIT_STATUS_SELECTION = [('installed', 'Installed'), ('available', 'Available')]

# Modul yang tetap tampil di menu Apps walaupun belum / tidak terinstall
POSVIT_ALLOWED_MODULES = POSVIT_CORE_APPS + POSVIT_CUSTOM_MODULES


def posvit_visible_module_domain():
    """Domain modul yang tampil di menu Apps."""
    return ['|', ('state', 'in', list(INSTALLED_STATES)), ('name', 'in', list(POSVIT_ALLOWED_MODULES))]


class IrModuleModulePosvitApps(models.Model):
    _inherit = 'ir.module.module'

    # Tidak disimpan (store=False): state modul juga diubah Odoo lewat SQL langsung
    # (modules/loading.py, modules/db.py), jadi nilai tersimpan bisa basi.
    # Filter dan nilai search panel dihitung dari state lewat _search_posvit_status
    # dan search_panel_select_range.
    posvit_status = fields.Selection(
        POSVIT_STATUS_SELECTION,
        string='Install Status', compute='_compute_posvit_status', search='_search_posvit_status',
        help='Installed: modul sedang terpasang. Available: belum / sudah tidak terpasang.')

    @api.depends('state')
    def _compute_posvit_status(self):
        for module in self:
            module.posvit_status = 'installed' if module.state in INSTALLED_STATES else 'available'

    def _search_posvit_status(self, operator, value):
        if operator not in ('=', '!=', 'in', 'not in'):
            raise NotImplementedError(operator)
        values = [value] if isinstance(value, str) else list(value or [])
        wanted = {v for v in values if v in ('installed', 'available')}
        if operator in ('!=', 'not in'):
            wanted = {'installed', 'available'} - wanted
        if wanted == {'installed', 'available'}:
            return []
        if not wanted:
            return [('id', '=', 0)]
        if wanted == {'installed'}:
            return [('state', 'in', list(INSTALLED_STATES))]
        return [('state', 'not in', list(INSTALLED_STATES))]

    @api.model
    def _posvit_mark_applications(self):
        modules = self.sudo().search([
            ('name', 'in', list(POSVIT_APP_MODULES)),
            ('application', '=', False),
        ])
        if modules:
            modules.write({'application': True})
        return True

    @api.model
    def update_list(self):
        res = super().update_list()
        self._posvit_mark_applications()
        return res

    @api.model
    def search_panel_select_range(self, field_name, **kwargs):
        if field_name == 'posvit_status':
            # Field tidak disimpan, jadi tidak bisa di-group oleh search panel bawaan
            Module = self.sudo()
            base_domain = expression.AND([
                kwargs.get('search_domain', []),
                kwargs.get('category_domain', []),
                kwargs.get('filter_domain', []),
            ])
            values = []
            for key, label in POSVIT_STATUS_SELECTION:
                value = {'id': key, 'display_name': label}
                if kwargs.get('enable_counters'):
                    value['__count'] = Module.search_count(
                        expression.AND([base_domain, [('posvit_status', '=', key)]]))
                values.append(value)
            return {'parent_field': False, 'values': values}
        result = super().search_panel_select_range(field_name, **kwargs)
        if field_name == 'category_id' and isinstance(result, dict) and result.get('values'):
            Module = self.sudo()
            visible = posvit_visible_module_domain()
            result['values'] = [
                value for value in result['values']
                if Module.search_count(expression.AND([
                    visible, [('category_id', 'child_of', value['id'])],
                ]), limit=1)
            ]
        return result
