# -*- coding: utf-8 -*-
import json

from odoo import fields
from odoo.http import content_disposition, route

from odoo.addons.report_xlsx.controllers.main import ReportController

REPORT_NAME = 'vit_report_to_pending.report_to_pending_xlsx'


class VitReportToPendingController(ReportController):
    """Nama file download: Report TO Pending (d-m-yyyy - d-m-yyyy).xlsx

    report_xlsx memakai nama report (statis) untuk report yang dibuka lewat wizard, jadi
    header Content-Disposition diisi di sini; report_download() tidak menimpanya bila sudah ada.
    Tanda "/" tidak boleh ada di nama file, jadi tanggal ditulis dengan "-".
    """

    @route()
    def report_routes(self, reportname, docids=None, converter=None, **data):
        response = super().report_routes(reportname, docids, converter, **data)
        if converter == 'xlsx' and reportname == REPORT_NAME:
            filename = self._vit_to_pending_filename(data)
            if filename:
                response.headers['Content-Disposition'] = content_disposition(filename)
        return response

    @staticmethod
    def _vit_format_date(value):
        value = fields.Date.to_date(value)
        return '%d-%d-%d' % (value.day, value.month, value.year)

    @classmethod
    def _vit_to_pending_filename(cls, data):
        try:
            options = json.loads(data.get('options') or '{}')
            date_from = options.get('date_from') or data.get('date_from')
            date_to = options.get('date_to') or data.get('date_to')
            if not (date_from and date_to):
                return False
            return 'Report TO Pending (%s - %s).xlsx' % (
                cls._vit_format_date(date_from), cls._vit_format_date(date_to))
        except (ValueError, TypeError, AttributeError):
            return False  # biarkan nama default dari report_xlsx
