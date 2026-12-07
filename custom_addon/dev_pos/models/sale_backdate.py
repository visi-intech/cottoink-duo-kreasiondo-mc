# -*- coding: utf-8 -*-
# Backdate SO / Delivery / Picking / Invoice (Odoo 17).
from datetime import datetime
import logging

import pytz

from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.http import request

_logger = logging.getLogger(__name__)


def _saved_from_picking_form():
    """True kalau kode ini sedang jalan karena KLIEN WEB menyimpan stock.picking
    secara langsung (form / list / import Excel), yaitu RPC
    /web/dataset/call_kw/stock.picking/<method>. Sengaja SEMPIT: picking yang
    dibuat KODE (konfirmasi PO, Transfer Request, API SAP, sync Store, cron) tidak
    ikut, walau kodenya dipicu dari tombol di UI, karena path RPC-nya lain."""
    try:
        path = request.httprequest.path or ''
    except (RuntimeError, AttributeError):
        return False          # tidak ada request web (cron, shell, test)
    return path.startswith('/web/dataset/call_kw/stock.picking/')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _prepare_confirmation_values(self):
        """Jangan timpa date_order dengan waktu konfirmasi (dipakai untuk backdate)."""
        vals = super()._prepare_confirmation_values()
        if self.date_order:
            vals.pop('date_order', None)
        return vals

    def action_confirm(self):
        """Scheduled Date Delivery mengikuti date_order (backdate)."""
        res = super().action_confirm()
        for order in self:
            if not order.date_order:
                continue
            deliveries = order.picking_ids.filtered(
                lambda p: p.picking_type_code == 'outgoing' and p.state not in ('done', 'cancel'))
            date_order_naive = order.date_order
            if isinstance(date_order_naive, datetime):
                date_order_naive = date_order_naive.replace(hour=0, minute=0, second=0, microsecond=0)
            else:
                date_order_naive = datetime.combine(date_order_naive, datetime.min.time())
            # Delivery (outgoing) selalu di-backdate ke Scheduled Date saat Validate
            deliveries.sudo().write({'scheduled_date': date_order_naive})
            _logger.info("Backdate (SO): set scheduled_date=%s untuk SO %s", date_order_naive, order.name)
        return res

    def _prepare_invoice(self):
        """Tanggal invoice = tanggal SO (backdate)."""
        vals = super()._prepare_invoice()
        if self.date_order:
            date_val = self.date_order.date() if isinstance(self.date_order, datetime) else self.date_order
            vals['invoice_date'] = date_val
            vals['date'] = date_val
            _logger.info("Backdate (Invoice): set invoice_date=%s untuk SO %s", date_val, self.name)
        return vals


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # Delivery (outgoing): SELALU di-backdate ke Scheduled Date (dari SO = date_order),
    # tanpa flag. Tipe lain (Receipt, Internal, Goods Receipt/Issue, TS Out/TS In, dst):
    # opt-in lewat flag ini, supaya alur otomatis tidak ikut ter-backdate tanpa sengaja:
    # Receipt PO (scheduled_date = rencana kedatangan), TS Out dari Transfer Request
    # (validate bisa beberapa hari kemudian), TS Out/TS In hasil sync Store.
    # Tercentang otomatis saat Scheduled Date diubah ke tanggal lewat di form, atau
    # dari API SAP (date_done).
    vit_backdate_done = fields.Boolean(
        string='Backdate Date Done', copy=False, tracking=True,
        help="Kalau dicentang, saat Validate: Date Done, tanggal stock move, "
             "dan jurnal persediaan mengikuti Scheduled Date (bukan waktu "
             "Validate). Otomatis tercentang saat Scheduled Date diubah ke "
             "tanggal yang sudah lewat di form. Scheduled Date di masa depan "
             "diabaikan.")

    @api.onchange('scheduled_date')
    def _onchange_scheduled_date_vit_backdate(self):
        """Di FORM: Scheduled Date diubah ke hari yang sudah lewat -> centang
        Backdate Date Done otomatis (masih bisa di-uncheck user)."""
        today = fields.Date.context_today(self)
        for picking in self:
            if not picking.scheduled_date or picking.state in ('done', 'cancel'):
                continue
            local_date = fields.Datetime.context_timestamp(picking, picking.scheduled_date).date()
            picking.vit_backdate_done = local_date < today

    def _vit_autoflag_backdate(self, vals):
        """SISI SERVER: saat user menyimpan Scheduled Date lewat form picking, centang
        Backdate Date Done kalau tanggalnya sudah lewat (hari ini = tidak dicentang).
        Kalau user sendiri mengirim vit_backdate_done (mis. di-uncheck), dihormati."""
        if not vals.get('scheduled_date') or 'vit_backdate_done' in vals:
            return vals
        if not _saved_from_picking_form():
            return vals
        scheduled = fields.Datetime.to_datetime(vals['scheduled_date'])
        local_date = fields.Datetime.context_timestamp(self, scheduled).date()
        return dict(vals, vit_backdate_done=local_date < fields.Date.context_today(self))

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._vit_autoflag_backdate(vals) for vals in vals_list])

    def write(self, vals):
        return super().write(self._vit_autoflag_backdate(vals))

    def _vit_backdate_not_future(self, backdate):
        """Date Done tidak boleh di masa depan: backdate di masa depan diabaikan."""
        if backdate and backdate > fields.Datetime.now():
            _logger.warning("Backdate (Picking): %s tanggal %s di masa depan, backdate diabaikan.",
                            self.name, backdate)
            return False
        return backdate

    def _get_backdate_for_delivery(self):
        """Delivery (outgoing): selalu Scheduled Date, fallback date_order SO."""
        self.ensure_one()
        if self.picking_type_code != 'outgoing':
            return False
        if self.scheduled_date:
            return self.scheduled_date
        if self.origin:
            so = self.env['sale.order'].search([('name', '=', self.origin)], limit=1)
            if so and so.date_order:
                return so.date_order
        return False

    def _get_backdate_for_manual(self):
        """Tipe selain outgoing: hanya kalau Backdate Date Done dicentang."""
        self.ensure_one()
        if not self.vit_backdate_done:
            return False
        return self.scheduled_date

    def _get_backdate(self):
        """Tanggal backdate saat Validate. Masa depan diabaikan (Date Done tidak boleh
        di masa depan)."""
        self.ensure_one()
        if self.picking_type_code == 'outgoing':
            backdate = self._get_backdate_for_delivery()
        else:
            backdate = self._get_backdate_for_manual()
        return self._vit_backdate_not_future(backdate)

    @api.model
    def _parse_backdate_from_api(self, date_done, ignore_future=False):
        """Parse date_done payload API ('YYYY-MM-DD HH:MM:SS' / 'YYYY-MM-DD', jam WIB)
        -> datetime naive UTC. False kalau kosong; UserError kalau format salah.
        Masa depan: UserError, atau False (tanpa backdate) kalau ignore_future=True."""
        if not date_done:
            return False
        try:
            local_dt = fields.Datetime.to_datetime(date_done)
        except (ValueError, TypeError):
            local_dt = None
        if not local_dt:
            raise UserError(_(
                "Invalid date_done '%s'. Format: YYYY-MM-DD HH:MM:SS (Asia/Jakarta)", date_done))
        backdate = pytz.timezone('Asia/Jakarta').localize(local_dt) \
            .astimezone(pytz.utc).replace(tzinfo=None)
        if backdate > fields.Datetime.now():
            if ignore_future:
                _logger.info("Backdate (API): date_done %s di masa depan, divalidasi tanpa backdate.", date_done)
                return False
            raise UserError(_("date_done '%s' cannot be in the future", date_done))
        return backdate

    @api.model
    def _vit_backdate_vals_from_api(self, date_done):
        """Vals picking untuk backdate dari payload API (SAP): Scheduled Date = date_done
        dan Backdate Date Done dicentang -> button_validate memakai tanggal tersebut.
        {} kalau date_done kosong / di masa depan (validasi biasa, perilaku lama)."""
        backdate = self._parse_backdate_from_api(date_done, ignore_future=True)
        if not backdate:
            return {}
        return {'scheduled_date': backdate, 'vit_backdate_done': True}

    @staticmethod
    def _vit_to_naive_utc(backdate):
        if isinstance(backdate, datetime):
            return backdate.replace(tzinfo=None) if backdate.tzinfo else backdate
        return datetime.combine(backdate, datetime.min.time())

    def _vit_backdate_before_validate(self, backdate_utc):
        """Set tanggal move & move line sebelum validate."""
        self.ensure_one()
        self.move_ids.sudo().write({'date': backdate_utc})
        if self.move_line_ids:
            self.move_line_ids.sudo().write({'date': backdate_utc})

    def _vit_backdate_after_validate(self, backdate_utc):
        """Set date_done, tanggal move/move line final dan SVL setelah validate
        (Odoo 17 menimpa semuanya dengan waktu sekarang di _action_done)."""
        self.ensure_one()
        if self.state != 'done':
            return
        self.sudo().write({'date_done': backdate_utc})
        final_moves = self.move_ids.filtered(lambda m: m.state == 'done')
        if not final_moves:
            return
        final_moves.sudo().write({'date': backdate_utc})
        if self.move_line_ids:
            self.move_line_ids.sudo().write({'date': backdate_utc})
        if 'stock_valuation_layer_ids' in self.env['stock.move']._fields:
            self._force_backdate_svl_create_date(
                final_moves.mapped('stock_valuation_layer_ids').ids, backdate_utc)

    def _vit_action_done_grpo(self, cancel_backorder=False, backdate=False):
        """Pengganti _action_done() langsung untuk endpoint yang TIDAK lewat
        button_validate(), dengan backdate dari date_done payload API.
        Tanpa backdate: _action_done() standar."""
        for picking in self:
            if not backdate:
                picking.with_context(cancel_backorder=cancel_backorder)._action_done()
                continue
            backdate_utc = self._vit_to_naive_utc(backdate)
            _logger.info("Backdate (API): applying %s untuk picking %s", backdate_utc, picking.name)
            picking._vit_backdate_before_validate(backdate_utc)
            picking.with_context(cancel_backorder=cancel_backorder,
                                 force_period_date=backdate_utc)._action_done()
            picking._vit_backdate_after_validate(backdate_utc)
        return True

    def _force_backdate_svl_create_date(self, svl_ids, backdate):
        """create_date SVL dipakai laporan valuasi 'at date' -> ikut backdate."""
        if not svl_ids:
            return
        self.env['stock.valuation.layer'].flush_model()
        backdate_str = fields.Datetime.to_string(backdate)
        self.env.cr.execute("""
            UPDATE stock_valuation_layer
            SET create_date = %s, write_date = %s
            WHERE id = ANY(%s)
        """, (backdate_str, backdate_str, list(svl_ids)))
        self.env['stock.valuation.layer'].invalidate_model(['create_date', 'write_date'])

    def button_validate(self):
        """Backdate Delivery (selalu) dan tipe lain yang Backdate Date Done-nya dicentang.
        Picking tanpa backdate divalidasi bersama dalam satu panggilan (perilaku standar)."""
        backdates = {}
        for picking in self:
            backdate = picking._get_backdate()
            if backdate:
                backdates[picking.id] = self._vit_to_naive_utc(backdate)

        if not backdates:
            return super().button_validate()

        results = []
        normal = self.filtered(lambda p: p.id not in backdates)
        if normal:
            results.append(super(StockPicking, normal).button_validate())

        for picking in self.filtered(lambda p: p.id in backdates):
            backdate_utc = backdates[picking.id]
            _logger.info("Backdate (Picking): applying %s untuk picking %s", backdate_utc, picking.name)
            # 1) tanggal move sebelum validate
            picking._vit_backdate_before_validate(backdate_utc)
            # 2) validate; force_period_date -> tanggal jurnal persediaan (stock_account)
            results.append(super(StockPicking, picking.with_context(force_period_date=backdate_utc)).button_validate())
            # 3) date_done, move final, SVL. Kalau belum done (wizard backorder muncul),
            #    tidak ada yang ditulis; saat wizard selesai button_validate dipanggil lagi.
            picking._vit_backdate_after_validate(backdate_utc)

        # kembalikan action pertama (mis. wizard backorder)
        for res in results:
            if isinstance(res, dict):
                return res
        return True


class AccountMove(models.Model):
    _inherit = 'account.move'

    def action_post(self):
        """Customer invoice dari SO: tanggal invoice = tanggal SO.
        Odoo 17: tanggal diset SEBELUM posting supaya nomor invoice langsung sesuai
        tanggalnya (tidak perlu reset ke draft + nomor ulang yang meninggalkan gap)."""
        for move in self.filtered(lambda m: m.move_type == 'out_invoice'
                                  and m.state == 'draft' and m.invoice_origin):
            so = self.env['sale.order'].search([('name', '=', move.invoice_origin)], limit=1)
            if not so or not so.date_order:
                continue
            date_order = so.date_order.date() if isinstance(so.date_order, datetime) else so.date_order
            if move.invoice_date != date_order:
                _logger.info("Backdate (Invoice): mengubah invoice %s dari %s ke %s",
                             move.name, move.invoice_date, date_order)
                move.write({'invoice_date': date_order, 'date': date_order})
        return super().action_post()
