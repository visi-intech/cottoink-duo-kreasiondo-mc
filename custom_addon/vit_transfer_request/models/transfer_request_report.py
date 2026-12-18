from odoo import _, api, models
from odoo.exceptions import UserError


class ReportTransferRequestStockTransfer(models.AbstractModel):
    """Pengaman report Stock Transfer milik Transfer Request.

    Report ini di-bind ke menu Print (Action > Print) supaya muncul di list dan form,
    tapi hanya boleh dicetak untuk Transfer Request In Progress atau Done. Menu Print tidak
    bisa disembunyikan per state, jadi dicek di sini."""
    _name = 'report.vit_transfer_request.report_tr_stock_transfer'
    _description = 'Report Stock Transfer (Transfer Request)'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['transfer.request'].browse(docids)
        not_allowed = docs.filtered(lambda r: r.state not in ('in_progress', 'done'))
        if not_allowed:
            raise UserError(_(
                "Report Stock Transfer hanya bisa dicetak untuk Transfer Request yang berstatus "
                "In Progress atau Done. Tidak bisa dicetak: %s", ', '.join(not_allowed.mapped('doc_num'))))
        return {
            'doc_ids': docids,
            'doc_model': 'transfer.request',
            'docs': docs,
            'data': data,
        }
