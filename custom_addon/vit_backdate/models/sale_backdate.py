# models/sale_backdate.py  (Odoo 17)
import logging
from datetime import datetime, time

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.http import request

_logger = logging.getLogger(__name__)

LOCAL_TZ = 'Asia/Jakarta'


def _saved_from_picking_form():
    """True kalau kode ini sedang jalan karena KLIEN WEB menyimpan stock.picking
    secara langsung (form / list / import Excel), yaitu RPC
    /web/dataset/call_kw/stock.picking/<method>. Sengaja SEMPIT: picking yang
    dibuat KODE (konfirmasi PO/SO, sync MC lewat XML-RPC, POS, cron) tidak ikut,
    walau kodenya dipicu dari tombol di UI, karena path RPC-nya lain."""
    try:
        path = request.httprequest.path or ''
    except (RuntimeError, AttributeError):
        return False          # tidak ada request web (cron, shell, test, XML-RPC tanpa request)
    return path.startswith('/web/dataset/call_kw/stock.picking/')


def _local_date(record, dt):
    """Tanggal LOKAL (tz user, default Asia/Jakarta) dari datetime naive UTC.
    Dipakai supaya tanggal jurnal/invoice tidak mundur sehari untuk transaksi pagi hari WIB."""
    if not dt:
        return False
    if not isinstance(dt, datetime):
        return dt
    tz_record = record.with_context(tz=record.env.context.get('tz') or record.env.user.tz or LOCAL_TZ)
    return fields.Datetime.context_timestamp(tz_record, dt).date()


def _local_midnight_utc(record, dt):
    """00:00 jam LOKAL pada tanggal lokal `dt`, dikembalikan sebagai datetime naive UTC."""
    tz = pytz.timezone(record.env.context.get('tz') or record.env.user.tz or LOCAL_TZ)
    local_day = _local_date(record, dt)
    return tz.localize(datetime.combine(local_day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _prepare_confirmation_values(self):
        """Confirm tidak menimpa date_order dengan waktu sekarang (supaya backdate tetap)."""
        vals = super()._prepare_confirmation_values()
        if self.date_order:
            vals.pop('date_order', None)
        return vals

    def action_confirm(self):
        """Scheduled Date Delivery = tanggal Order Date (00:00 waktu lokal)."""
        res = super().action_confirm()
        for order in self.filtered('date_order'):
            deliveries = order.picking_ids.filtered(
                lambda p: p.picking_type_code == 'outgoing' and p.state not in ('done', 'cancel'))
            if not deliveries:
                continue
            scheduled = _local_midnight_utc(order, order.date_order)
            deliveries.sudo().write({'scheduled_date': scheduled})
            _logger.info("Backdate (SO): set scheduled_date=%s untuk SO %s", scheduled, order.name)
        return res

    def _prepare_invoice(self):
        """Invoice Date / Accounting Date = tanggal Order Date."""
        vals = super()._prepare_invoice()
        if self.date_order:
            date_val = _local_date(self, self.date_order)
            vals['invoice_date'] = date_val
            vals['date'] = date_val
            _logger.info("Backdate (Invoice): set invoice_date=%s untuk SO %s", date_val, self.name)
        return vals


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # Opt-in backdate Date Done untuk picking yang BUKAN Delivery dari SO (Receipt, Internal,
    # TS Out/TS In, Goods Receipt/Issue, dst). Delivery dari SO selalu backdate.
    # Sengaja opt-in supaya alur otomatis tidak ikut ter-backdate: Receipt PO (scheduled_date =
    # rencana kedatangan), TS Out (scheduled_date = saat dibuat, validate bisa beberapa hari kemudian).
    vit_backdate_done = fields.Boolean(
        string='Backdate Date Done', copy=False, tracking=True,
        help="Kalau dicentang, saat Validate: Date Done, tanggal stock move, "
             "dan jurnal persediaan mengikuti Scheduled Date (bukan waktu "
             "Validate). Otomatis tercentang saat Scheduled Date diubah ke "
             "tanggal yang sudah lewat di form. Scheduled Date di masa depan "
             "diabaikan.")
    # Tanggal Date Done dari API (SAP date_done), terpisah dari Scheduled Date supaya
    # Scheduled Date tetap sesuai yang dikirim. Kosong -> backdate memakai Scheduled Date.
    vit_backdate_date = fields.Datetime(
        string='Backdate Date (API)', copy=False, readonly=True,
        help="Tanggal Date Done dari API (date_done). Kalau terisi dan Backdate Date Done "
             "dicentang, saat Validate dipakai tanggal ini, bukan Scheduled Date.")

    @api.onchange('scheduled_date')
    def _onchange_scheduled_date_vit_backdate(self):
        """Di FORM: Scheduled Date diubah ke hari yang sudah lewat -> centang Backdate Date Done
        otomatis (masih bisa di-uncheck user)."""
        today = fields.Date.context_today(self)
        for picking in self:
            if not picking.scheduled_date or picking.sale_id:
                continue
            picking.vit_backdate_done = _local_date(picking, picking.scheduled_date) < today

    def _vit_autoflag_backdate(self, vals):
        """SISI SERVER: saat user menyimpan Scheduled Date lewat form picking, centang Backdate
        Date Done kalau tanggalnya sudah lewat. Nilai vit_backdate_done yang dikirim user
        dihormati (tidak ditimpa)."""
        if not vals.get('scheduled_date') or 'vit_backdate_done' in vals:
            return vals
        if not _saved_from_picking_form():
            return vals
        scheduled = fields.Datetime.to_datetime(vals['scheduled_date'])
        return dict(vals, vit_backdate_done=_local_date(self, scheduled) < fields.Date.context_today(self))

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._vit_autoflag_backdate(vals) for vals in vals_list])

    def write(self, vals):
        return super().write(self._vit_autoflag_backdate(vals))

    def _vit_is_so_delivery(self):
        self.ensure_one()
        return self.picking_type_code == 'outgoing' and bool(self.sale_id)

    def _get_backdate_for_manual(self):
        """Backdate opt-in: hanya kalau vit_backdate_done dicentang dan scheduled_date terisi.
        Scheduled Date di masa depan diabaikan (Date Done tidak boleh di masa depan)."""
        self.ensure_one()
        backdate = self.vit_backdate_date or self.scheduled_date
        if not self.vit_backdate_done or not backdate:
            return False
        if backdate > fields.Datetime.now():
            _logger.warning("Backdate (Picking): %s tanggal backdate %s di masa depan, backdate diabaikan.",
                            self.name, backdate)
            return False
        return backdate

    def _get_backdate_for_delivery(self):
        """Backdate Delivery dari SO: Scheduled Date, kalau kosong Order Date SO.
        Tanggal di masa depan diabaikan."""
        self.ensure_one()
        if not self._vit_is_so_delivery():
            return False
        backdate = self.scheduled_date or self.sale_id.date_order
        if not backdate or backdate > fields.Datetime.now():
            return False
        return backdate

    @api.model
    def _parse_backdate_from_api(self, date_done, ignore_future=False):
        """Parse date_done dari payload API ('YYYY-MM-DD HH:MM:SS' atau 'YYYY-MM-DD') dalam jam
        lokal Asia/Jakarta, lalu dikonversi ke datetime naive UTC. Return False kalau kosong.
        Raise UserError kalau format salah. Masa depan: UserError, atau False (tanpa backdate)
        kalau ignore_future=True (signature sama dengan dev_pos/models/sale_backdate.py yang
        memanggilnya dengan ignore_future=True dari API SAP)."""
        if not date_done:
            return False
        try:
            local_dt = fields.Datetime.to_datetime(date_done)
        except (ValueError, TypeError):
            local_dt = None
        if not local_dt:
            raise UserError(_("Invalid date_done '%s'. Format: YYYY-MM-DD HH:MM:SS (Asia/Jakarta)", date_done))
        backdate = pytz.timezone(LOCAL_TZ).localize(local_dt).astimezone(pytz.utc).replace(tzinfo=None)
        if backdate > fields.Datetime.now():
            if ignore_future:
                _logger.info("Backdate (API): date_done %s di masa depan, divalidasi tanpa backdate.", date_done)
                return False
            raise UserError(_("date_done '%s' cannot be in the future", date_done))
        return backdate

    @api.model
    def _vit_backdate_vals_from_api(self, date_done):
        """Vals picking untuk backdate dari payload API (SAP, dipakai dev_pos): date_done disimpan
        di vit_backdate_date dan Backdate Date Done dicentang -> button_validate memakai tanggal
        tersebut sebagai Date Done. Scheduled Date TIDAK diubah (tetap dari payload).
        {} kalau date_done kosong / di masa depan (validasi biasa)."""
        backdate = self._parse_backdate_from_api(date_done, ignore_future=True)
        if not backdate:
            return {}
        return {'vit_backdate_date': backdate, 'vit_backdate_done': True}

    @staticmethod
    def _vit_to_naive_utc(backdate):
        if isinstance(backdate, datetime):
            return backdate.replace(tzinfo=None) if backdate.tzinfo else backdate
        return datetime.combine(backdate, time.min)

    def _vit_backdate_context(self, backdate_utc):
        """force_period_date (dipakai stock_account Odoo 17 untuk tanggal jurnal persediaan)
        diisi TANGGAL LOKAL, bukan datetime UTC, supaya tidak mundur sehari."""
        return {'force_period_date': _local_date(self, backdate_utc)}

    def _vit_backdate_before_validate(self, backdate_utc):
        self.ensure_one()
        self.move_ids.sudo().write({'date': backdate_utc})
        if self.move_line_ids:
            self.move_line_ids.sudo().write({'date': backdate_utc})

    def _vit_backdate_after_validate(self, backdate_utc):
        """Odoo 17 _action_done menimpa date_done / move.date / move_line.date dengan waktu
        sekarang, jadi ditulis ulang di sini. Hanya untuk picking yang sudah done."""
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
            svl_ids = final_moves.mapped('stock_valuation_layer_ids').ids
            if svl_ids:
                self._force_backdate_svl_create_date(svl_ids, backdate_utc)

    def _vit_action_done_grpo(self, cancel_backorder=False, backdate=False):
        """Pengganti _action_done() untuk endpoint GRPO (kalau ada) dengan date_done dari API.
        Tanpa backdate: _action_done() standar."""
        for picking in self:
            if not backdate:
                picking.with_context(cancel_backorder=cancel_backorder)._action_done()
                continue
            backdate_utc = self._vit_to_naive_utc(backdate)
            _logger.info("Backdate (GRPO): applying %s untuk picking %s", backdate_utc, picking.name)
            picking._vit_backdate_before_validate(backdate_utc)
            picking.with_context(cancel_backorder=cancel_backorder,
                                 **picking._vit_backdate_context(backdate_utc))._action_done()
            picking._vit_backdate_after_validate(backdate_utc)
        return True

    def _force_backdate_svl_create_date(self, svl_ids, backdate):
        if not svl_ids:
            return
        backdate_str = fields.Datetime.to_string(backdate)
        self.env.cr.execute("""
            UPDATE stock_valuation_layer
               SET create_date = %s, write_date = %s
             WHERE id = ANY(%s)
        """, (backdate_str, backdate_str, svl_ids))
        self.env['stock.valuation.layer'].invalidate_model(['create_date', 'write_date'])

    def button_validate(self):
        """Delivery dari SO: selalu backdate ke Scheduled Date. Picking lain: hanya kalau
        Backdate Date Done dicentang. Selain itu: proses standar."""
        results = []
        for picking in self:
            if picking._vit_is_so_delivery():
                backdate = picking._get_backdate_for_delivery()
            else:
                backdate = picking._get_backdate_for_manual()

            if not backdate:
                results.append(super(StockPicking, picking).button_validate())
                continue

            backdate_utc = self._vit_to_naive_utc(backdate)
            _logger.info("Backdate (Picking): applying %s untuk picking %s", backdate_utc, picking.name)
            # Scheduled Date dihitung ulang dari tanggal move (yang diset ke tanggal backdate),
            # jadi disimpan dulu untuk dikembalikan kalau Date Done berbeda dari Scheduled Date.
            original_scheduled = picking.scheduled_date

            # 1) tanggal move sebelum validate
            picking._vit_backdate_before_validate(backdate_utc)
            # 2) validate dengan force_period_date (tanggal jurnal persediaan)
            results.append(super(StockPicking, picking.with_context(
                **picking._vit_backdate_context(backdate_utc))).button_validate())
            # 3) date_done, move final, SVL. Kalau belum done (wizard backorder / immediate
            #    transfer muncul), tidak ditulis; saat wizard selesai button_validate dipanggil lagi.
            picking._vit_backdate_after_validate(backdate_utc)
            if (picking.state == 'done' and picking.vit_backdate_date and original_scheduled
                    and picking.scheduled_date != original_scheduled):
                picking.sudo().write({'scheduled_date': original_scheduled})

        for r in results:
            if isinstance(r, dict):
                return r
        return True


class AccountMove(models.Model):
    _inherit = 'account.move'

    def action_post(self):
        """Customer invoice dari SO: Invoice Date / Accounting Date disamakan dengan Order Date
        SEBELUM posting (versi Odoo 19 me-reset ke draft lalu post ulang setelah posting; di
        Odoo 17 itu membuang nomor invoice yang sudah terpakai, jadi diubah ke sebelum posting)."""
        for move in self.filtered(lambda m: m.state == 'draft'
                                  and m.move_type == 'out_invoice' and m.invoice_origin):
            so = self.env['sale.order'].search([('name', '=', move.invoice_origin)], limit=1)
            if not so or not so.date_order:
                continue
            date_order = _local_date(so, so.date_order)
            if move.invoice_date != date_order or move.date != date_order:
                _logger.info("Backdate (Invoice): %s invoice_date %s -> %s",
                             move.name or move.id, move.invoice_date, date_order)
                move.write({'invoice_date': date_order, 'date': date_order})
        return super().action_post()
