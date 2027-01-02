import functools
import inspect
import json
import logging
import xmlrpc.client
from datetime import datetime, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..models.merchandise_category import MERCHANDISE_CATEGORY_FIELDS
from .data_integrator import DataIntegrator
from .data_transaksi import DataTransaksi
from .data_transaksiMCtoSS import DataTransaksiMCtoSS
from .odoo_client import OdooClient, OdooConnectionError

_logger = logging.getLogger(__name__)


class SettingConfig(models.Model):
    _name = "setting.config"
    _rec_name = "vit_config_server_name"
    _description = "Master Configuration"

    SERVER_SELECTION = [
        ('mc', 'Master Console'),
        ('ss', 'Store Server'),
    ]

    vit_config_server = fields.Selection(selection=SERVER_SELECTION, string='Server Selection')
    vit_config_server_name = fields.Char(string='Warehouse Name')
    vit_config_url = fields.Char(string='url')
    vit_config_db = fields.Char(string='Database Name')
    vit_config_username = fields.Char(string='Username')
    vit_config_password = fields.Char(string='Password')
    vit_config_password_api = fields.Char(string='Password API')
    vit_linked_server = fields.Boolean(string="Linked Server", default=False)
    vit_state = fields.Selection([
        ('failed', 'Failed'),
        ('success', 'Success')], default='failed', string="Status")

    # ------------------------------------------------------------------
    # Log note untuk server yang tidak bisa dihubungi (sync di-skip)
    # ------------------------------------------------------------------
    def _log_sync_connection_failed(self, server_name, process, error):
        """Catat ke log.note (MC) bahwa sync ke/dari server ini di-skip karena tidak bisa dihubungi."""
        message = f"[{process}] Sync di-skip, server {server_name} tidak bisa dihubungi: {error}"
        _logger.warning(message)
        try:
            now = fields.Datetime.now()
            # savepoint: kegagalan menulis log tidak boleh membatalkan transaksi sync
            with self.env.cr.savepoint():
                self.env['log.note'].sudo().create({
                    'vit_doc_type': 'Koneksi Server',
                    'vit_trx_key': server_name or '-',
                    'vit_trx_date': now,
                    'vit_sync_date': now,
                    'vit_sync_status': 'Failed',
                    'vit_sync_desc': message,
                })
        except Exception as e:
            _logger.error(f"Gagal membuat log note koneksi untuk {server_name}: {e}")

    def get_config_mc(self):
        search_config = self.env['setting.config'].search([('vit_config_server', '=', 'mc')])
        if not search_config:
            raise ValidationError(_("Master Console belum terkonfigurasi"))

        config_mc = search_config[0]
        if not config_mc.vit_linked_server:
            return None

        url = config_mc.vit_config_url + "/jsonrpc"
        try:
            return OdooClient(url, config_mc.vit_config_db, config_mc.vit_config_username,
                              config_mc.vit_config_password, config_mc.vit_config_server_name)
        except Exception as e:
            # MC tidak bisa dihubungi -> tidak ada yang bisa di-sync, catat lalu skip
            self._log_sync_connection_failed(config_mc.vit_config_server_name or 'MC', 'Koneksi MC', e)
            return None

    def get_config(self, store):
        """Kembalikan (mc_client, ss_clients). Store yang tidak bisa dihubungi di-skip dan dicatat
        di log note. Hasilnya bisa (None, []) / (mc, []) kalau semua server tidak bisa dihubungi."""
        if store:
            search_config = self.env['setting.config'].search([('id', 'in', store if isinstance(store, (list, tuple)) else [store])])
        else:
            # get config all store
            search_config = self.env['setting.config'].search([('vit_config_server', '=', 'ss')])

        linked_configs = search_config.filtered(lambda c: c.vit_linked_server)
        if not linked_configs:
            raise ValueError("Both Master Console and Store Server configurations are required.")

        mc_client = self.get_config_mc()
        ss_clients = []
        if mc_client is None:
            return None, ss_clients

        for configs in linked_configs:
            url = configs.vit_config_url + "/jsonrpc"
            try:
                ss_clients.append(OdooClient(url, configs.vit_config_db, configs.vit_config_username,
                                             configs.vit_config_password, configs.vit_config_server_name))
            except Exception as e:
                self._log_sync_connection_failed(configs.vit_config_server_name, 'Koneksi Store', e)

        self._push_mc_connection_to_stores(ss_clients)
        return mc_client, ss_clients

    # Parameter sistem di store yang dibaca integrasi_pos_loyalty (store) untuk cek coupon ke MC.
    STORE_MC_CONNECTION_PARAM = 'integrasi_pos.mc_connection'

    def _push_mc_connection_to_stores(self, ss_clients):
        """Kirim koneksi Master Console (setting.config) ke tiap store, supaya POS store bisa
        membaca dan mengurangi coupon di MC secara real-time. Kredensial tetap dikelola di sini;
        set_param di store hanya menulis kalau nilainya berubah."""
        config_mc = self.env['setting.config'].search([('vit_config_server', '=', 'mc')], limit=1)
        if not config_mc or not config_mc.vit_config_url:
            return
        value = json.dumps({
            'url': config_mc.vit_config_url,
            'db': config_mc.vit_config_db,
            'username': config_mc.vit_config_username,
            'password': config_mc.vit_config_password,
        })
        for ss_client in ss_clients:
            try:
                ss_client.call_odoo('object', 'execute_kw', ss_client.db, ss_client.uid, ss_client.password,
                                    'ir.config_parameter', 'set_param',
                                    [self.STORE_MC_CONNECTION_PARAM, value])
            except Exception as e:
                _logger.warning(f"Gagal mengirim koneksi MC ke store {ss_client.server_name}: {e}")

    def get_date(self, datefrom, dateto):
        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
        else:
            date_to = datetime.today() + timedelta(days=1)
            date_from = date_to - timedelta(days=3)

        return date_from, date_to

    def create_list_warehouse(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_warehouse_master('stock.warehouse', ['name', 'lot_stock_id', 'location_transit'], 'Insert Warehouse', datefrom, dateto)

    def convert_datetime_to_string(self, date_from, date_to):
        # Konversi datetime ke string
        if isinstance(date_from, datetime):
            date_from = date_from.strftime('%Y-%m-%d %H:%M:%S')
        if isinstance(date_to, datetime):
            date_to = date_to.strftime('%Y-%m-%d %H:%M:%S')

        return date_from, date_to

    def update_location_idmc(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.update_location_id_mc('stock.location', ['id', 'complete_name', 'allow_negative_stock'], 'Update ID MC', datefrom, dateto)

    def create_master_employee(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)  # belum ditambahkan is_store dan is_cashier
            integrator_master.transfer_data('hr.employee', ['name', 'mobile_phone', 'work_phone', 'work_email', 'is_sales', 'is_cashier', 'is_pic', 'pin', 'create_date', 'write_date'], 'Sales Employee', date_from, date_to)
            # Betulkan id_mc employee yang sudah terlanjur ada di store (setiap store)
            DataTransaksiMCtoSS(mc_client, ss_client).reconcile_id_mc('hr.employee')
            # User tidak disync, hanya id_mc user store diisi / dibetulkan (dicocokkan lewat login)
            DataTransaksiMCtoSS(mc_client, ss_client).reconcile_id_mc('res.users', match_field='login')
            # Employee PIC -> Related User = user SPV store; bukan PIC -> dilepas dari user SPV
            DataTransaksiMCtoSS(mc_client, ss_client).sync_employee_spv_user()

    def create_master_item_utility(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            integrator_master.transfer_data('account.tax', ['name', 'description', 'amount_type', 'active', 'type_tax_use', 'tax_scope', 'amount', 'invoice_label', 'price_include', 'include_base_amount', 'invoice_repartition_line_ids', 'refund_repartition_line_ids', 'create_date', 'write_date'], 'Master Tax', date_from, date_to)
            integrator_master.transfer_data('product.category', ['complete_name', 'name', 'parent_id', 'property_valuation', 'create_date', 'write_date'], 'Master Item Group', date_from, date_to)
            integrator_master.transfer_data('pos.category', ['name', 'parent_id', 'sequence', 'create_date', 'write_date'], 'Master POS Category', date_from, date_to)
            integrator_master.transfer_data('uom.category', ['name', 'is_pos_groupable', 'create_date', 'write_date'], 'Master UoM Group', date_from, date_to)
            integrator_master.transfer_data('uom.uom', ['category_id', 'uom_type', 'name', 'factor', 'rounding', 'active', 'create_date', 'write_date'], 'Master UoM', date_from, date_to)

    def create_master_items(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            # raise ValidationError(_(f"{mc_client}, {ss_client}, {ss_clients}, {mc}, {ss}, {datefrom}, {dateto}, {date_from}, {date_to}")) # buat check debug ya
            # Master Merchandise Category harus sudah ada di SS sebelum produk (Many2one vit_merchandise_category_id)
            integrator_master.transfer_data('vit.merchandise.category', MERCHANDISE_CATEGORY_FIELDS + ['active', 'create_date', 'write_date'], 'Master Merchandise Category', date_from, date_to)
            integrator_master.transfer_data('product.template', ['name', 'sale_ok', 'purchase_ok', 'detailed_type', 'invoice_policy', 'uom_id', 'uom_po_id', 'list_price', 'standard_price', 'categ_id', 'default_code', 'pos_categ_ids', 'available_in_pos', 'taxes_id', 'active', 'create_date', 'write_date', 'image_1920', 'barcode', 'vit_sub_div', 'vit_item_kel', 'vit_item_type', 'brand', 'vit_merchandise_category_id'], 'Master Item', date_from, date_to)  # , 'multi_barcode_ids'

    def create_master_tags(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            integrator_master.transfer_data('product.tag', ['name', 'color', 'product_template_ids', 'create_date', 'write_date'], 'Master Tags', date_from, date_to)

    def create_master_barcode(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            integrator_master.transfer_data('multiple.barcode', ['barcode', 'product_tmpl_id', 'create_date', 'write_date'], 'Master Multiple Barcode', date_from, date_to)  # , 'multi_barcode_ids'

    def create_location(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.update_location_id_mc('stock.location', ['id', 'complete_name', 'allow_negative_stock'], 'Update ID MC', datefrom, dateto)

    def create_payment_method_pos_config_journal_invoicing(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.account_account_from_mc('account.account', ['id', 'name', 'code', 'account_type', 'reconcile'], 'Transaksi COA', datefrom, dateto)
            integrator_transaksiMCtoSS.journal_account_from_mc('account.journal', ['id', 'name', 'type', 'refund_sequence', 'is_store', 'code', 'account_control_ids', 'invoice_reference_type', 'invoice_reference_model'], 'Transaksi Journal', datefrom, dateto)
            integrator_transaksiMCtoSS.pos_config_from_mc('pos.config', ['id', 'name', 'module_pos_hr', 'is_store', 'is_posbox', 'other_devices'], 'Transaksi PoS Config', datefrom, dateto)
            # Isi / betulkan id_mc PoS Config yang sudah ada di store (dicocokkan lewat nama,
            # PoS Config MC milik store lain diabaikan)
            integrator_transaksiMCtoSS.reconcile_id_mc('pos.config', store_field='is_store')
            # id_mc journal harus benar SEBELUM payment method di-sync (journal dicari lewat id_mc)
            integrator_transaksiMCtoSS.reconcile_id_mc('account.journal', match_field='code', store_field='is_store')
            integrator_transaksiMCtoSS.payment_method_from_mc('pos.payment.method', ['id', 'name', 'is_online_payment', 'is_store', 'split_transactions', 'journal_id', 'config_ids', 'is_card', 'is_voucher'], 'Transaksi PoS Payment Method', datefrom, dateto)
            # Betulkan id_mc payment method yang sudah terlanjur ada di store (setiap store)
            integrator_transaksiMCtoSS.reconcile_id_mc('pos.payment.method', store_field='is_store')

    def create_master_pricelist(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            # Sync cepat: per baris harga yang berubah, batch (pengganti transfer_data pricelist)
            integrator_master.transfer_pricelist_fast(date_from, date_to)

    def create_master_operation_type(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            integrator_master.update_operation_types('stock.picking.type', ['name', 'code', 'sequence_id', 'sequence_code', 'warehouse_id', 'reservation_method', 'return_picking_type_id', 'default_location_return_id', 'create_backorder', 'use_create_lots', 'use_existing_lots', 'default_location_src_id', 'default_location_dest_id', 'create_date', 'write_date'], 'Update Master Operation', date_from, date_to)
            integrator_master.transfer_data('ir.sequence', ['name', 'implementation', 'code', 'active', 'prefix', 'suffix', 'use_date_range', 'padding', 'number_increment', 'create_date', 'write_date'], 'Master Sequence', date_from, date_to)
            integrator_master.transfer_data('stock.picking.type', ['name', 'code', 'sequence_id', 'sequence_code', 'warehouse_id', 'reservation_method', 'return_picking_type_id', 'default_location_return_id', 'create_backorder', 'use_create_lots', 'use_existing_lots', 'default_location_src_id', 'default_location_dest_id', 'create_date', 'write_date'], 'Master Operation', date_from, date_to)

    def create_master_discount(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksiMCtoSS.transfer_discount_loyalty('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'index_store', 'reward_ids', 'rule_ids', 'schedule_ids', 'member_ids'], 'Transfer Discount/Loyalty', datefrom, dateto)
            # integrator_transaksiMCtoSS.update_discount_loyalty('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'index_store', 'reward_ids', 'rule_ids'], 'Transfer Discount/Loyalty', datefrom, dateto)

    def update_master_discount(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.update_discount_loyalty('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'active', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'index_store', 'reward_ids', 'rule_ids', 'schedule_ids', 'member_ids'], 'Transfer Discount/Loyalty', datefrom, dateto)

    def create_manufacture_unbuild(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_manufacture_order('mrp.production', ['id', 'name', 'state', 'is_integrated', 'create_date', 'location_src_id', 'location_dest_id', 'picking_type_id', 'product_id', 'product_qty', 'bom_id', 'user_id', 'date_start', 'date_finished', 'move_raw_ids'], 'Transaksi Manufacture Order Inventory', datefrom, dateto)
            integrator_transaksi.transfer_unbuild_order('mrp.unbuild', ['id', 'name', 'state', 'is_integrated', 'create_date', 'location_id', 'location_dest_id', 'product_id', 'product_qty', 'bom_id', 'mo_id', 'unbuild_line_ids'], 'Transaksi Unbuild Order Inventory', datefrom, dateto)

    def create_master_bom(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.transfer_bom_master('mrp.bom', ['id', 'product_tmpl_id', 'product_id', 'code', 'type', 'product_qty', 'consumption', 'produce_delay', 'days_to_prepare_mo', 'create_date', 'is_integrated', 'bom_line_ids'], 'Master BOM', datefrom, dateto)

    def create_voucher_loyalty(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksiMCtoSS.transfer_loyalty_point_mc_to_ss('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'index_store', 'reward_ids', 'rule_ids'], 'Transfer Loyalty Point', datefrom, dateto)
            # integrator_transaksi.update_loyalty_point_ss_to_mc('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'reward_ids', 'rule_ids'], 'Transfer Discount/Loyalty', datefrom, dateto)

    def update_voucher_loyalty_store_to_mc(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.update_loyalty_point_ss_to_mc('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'reward_ids', 'rule_ids'], 'Transfer Discount/Loyalty', datefrom, dateto)
            integrator_transaksi.create_loyalty_point_ss_to_mc('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'reward_ids', 'rule_ids'], 'Transfer Discount/Loyalty', datefrom, dateto)

    def update_voucher_loyalty_mc_to_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksiMCtoSS.update_loyalty_point_mc_to_ss('loyalty.program', ['id', 'name', 'program_type', 'currency_id', 'pricelist_ids', 'portal_point_name', 'portal_visible', 'trigger', 'applies_on', 'date_from', 'date_to', 'limit_usage', 'pos_ok', 'pos_config_ids', 'sale_ok', 'vit_trxid', 'reward_ids', 'rule_ids'], 'Transfer Discount/Loyalty', datefrom, dateto)

    def create_master_customers_from_mc_to_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_master = DataIntegrator(mc_client, ss_client)
            integrator_master.transfer_data('res.partner.title', ['name', 'shortcut', 'create_date', 'write_date'], 'Master Customer Title', date_from, date_to)
            integrator_master.transfer_data('res.partner', ['name', 'street', 'street2', 'phone', 'mobile', 'email', 'website', 'title', 'customer_rank', 'supplier_rank', 'customer_code', 'vit_customer_group', 'property_product_pricelist', 'create_date', 'write_date'], 'Master Customer', date_from, date_to)
            # integrator_transaksiMCtoSS.transfer_customer_group('customer.group', ['id', 'vit_group_name', 'vit_pricelist_id'], 'Insert Customer Group', date_from, date_to)

    def create_master_customers_from_ss_to_mc(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            # raise ValidationError(_(f"{mc_client}, {ss_client}, {ss_clients}, {mc}, {ss}, {datefrom}, {dateto}, {date_from}, {date_to}")) buat check debug ya
            integrator_master.transfer_data_mc('res.partner.title', ['name', 'shortcut', 'create_date', 'write_date'], 'Master Customer Title', date_from, date_to)
            integrator_master.transfer_data_mc('res.partner', ['name', 'street', 'street2', 'phone', 'mobile', 'email', 'website', 'title', 'customer_rank', 'supplier_rank', 'customer_code', 'vit_customer_group', 'property_product_pricelist', 'create_date', 'write_date'], 'Master Customer', date_from, date_to)
            integrator_master.transfer_data_mc('loyalty.card', ['code', 'points_display', 'expiration_date', 'partner_id', 'points', 'program_id'], 'Master Loyalty', date_from, date_to)

    def create_master_employee_from_ss_to_mc(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_master = DataIntegrator(mc_client, ss_client)
            integrator_master.transfer_data_mc('hr.employee', ['name', 'mobile_phone', 'work_phone', 'work_email', 'is_cashier', 'is_pic', 'create_date', 'write_date'], 'Sales Employee', date_from, date_to)

    def create_purchase_order_from_mc_to_ss(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            # integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            # integrator_transaksiMCtoSS.purchase_order_from_mc('purchase.order', ['name', 'partner_id', 'partner_ref', 'currency_id', 'date_approve', 'date_planned', 'picking_type_id', 'vit_trxid'], 'Transaksi Purchase Order', date_from, date_to)
            integrator_master = DataIntegrator(mc_client, ss_client)
            integrator_master.transfer_data('purchase.order', ['partner_id', 'partner_ref', 'currency_id', 'date_approve', 'date_planned', 'picking_type_id', 'vit_trxid', 'order_line', 'create_date', 'write_date'], 'Transaksi Purchase Order', date_from, date_to)

    def delete_log_note(self):
        mc_client, ss_clients = self.get_config(False)
        for ss_client in ss_clients:
            try:
                integrator_master = DataIntegrator(mc_client, ss_client)
                integrator_master.set_log_mc.delete_data_log_expired()
                integrator_master.set_log_ss.delete_data_log_expired()
            except OdooConnectionError as e:
                self._log_sync_connection_failed(e.server_name or ss_client.server_name, 'delete_log_note', e)

    def transfer_pos_order_invoice(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
            print(f"mc_client: {mc_client}, ss_clients: {ss_clients}")
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksi.transfer_pos_order_invoice_ss_to_mc('pos.order', ['id', 'name', 'vit_pos_store', 'date_order', 'session_id', 'user_id', 'partner_id', 'pos_reference', 'vit_trxid', 'tracking_number', 'pricelist_id', 'employee_id', 'margin', 'amount_tax', 'amount_total', 'amount_paid', 'amount_return', 'state', 'lines', 'payment_ids'], 'Transaksi PoS Order Invoice', date_from, date_to)
            integrator_transaksiMCtoSS.validate_invoice('pos.order', ['id'], 'Validate PoS Order Invoice', date_from, date_to)
            # Tutup session MC setelah order masuk & di-invoice (lihat create_update_session_pos)
            integrator_transaksi.update_session_status('pos.session', ['name', 'state', 'start_at', 'stop_at', 'config_id'], 'Update Session PoS Order', date_from, date_to)

    def transfer_pos_order_invoice_rescue(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_pos_order_invoice_session_closed('pos.order', ['id', 'name', 'vit_pos_store', 'date_order', 'session_id', 'user_id', 'partner_id', 'pos_reference', 'vit_trxid', 'tracking_number', 'pricelist_id', 'employee_id', 'margin', 'amount_tax', 'amount_total', 'amount_paid', 'amount_return', 'state', 'lines', 'payment_ids'], 'Transaksi PoS Order Invoice', date_from, date_to)

    def create_end_of_shift(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_end_shift_from_store('end.shift', ['doc_num', 'vit_notes', 'cashier_id', 'session_id', 'start_date', 'end_date', 'is_integrated', 'line_ids', 'modal'], 'Transfer End Shift')

    def create_update_session_pos(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            # Session dulu dibuat di MC (selalu 'opened'), lalu order. Session MC baru di-close
            # di akhir transfer_pos_order_invoice, setelah order masuk & di-invoice, supaya Odoo
            # membuat delivery order (DO hanya dibuat bila session masih terbuka).
            integrator_transaksi.transfer_pos_order_session('pos.session', ['name', 'config_id', 'user_id', 'start_at', 'stop_at', 'state'], 'Master Session PoS Order Invoice', date_from, date_to)
            integrator_transaksi.transfer_pos_order_invoice_ss_to_mc_session_closed_before_inv('pos.order', ['id', 'name', 'date_order', 'session_id', 'user_id', 'partner_id', 'pos_reference', 'vit_trxid', 'tracking_number', 'pricelist_id', 'employee_id', 'margin', 'amount_tax', 'amount_total', 'amount_paid', 'amount_return', 'state', 'lines', 'payment_ids'], 'Transaksi PoS Order Invoice', date_from, date_to)

    def create_pos_order_utility(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_pos_order_invoice_ss_to_mc('pos.order', ['id', 'name', 'date_order', 'session_id', 'user_id', 'partner_id', 'pos_reference', 'vit_trxid', 'tracking_number', 'pricelist_id', 'employee_id', 'margin', 'amount_tax', 'amount_total', 'amount_paid', 'amount_return', 'state', 'lines', 'payment_ids'], 'Transaksi PoS Order Invoice', date_from, date_to)
            integrator_transaksi.update_session_status('pos.session', ['name', 'id', 'state', 'start_at', 'stop_at'], "Session Updated", date_from, date_to)
            integrator_transaksi.transfer_pos_order_session('pos.session', ['name', 'config_id', 'user_id', 'start_at', 'stop_at', 'state'], 'Master Session PoS Order Invoice', date_from, date_to)

    def validate_GRPO(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.validate_GRPO('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'move_ids_without_package'], 'Validate GRPO Inventory', date_from, date_to)

    def validate_goods_receipts_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.validate_goods_receipts_store('stock.picking', ['id'], 'Validate GRPO Inventory', date_from, date_to)

    def validate_goods_issue_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.validate_goods_issue_store('stock.picking', ['id'], 'Validate GRPO Inventory', date_from, date_to)

    def transfer_goods_receipt(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_goods_receipt('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'move_ids_without_package'], 'Transaksi Goods Receipt', date_from, date_to)

    def transfer_goods_issue(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_goods_issue('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'move_ids_without_package'], 'Transaksi PoS Order Inventory', date_from, date_to)

    def transfer_internal_transfers(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_internal_transfers_ss_to_mc('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'target_location', 'move_ids_without_package'], 'Transaksi TS Out', date_from, date_to)

    def transfer_receipts_ss_to_mc(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_receipts_ss('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'move_ids_without_package'], 'Transaksi Receipt', date_from, date_to)

    def transfer_inventory_adjustment(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_stock_adjustment('stock.move.line', ['reference', 'quantity', 'product_id', 'location_id', 'location_dest_id', 'company_id', 'state'], 'Transaksi Adjustment Stock', date_from, date_to)

    def transfer_inventory_counting(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksi.transfer_inventory_stock('inventory.stock', ['id', 'doc_num', 'vit_notes', 'warehouse_id', 'location_id', 'company_id', 'create_date', 'from_date', 'to_date', 'inventory_date', 'state'], 'Transaksi Inventory Counting', date_from, date_to)

    def transfer_ts_out(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksi.transfer_TSOUT_NEW('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'target_location', 'note', 'move_ids_without_package'], 'Transaksi TS Out', date_from, date_to)
            # integrator_transaksiMCtoSS.ts_in_from_mc('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'target_location', 'move_ids_without_package'], 'Transaksi TS In', date_from, date_to)
            # integrator_transaksi.validate_tsin_tsout('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'vit_trxid', 'move_ids_without_package'], 'Transaksi PoS Order Inventory', date_from, date_to)

    def transfer_ts_in(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.ts_in_from_mc('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'target_location', 'move_ids_without_package'], 'Transaksi TS In', date_from, date_to)
            # integrator_transaksi.validate_tsin_tsout('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'vit_trxid', 'move_ids_without_package'], 'Transaksi PoS Order Inventory', date_from, date_to)

    def validate_transfer_ts_in(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksi = DataTransaksi(ss_client, mc_client)
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            # integrator_transaksiMCtoSS.ts_in_from_mc('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'target_location', 'move_ids_without_package'], 'Transaksi TS In', date_from, date_to)
            integrator_transaksi.validate_tsin_tsout('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'vit_trxid', 'move_ids_without_package'], 'Transaksi PoS Order Inventory', date_from, date_to)

    def transfer_goods_receipt_from_mc_to_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.transfer_goods_receipt('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'move_ids_without_package'], 'Transaksi Goods Receipts', date_from, date_to)

    def validate_invoice(self, mc, ss, datefrom, dateto):
            if mc and ss:
                mc_client = mc
                ss_clients = ss
            else:
                mc_client, ss_clients = self.get_config(False)

            if datefrom and dateto:
                date_from = datefrom
                date_to = dateto
                # Format date_from and date_to to include time
                date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
                date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
            else:
                date_from, date_to = self.get_date(False, False)

            date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

            for ss_client in ss_clients:
                integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
                integrator_transaksiMCtoSS.validate_invoice('pos.order', ['id'], 'Validate PoS Order Invoice', date_from, date_to)

    def validate_ts_out_mc(self, mc, ss, datefrom, dateto):
            if mc and ss:
                mc_client = mc
                ss_clients = ss
            else:
                mc_client, ss_clients = self.get_config(False)

            if datefrom and dateto:
                date_from = datefrom
                date_to = dateto
                # Format date_from and date_to to include time
                date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
                date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
            else:
                date_from, date_to = self.get_date(False, False)

            date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

            for ss_client in ss_clients:
                integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
                integrator_transaksiMCtoSS.validate_tsout_mc('stock.picking', ['id'], 'Validate TS Out MC', date_from, date_to)

    def validate_goods_receipts_mc(self, mc, ss, datefrom, dateto):
            if mc and ss:
                mc_client = mc
                ss_clients = ss
            else:
                mc_client, ss_clients = self.get_config(False)

            if datefrom and dateto:
                date_from = datefrom
                date_to = dateto
                # Format date_from and date_to to include time
                date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
                date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
            else:
                date_from, date_to = self.get_date(False, False)

            date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

            for ss_client in ss_clients:
                integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
                integrator_transaksiMCtoSS.validate_goods_receipts_mc('stock.picking', ['id'], 'Validate Goods Receipts MC', date_from, date_to)

    def validate_goods_issue_mc(self, mc, ss, datefrom, dateto):
            if mc and ss:
                mc_client = mc
                ss_clients = ss
            else:
                mc_client, ss_clients = self.get_config(False)

            if datefrom and dateto:
                date_from = datefrom
                date_to = dateto
                # Format date_from and date_to to include time
                date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
                date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
            else:
                date_from, date_to = self.get_date(False, False)

            date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

            for ss_client in ss_clients:
                integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
                integrator_transaksiMCtoSS.validate_goods_issue_mc('stock.picking', ['id'], 'Validate Goods Receipts MC', date_from, date_to)

    def transfer_receipt_from_mc_to_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.transfer_receipts('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'move_ids_without_package'], 'Transaksi Goods Receipts', date_from, date_to)

    def transfer_goods_issue_from_mc_to_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.transfer_goods_issue('stock.picking', ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'move_ids_without_package'], 'Transaksi Goods Issue', date_from, date_to)

    def transfer_config_timbangan(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.config_timbangan('barcode.config', ['id', 'prefix_timbangan', 'digit_awal', 'digit_akhir', 'panjang_barcode'], 'Transaksi Goods Issue', date_from, date_to)

    def transfer_internal_transfers_from_mc_to_store(self, mc, ss, datefrom, dateto):
        if mc and ss:
            mc_client = mc
            ss_clients = ss
        else:
            mc_client, ss_clients = self.get_config(False)

        if datefrom and dateto:
            date_from = datefrom
            date_to = dateto
            # Format date_from and date_to to include time
            date_from = date_from.strftime("%Y-%m-%d %H:%M:%S.%f")
            date_to = date_to.strftime("%Y-%m-%d %H:%M:%S.%f")
        else:
            date_from, date_to = self.get_date(False, False)

        date_from, date_to = self.convert_datetime_to_string(date_from, date_to)

        for ss_client in ss_clients:
            integrator_transaksiMCtoSS = DataTransaksiMCtoSS(mc_client, ss_client)
            integrator_transaksiMCtoSS.transfer_internal_transfers_mc_to_ss('stock.picking', ['id', 'name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'target_location', 'move_ids_without_package'], 'Transaksi PoS Order Inventory', date_from, date_to)

    def create(self, vals):
        if vals:
            try:
                url = vals.get('vit_config_url')
                db = vals.get('vit_config_db')
                username = vals.get('vit_config_username')
                password = vals.get('vit_config_password')
                common = xmlrpc.client.ServerProxy(f'{url}/xmlrpc/2/common')
                uid = common.authenticate(db, username, password, {})

                if uid:
                    vals['vit_linked_server'] = True
                    vals['vit_state'] = 'success'
                if not uid:
                    vals['vit_linked_server'] = False
                    vals['vit_state'] = 'failed'
            except Exception as e:
                vals['vit_linked_server'] = False
                vals['vit_state'] = 'failed'

        # if vals.get('vit_config_url'):
        #     existing_record = self.env['setting.config'].search([('vit_config_url', '=', vals['vit_config_url'])])
        #     if existing_record:
        #         raise UserError(_("URL already exists"))

        if vals.get('vit_config_server_name'):
            existing_record = self.env['setting.config'].search([('vit_config_server_name', '=', vals['vit_config_server_name'])])
            if existing_record:
                raise UserError(_("Server Name already exists"))

        return super(SettingConfig, self).create(vals)

    # def write(self, vals):
        # if 'vit_config_url' in vals:
        #      existing_record = self.env['setting.config'].search([('vit_config_url', '=', vals['vit_config_url'])])
        #      if existing_record:
        #          raise UserError(_("URL already exists"))

        # if vals.get('vit_config_server_name'):
        #      existing_record = self.env['setting.config'].search([('vit_config_server_name', '=', vals['vit_config_server_name'])])
        #      if existing_record:
        #          raise UserError(_("Server Name already exists"))

        # if vals:
        #     try:
        #         for record in self:
        #         # URL dan parameter koneksi API Odoo
        #             url = record.vit_config_url
        #             db = record.vit_config_db
        #             username = record.vit_config_username
        #             password = record.vit_config_password

        #             url = vals.get('vit_config_url') if vals.get('vit_config_url') is not None else record.vit_config_url
        #             db = vals.get('vit_config_db') if vals.get('vit_config_db') is not None else record.vit_config_db
        #             username = vals.get('vit_config_username') if vals.get('vit_config_username') is not None else record.vit_config_username
        #             password = vals.get('vit_config_password') if vals.get('vit_config_password') is not None else record.vit_config_password

        #             # raise ValidationError(_(f"{url}, {db}, {username}, {password}")) # buat check debug ya
        #             common = xmlrpc.client.ServerProxy(f'{url}/xmlrpc/2/common')
        #             uid = common.authenticate(db, username, password, {})

        #             if uid:
        #                 vals['vit_linked_server'] = True
        #                 vals['vit_state'] = 'success'
        #             if not uid:
        #                 vals['vit_linked_server'] = False
        #                 vals['vit_state'] = 'failed'
        #     except Exception as e:
        #         raise UserError(_(f"{url} {db} {username} {password} {e}"))
        #         vals['vit_linked_server'] = False
        #         vals['vit_state'] = 'failed'

        # super(SettingConfig, self).write(vals)

    def write(self, vals):
        if vals.get('vit_config_server_name'):
            existing_record = self.env['setting.config'].search([
                ('vit_config_server_name', '=', vals['vit_config_server_name']),
            ])
            if existing_record:
                raise UserError(_("Server Name already exists"))

        if vals:
            try:
                record = self[0]
                # Ambil nilai dari vals atau fallback ke record pertama
                url = vals.get('vit_config_url') or record.vit_config_url
                db = vals.get('vit_config_db') or record.vit_config_db
                username = vals.get('vit_config_username') or record.vit_config_username
                password = vals.get('vit_config_password') or record.vit_config_password

                if not url or not db or not username or not password:
                    vals['vit_linked_server'] = False
                    vals['vit_state'] = 'failed'
                    return super(SettingConfig, self).write(vals)

                # Tambahkan protokol otomatis kalau tidak ada
                if url and not url.startswith(('http://', 'https://')):
                    url = 'http://' + url

                common = xmlrpc.client.ServerProxy(f'{url}/xmlrpc/2/common')
                uid = common.authenticate(db, username, password, {})

                if uid:
                    vals['vit_linked_server'] = True
                    vals['vit_state'] = 'success'
                else:
                    vals['vit_linked_server'] = False
                    vals['vit_state'] = 'failed'

            except Exception as e:
                # vals['vit_linked_server'] = False
                # vals['vit_state'] = 'failed'
                raise UserError(_(f"URL: {url}, DB: {db}, Username: {username}, Error: {e}"))

        return super(SettingConfig, self).write(vals)

    def action_test_connect_button(self):
        for record in self:
            try:
                # URL dan parameter koneksi API Odoo
                url = (record.vit_config_url or '').strip().rstrip('/')
                db = record.vit_config_db
                username = record.vit_config_username
                password = record.vit_config_password

                # Autentikasi ke instance Odoo menggunakan xmlrpc.client
                common = xmlrpc.client.ServerProxy(f'{url}/xmlrpc/2/common')
                uid = common.authenticate(db, username, password, {})

                if uid:
                    # Jika koneksi berhasil, set vit_linked_server menjadi True dan kirim notifikasi
                    # record.write({'vit_linked_server': True})
                    # record.write({'vit_state': 'success'})
                    # return True

                    message = _("Connection success for %s." % record.vit_config_server_name)
                    return {'type': 'ir.actions.client',
                            'tag': 'display_notification',
                            'params': {
                                'title': _('Success'),
                                'message': message,
                                'type': 'info',  # types: success, warning, info, danger
                                'sticky': False,  # True/False will display for few seconds if false
                            }}

                if not uid:
                    # Jika koneksi gagal
                    # record.write({'vit_linked_server': False})
                    # record.write({'vit_state': 'failed'})
                    # return True

                    message = _("Connection failed for %s. Please check your credentials." % record.vit_config_server_name)
                    return {'type': 'ir.actions.client',
                            'tag': 'display_notification',
                            'params': {
                                'title': _('Warning'),
                                'message': message,
                                'type': 'warning',  # types: success, warning, info, danger
                                'sticky': False,  # True/False will display for few seconds if false
                            }}

            except Exception as e:
                # Jika terjadi error lainnya
                # record.write({'vit_linked_server': False})
                # record.write({'vit_state': 'failed'})
                # return True

                # Tampilkan error asli supaya bisa dibedakan masalah jaringan/VPN vs kredensial
                message = _("Connection failed for %s: %s") % (record.vit_config_server_name, e)
                return {'type': 'ir.actions.client',
                            'tag': 'display_notification',
                            'params': {
                                'title': _('Warning'),
                                'message': message,
                                'type': 'warning',  # types: success, warning, info, danger
                                'sticky': False,  # True/False will display for few seconds if false
                            }}

    @api.onchange('vit_config_server')
    def _onchange_vit_config_server(self):
        if self.vit_config_server == 'mc':
            self.vit_config_server_name = 'MC'
        if self.vit_config_server == 'ss':
            self.vit_config_server_name = ''


# ----------------------------------------------------------------------
# Semua fungsi sync (signature: self, mc, ss, datefrom, dateto) dijalankan per store.
# Kalau satu store (atau MC) putus/timeout di tengah sync, store itu di-skip,
# dicatat di log note, lalu lanjut ke store berikutnya.
# ----------------------------------------------------------------------
def _sync_skip_unreachable(func):
    @functools.wraps(func)
    def wrapper(self, mc, ss, datefrom, dateto):
        if ss is None or ss is False:
            # dipanggil tanpa client (scheduled action) -> ambil semua store
            mc, ss = self.get_config(False)
        if not mc or getattr(mc, 'unreachable', None) is not None:
            return False
        for ss_client in ss or []:
            if getattr(mc, 'unreachable', None) is not None:
                # MC putus di tengah jalan -> store berikutnya juga tidak bisa di-sync
                self._log_sync_connection_failed(mc.server_name, func.__name__, mc.unreachable)
                break
            if getattr(ss_client, 'unreachable', None) is not None:
                # sudah gagal koneksi di langkah sebelumnya pada sync ini -> skip tanpa menunggu
                continue
            try:
                func(self, mc, [ss_client], datefrom, dateto)
            except OdooConnectionError as e:
                self._log_sync_connection_failed(e.server_name or ss_client.server_name, func.__name__, e)
                continue
            if getattr(ss_client, 'unreachable', None) is not None:
                # koneksi putus di tengah langkah, tapi error-nya ditangkap di dalam fungsi sync
                self._log_sync_connection_failed(ss_client.server_name, func.__name__, ss_client.unreachable)
        return True
    return wrapper


_SYNC_METHOD_PREFIXES = ('create_', 'update_', 'transfer_', 'validate_')
for _attr, _func in list(vars(SettingConfig).items()):
    if (callable(_func) and _attr.startswith(_SYNC_METHOD_PREFIXES)
            and list(inspect.signature(_func).parameters) == ['self', 'mc', 'ss', 'datefrom', 'dateto']):
        setattr(SettingConfig, _attr, _sync_skip_unreachable(_func))
