# -*- coding: utf-8 -*-
"""Transfer Request mendapat status Draft (request baru = Draft, tombol Confirm -> In Progress).

Sebelumnya request baru langsung In Progress, jadi request yang belum di-Confirm (belum punya
Transfer Out aktif) ikut berstatus In Progress. Request seperti itu dikembalikan ke Draft supaya
bisa dibedakan dengan request yang sudah di-Confirm.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    cr.execute("""
        UPDATE transfer_request tr
           SET state = 'draft'
         WHERE tr.state = 'in_progress'
           AND NOT EXISTS (
                SELECT 1 FROM stock_picking sp
                 WHERE sp.vit_transfer_request_id = tr.id
                   AND sp.state != 'cancel'
           )
    """)
    _logger.info("vit_transfer_request: %s Transfer Request In Progress tanpa Transfer Out -> Draft", cr.rowcount)
