# -*- coding: utf-8 -*-
from odoo import fields, models


class VitReportToPendingStatus(models.Model):
    """Daftar pilihan Status di wizard Report TO Pending (data tetap, lihat data/status_data.xml).

    code dipakai sebagai kunci filter di report, bukan nama, jadi mengganti label tidak merusak filter.
    code 'all' = ALL (semua status, tanpa filter)."""
    _name = 'vit.report.to.pending.status'
    _description = 'Status Report TO Pending'
    _order = 'sequence, id'

    name = fields.Char(string='Status', required=True, translate=True)
    code = fields.Char(string='Code', required=True)
    sequence = fields.Integer(string='Sequence', default=10)

    _sql_constraints = [
        ('code_uniq', 'unique(code)', 'Code status harus unik.'),
    ]
