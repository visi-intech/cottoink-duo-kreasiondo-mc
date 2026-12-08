# -*- coding: utf-8 -*-
import base64

from odoo import api, models
from odoo.tools.misc import file_open

POSVIT_BOT_NAME = 'POSVIT Bot'


class ResPartnerPosvitBot(models.Model):
    _inherit = 'res.partner'

    @api.model
    def _posvit_rename_bot(self):
        """Ganti nama + avatar OdooBot (base.partner_root) menjadi POSVIT Bot.

        Record base.partner_root bertanda noupdate=1, jadi tidak bisa diubah lewat
        <record> saat upgrade; dipanggil lewat <function> di data/posvit_bot_data.xml
        dan idempoten (tidak melakukan apa-apa bila sudah bernama POSVIT Bot).
        """
        bot = self.env.ref('base.partner_root', raise_if_not_found=False)
        if not bot or bot.name == POSVIT_BOT_NAME:
            return True
        with file_open('dev_pos/static/src/img/posvit_bot.png', 'rb') as f:
            avatar = base64.b64encode(f.read())
        bot.with_context(tracking_disable=True, mail_notrack=True).write({
            'name': POSVIT_BOT_NAME,
            'image_1920': avatar,
            # override write() di modul ini menandai partner sebagai terintegrasi; bot tidak perlu
            'is_integrated': False,
        })
        return True
