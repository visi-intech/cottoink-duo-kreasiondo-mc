# -*- coding: utf-8 -*-
from odoo import models


class PosOrder(models.Model):
    _inherit = 'pos.order'

    # ---------------- Label Pengiriman (PDF) ----------------
    def _vit_label_sender(self):
        """Pengirim: alamat gudang store (dari operation type POS), kalau kosong pakai perusahaan."""
        self.ensure_one()
        warehouse = self.config_id.picking_type_id.warehouse_id
        return warehouse.partner_id or self.company_id.partner_id

    def _vit_label_recipient(self):
        """Penerima: alamat pengiriman customer kalau ada, selain itu customer itu sendiri."""
        self.ensure_one()
        partner = self.partner_id
        if not partner:
            return partner
        delivery_id = partner.address_get(['delivery']).get('delivery')
        return self.env['res.partner'].browse(delivery_id) if delivery_id else partner

    def _vit_label_phone(self, partner):
        if not partner:
            return ''
        return (partner.mobile or partner.phone
                or partner.parent_id.mobile or partner.parent_id.phone or '')

    def _vit_label_address(self, partner):
        if not partner:
            return ''
        parts = [
            partner.street, partner.street2, partner.city,
            partner.state_id.name, partner.zip, partner.country_id.name,
        ]
        return ', '.join(p.strip() for p in parts if p and p.strip())
