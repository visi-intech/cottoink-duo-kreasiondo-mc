# -*- coding: utf-8 -*-
"""Branding POSVIT tahap C: sisa teks "Odoo" yang berasal dari core.

Teks core tidak diubah di database (supaya tidak hilang / bentrok saat core
di-upgrade), melainkan diganti saat dibaca:

* ir.ui.view._get_combined_arch : teks + atribut berlabel di view form/list/QWeb
  (sesudah semua view warisan digabung, jadi xpath berbasis teks tidak terpengaruh)
* ir.actions.act_window.read    : teks help "No record found..." di list kosong
* base.fields_get               : label/help field + label selection dari Python

Record data bertanda noupdate (email template, nama digest, dsb.) tidak bisa
diubah lewat <record>, jadi diubah oleh posvit.rebrand._run() yang dipanggil
dari data/posvit_rebrand_data.xml (idempoten).
"""
import re

from odoo import api, models

BRAND = 'POSVIT'
BRAND_BOT = 'POSVIT Bot'
BRAND_URL = 'https://visiintechsupport.odoo.com/'

# "Odoo" berdiri sendiri; jangan sentuh URL, email, identifier (odoo.com, odoo.sh,
# user@odoo..., self.env.odoo, #odoo, dst.)
_ODOO = re.compile(r"(?<![\w/.@#-])Odoo(?![\w@]|\.(?:com|sh|org|net|io)\b|[\w.]*@)")
# nama produk berbayar/sub-produk Odoo: dibiarkan
_KEEP = re.compile(r"Odoo (?:Studio|Enterprise|Online|Community|Apps|Accounting|Documents|Sign)\b")

# atribut berlabel yang tampil ke user
_ATTRS = ('string', 'help', 'placeholder', 'title', 'alt', 'aria-label', 'label', 'confirm')
_RAW_TEXT_TAGS = ('script', 'style')


def rebrand(text):
    """Ganti kata "Odoo" menjadi POSVIT pada sebuah string (tanpa mengubah URL)."""
    if not text or 'Odoo' not in text:
        return text
    text = text.replace('Odoo S.A.', BRAND)
    out = []
    pos = 0
    for match in _ODOO.finditer(text):
        if _KEEP.match(text, match.start()):
            continue
        out.append(text[pos:match.start()])
        out.append(BRAND)
        pos = match.end()
    out.append(text[pos:])
    return ''.join(out)


def rebrand_tree(root):
    """Ganti kata "Odoo" di teks dan atribut berlabel sebuah elemen lxml (in place)."""
    for node in root.iter():
        if not isinstance(node.tag, str):  # komentar / processing instruction
            continue
        if node.text and 'Odoo' in node.text and node.tag not in _RAW_TEXT_TAGS:
            node.text = rebrand(node.text)
        if node.tail and 'Odoo' in node.tail:
            node.tail = rebrand(node.tail)
        for attr in _ATTRS:
            value = node.get(attr)
            if value and 'Odoo' in value:
                node.set(attr, rebrand(value))
    return root


# Paragraf promosi Odoo di email undangan (auth_signup.set_password_email)
_PROMO = re.compile(
    r"Never heard of Odoo\?.*?Have a look at the <a [^>]*>Odoo Tour</a> to discover the tool\."
    r"\s*<br\s*/?>\s*<br\s*/?>\s*",
    re.S)
_POWERED_LINK = re.compile(
    r"https://www\.odoo\.com\?utm_source=db&(?:amp;)?utm_medium=(?:auth|portalinvite)")


def rebrand_template_html(text):
    """Versi rebrand() untuk isi email (HTML): hapus promosi + ganti link Powered by."""
    if not text or ('Odoo' not in text and 'odoo.com' not in text):
        return text
    text = _PROMO.sub('', text)
    text = _POWERED_LINK.sub(BRAND_URL, text)
    text = text.replace('OdooBot', BRAND_BOT)
    return rebrand(text)


class IrUiViewPosvitRebrand(models.Model):
    _inherit = 'ir.ui.view'

    def _get_combined_arch(self):
        arch = super()._get_combined_arch()
        rebrand_tree(arch)
        return arch


class IrActionsActWindowPosvitRebrand(models.Model):
    _inherit = 'ir.actions.act_window'

    def read(self, fields=None, load='_classic_read'):
        result = super().read(fields, load=load)
        for values in result:
            value = values.get('help')
            if isinstance(value, str) and 'Odoo' in value:
                values['help'] = rebrand(value)
        return result


class BaseModelPosvitRebrand(models.AbstractModel):
    _inherit = 'base'

    @api.model
    def fields_get(self, allfields=None, attributes=None):
        result = super().fields_get(allfields, attributes)
        for info in result.values():
            for key in ('string', 'help'):
                value = info.get(key)
                if isinstance(value, str) and 'Odoo' in value:
                    info[key] = rebrand(value)
            selection = info.get('selection')
            if isinstance(selection, (list, tuple)):
                info['selection'] = [
                    (item[0], rebrand(item[1]))
                    if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[1], str)
                    else item
                    for item in selection
                ]
        return result


class PosvitRebrand(models.AbstractModel):
    _name = 'posvit.rebrand'
    _description = 'POSVIT rebrand data helper'

    # (xml id, {field: fungsi}) record core ber-noupdate yang berisi kata "Odoo"
    _POSVIT_TARGETS = (
        ('auth_signup.set_password_email', {'subject': rebrand, 'body_html': rebrand_template_html}),
        ('auth_signup.mail_template_user_signup_account_created', {'body_html': rebrand_template_html}),
        ('portal.mail_template_data_portal_welcome', {'body_html': rebrand_template_html}),
        ('digest.digest_digest_default', {'name': rebrand}),
        ('digest.digest_tip_digest_2', {'name': rebrand, 'tip_description': rebrand_template_html}),
        ('digest.digest_tip_digest_3', {'tip_description': rebrand_template_html}),
        ('stock.digest_tip_stock_0', {'tip_description': rebrand_template_html}),
        ('purchase.digest_tip_purchase_0', {'tip_description': rebrand_template_html}),
        ('purchase.digest_tip_purchase_1', {'tip_description': rebrand_template_html}),
        ('mrp.digest_tip_mrp_0', {'tip_description': rebrand_template_html}),
        ('sale_management.digest_tip_sale1_management_0', {'name': rebrand, 'tip_description': rebrand_template_html}),
        ('mail.group_mail_notification_type_inbox', {'name': rebrand}),
        # mail.message.subject tidak translatable
        ('mail.module_install_notification', {'subject': rebrand}),
    )

    @api.model
    def _run(self):
        """Ganti teks "Odoo" pada record data noupdate. Idempoten: record yang sudah
        bersih (atau tidak ada) dilewati."""
        langs = sorted({code for code, _name in self.env['res.lang'].get_installed()} - {'en_US'})
        for xmlid, fields_map in self._POSVIT_TARGETS:
            record = self.env.ref(xmlid, raise_if_not_found=False)
            if not record:
                continue
            record = record.with_context(tracking_disable=True, mail_notrack=True)
            for fname, func in fields_map.items():
                field = record._fields.get(fname)
                if field is None:
                    continue
                # en_US dulu; bahasa lain yang jatuh ke fallback en_US otomatis ikut bersih.
                # Hanya terjemahan sungguhan yang masih berisi "Odoo" yang ditulis ulang
                # (field translate=True saja; field translate berbasis term cukup en_US).
                targets = ['en_US']
                if field.translate is True:
                    targets += langs
                for lang in targets:
                    rec = record.with_context(lang=lang)
                    old = rec[fname]
                    new = func(old) if isinstance(old, str) else old
                    if new != old:
                        rec.write({fname: new})
        return True
