# -*- coding: utf-8 -*-
"""Branding POSVIT untuk halaman database manager (/web/database/manager dan /selector).

Override controller bawaan Odoo (web/controllers/database.py) tanpa mengubah core:
hasil render template dari super() diganti teks/logonya.

Catatan: route ini auth="none". Override hanya terpakai bila request sudah terikat ke
satu database (mis. hanya ada 1 database di server, atau dbfilter). Bila server punya
banyak database dan tidak ada dbfilter, halaman dilayani tanpa database dan controller
modul biasa tidak dipakai (perlu server_wide_modules).
"""
from odoo.addons.web.controllers.database import Database

POSVIT_IMG = '/dev_pos/static/src/img/'


class PosvitDatabase(Database):

    # (cari, ganti) pada hasil render halaman database manager
    POSVIT_REPLACEMENTS = [
        ('<title>Odoo</title>', '<title>POSVIT</title>'),
        ('/web/static/img/favicon.ico', POSVIT_IMG + 'fav-icon.ico'),
        ('/web/static/img/logo2.png', POSVIT_IMG + 'posvit_logo_wide.png'),
        ('your Odoo database manager', 'your POSVIT database manager'),
        ('Odoo needs to know', 'POSVIT needs to know'),
    ]

    def _render_template(self, **d):
        result = super()._render_template(**d)
        data = result if isinstance(result, bytes) else str(result).encode('utf-8')
        for old, new in self.POSVIT_REPLACEMENTS:
            data = data.replace(old.encode('utf-8'), new.encode('utf-8'))
        return data
