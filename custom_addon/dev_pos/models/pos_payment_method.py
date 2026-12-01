import requests
from datetime import datetime, timedelta
import pytz
from odoo import models, fields, api, SUPERUSER_ID
from odoo.exceptions import UserError

class PoSPaymentMethodInherit(models.Model):
    _inherit = 'pos.payment.method'

    is_integrated = fields.Boolean(string="Integrated", default=False)
    is_updated = fields.Boolean(string="Updated", default=False)
    is_store = fields.Many2one('setting.config', string="Send Store")
    vit_trxid = fields.Char(string="Transaction ID", default=False)
    mdr = fields.Float(string="MDR", default=0.0, digits=(16, 2),
                       help="Merchant Discount Rate (biaya potongan bank/EDC) untuk metode pembayaran ini.")
    is_card = fields.Boolean(
        string="Is Card",
        default=False,
        help="Kalau dicentang, kasir diminta mengisi nomor kartu (4 digit terakhir) "
             "saat memilih payment method ini di POS.",
    )
    is_voucher = fields.Boolean(
        string="Is Voucher",
        default=False,
        help="Kalau dicentang, kasir diminta mengisi keterangan (mis. nomor voucher) "
             "saat memilih payment method ini di POS. Keterangan disimpan di payment line.",
    )