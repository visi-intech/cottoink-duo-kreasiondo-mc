# -*- coding: utf-8 -*-
"""Branding POSVIT untuk PWA (manifest + ikon) dan halaman database manager.

Override controller bawaan Odoo (web/controllers/webmanifest.py dan
web/controllers/database.py) tanpa mengubah core.
Catatan: /web/database/* berjalan tanpa database (auth="none"); override ini
hanya terpakai bila request sudah terikat ke satu database (dbfilter / session).
"""
import json

import odoo
from odoo import http
from odoo.http import request
from odoo.tools.misc import file_open
from odoo.addons.base.models.ir_qweb import render as qweb_render
from odoo.addons.web.controllers.database import Database, DBNAME_PATTERN
from odoo.addons.web.controllers.webmanifest import WebManifest

from lxml import html

POSVIT_MODULE = 'dev_pos'
POSVIT_NAME = 'POSVIT'
POSVIT_COLOR = '#8dc63f'
POSVIT_IMG = '/%s/static/src/img/' % POSVIT_MODULE


class PosvitWebManifest(WebManifest):

    @http.route()
    def webmanifest(self):
        response = super().webmanifest()
        try:
            manifest = json.loads(response.get_data(as_text=True))
        except ValueError:
            return response
        # Nama dari setting web.web_app_name tetap dihormati; hanya default 'Odoo' yang diganti.
        if manifest.get('name') in (None, '', 'Odoo'):
            manifest['name'] = POSVIT_NAME
        manifest['short_name'] = POSVIT_NAME
        manifest['background_color'] = POSVIT_COLOR
        manifest['theme_color'] = POSVIT_COLOR
        manifest['icons'] = [{
            'src': POSVIT_IMG + 'posvit_icon_%s.png' % size.split('x')[0],
            'sizes': size,
            'type': 'image/png',
        } for size in ('192x192', '512x512')]
        return request.make_response(json.dumps(manifest), [
            ('Content-Type', 'application/manifest+json'),
        ])

    def _icon_path(self):
        # dipakai halaman /web/offline
        return POSVIT_MODULE + '/static/src/img/posvit_icon_192.png'


class PosvitDatabase(Database):

    # (cari, ganti) untuk semua template database manager
    POSVIT_REPLACEMENTS = [
        ('<title>Odoo</title>', '<title>POSVIT</title>'),
        ('/web/static/img/favicon.ico', POSVIT_IMG + 'fav-icon.ico'),
        ('/web/static/img/logo2.png', POSVIT_IMG + 'posvit_logo_wide.png'),
        ('your Odoo database manager', 'your POSVIT database manager'),
        ('Odoo needs to know', 'POSVIT needs to know'),
    ]

    def _posvit_brand(self, text):
        for old, new in self.POSVIT_REPLACEMENTS:
            text = text.replace(old, new)
        return text

    def _render_template(self, **d):
        # Salinan Database._render_template (Odoo 17.0) + branding POSVIT pada templatenya.
        d.setdefault('manage', True)
        d['insecure'] = odoo.tools.config.verify_admin_password('admin')
        d['list_db'] = odoo.tools.config['list_db']
        d['langs'] = odoo.service.db.exp_list_lang()
        d['countries'] = odoo.service.db.exp_list_countries()
        d['pattern'] = DBNAME_PATTERN
        # databases list
        try:
            d['databases'] = http.db_list()
            d['incompatible_databases'] = odoo.service.db.list_db_incompatible(d['databases'])
        except odoo.exceptions.AccessDenied:
            d['databases'] = [request.db] if request.db else []

        templates = {}
        for key, path in (
            ('database_manager', 'web/static/src/public/database_manager.qweb.html'),
            ('master_input', 'web/static/src/public/database_manager.master_input.qweb.html'),
            ('create_form', 'web/static/src/public/database_manager.create_form.qweb.html'),
        ):
            with file_open(path, 'r') as fd:
                templates[key] = self._posvit_brand(fd.read())

        def load(template_name):
            fromstring = html.document_fromstring if template_name == 'database_manager' else html.fragment_fromstring
            return (fromstring(templates[template_name]), template_name)

        return qweb_render('database_manager', d, load)
