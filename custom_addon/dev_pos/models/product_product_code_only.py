# -*- coding: utf-8 -*-
from odoo import api, models

# Kunci context: field Product yang diberi context ini menampilkan KODE produk saja
# (dipakai line Transfer/Picking, Transfer Request, Invoice / Bill, dan PoS Order)
# (tanpa nama), kalau produk tidak punya kode jatuh ke nama. Dipasang per field di view,
# jadi tampilan produk di tempat lain tidak berubah.
CODE_ONLY_CONTEXT_KEY = 'posvit_code_only'


class ProductProduct(models.Model):
    _inherit = 'product.product'

    # depends_context wajib: tanpa ini nilai display_name yang di-cache bisa tercampur antara
    # tampilan kode saja dan tampilan lengkap "[kode] nama".
    @api.depends_context(CODE_ONLY_CONTEXT_KEY)
    def _compute_display_name(self):
        super()._compute_display_name()
        if not self.env.context.get(CODE_ONLY_CONTEXT_KEY):
            return
        for product in self:
            # fallback ke tampilan bawaan (nama) kalau produk tidak punya kode
            if product.default_code:
                product.display_name = product.default_code
