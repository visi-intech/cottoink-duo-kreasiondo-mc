# -*- coding: utf-8 -*-
"""Branding POSVIT untuk PWA (manifest + ikon).

Override controller bawaan Odoo (web/controllers/webmanifest.py) tanpa mengubah core.
"""
import json

from odoo import http
from odoo.http import request
from odoo.addons.web.controllers.webmanifest import WebManifest

POSVIT_MODULE = 'dev_pos'
POSVIT_NAME = 'POSVIT'
POSVIT_COLOR = '#059669'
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
