from odoo import api, models, _
from odoo.exceptions import UserError


class ReportTransferRequestStockTransfer(models.AbstractModel):
    """Pengaman report Stock Transfer milik Transfer Request.

    Report ini di-bind ke menu Print (Action > Print) supaya muncul di list dan form,
    tapi hanya boleh dicetak untuk Transfer Request yang sudah Done. Menu Print tidak
    bisa disembunyikan per state, jadi dicek di sini."""
    _name = 'report.vit_transfer_request.report_transfer_request_stock_transfer_template'
    _description = 'Report Stock Transfer (Transfer Request)'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['transfer.request'].browse(docids)
        not_done = docs.filtered(lambda r: r.state != 'done')
        if not_done:
            raise UserError(_(
                "Report Stock Transfer hanya bisa dicetak untuk Transfer Request yang sudah Done. "
                "Belum Done: %s", ', '.join(not_done.mapped('doc_num'))))
        return {
            'doc_ids': docids,
            'doc_model': 'transfer.request',
            'docs': docs,
            'data': data,
        }
