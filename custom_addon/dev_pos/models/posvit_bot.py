# -*- coding: utf-8 -*-
import base64
import re

from odoo import api, models
from odoo.tools.misc import file_open

POSVIT_BOT_NAME = 'POSVIT Bot'


def posvit_bot_text(text):
    """Teks pesan POSVIT Bot: "Odoo" -> POSVIT, "@OdooBot" -> "@POSVIT Bot"."""
    text = str(text)
    if 'Odoo' not in text:
        return text
    text = text.replace('@OdooBot', '@%s' % POSVIT_BOT_NAME).replace('OdooBot', POSVIT_BOT_NAME)
    return re.sub(r"(?<![\w/.@#-])Odoo(?![\w@]|\.(?:com|sh|org|net|io)\b)", 'POSVIT', text)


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


class MailBotPosvit(models.AbstractModel):
    """Branding POSVIT untuk pesan POSVIT Bot (modul mail_bot).

    Teks bot dibuat di Python lewat _() lalu di-post sebagai pesan baru, jadi tidak kena
    rebrand view/field di posvit_rebrand.py. Pesan bot diganti sesaat sebelum dibuat:
    kata "Odoo" menjadi POSVIT, dan mention "@OdooBot" menjadi "@POSVIT Bot" (sama dengan
    nama partner bot setelah _posvit_rename_bot)."""
    _inherit = 'mail.message'

    @api.model_create_multi
    def create(self, vals_list):
        bot_id = self.env['ir.model.data']._xmlid_to_res_id('base.partner_root')
        if bot_id:
            for vals in vals_list:
                if vals.get('author_id') == bot_id and isinstance(vals.get('body'), str):
                    vals['body'] = posvit_bot_text(vals['body'])
        return super().create(vals_list)

    @api.model
    def _posvit_rebrand_bot_messages(self):
        """Ganti teks "Odoo" pada pesan POSVIT Bot yang sudah terkirim (mis. pesan pembuka
        yang sudah ada di Discuss user lama). Idempoten: pesan yang sudah bersih dilewati."""
        bot_id = self.env['ir.model.data']._xmlid_to_res_id('base.partner_root')
        if not bot_id:
            return True
        messages = self.sudo().with_context(tracking_disable=True, mail_notrack=True).search([
            ('author_id', '=', bot_id),
            ('body', 'like', 'Odoo'),
        ])
        for message in messages:
            new_body = posvit_bot_text(message.body)
            if new_body != message.body:
                message.write({'body': new_body})
        return True
