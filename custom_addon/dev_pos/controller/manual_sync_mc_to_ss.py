from odoo import models, fields, _, api
from odoo.exceptions import UserError
from odoo.exceptions import ValidationError
from .odoo_client import OdooClient

class ManualSyncMCToSSIntegration(models.TransientModel):
    _name = 'manual.sync.mc.to.ss'
    _inherit = "setting.config"
    _description = 'Manual Sync For Integration'

    store_sync = fields.Many2many('setting.config', string='Stores')
    date_from = fields.Date(string='Date from')
    date_to = fields.Date(string='Date To')
    #MC To Store
    master_employee = fields.Boolean(string="Master Employee", default=False)
    master_item_utils = fields.Boolean(string="Master Item Utility", default=False)
    # Master Item: Item Utility + Item dalam satu pilihan
    master_item = fields.Boolean(string="Master Item", default=False)
    master_tag = fields.Boolean(string="Master Tag", default=False)
    master_barcode = fields.Boolean(string="Master Barcode", default=False)
    master_bom_to_ss = fields.Boolean(string="Master BoM", default=False)
    # Master Customer & Tag: Tag + Customer dalam satu pilihan
    master_customer = fields.Boolean(string="Master Customer & Tag", default=False)
    # Master Warehouse & Location: Location + Operation Type + List Warehouse dalam satu pilihan
    master_location = fields.Boolean(string="Master Warehouse & Location", default=False)
    master_pricelist = fields.Boolean(string="Master Pricelist", default=False)
    master_operation_type = fields.Boolean(string="Master Operation Type", default=False)
    # Discount & Promo / Voucher & Loyalty: satu pilihan menjalankan create + update sekaligus
    master_discount = fields.Boolean(string="Discount & Promo", default=False)
    update_discount = fields.Boolean(string="Update Discount & Promo", default=False)
    master_voucher = fields.Boolean(string="Voucher & Loyalty", default=False)
    update_voucher_mc = fields.Boolean(string="Update Voucher & Loyalty Store to MC", default=False)
    update_voucher_store = fields.Boolean(string="Update Voucher & Loyalty MC to Store", default=False)
    master_pos_utility = fields.Boolean(string="Master PoS Config", default=False)
    list_warehouse = fields.Boolean(string="Master List Warehouse", default=False)
    config_print_timbangan = fields.Boolean(string="Barcode Config", default=False)
    vit_internal_transfers = fields.Boolean(string="Internal Transfers", default=False)
    vit_goods_issue = fields.Boolean(string="Goods Issue", default=False)
    vit_goods_receipts = fields.Boolean(string="Goods Receipts", default=False)
    vit_receipts_to_ss = fields.Boolean(string="GRPO", default=False)
    vit_ts_in = fields.Boolean(string="TS In", default=False)
    vit_po = fields.Boolean(string="Purchase Orders", default=False)
    vit_val_inv = fields.Boolean(string="Create Invoice", default=False)
    vit_val_goods_receipts = fields.Boolean(string="Validate Goods Receipts", default=False)
    vit_val_goods_issue = fields.Boolean(string="Validate Goods Issue", default=False)
    vit_val_ts_out = fields.Boolean(string="Validate TS Out", default=False)

    def action_start(self):
        # store, date_from, date_to, master_employee, master_item_utils, master_item, 
        # master_tag, master_barcode, master_bom_to_ss, master_customer, master_location, 
        # master_pricelist, master_operation_type, master_discount, update_discount, master_voucher, 
        # update_voucher_mc, update_voucher_store, master_pos_utility, list_warehouse, config_print_timbangan, 
        # vit_internal_transfers, vit_goods_issue, vit_goods_receipts, vit_receipts_to_ss, 
        # vit_ts_in, vit_po, vit_val_inv, vit_val_goods_receipts, vit_val_goods_issue, vit_val_ts_out = self.search_manual_sync()
        # mc_client, ss_clients = self.get_config(store.id)
        
        # read() -> menghasilkan list of dict, kita ambil record pertama
        self.ensure_one()
        vals = self.read([
            'store_sync','date_from','date_to','master_employee','master_item_utils',
            'master_item','master_tag','master_barcode','master_bom_to_ss','master_customer',
            'master_location','master_pricelist','master_operation_type','master_discount',
            'update_discount','master_voucher','update_voucher_mc','update_voucher_store',
            'master_pos_utility','list_warehouse','config_print_timbangan','vit_internal_transfers',
            'vit_goods_issue','vit_goods_receipts','vit_receipts_to_ss','vit_ts_in','vit_po',
            'vit_val_inv','vit_val_goods_receipts','vit_val_goods_issue','vit_val_ts_out'
        ])[0]

        # ---- Ambil Nilai dari Wizard ----
        store_ids       = vals['store_sync']          # list of store IDs (Many2many)
        date_from       = vals['date_from']
        date_to         = vals['date_to']
        master_employee = vals['master_employee']
        master_item_utils = vals['master_item_utils']
        master_item     = vals['master_item']
        master_tag      = vals['master_tag']
        master_barcode  = vals['master_barcode']
        master_bom_to_ss= vals['master_bom_to_ss']
        master_customer = vals['master_customer']
        master_location = vals['master_location']
        master_pricelist= vals['master_pricelist']
        master_operation_type = vals['master_operation_type']
        master_discount = vals['master_discount']
        update_discount = vals['update_discount']
        master_voucher  = vals['master_voucher']
        update_voucher_mc = vals['update_voucher_mc']
        update_voucher_store = vals['update_voucher_store']
        master_pos_utility = vals['master_pos_utility']
        list_warehouse  = vals['list_warehouse']
        config_print_timbangan = vals['config_print_timbangan']
        vit_internal_transfers = vals['vit_internal_transfers']
        vit_goods_issue = vals['vit_goods_issue']
        vit_goods_receipts = vals['vit_goods_receipts']
        vit_receipts_to_ss = vals['vit_receipts_to_ss']
        vit_ts_in       = vals['vit_ts_in']
        vit_po          = vals['vit_po']
        vit_val_inv     = vals['vit_val_inv']
        vit_val_goods_receipts = vals['vit_val_goods_receipts']
        vit_val_goods_issue = vals['vit_val_goods_issue']
        vit_val_ts_out  = vals['vit_val_ts_out']

        if not store_ids:
            all_store = self.env['setting.config'].search([('vit_config_server', '=', 'ss')])
            if not all_store:
                raise UserError(_("Tidak ada konfigurasi store dengan server 'ss'."))
            store_ids = all_store.ids   # gunakan semua id store sebagai default

        mc_client, ss_clients = self.get_config(store_ids)
        datefrom, dateto = self.get_date(date_from, date_to)

        if not mc_client or not ss_clients:
            return {'type': 'ir.actions.client',
                    'tag': 'display_notification',
                    'params': {
                        'title': _('Sync Di-skip'),
                        'message': _("Server tidak bisa dihubungi, sync di-skip. Detail ada di Log Note."),
                        'type': 'warning',
                        'sticky': True,
                    }}

        # mc_name = mc_client.server_name
        # ss_names = ", ".join([s.server_name for s in ss_clients])
        # raise UserError(_(f"{mc_client}, {ss_clients} {datefrom}, {dateto}, {master_item_utils}"))
                

        # ---- Proses Per Store ----
        # for store_id in store_ids:
        if master_employee:
            self.create_master_employee(mc_client, ss_clients, datefrom, dateto)
        # Master Item: utility (kategori, UoM, dll) dulu, lalu item
        if master_item or master_item_utils:
            self.create_master_item_utility(mc_client, ss_clients, datefrom, dateto)
            self.create_master_items(mc_client, ss_clients, datefrom, dateto)
        if master_pricelist:
            self.create_master_pricelist(mc_client, ss_clients, datefrom, dateto)
        if master_barcode:
            self.create_master_barcode(mc_client, ss_clients, datefrom, dateto)
        if master_bom_to_ss:
            self.create_master_bom(mc_client, ss_clients, datefrom, dateto)
        # Master Customer & Tag: tag dulu, lalu customer
        if master_customer or master_tag:
            self.create_master_tags(mc_client, ss_clients, datefrom, dateto)
            self.create_master_customers_from_mc_to_store(mc_client, ss_clients, datefrom, dateto)
        # Master Warehouse & Location: location dulu, lalu operation type, lalu list warehouse
        if master_location or master_operation_type or list_warehouse:
            self.create_location(mc_client, ss_clients, datefrom, dateto)
            self.create_master_operation_type(mc_client, ss_clients, datefrom, dateto)
            self.create_list_warehouse(mc_client, ss_clients, datefrom, dateto)
        # Discount & Promo: create yang belum ada di Store, lalu update yang sudah ada
        if master_discount or update_discount:
            self.create_master_discount(mc_client, ss_clients, datefrom, dateto)
            self.update_master_discount(mc_client, ss_clients, datefrom, dateto)
        # Voucher & Loyalty: create ke Store, tarik kartu/poin Store -> MC, lalu update MC -> Store
        # (tarik dulu supaya perubahan poin di Store tidak tertimpa data MC yang lama)
        if master_voucher or update_voucher_mc or update_voucher_store:
            self.create_voucher_loyalty(mc_client, ss_clients, datefrom, dateto)
            self.update_voucher_loyalty_store_to_mc(mc_client, ss_clients, datefrom, dateto)
            self.update_voucher_loyalty_mc_to_store(mc_client, ss_clients, datefrom, dateto)
        if master_pos_utility:
            self.create_payment_method_pos_config_journal_invoicing(mc_client, ss_clients, datefrom, dateto)
        if config_print_timbangan:
            self.transfer_config_timbangan(mc_client, ss_clients, datefrom, dateto)
        if vit_internal_transfers:
            self.transfer_internal_transfers_from_mc_to_store(mc_client, ss_clients, datefrom, dateto)
        if vit_goods_issue:
            self.transfer_goods_issue_from_mc_to_store(mc_client, ss_clients, datefrom, dateto)
        if vit_goods_receipts:
            self.transfer_goods_receipt_from_mc_to_store(mc_client, ss_clients, datefrom, dateto)
        if vit_receipts_to_ss:
            self.transfer_receipt_from_mc_to_store(mc_client, ss_clients, datefrom, dateto)
        if vit_ts_in:
            self.transfer_ts_in(mc_client, ss_clients, datefrom, dateto)
        if vit_po:
            self.create_purchase_order_from_mc_to_ss(mc_client, ss_clients, datefrom, dateto)
        if vit_val_inv:
            self.validate_invoice(mc_client, ss_clients, datefrom, dateto)
        if vit_val_goods_receipts:
            self.validate_goods_receipts_mc(mc_client, ss_clients, datefrom, dateto)
        if vit_val_goods_issue:
            self.validate_goods_issue_mc(mc_client, ss_clients, datefrom, dateto)
        if vit_val_ts_out:
            self.validate_ts_out_mc(mc_client, ss_clients, datefrom, dateto)

        message = _("Sync Finished")
        return {'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Success'),
                    'message': message,
                    'type': 'info',  # types: success, warning, info, danger
                    'sticky': False,  # True/False will display for few seconds if false
                }}

        
    # def search_manual_sync(self):
    #     search_manual_sync = self.env['manual.sync.mc.to.ss'].search([], order='id desc', limit=1)
    #     if search_manual_sync:
    #         configs = search_manual_sync[0]
    #         store = configs.store_sync
    #         date_from = configs.date_from
    #         date_to = configs.date_to
    #         master_employee = configs.master_employee
    #         master_item_utils = configs.master_item_utils
    #         master_item = configs.master_item
    #         master_barcode = configs.master_barcode
    #         master_tag = configs.master_tag
    #         master_bom_to_ss = configs.master_bom_to_ss
    #         master_customer = configs.master_customer
    #         master_location = configs.master_location
    #         master_pricelist = configs.master_pricelist
    #         master_operation_type = configs.master_operation_type
    #         master_discount = configs.master_discount
    #         update_discount = configs.update_discount
    #         master_voucher = configs.master_voucher
    #         update_voucher_mc = configs.update_voucher_mc
    #         update_voucher_store = configs.update_voucher_store
    #         master_pos_utility = configs.master_pos_utility
    #         list_warehouse = configs.list_warehouse
    #         config_print_timbangan = configs.config_print_timbangan
    #         vit_internal_transfers= configs.vit_internal_transfers
    #         vit_goods_issue= configs.vit_goods_issue
    #         vit_goods_receipts = configs.vit_goods_receipts
    #         vit_receipts_to_ss = configs.vit_receipts_to_ss
    #         vit_ts_in = configs.vit_ts_in
    #         vit_po = configs.vit_po
    #         vit_val_inv = configs.vit_val_inv
    #         vit_val_goods_receipts = configs.vit_val_goods_receipts
    #         vit_val_goods_issue = configs.vit_val_goods_issue
    #         vit_val_ts_out = configs.vit_val_ts_out
    #     return store, date_from, date_to, master_employee, master_item_utils, master_item, master_tag, master_barcode, master_bom_to_ss, master_customer, master_location, master_pricelist, master_operation_type, master_discount, update_discount, master_voucher, update_voucher_mc, update_voucher_store, master_pos_utility, list_warehouse, config_print_timbangan, vit_internal_transfers, vit_goods_issue, vit_goods_receipts, vit_receipts_to_ss, vit_ts_in, vit_po, vit_val_inv, vit_val_goods_receipts, vit_val_goods_issue, vit_val_ts_out
    
    # def create(self, vals):
        # if vals.get('store_sync'):
        #     store_ids = vals['store_sync'][0][2] if isinstance(vals['store_sync'][0], (list, tuple)) else vals['store_sync']
        #     store_sync = self.env['setting.config'].browse(store_ids)
        #     vals['vit_config_server'] = store_sync.vit_config_server
        #     vals['vit_config_server_name'] = store_sync.vit_config_server_name + " - " + fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        #     vals['vit_config_url'] = store_sync.vit_config_url + " - " + fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        #     vals['vit_config_db'] = store_sync.vit_config_db
        #     vals['vit_config_username'] = store_sync.vit_config_username
        #     vals['vit_config_password'] = store_sync.vit_config_password
        #     vals['vit_linked_server'] = store_sync.vit_linked_server
        # else:
            # jika store_sync kosong karena untuk semua store
        # store_sync = self.env['setting.config'].search([('vit_config_server', '=', 'mc')])
        # if store_sync:
        #     vals['vit_config_server'] = store_sync.vit_config_server
        #     vals['vit_config_server_name'] = store_sync.vit_config_server_name + " - " + fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        #     vals['vit_config_url'] = store_sync.vit_config_url + " - " + fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        #     vals['vit_config_db'] = store_sync.vit_config_db
        #     vals['vit_config_username'] = store_sync.vit_config_username
        #     vals['vit_config_password'] = store_sync.vit_config_password
        #     vals['vit_linked_server'] = store_sync.vit_linked_server
        # else:
        #     raise ValidationError(_(f"The master configuration has not been set. Please set the master configuration first."))
            
        # return super(ManualSyncMCToSSIntegration, self).create(vals)
    
    # def create(self, vals):
    #     store_ids = []

    #     # --- 1. Cek apakah user memilih store ---
    #     # if vals.get('store_sync'):
    #     #     commands = vals['store_sync']
    #     #     # contoh format commands = [(6, 0, [1,2,3])]
    #     #     if commands and isinstance(commands[0], (list, tuple)) and len(commands[0]) >= 3:
    #     #         store_ids = commands[0][2]  # ambil list id dari command
    #     #     else:
    #     #         # fallback kalau langsung list of ids
    #     #         store_ids = commands

    #     # --- 2. Jika user TIDAK memilih store ---
    #     if not store_ids:
    #         mc_store = self.env['setting.config'].search([('vit_config_server', '=', 'mc')], limit=1)
    #         if mc_store:
    #             vals.update({
    #                 'vit_config_server': mc_store.vit_config_server,
    #                 'vit_config_server_name': f"{mc_store.vit_config_server_name} - {fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    #                 'vit_config_url': f"{mc_store.vit_config_url} - {fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    #                 'vit_config_db': mc_store.vit_config_db,
    #                 'vit_config_username': mc_store.vit_config_username,
    #                 'vit_config_password': mc_store.vit_config_password,
    #                 'vit_linked_server': mc_store.vit_linked_server,
    #             })
    #             return super(ManualSyncMCToSSIntegration, self).create(vals)
    #         else:
    #             raise ValidationError(_("The master configuration has not been set. Please set the master configuration first."))

    #     # --- 3. Jika user memilih store ---
    #     # browse akan mengembalikan recordset -> ambil hanya 1 untuk menghindari singleton error
    #     # store_sync = self.env['setting.config'].browse(store_ids)[:1]

    #     # vals.update({
    #     #     'vit_config_server': store_sync.vit_config_server,
    #     #     'vit_config_server_name': f"{store_sync.vit_config_server_name} - {fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    #     #     'vit_config_url': f"{store_sync.vit_config_url} - {fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    #     #     'vit_config_db': store_sync.vit_config_db,
    #     #     'vit_config_username': store_sync.vit_config_username,
    #     #     'vit_config_password': store_sync.vit_config_password,
    #     #     'vit_linked_server': store_sync.vit_linked_server,
    #     # })

    #     # return super(ManualSyncMCToSSIntegration, self).create(vals)