# -*- coding: utf-8 -*-
"""Label status wizard Report TO Pending diganti:
    Belum dikirim  -> Belum proses TS Out
    Sudah dikirim  -> Belum proses TS In
    Sudah diterima -> Done

Record status ber-noupdate, jadi file data tidak menimpa label yang sudah ada di database.
Key filter (code) tidak berubah, hanya label tampilan. Hanya record milik modul ini yang diubah,
dan hanya kalau labelnya masih nilai lama (label yang sudah diubah manual tidak ditimpa).
"""
import json
import logging

_logger = logging.getLogger(__name__)

RENAME = (
    ('not_sent', 'Belum dikirim', 'Belum proses TS Out'),
    ('sent', 'Sudah dikirim', 'Belum proses TS In'),
    ('received', 'Sudah diterima', 'Done'),
)


def migrate(cr, version):
    cr.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'vit_report_to_pending_status'")
    if not cr.fetchone():
        return
    for code, old, new in RENAME:
        # kolom name bertipe jsonb (field translate=True): {"en_US": "..."}
        cr.execute("SELECT id, name FROM vit_report_to_pending_status WHERE code = %s", (code,))
        for rec_id, name in cr.fetchall():
            names = name if isinstance(name, dict) else json.loads(name or '{}')
            changed = False
            for lang, value in list(names.items()):
                if value == old:
                    names[lang] = new
                    changed = True
            if changed:
                cr.execute("UPDATE vit_report_to_pending_status SET name = %s::jsonb WHERE id = %s",
                           (json.dumps(names), rec_id))
                _logger.info("vit_report_to_pending: status %s diubah menjadi %r", code, new)
