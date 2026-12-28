import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare
from odoo.tools.mail import plaintext2html

_logger = logging.getLogger(__name__)

# Nama operation type yang dipakai WH untuk Transfer Out. Dipakai sebagai default,
# bisa dioverride lewat ir.config_parameter kalau di DB client namanya beda.
# PENTING: endpoint /api/transfer_stock_out/ di dev_pos memfilter
# picking_type_id.name = 'TS Out', jadi kalau nama ini diganti, SAP tidak akan
# menarik Transfer Out yang dibuat dari sini.
DEFAULT_TRANSFER_OUT_PICKING_TYPE = 'TS Out'
PICKING_TYPE_PARAM = 'vit_transfer_request.transfer_out_picking_type_name'


class TransferRequest(models.Model):
    _name = 'transfer.request'
    _description = 'Transfer Request'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'request_date desc, id desc'
    _rec_name = 'doc_num'

    REQUEST_TYPE_SELECTION = [
        ('allocation', 'Alokasi Stock ke Store'),
        ('borrow', 'Peminjaman ke WH'),
    ]

    doc_num = fields.Char(string='Request Number', readonly=True, copy=False, tracking=True)
    request_date = fields.Datetime(string='Request Date', required=True, tracking=True,
                                   default=fields.Datetime.now)
    scheduled_date = fields.Datetime(string='Scheduled Date', tracking=True)
    request_type = fields.Selection(selection=REQUEST_TYPE_SELECTION, string='Request Type',
                                     required=True, default='allocation', tracking=True,
                                     help='Alokasi Stock ke Store: MD mengalokasikan stock WH ke store. '
                                          'Peminjaman ke WH: MD meminta pinjam stock dari WH.')
    transfer_type_id = fields.Many2one('transfer.type', string='Transfer Type', tracking=True,
                                        help='Jenis transaksi. Diteruskan ke Transfer Out yang dibuat dari request ini.')

    # Sumber barang (umumnya WH) dan tujuan barang (store / MD)
    warehouse_id = fields.Many2one('stock.warehouse', string='Source Warehouse', required=True, tracking=True)
    location_id = fields.Many2one('stock.location', string='Source Location', required=True, tracking=True,
                                   domain="[('usage', 'in', ('internal', 'transit'))]")
    warehouse_dest_id = fields.Many2one('stock.warehouse', string='Destination Warehouse', tracking=True)
    location_dest_id = fields.Many2one('stock.location', string='Destination Location', required=True, tracking=True,
                                        domain="[('usage', 'in', ('internal', 'transit'))]")

    requested_by_id = fields.Many2one('res.users', string='Requested By', tracking=True,
                                       default=lambda self: self.env.user)
    company_id = fields.Many2one('res.company', string='Company', required=True,
                                  default=lambda self: self.env.company)
    vit_notes = fields.Text(string='Note')

    state = fields.Selection([
        ('draft', 'Draft'),
        ('in_progress', 'In Progress'),
        ('done', 'Done'),
        ('cancel', 'Cancelled'),
    ], string='Status', default='draft', required=True, readonly=True, copy=False, tracking=True)

    line_ids = fields.One2many('transfer.request.line', 'request_id', string='Request Lines', copy=True)

    # Dipakai integrasi SAP, mengikuti pola dev_pos
    vit_trxid = fields.Char(string='Transaction ID', default=False, tracking=True)
    is_integrated = fields.Boolean(string='Integrated', default=False, readonly=True, tracking=True)

    picking_ids = fields.One2many('stock.picking', 'vit_transfer_request_id', string='Transfer Out')
    picking_count = fields.Integer(string='Transfer Out Count', compute='_compute_picking_count')
    has_active_transfer_out = fields.Boolean(
        string='Has Active Transfer Out', compute='_compute_has_active_transfer_out',
        help='True kalau sudah ada Transfer Out yang tidak Cancelled. Dipakai untuk menyembunyikan tombol '
             'Rilis Transfer Out dan mengunci form Transfer Request.')
    total_qty_requested = fields.Float(string='Total Requested', compute='_compute_total_qty', digits=(16, 3))
    total_qty_transferred = fields.Float(string='Total Transferred', compute='_compute_total_qty', digits=(16, 3))

    _sql_constraints = [
        ('doc_num_uniq', 'unique(doc_num)', 'Request Number harus unik.'),
    ]

    @api.depends('picking_ids')
    def _compute_picking_count(self):
        for record in self:
            record.picking_count = len(record.picking_ids)

    @api.depends('picking_ids.state')
    def _compute_has_active_transfer_out(self):
        for record in self:
            record.has_active_transfer_out = bool(
                record.picking_ids.filtered(lambda p: p.state != 'cancel'))

    @api.depends('line_ids.product_uom_qty', 'line_ids.qty_transferred')
    def _compute_total_qty(self):
        for record in self:
            record.total_qty_requested = sum(record.line_ids.mapped('product_uom_qty'))
            record.total_qty_transferred = sum(record.line_ids.mapped('qty_transferred'))

    @api.constrains('location_id', 'location_dest_id')
    def _check_locations(self):
        for record in self:
            if record.location_id and record.location_id == record.location_dest_id:
                raise ValidationError(_("Source Location dan Destination Location tidak boleh sama."))

    # ------------------------------------------------------------------
    # Blocking stock: qty TR tidak boleh melebihi stock available gudang
    # available = on hand source location
    #             - qty TS Out yang belum Done (Draft / Waiting / Ready) dari lokasi ini
    #             - sisa qty TR lain yang masih Draft (TR In Progress tidak dihitung; stock-nya
    #               sudah terwakili TS Out yang belum Done di atas)
    # Dihitung ulang setiap kali dibaca (field compute tidak disimpan).
    # ------------------------------------------------------------------
    BLOCKING_STATES = ('draft', 'in_progress')   # state TR yang dicek saat dibuat/diubah/confirm
    RESERVING_STATES = ('draft',)                # state TR lain yang dianggap memakai stock
    PENDING_MOVE_EXCLUDED_STATES = ('done', 'cancel')

    @api.model
    def _vit_lock_locations(self, location_ids):
        """Kunci stock per source location untuk TR & TS Out yang disimpan bersamaan.
        Odoo memakai isolasi REPEATABLE READ: advisory lock saja membuat B menunggu A, tapi B
        tetap membaca snapshot lama (tanpa simpanan A). UPDATE kosong pada baris lokasi membuat
        transaksi B gagal 'serialization failure' kalau A sudah commit lebih dulu; Odoo lalu
        mengulang request B dengan snapshot baru, sehingga stock available B dihitung ulang."""
        for location_id in sorted(set(location_ids)):
            self.env.cr.execute("UPDATE stock_location SET id = id WHERE id = %s", (location_id,))

    @api.model
    def _get_reserved_qty(self, location, products, exclude_ids=(), exclude_picking_ids=()):
        """Qty (UoM produk) yang sudah 'dipakai' di source location, per produk:
        1. TS Out yang belum Done/Cancel dari lokasi ini (termasuk Draft). Qty = Quantity yang
           sudah diisi user kalau ada, kalau belum pakai Demand. TS Out milik TR yang sedang
           dibuka (exclude_ids) dan TS Out yang sedang dibuka (exclude_picking_ids) tidak dihitung.
        2. Sisa qty TR lain yang masih Draft dikurangi qty TS Out-nya yang sudah dihitung
           di poin 1, supaya tidak terhitung dua kali.
        Return {product_id: qty}."""
        if not products:
            return {}
        exclude_ids = set(exclude_ids or ())
        exclude_picking_ids = set(exclude_picking_ids or ())
        reserved = {}

        def add(product_id, qty):
            reserved[product_id] = reserved.get(product_id, 0.0) + qty

        # 1. TS Out yang belum Done
        moves = self.env['stock.move'].sudo().search([
            ('product_id', 'in', products.ids),
            ('state', 'not in', self.PENDING_MOVE_EXCLUDED_STATES),
            ('picking_id', '!=', False),
            ('location_id', 'child_of', location.id),
        ]).filtered(lambda m: m.picking_id.vit_is_ts_out
                    and m.picking_id.id not in exclude_picking_ids
                    and m.vit_transfer_request_line_id.request_id.id not in exclude_ids)
        pending_by_line = {}
        for move in moves:
            qty_move_uom = move.quantity if move.quantity > 0 else move.product_uom_qty
            qty = move.product_uom._compute_quantity(qty_move_uom, move.product_id.uom_id)
            add(move.product_id.id, qty)
            if move.vit_transfer_request_line_id:
                line_id = move.vit_transfer_request_line_id.id
                pending_by_line[line_id] = pending_by_line.get(line_id, 0.0) + qty

        # 2. Sisa TR lain yang belum tercakup TS Out
        domain = [
            ('request_id.state', 'in', self.RESERVING_STATES),
            ('request_id.location_id', '=', location.id),
            ('product_id', 'in', products.ids),
            ('qty_remaining', '>', 0),
        ]
        if exclude_ids:
            domain.append(('request_id', 'not in', list(exclude_ids)))
        for line in self.env['transfer.request.line'].sudo().search(domain):
            remaining = line._qty_in_product_uom(line.qty_remaining) - pending_by_line.get(line.id, 0.0)
            if remaining > 0:
                add(line.product_id.id, remaining)
        return reserved

    def _check_stock_available(self):
        precision = self.env['decimal.precision'].precision_get('Product Unit of Measure')
        records = self.filtered(lambda r: r.state in self.BLOCKING_STATES and r.location_id and r.line_ids)
        if not records:
            return
        # Kunci per source location supaya 2 TR / TS Out yang disimpan bersamaan tidak sama-sama lolos:
        # yang menyimpan belakangan dihitung ulang dengan data simpanan yang pertama.
        self._vit_lock_locations(records.mapped('location_id').ids)

        for record in records:
            errors = []
            # Hanya produk storable yang punya stock on hand
            lines = record.line_ids.filtered(lambda l: l.product_id.type == 'product')
            requested = {}
            for line in lines:
                requested[line.product_id] = requested.get(line.product_id, 0.0) + \
                    line._qty_in_product_uom(line.qty_remaining)
            if not requested:
                continue
            products = self.env['product.product'].browse([p.id for p in requested])
            reserved = self._get_reserved_qty(record.location_id, products, exclude_ids=record.ids)
            on_hand = {p.id: p.qty_available for p in products.with_context(
                location=record.location_id.id, compute_child=True)}
            for product, qty in requested.items():
                available = on_hand.get(product.id, 0.0) - reserved.get(product.id, 0.0)
                if float_compare(qty, available, precision_digits=precision) > 0:
                    errors.append(_(
                        "- %(product)s: diminta %(qty)s %(uom)s, stock available %(available)s "
                        "(on hand %(on_hand)s, dipakai TR / TS Out lain %(reserved)s)",
                        product=product.display_name, qty=qty, uom=product.uom_id.name,
                        available=max(available, 0.0), on_hand=on_hand.get(product.id, 0.0),
                        reserved=reserved.get(product.id, 0.0)))
            if errors:
                raise ValidationError(_(
                    "Transfer Request %(doc)s tidak bisa disimpan/confirm karena qty melebihi "
                    "stock available di %(loc)s:\n%(lines)s",
                    doc=record.doc_num or _('baru'), loc=record.location_id.display_name,
                    lines="\n".join(errors)))

    @api.constrains('location_id', 'state', 'line_ids')
    def _constrains_stock_available(self):
        self._check_stock_available()

    @api.onchange('warehouse_id')
    def _onchange_warehouse_id(self):
        """Isi otomatis source location dari stock location warehouse."""
        if self.warehouse_id:
            self.location_id = self.warehouse_id.lot_stock_id

    @api.onchange('warehouse_dest_id')
    def _onchange_warehouse_dest_id(self):
        """Isi otomatis destination location. Pakai transit location kalau ada,
        karena konvensi TS Out di repo ini mengirim barang ke transit dulu."""
        if self.warehouse_dest_id:
            self.location_dest_id = self.warehouse_dest_id.location_transit or self.warehouse_dest_id.lot_stock_id

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('doc_num'):
                vals['doc_num'] = self.env['ir.sequence'].next_by_code('transfer.request.doc.num') or '/'
        return super(TransferRequest, self).create(vals_list)

    def unlink(self):
        for record in self:
            # Dokumen baru langsung In Progress, jadi masih boleh dihapus selama belum punya Transfer Out.
            if record.state == 'done' or (record.state == 'in_progress' and record.picking_ids):
                raise UserError(_("Transfer Request %s tidak bisa dihapus karena statusnya %s.",
                                  record.doc_num, record.state))
        return super(TransferRequest, self).unlink()

    # ------------------------------------------------------------------
    # Workflow IT-01: MD membuat Transfer Request (langsung In Progress, tanpa approval)
    # ------------------------------------------------------------------
    def action_submit(self):
        for record in self:
            if record.state != 'draft':
                raise UserError(_("Hanya request dengan status Draft yang bisa disubmit."))
            if not record.line_ids:
                raise UserError(_("Transfer Request %s belum punya item.", record.doc_num))
            record.state = 'in_progress'
        self._check_stock_available()

    def action_cancel(self):
        for record in self:
            if record.state == 'done':
                raise UserError(_("Transfer Request %s sudah Done, tidak bisa dibatalkan.", record.doc_num))
            if record.picking_ids.filtered(lambda p: p.state not in ('cancel',)):
                raise UserError(_("Batalkan dulu Transfer Out yang terkait dengan request %s.", record.doc_num))
            record.state = 'cancel'

    def _cancel_after_transfer_out_cancelled(self):
        """Dipanggil setelah Transfer Out dibatalkan. Request In Progress ikut Cancel kalau semua
        Transfer Out-nya sudah Cancel (tidak ada yang Done / masih berjalan). Request yang sudah
        pernah mengirim barang (ada TS Out Done) tidak dibatalkan. Request yang dibatalkan lewat sini
        tidak bisa dikembalikan ke Draft karena sudah punya Transfer Out, jadi user wajib membuat
        Transfer Request baru."""
        for record in self:
            if record.state not in ('draft', 'in_progress'):
                continue
            pickings = record.picking_ids
            if not pickings or any(p.state != 'cancel' for p in pickings):
                continue
            record.state = 'cancel'
            record.message_post(body=_(
                "Transfer Request dibatalkan otomatis karena Transfer Out %s dibatalkan. "
                "Silakan buat Transfer Request baru.", ', '.join(pickings.mapped('name'))))

    def action_reset_draft(self):
        for record in self:
            if record.state != 'cancel':
                raise UserError(_("Request %s tidak bisa dikembalikan ke Draft.", record.doc_num))
            if record.picking_ids:
                raise UserError(_("Request %s sudah punya Transfer Out, tidak bisa dikembalikan ke Draft.",
                                  record.doc_num))
            record.state = 'draft'

    # ------------------------------------------------------------------
    # Workflow IT-02: WH membuat Transfer Out berdasarkan Transfer Request
    # ------------------------------------------------------------------
    def _get_transfer_out_picking_type(self):
        """Cari operation type TS Out milik source warehouse."""
        self.ensure_one()
        picking_type_name = self.env['ir.config_parameter'].sudo().get_param(
            PICKING_TYPE_PARAM, DEFAULT_TRANSFER_OUT_PICKING_TYPE)

        domain = [('name', '=', picking_type_name), ('code', '=', 'internal')]
        picking_type = self.env['stock.picking.type'].search(
            domain + [('warehouse_id', '=', self.warehouse_id.id)], limit=1)
        if not picking_type:
            # fallback: operation type TS Out tanpa warehouse spesifik
            picking_type = self.env['stock.picking.type'].search(domain, limit=1)
        if not picking_type:
            raise UserError(_("Operation Type '%s' tidak ditemukan untuk warehouse %s.",
                              picking_type_name, self.warehouse_id.name))
        return picking_type

    def _prepare_transfer_out_values(self, picking_type, lines):
        """Siapkan vals stock.picking + move lines dari sisa qty request."""
        self.ensure_one()
        move_vals = []
        for line_number, line in enumerate(lines, start=1):
            move_vals.append((0, 0, {
                'name': line.product_id.name,
                'product_id': line.product_id.id,
                'product_uom': line.product_uom_id.id,
                'product_uom_qty': line.qty_remaining,
                'location_id': self.location_id.id,
                'location_dest_id': self.location_dest_id.id,
                'vit_line_number_sap': line_number,
                'vit_transfer_request_line_id': line.id,
            }))

        return {
            'picking_type_id': picking_type.id,
            'location_id': self.location_id.id,
            'location_dest_id': self.location_dest_id.id,
            'scheduled_date': self.scheduled_date or self.request_date,
            'origin': self.doc_num,
            # picking.note = Html, vit_notes = Text: konversi supaya baris baru tidak hilang
            'note': plaintext2html(self.vit_notes) if self.vit_notes else False,
            'company_id': self.company_id.id,
            'vit_transfer_type_id': self.transfer_type_id.id,
            'vit_warehouse_id': self.warehouse_id.id,
            'vit_warehouse_dest_id': self.warehouse_dest_id.id,
            'vit_transfer_request_id': self.id,
            'move_ids_without_package': move_vals,
        }

    def action_create_transfer_out(self):
        self.ensure_one()
        if self.state not in ('draft', 'in_progress'):
            raise UserError(_("Transfer Out hanya bisa dibuat dari request dengan status Draft / In Progress."))
        if not self.line_ids:
            raise UserError(_("Transfer Request %s belum punya item.", self.doc_num))
        # Guard anti dobel: tombol sudah disembunyikan di UI, ini jaga-jaga untuk klik ganda /
        # form yang belum ke-refresh. Row dikunci dulu supaya klik paralel menunggu, lalu re-read dari DB.
        self.env.cr.execute("SELECT id FROM transfer_request WHERE id = %s FOR UPDATE", (self.id,))
        self.invalidate_recordset(['picking_ids'])
        active_pickings = self.picking_ids.filtered(lambda p: p.state != 'cancel')
        if active_pickings:
            raise UserError(_("Request %s sudah punya Transfer Out (%s). Transfer Out tidak bisa dibuat dua kali.",
                              self.doc_num, ', '.join(active_pickings.mapped('name'))))

        precision = self.env['decimal.precision'].precision_get('Product Unit of Measure')
        lines = self.line_ids.filtered(
            lambda l: float_compare(l.qty_remaining, 0.0, precision_digits=precision) > 0)
        if not lines:
            raise UserError(_("Semua item pada request %s sudah ditransfer.", self.doc_num))

        if self.state == 'draft':
            # Confirm pertama: Draft -> In Progress (cek stock seperti Submit)
            self.state = 'in_progress'
            self._check_stock_available()

        picking_type = self._get_transfer_out_picking_type()
        picking = self.env['stock.picking'].create(
            self._prepare_transfer_out_values(picking_type, lines))

        self.message_post(body=_("Transfer Out %s dibuat dari request ini.", picking.name))

        # Sengaja tidak me-return action: user tetap di form Transfer Request (form di-reload,
        # smart button Transfer Out & chatter ter-update). TS Out dibuka lewat smart button.
        return True

    def action_print_stock_transfer(self):
        """Cetak report Stock Transfer. Boleh untuk Transfer Request In Progress (lampiran gudang)
        dan Done."""
        if any(record.state not in ('in_progress', 'done') for record in self):
            raise UserError(_("Report Stock Transfer hanya bisa dicetak untuk Transfer Request "
                              "yang berstatus In Progress atau Done."))
        return self.env.ref(
            'vit_transfer_request.action_report_transfer_request_stock_transfer').report_action(self)

    def action_view_transfer_out(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Transfer Out'),
            'res_model': 'stock.picking',
            'view_mode': 'tree,form',
            'domain': [('vit_transfer_request_id', '=', self.id)],
            'context': {'create': False, 'vit_default_ts_kind': 'ts_out',
                        'form_view_ref': 'vit_transfer_request.view_stock_picking_form_ts_only',
                        'tree_view_ref': 'vit_transfer_request.view_stock_picking_tree_ts_only'},
        }

    def _update_fulfilment_state(self):
        """Dipanggil setelah Transfer Out divalidasi / dibatalkan. Request maju ke Done kalau:
        - semua item sudah ditransfer penuh, ATAU
        - sudah ada Transfer Out yang Done dan tidak ada lagi Transfer Out yang masih berjalan
          (bukan Done / Cancel). Pengiriman sebagian tetap menutup request; sisanya tidak
          dikirim dan tetap terlihat di Remaining Qty.
        Kalau user memilih Create Backorder, request baru Done setelah backorder itu Done / Cancel."""
        precision = self.env['decimal.precision'].precision_get('Product Unit of Measure')
        for record in self:
            if record.state != 'in_progress':
                continue
            lines = record.line_ids
            if not lines:
                continue
            fully_transferred = all(
                float_compare(line.qty_remaining, 0.0, precision_digits=precision) <= 0
                for line in lines)
            pickings = record.picking_ids
            has_done = any(p.state == 'done' for p in pickings)
            has_pending = any(p.state not in ('done', 'cancel') for p in pickings)
            if fully_transferred or (has_done and not has_pending):
                record.state = 'done'


class TransferRequestLine(models.Model):
    _name = 'transfer.request.line'
    _description = 'Transfer Request Line'
    _order = 'request_id, id'

    request_id = fields.Many2one('transfer.request', string='Transfer Request', required=True,
                                  ondelete='cascade')
    product_id = fields.Many2one('product.product', string='Product', required=True,
                                  domain="[('type', 'in', ('product', 'consu'))]")
    product_code = fields.Char(string='Product Code', related='product_id.default_code', readonly=True)
    product_name = fields.Char(string='Product Name', related='product_id.name', readonly=True)
    product_uom_qty = fields.Float(string='Requested Qty', required=True, default=1.0, digits=(16, 3))
    product_uom_id = fields.Many2one('uom.uom', string='UoM', required=True)
    vit_notes = fields.Char(string='Note')
    vit_line_number_sap = fields.Integer(string='Line Number SAP')

    move_ids = fields.One2many('stock.move', 'vit_transfer_request_line_id', string='Stock Moves')
    qty_transferred = fields.Float(string='Transferred Qty', compute='_compute_qty_transferred',
                                    store=True, digits=(16, 3))
    qty_remaining = fields.Float(string='Remaining Qty', compute='_compute_qty_transferred',
                                  store=True, digits=(16, 3))

    @api.depends('product_uom_qty', 'move_ids.state', 'move_ids.quantity')
    def _compute_qty_transferred(self):
        for line in self:
            done_moves = line.move_ids.filtered(lambda m: m.state == 'done')
            transferred = sum(done_moves.mapped('quantity'))
            line.qty_transferred = transferred
            line.qty_remaining = max(line.product_uom_qty - transferred, 0.0)

    qty_available = fields.Float(string='Stock Available', compute='_compute_qty_available',
                                 digits=(16, 3),
                                 help='On hand di source location dikurangi qty TS Out yang belum Done '
                                      '(termasuk Draft) dan sisa qty TR lain yang masih Draft '
                                      '(dalam UoM produk). Dihitung ulang setiap kali dibuka.')

    def _qty_in_product_uom(self, qty):
        self.ensure_one()
        if self.product_uom_id and self.product_id and self.product_uom_id != self.product_id.uom_id:
            return self.product_uom_id._compute_quantity(qty, self.product_id.uom_id)
        return qty

    @api.depends('product_id', 'request_id.location_id')
    def _compute_qty_available(self):
        for line in self:
            location = line.request_id.location_id
            if not line.product_id or not location or line.product_id.type != 'product':
                line.qty_available = 0.0
                continue
            on_hand = line.product_id.with_context(location=location.id, compute_child=True).qty_available
            exclude = [line.request_id._origin.id] if line.request_id._origin.id else []
            reserved = self.env['transfer.request']._get_reserved_qty(
                location, line.product_id, exclude_ids=exclude)
            line.qty_available = on_hand - reserved.get(line.product_id.id, 0.0)

    @api.constrains('product_id', 'product_uom_qty', 'product_uom_id')
    def _constrains_stock_available(self):
        self.mapped('request_id')._check_stock_available()

    @api.constrains('product_uom_qty')
    def _check_product_uom_qty(self):
        for line in self:
            if line.product_uom_qty <= 0:
                raise ValidationError(_("Requested Qty untuk produk %s harus lebih besar dari 0.",
                                        line.product_id.display_name))

    @api.onchange('product_id')
    def _onchange_product_id(self):
        if self.product_id:
            self.product_uom_id = self.product_id.uom_id
