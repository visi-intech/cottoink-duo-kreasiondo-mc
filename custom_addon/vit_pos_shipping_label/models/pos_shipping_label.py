# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class VitPosShippingLabel(models.Model):
    """Label Pengiriman PoS Order (menu Point of Sale > Orders > Label Pengiriman).
    Pilih PoS Order -> data pengirim/penerima terisi otomatis, bisa diedit, teksnya bisa
    di-copy, dan label bisa di-print sebanyak Jumlah Copy. Record bisa di-Duplicate
    untuk membuat label serupa."""
    _name = 'vit.pos.shipping.label'
    _description = 'Label Pengiriman PoS Order'
    _order = 'id desc'
    _rec_name = 'order_ref'

    order_id = fields.Many2one('pos.order', string='PoS Order', required=True)
    order_ref = fields.Char(string='No. Order')
    sender_name = fields.Char(string='Nama Pengirim')
    sender_phone = fields.Char(string='No HP Pengirim')
    sender_address = fields.Text(string='Alamat Pengirim')
    recipient_name = fields.Char(string='Nama Penerima')
    recipient_phone = fields.Char(string='No HP Penerima')
    recipient_address = fields.Text(string='Alamat Penerima')
    copies = fields.Integer(string='Jumlah Copy', default=1,
                            help='Berapa lembar label yang dicetak.')
    label_text = fields.Text(string='Teks Label', compute='_compute_label_text',
                             help='Teks label siap di-copy.')

    @api.depends('order_ref', 'sender_name', 'sender_phone', 'sender_address',
                 'recipient_name', 'recipient_phone', 'recipient_address')
    def _compute_label_text(self):
        for rec in self:
            rec.label_text = '\n'.join([
                'PENGIRIM',
                'Nama   : %s' % (rec.sender_name or ''),
                'No HP  : %s' % (rec.sender_phone or ''),
                'Alamat : %s' % (rec.sender_address or ''),
                '',
                'PENERIMA',
                'Nama   : %s' % (rec.recipient_name or ''),
                'No HP  : %s' % (rec.recipient_phone or ''),
                'Alamat : %s' % (rec.recipient_address or ''),
                '',
                'No. Order: %s' % (rec.order_ref or ''),
            ])

    @api.model
    def _vals_from_order(self, order):
        sender = order._vit_label_sender()
        recipient = order._vit_label_recipient()
        ref = order.name or ''
        if order.pos_reference:
            ref = '%s / %s' % (ref, order.pos_reference)
        return {
            'order_ref': ref,
            'sender_name': sender.name or '',
            'sender_phone': order._vit_label_phone(sender),
            'sender_address': order._vit_label_address(sender),
            'recipient_name': recipient.name or '',
            'recipient_phone': order._vit_label_phone(recipient),
            'recipient_address': order._vit_label_address(recipient),
        }

    @api.onchange('order_id')
    def _onchange_order_id(self):
        """Pilih / ganti PoS Order: isi ulang data label dari order tersebut."""
        if self.order_id:
            self.update(self._vals_from_order(self.order_id))

    @api.model_create_multi
    def create(self, vals_list):
        # Dibuat tanpa form (import / API): lengkapi field yang tidak dikirim dari order
        for vals in vals_list:
            if vals.get('order_id'):
                order = self.env['pos.order'].browse(vals['order_id'])
                for key, value in self._vals_from_order(order).items():
                    vals.setdefault(key, value)
        return super().create(vals_list)

    def action_print(self):
        if any(rec.copies < 1 for rec in self):
            raise UserError(_("Jumlah Copy minimal 1."))
        # config=False: tanpa wizard "Configure your document layout", langsung unduh PDF
        return self.env.ref('vit_pos_shipping_label.action_report_pos_shipping_label').report_action(self, config=False)
