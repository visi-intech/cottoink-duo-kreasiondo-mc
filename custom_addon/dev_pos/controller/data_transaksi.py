import concurrent.futures
import random
import time
from datetime import datetime, timedelta
from threading import Lock

# Lock pembuatan invoice PoS order di MC, per store (dipakai bersama oleh cron & Manual Sync
# dalam proses Odoo yang sama). Nomor invoice Odoo dihitung dari invoice terakhir di journal;
# kalau beberapa invoice dibuat bersamaan (terutama invoice pertama di tahun/journal baru),
# semuanya dapat nomor yang sama -> account_move_unique_name.
_INVOICE_LOCKS = {}
_INVOICE_LOCKS_GUARD = Lock()


def _get_invoice_lock(key):
    with _INVOICE_LOCKS_GUARD:
        return _INVOICE_LOCKS.setdefault(key, Lock())


# (dulu ada 'import datetime' di sini: menimpa class datetime di atas sehingga
#  datetime.now() di pencatat log selalu error dan log note tidak pernah tersimpan)
# kalau ada case store nya beda zona waktu gimana
class DataTransaksi:
    def __init__(self, source_client, target_client):
        self.source_client = source_client
        self.target_client = target_client
        self.set_log_mc = SetLogMC(self.source_client)
        self.set_log_ss = SetLogSS(self.target_client)

    # Master Console --> Store Server
    # Store Server --> Master Console

    def transfer_unbuild_order(self, model_name, fields, description, date_from, date_to):
        try:
            transaksi_unbuild_order = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                model_name, 'search_read',
                [[['state', '=', 'done'], ['is_integrated', '=', False]]],
                {'fields': fields})

            if not transaksi_unbuild_order:
                print("Semua transaksi telah diproses.")
                return

            # Extract IDs
            location_ids = [record['location_id'][0] if isinstance(record['location_id'], list) else record['location_id'] for record in transaksi_unbuild_order]
            location_dest_ids = [record['location_dest_id'][0] if isinstance(record['location_dest_id'], list) else record['location_dest_id'] for record in transaksi_unbuild_order]
            bom_ids = [record['bom_id'][0] if isinstance(record['bom_id'], list) else record['bom_id'] for record in transaksi_unbuild_order]
            mo_ids = [record['mo_id'][0] if isinstance(record['mo_id'], list) else record['mo_id'] for record in transaksi_unbuild_order]

            # Product Mapping
            product_variant_ids = [record['product_id'][0] if isinstance(record['product_id'], list) else record['product_id'] for record in transaksi_unbuild_order if record.get('product_id')]

            product_variant_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'product.product', 'search_read',
                [[['id', 'in', list(set(product_variant_ids))]]],
                {'fields': ['id', 'product_tmpl_id', 'default_code']})

            product_id_to_default_code = {p['id']: p['default_code'] for p in product_variant_source if p.get('default_code')}
            default_code_to_product_tmpl_id = {p['default_code']: p['product_tmpl_id'] for p in product_variant_source if p.get('default_code')}

            product_variant_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'product.product', 'search_read',
                [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                {'fields': ['id', 'default_code']})

            default_code_to_target_product_id = {p['default_code']: p['id'] for p in product_variant_target}

            mo_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'mrp.production', 'search_read',
                        [[['id', 'in', mo_ids]]],
                        {'fields': ['id', 'name']})

            mo_source_dict = {str(mo['id']): mo['name'] for mo in mo_source}

            mo_trxids = list(mo_source_dict.values())

            mo_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'mrp.production', 'search_read',
                [[['vit_trxid', 'in', mo_trxids]]],
                {'fields': ['id', 'vit_trxid']})

            mo_target_dict = {mo['vit_trxid']: mo['id'] for mo in mo_target}

            # Location Mapping
            location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'stock.location', 'search_read',
                [[['id', 'in', location_ids]]],
                {'fields': ['id', 'id_mc']})

            location_dest_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'stock.location', 'search_read',
                [[['id', 'in', location_dest_ids]]],
                {'fields': ['id', 'id_mc']})

            location_source_dict = {str(loc['id']): loc['id_mc'] for loc in location_source}
            location_dest_source_dict = {str(loc['id']): loc['id_mc'] for loc in location_dest_source}

            # BoM
            # 🔹 BoM Mapping menggunakan 'code'
            # Ambil kode BoM dari source
            bom_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'mrp.bom', 'search_read',
                [[['id', 'in', bom_ids]]],
                {'fields': ['id', 'code']})

            # Buat mapping id_source -> code
            bom_source_dict = {str(b['id']): b.get('code') for b in bom_source if b.get('code')}

            # Cari BoM di target berdasarkan code
            bom_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'mrp.bom', 'search_read',
                [[['code', 'in', list(bom_source_dict.values())]]],
                {'fields': ['id', 'code']})

            # Buat mapping code -> id_target
            bom_target_dict = {b['code']: b['id'] for b in bom_target}

            # Mapping akhir: id_source -> id_target berdasarkan code yang sama
            bom_dict = {src_id: bom_target_dict.get(code) for src_id, code in bom_source_dict.items() if code in bom_target_dict}

            # Manufacture Order Lines
            picking_ids = [record['id'] for record in transaksi_unbuild_order if record.get('id')]
            unbuild_order_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'mrp.unbuild.line', 'search_read',
                [[['unbuild_id', 'in', picking_ids]]],
                {'fields': ['product_id', 'location_id', 'product_uom_qty', 'product_uom', 'unbuild_id']})

            unbuild_order_lines_dict = {}
            for line in unbuild_order_lines:
                picking_id = line['unbuild_id'][0] if isinstance(line['unbuild_id'], list) else line['unbuild_id']
                unbuild_order_lines_dict.setdefault(picking_id, []).append(line)

            uom_ids = [line['product_uom'][0] for line in unbuild_order_lines if line.get('product_uom')]
            uom_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'uom.uom', 'search_read',
                                                            [[['id', 'in', uom_ids]]],
                                                            {'fields': ['id', 'name']})
            uom_source_dict = {str(mo['id']): mo['name'] for mo in uom_source}

            uom_name = list(uom_source_dict.values())

            uom_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'uom.uom', 'search_read',
                [[['name', 'in', uom_name]]],
                {'fields': ['id', 'name']})

            uom_target_dict = {mo['name']: mo['id'] for mo in uom_target}

            print(uom_target_dict)

            product_ids = [line['product_id'][0] for line in unbuild_order_lines if line.get('product_id')]
            # Step 1: Fetch product.product data from source_client using product_ids
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.product', 'search_read',
                                                            [[['id', 'in', product_ids]]],
                                                            {'fields': ['id', 'product_tmpl_id', 'default_code']})

            # Step 2: Create a dictionary to map product_id to default_code
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Step 3: Create a mapping from default_code to product_tmpl_id
            default_code_to_product_tmpl_id = {product['default_code']: product['product_tmpl_id'] for product in product_source if 'default_code' in product}

            # Step 4: Fetch product.template data from target_client using default_code
            product_template_target_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'product.product', 'search_read',
                                                                            [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                                                                            {'fields': ['id', 'default_code']})

            # Step 5: Create a mapping from default_code to id in target_client
            default_code_to_target_id = {template['default_code']: template['id'] for template in product_template_target_source}

            def process_unbuild_order(record):
                try:
                    existing_unbuild = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'mrp.unbuild', 'search_read',
                        [[['vit_trxid', '=', record.get('name')]]],
                        {'fields': ['id'], 'limit': 1})
                    if existing_unbuild:
                        error_message = f"Unbuild Order {record.get('name')} already exists in target — skipped."
                        print(error_message)
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'Unbuild Order', error_message, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'Unbuild Order', error_message, write_date)
                        return

                    unbuild_order_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                            self.source_client.uid, self.source_client.password,
                                                                            'mrp.unbuild.line', 'search_read',
                                                                            [[['unbuild_id', 'in', [record['id']]]]],
                                                                            {'fields': ['product_id', 'location_id', 'product_uom_qty', 'product_uom', 'unbuild_id']})

                    location_id = location_source_dict.get(str(record['location_id'][0] if isinstance(record['location_id'], list) else record['location_id']))
                    location_dest_id = location_dest_source_dict.get(str(record['location_dest_id'][0] if isinstance(record['location_dest_id'], list) else record['location_dest_id']))
                    bom_src_id = str(record['bom_id'][0] if isinstance(record['bom_id'], list) else record['bom_id'])
                    bom_id = bom_dict.get(bom_src_id)

                    src_mo_id = record['mo_id'][0] if isinstance(record['mo_id'], list) else record['mo_id']
                    mo_name = mo_source_dict.get(str(src_mo_id))
                    mo_id = mo_target_dict.get(mo_name)

                    src_variant_id = record['product_id'][0] if isinstance(record['product_id'], list) else record['product_id']
                    src_variant_code = product_id_to_default_code.get(src_variant_id)
                    product_variant_id = default_code_to_target_product_id.get(src_variant_code) if src_variant_code else False

                    if not all([location_id, location_dest_id, product_variant_id, bom_id]):
                        error_message = f"Missing mapping details: location_id={location_id}, location_dest_id={location_dest_id}, mo_id={mo_id}, product_id={product_variant_id}, bom_id={bom_id}"
                        print(error_message)
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'Unbuild Order', error_message, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'Unbuild Order', error_message, write_date)
                        return

                    missing_products = []
                    unbuild_order_line_ids = []
                    should_skip_create = False
                    for line in unbuild_order_lines:
                        source_product_code = product_source_dict.get(line.get('product_id')[0])

                        # Step 7: Get the target product ID using the default_code mapping
                        target_product_template_id = default_code_to_target_id.get(source_product_code)

                        if not target_product_template_id:
                            missing_products.append(source_product_code)
                            should_skip_create = True
                            continue

                        uom_id_source = line.get('product_uom')[0] if line.get('product_uom') else None
                        uom_name = uom_source_dict.get(str(uom_id_source))
                        uom_id_target = uom_target_dict.get(uom_name)

                        print(uom_id_target, uom_name)

                        unbuild_order_line_ids.append((0, 0, {
                            'product_id': int(target_product_template_id),
                            'product_uom_qty': line.get('product_uom_qty'),
                            'location_id': int(location_id),
                            'product_uom': int(uom_id_target),
                        }))

                    if should_skip_create:
                        missing_products_str = ", ".join(missing_products)
                        message = f"Terdapat produk tidak ditemukan di target_client: {missing_products_str}. Unbuild Order tidak dibuat."
                        print(message)
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'Unbuild Order', message, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'Unbuild Order', message, write_date)
                        return

                    if len(unbuild_order_lines) != len(unbuild_order_line_ids):
                        return

                    unbuild_data = {
                        'product_qty': record.get('product_qty'),
                        'vit_trxid': record.get('name'),
                        'location_id': int(location_id),
                        'location_dest_id': int(location_dest_id),
                        'bom_id': int(bom_id),
                        'product_id': product_variant_id,
                        'mo_id': int(mo_id) if mo_id else False,
                        'unbuild_line_ids': unbuild_order_line_ids,
                    }

                    new_unbuild_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'mrp.unbuild', 'create', [unbuild_data])

                    self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                self.target_client.uid, self.target_client.password,
                                                'mrp.unbuild', 'action_validate',
                                                [[new_unbuild_id]])
                    print(f"Unbuild Order dengan ID {new_unbuild_id} telah divalidasi.")

                    self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'mrp.unbuild', 'write', [[record['id']], {'is_integrated': True}])

                    print(f"Unbuild Order dengan ID {new_unbuild_id} berhasil dibuat dan ditandai integrated.")

                except Exception as e:
                    print(f"Gagal proses MO ID {record.get('id')}: {e}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_unbuild_order, record) for record in transaksi_unbuild_order]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"ERROR di transfer_unbiild_order: {e}")

    def transfer_manufacture_order(self, model_name, fields, description, date_from, date_to):
        try:
            transaksi_manufacture_order = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                model_name, 'search_read',
                [[['state', '=', 'done'], ['is_integrated', '=', False]]],
                {'fields': fields})

            if not transaksi_manufacture_order:
                print("Semua transaksi telah diproses.")
                return

            # Extract IDs
            location_ids = [record['location_src_id'][0] if isinstance(record['location_src_id'], list) else record['location_src_id'] for record in transaksi_manufacture_order]
            location_dest_ids = [record['location_dest_id'][0] if isinstance(record['location_dest_id'], list) else record['location_dest_id'] for record in transaksi_manufacture_order]
            picking_type_ids = [record['picking_type_id'][0] if isinstance(record['picking_type_id'], list) else record['picking_type_id'] for record in transaksi_manufacture_order]
            bom_ids = [record['bom_id'][0] if isinstance(record['bom_id'], list) else record['bom_id'] for record in transaksi_manufacture_order]
            user_ids = [record['user_id'][0] if isinstance(record['user_id'], list) else record['user_id'] for record in transaksi_manufacture_order]

            # Product Mapping
            product_variant_ids = [record['product_id'][0] if isinstance(record['product_id'], list) else record['product_id'] for record in transaksi_manufacture_order if record.get('product_id')]

            product_variant_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'product.product', 'search_read',
                [[['id', 'in', list(set(product_variant_ids))]]],
                {'fields': ['id', 'product_tmpl_id', 'default_code']})

            product_id_to_default_code = {p['id']: p['default_code'] for p in product_variant_source if p.get('default_code')}
            default_code_to_product_tmpl_id = {p['default_code']: p['product_tmpl_id'] for p in product_variant_source if p.get('default_code')}

            product_variant_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'product.product', 'search_read',
                [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                {'fields': ['id', 'default_code']})

            default_code_to_target_product_id = {p['default_code']: p['id'] for p in product_variant_target}

            # Location Mapping
            location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'stock.location', 'search_read',
                [[['id', 'in', location_ids]]],
                {'fields': ['id', 'id_mc']})

            location_dest_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'stock.location', 'search_read',
                [[['id', 'in', location_dest_ids]]],
                {'fields': ['id', 'id_mc']})

            location_source_dict = {str(loc['id']): loc['id_mc'] for loc in location_source}
            location_dest_source_dict = {str(loc['id']): loc['id_mc'] for loc in location_dest_source}

            # Picking type mapping
            picking_type_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'stock.picking.type', 'search_read',
                [[['id', 'in', picking_type_ids]]],
                {'fields': ['id', 'id_mc']})

            picking_type_mapping = {str(pt['id']): pt['id_mc'] for pt in picking_type_source if pt.get('id_mc')}

            # BoM
            # 🔹 BoM Mapping menggunakan 'code'
            # Ambil kode BoM dari source
            bom_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'mrp.bom', 'search_read',
                [[['id', 'in', bom_ids]]],
                {'fields': ['id', 'code']})

            # Buat mapping id_source -> code
            bom_source_dict = {str(b['id']): b.get('code') for b in bom_source if b.get('code')}

            # Cari BoM di target berdasarkan code
            bom_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'mrp.bom', 'search_read',
                [[['code', 'in', list(bom_source_dict.values())]]],
                {'fields': ['id', 'code']})

            # Buat mapping code -> id_target
            bom_target_dict = {b['code']: b['id'] for b in bom_target}

            # Mapping akhir: id_source -> id_target berdasarkan code yang sama
            bom_dict = {src_id: bom_target_dict.get(code) for src_id, code in bom_source_dict.items() if code in bom_target_dict}

            # User Mapping
            user_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'res.users', 'search_read',
                [[['id', 'in', user_ids]]],
                {'fields': ['id', 'id_mc']})

            user_source_map = {str(u['id']): u['id_mc'] for u in user_source if u.get('id_mc')}
            user_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'res.users', 'search_read',
                [[['id', 'in', list(user_source_map.values())]]],
                {'fields': ['id']})
            user_map = {int(u['id']): u['id'] for u in user_target}
            user_id_mapping = {src_id: user_map.get(int(id_mc)) for src_id, id_mc in user_source_map.items()}

            # Manufacture Order Lines
            picking_ids = [record['id'] for record in transaksi_manufacture_order]
            manufacture_order_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                'stock.move', 'search_read',
                [[['raw_material_production_id', 'in', picking_ids]]],
                {'fields': ['product_id', 'location_id', 'product_uom_qty', 'quantity', 'picked', 'picking_id']})

            manufacture_order_lines_dict = {}
            for line in manufacture_order_lines:
                picking_id = line['picking_id'][0] if isinstance(line['picking_id'], list) else line['picking_id']
                manufacture_order_lines_dict.setdefault(picking_id, []).append(line)

            product_ids = [line['product_id'][0] for line in manufacture_order_lines if line.get('product_id')]
            # Step 1: Fetch product.product data from source_client using product_ids
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.product', 'search_read',
                                                            [[['id', 'in', product_ids]]],
                                                            {'fields': ['id', 'product_tmpl_id', 'default_code']})

            # Step 2: Create a dictionary to map product_id to default_code
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Step 3: Create a mapping from default_code to product_tmpl_id
            default_code_to_product_tmpl_id = {product['default_code']: product['product_tmpl_id'] for product in product_source if 'default_code' in product}

            # Step 4: Fetch product.template data from target_client using default_code
            product_template_target_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'product.product', 'search_read',
                                                                            [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                                                                            {'fields': ['id', 'default_code']})

            # Step 5: Create a mapping from default_code to id in target_client
            default_code_to_target_id = {template['default_code']: template['id'] for template in product_template_target_source}

            def process_mrp_order(record):
                try:
                    existing_mrp = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'stock.picking', 'search_read',
                        [[['vit_trxid', '=', record.get('name')]]],
                        {'fields': ['id'], 'limit': 1})
                    if existing_mrp:
                        return

                    manufacture_order_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                            self.source_client.uid, self.source_client.password,
                                                                            'stock.move', 'search_read',
                                                                            [[['raw_material_production_id', 'in', [record['id']]]]],
                                                                            {'fields': ['product_id', 'location_id', 'product_uom_qty', 'quantity', 'picked', 'picking_id']})

                    location_id = location_source_dict.get(str(record['location_src_id'][0] if isinstance(record['location_src_id'], list) else record['location_src_id']))
                    location_dest_id = location_dest_source_dict.get(str(record['location_dest_id'][0] if isinstance(record['location_dest_id'], list) else record['location_dest_id']))
                    picking_type_id = picking_type_mapping.get(str(record['picking_type_id'][0] if isinstance(record['picking_type_id'], list) else record['picking_type_id']))
                    bom_src_id = str(record['bom_id'][0] if isinstance(record['bom_id'], list) else record['bom_id'])
                    bom_id = bom_dict.get(bom_src_id)

                    user_id = user_id_mapping.get(str(record['user_id'][0] if isinstance(record['user_id'], list) else record['user_id']))

                    src_variant_id = record['product_id'][0] if isinstance(record['product_id'], list) else record['product_id']
                    src_variant_code = product_id_to_default_code.get(src_variant_id)
                    product_variant_id = default_code_to_target_product_id.get(src_variant_code) if src_variant_code else False

                    if not all([location_id, location_dest_id, picking_type_id, product_variant_id, bom_id, user_id]):
                        error_message = f"Data tidak lengkap untuk MO {record.get('id')} → location_id: {location_id}, location_dest_id: {location_dest_id}, picking_type_id: {picking_type_id}, product_id: {product_variant_id}, bom_id: {bom_id}, user_id: {user_id}"
                        print(error_message)
                        write_date = self.get_write_date(model_name, record.get('id'))
                        self.set_log_mc.create_log_note_failed(record, 'Manufacture Order', error_message, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'Manufacture Order', error_message, write_date)
                        return

                    missing_products = []
                    manufacture_order_line_ids = []
                    should_skip_create = False
                    for line in manufacture_order_lines:
                        source_product_code = product_source_dict.get(line.get('product_id')[0])

                        # Step 7: Get the target product ID using the default_code mapping
                        target_product_template_id = default_code_to_target_id.get(source_product_code)

                        if not target_product_template_id:
                            missing_products.append(source_product_code)
                            should_skip_create = True
                            continue

                        manufacture_order_line_ids.append((0, 0, {
                            'product_id': int(target_product_template_id),
                            'product_uom_qty': line.get('product_uom_qty'),
                            'quantity': line.get('quantity'),
                            'location_id': int(location_id),
                        }))

                    if should_skip_create:
                        missing_products_str = ", ".join(missing_products)
                        message = f"Terdapat produk tidak ditemukan di target_client: {missing_products_str}. Manufacture Order tidak dibuat."
                        print(message)
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'Manufacture Order', message, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'Manufacture Order', message, write_date)
                        return

                    if len(manufacture_order_lines) != len(manufacture_order_line_ids):
                        return

                    mrp_data = {
                        'date_start': record.get('date_start'),
                        'date_finished': record.get('date_finished'),
                        'product_qty': record.get('product_qty'),
                        'user_id': user_id,
                        'vit_trxid': record.get('name'),
                        'location_src_id': int(location_id),
                        'location_dest_id': int(location_dest_id),
                        'picking_type_id': int(picking_type_id),
                        'bom_id': int(bom_id),
                        'product_id': product_variant_id,
                        'move_raw_ids': manufacture_order_line_ids,
                    }

                    new_mrp_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'mrp.production', 'create', [mrp_data])

                    for action in ['action_confirm', 'action_assign', 'button_mark_done']:
                        self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                            self.target_client.uid, self.target_client.password,
                            'mrp.production', action, [[new_mrp_id]])

                    self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'mrp.production', 'write', [[record['id']], {'is_integrated': True}])

                    print(f"MRP ID {new_mrp_id} berhasil dibuat dan ditandai integrated.")

                except Exception as e:
                    print(f"Gagal proses MO ID {record.get('id')}: {e}")

            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_mrp_order, record) for record in transaksi_manufacture_order]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"ERROR di transfer_manufacture_order: {e}")

    def transfer_inventory_stock(self, model_name, fields, description, date_from, date_to):
        try:
            print(f"Memulai transfer {description}...")

            # Ambil data inventory.stock dari sumber
            inventory_stocks = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            model_name, 'search_read',
                                                            [[['is_integrated', '=', False], ['create_date', '>=', date_from], ['create_date', '<=', date_to], ['state', '=', 'counted']]],
                                                            {'fields': fields})

            if not inventory_stocks:
                print("Semua transaksi inventory.stock telah diproses.")
                return

            # Ambil data terkait warehouse, location, dan company untuk mapping
            warehouse_ids = [record.get('warehouse_id')[0] if isinstance(record.get('warehouse_id'), list) else record.get('warehouse_id') for record in inventory_stocks if record.get('warehouse_id')]
            location_ids = [record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id') for record in inventory_stocks if record.get('location_id')]
            company_ids = [record.get('company_id')[0] if isinstance(record.get('company_id'), list) else record.get('company_id') for record in inventory_stocks if record.get('company_id')]

            # Ambil mapping warehouse
            warehouses_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'stock.warehouse', 'search_read',
                                                            [[['id', 'in', warehouse_ids]]],
                                                            {'fields': ['id', 'name']})
            warehouse_source_dict = {warehouse['id']: warehouse['name'] for warehouse in warehouses_source if 'name' in warehouse}

            warehouses_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                            self.target_client.uid, self.target_client.password,
                                                            'stock.warehouse', 'search_read',
                                                            [[['name', 'in', list(warehouse_source_dict.values())]]],
                                                            {'fields': ['id', 'name']})
            warehouse_target_dict = {warehouse['id']: warehouse['id'] for warehouse in warehouses_target if 'id' in warehouse}
            print(f"warehouse_target_dict: {warehouse_target_dict}")
            # Ambil mapping location
            locations_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'stock.location', 'search_read',
                                                            [[['id', 'in', location_ids]]],
                                                            {'fields': ['id', 'id_mc']})
            location_source_dict = {location['id']: location['id_mc'] for location in locations_source if 'id_mc' in location}

            # Ambil mapping company
            companies_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                self.source_client.uid, self.source_client.password,
                                                'res.company', 'search_read',
                                                [[['id', 'in', company_ids]]],
                                                {'fields': ['id', 'name']})
            company_source_dict = {company['id']: company['name'] for company in companies_source if 'name' in company}

            companies_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                            self.target_client.uid, self.target_client.password,
                                                            'res.company', 'search_read',
                                                            [[['name', 'in', list(company_source_dict.values())]]],
                                                            {'fields': ['id', 'name']})
            company_target_dict = {company['id']: company['id'] for company in companies_target if 'id' in company}
            print(f"company_target_dict: {company_target_dict}")

            # Cek inventory stock yang sudah ada di target berdasarkan doc_num
            existing_inventory_stock_dict = {}
            for record in inventory_stocks:
                if record.get('doc_num'):
                    existing_stocks = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                self.target_client.uid, self.target_client.password,
                                                                'inventory.stock', 'search_read',
                                                                [[['doc_num', '=', record.get('doc_num')]]],
                                                                {'fields': ['id'], 'limit': 1})
                    if existing_stocks:
                        existing_inventory_stock_dict[record['id']] = existing_stocks[0]['id']

            # Ambil inventory.counting untuk setiap inventory.stock
            inventory_stock_ids = [record['id'] for record in inventory_stocks]
            inventory_countings = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'inventory.counting', 'search_read',
                                                            [[['inventory_counting_id', 'in', inventory_stock_ids]]],
                                                            {'fields': ['product_id', 'location_id', 'qty_hand', 'counted_qty', 'difference_qty', 'uom_id', 'inventory_date', 'inventory_counting_id', 'state']})

            # Buat mapping inventory_counting berdasarkan inventory_stock
            inventory_counting_dict = {}
            for line in inventory_countings:
                if 'inventory_counting_id' in line and line['inventory_counting_id']:
                    counting_id = line['inventory_counting_id'][0] if isinstance(line['inventory_counting_id'], list) else line['inventory_counting_id']
                    if counting_id not in inventory_counting_dict:
                        inventory_counting_dict[counting_id] = []
                    inventory_counting_dict[counting_id].append(line)

            # Ambil product IDs dari inventory_counting
            product_ids = [line['product_id'][0] if isinstance(line['product_id'], list) else line['product_id'] for line in inventory_countings if line.get('product_id')]
            uom_ids = [line['uom_id'][0] if isinstance(line['uom_id'], list) else line['uom_id'] for line in inventory_countings if line.get('uom_id')]

            # Mapping product dari source ke target
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'product.product', 'search_read',
                                                        [[['id', 'in', product_ids]]],
                                                        {'fields': ['id', 'default_code']})
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Get product IDs in target system
            default_codes = [product['default_code'] for product in product_source if 'default_code' in product]
            product_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        'product.product', 'search_read',
                                                        [[['default_code', 'in', default_codes]]],
                                                        {'fields': ['id', 'default_code']})
            target_product_dict = {product['default_code']: product['id'] for product in product_target}

            # Mapping UOM dari source ke target
            uom_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                    self.source_client.uid, self.source_client.password,
                                                    'uom.uom', 'search_read',
                                                    [[['id', 'in', uom_ids]]],
                                                    {'fields': ['id', 'id_mc']})
            uom_source_dict = {uom['id']: uom['id_mc'] for uom in uom_source if 'id_mc' in uom}

            def process_inventory_stock(record):
                if record['id'] in existing_inventory_stock_dict:
                    print(f"Inventory Stock dengan doc_num {record.get('doc_num')} sudah ada di target system.")
                    return

                # Ambil data warehouse, location, dan company dari mapping
                warehouse_id = warehouse_target_dict.get(record.get('warehouse_id')[0] if isinstance(record.get('warehouse_id'), list) else record.get('warehouse_id'))
                location_id = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                company_id = company_target_dict.get(record.get('company_id')[0] if isinstance(record.get('company_id'), list) else record.get('company_id'))

                print(warehouse_id, location_id, company_id)
                if not warehouse_id or not location_id or not company_id:
                    print(f"Data tidak lengkap untuk Inventory Stock dengan ID {record.get('id')}. Tidak membuat dokumen.")
                    write_date = self.get_write_date(model_name, record['id'])
                    message = "Data warehouse, location, atau company tidak lengkap"
                    self.set_log_mc.create_log_note_failed(record, 'Inventory Stock', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Inventory Stock', message, write_date)
                    return

                # Persiapkan inventory counting lines jika ada
                inventory_counting_lines = []
                missing_products = []

                if record['id'] in inventory_counting_dict:
                    for line in inventory_counting_dict[record['id']]:
                        source_product_id = line.get('product_id')[0] if isinstance(line.get('product_id'), list) else line.get('product_id')
                        source_product_code = product_source_dict.get(source_product_id)
                        target_product_id = target_product_dict.get(source_product_code)

                        source_uom_id = line.get('uom_id')[0] if isinstance(line.get('uom_id'), list) else line.get('uom_id')
                        target_uom_id = uom_source_dict.get(source_uom_id)

                        if not target_product_id:
                            missing_products.append(source_product_code)
                            continue

                        if not target_uom_id:
                            print(f"UOM dengan ID {source_uom_id} tidak ditemukan di target system.")
                            continue

                        counting_line_data = {
                            'product_id': int(target_product_id),
                            'location_id': int(location_id),
                            'inventory_date': line.get('inventory_date'),
                            'qty_hand': line.get('qty_hand', 0.0),
                            'counted_qty': line.get('counted_qty', 0.0),
                            'difference_qty': line.get('difference_qty', 0.0),
                            'uom_id': int(target_uom_id),
                            'state': line.get('state', 'draft'),
                        }

                        inventory_counting_lines.append((0, 0, counting_line_data))

                if missing_products:
                    missing_products_str = ", ".join(missing_products)
                    message = f"Terdapat produk tidak aktif dalam Inventory Stock: {missing_products_str}"
                    print(message)
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Inventory Stock', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Inventory Stock', message, write_date)

                # Persiapkan data inventory stock untuk dibuat di target
                inventory_stock_data = {
                    'doc_num': record.get('doc_num'),
                    'warehouse_id': int(warehouse_id),
                    'location_id': int(location_id),
                    'company_id': int(company_id),
                    'create_date': record.get('create_date'),
                    'vit_notes': record.get('vit_notes'),
                    'from_date': record.get('from_date'),
                    'to_date': record.get('to_date'),
                    'inventory_date': record.get('inventory_date'),
                    'state': record.get('state', 'draft'),
                    'inventory_counting_ids': inventory_counting_lines,
                }

                try:
                    start_time = time.time()

                    # Buat inventory stock di target
                    new_inventory_stock_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'inventory.stock', 'create',
                                                                    [inventory_stock_data])

                    # Update flag is_integrated di source
                    self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                            self.source_client.uid, self.source_client.password,
                                            'inventory.stock', 'write',
                                            [[record['id']], {'is_integrated': True}])

                    end_time = time.time()
                    duration = end_time - start_time

                    print(f"Inventory Stock baru telah dibuat dengan ID: {new_inventory_stock_id}")

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Inventory Stock', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Inventory Stock', write_date)

                except Exception as e:
                    error_message = str(e)
                    print(f"Gagal membuat Inventory Stock baru: {error_message}")
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Inventory Stock', error_message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Inventory Stock', error_message, write_date)

            # Proses semua inventory stock dengan multithreading
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_inventory_stock, record) for record in inventory_stocks]
                concurrent.futures.wait(futures)

            print(f"Transfer {description} selesai.")

        except Exception as e:
            print(f"Error pada transfer {description}: {e}")

    def _optional_source_fields(self, model, field_names):
        """Field yang benar-benar ada di store (store lama mungkin belum punya field custom)."""
        cache = self.__dict__.setdefault('_source_fields_cache', {})
        if model not in cache:
            try:
                cache[model] = set(self.source_client.call_odoo(
                    'object', 'execute_kw', self.source_client.db,
                    self.source_client.uid, self.source_client.password,
                    model, 'fields_get', [field_names], {'attributes': ['type']}) or {})
            except Exception:
                cache[model] = set()
        return [f for f in field_names if f in cache[model]]

    def transfer_pos_order_invoice_ss_to_mc(self, model_name, fields, description, date_from, date_to):
        def m2o_id(value):
            return value[0] if isinstance(value, list) and value else value

        def search_read(client, model, domain, read_fields):
            return client.call_odoo('object', 'execute_kw', client.db, client.uid, client.password,
                                    model, 'search_read', [domain], {'fields': read_fields})

        def run_parallel(tasks):
            """Jalankan beberapa RPC independen secara paralel. tasks = {key: callable}"""
            if not tasks:
                return {}
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(tasks), 10)) as executor:
                futures = {key: executor.submit(fn) for key, fn in tasks.items()}
                return {key: future.result() for key, future in futures.items()}

        def chunked(items, size=1000):
            for i in range(0, len(items), size):
                yield items[i:i + size]

        def call_with_retry(fn, attempts=5):
            """Ulangi RPC jika gagal karena konflik konkurensi di server: lock / serialization,
            atau nomor invoice bentrok (account_move_unique_name) karena invoice lain dibuat
            bersamaan. Aman diulang: order yang sudah punya invoice tidak di-invoice dua kali."""
            for attempt in range(attempts):
                try:
                    return fn()
                except Exception as e:
                    msg = str(e).lower()
                    is_concurrency = any(k in msg for k in (
                        'serializ', 'concurren', 'could not obtain lock', 'deadlock', 'lock',
                        'account_move_unique_name', 'another entry with the same name already exists'))
                    if attempt < attempts - 1 and is_concurrency:
                        time.sleep(1 + attempt * 2 + random.uniform(0, 1.5))
                        continue
                    raise

        store_name = getattr(self.source_client, 'server_name', 'Store')
        # Invoice dibuat bergiliran per store (lihat _INVOICE_LOCKS)
        invoice_lock = _get_invoice_lock((self.target_client.db, store_name))

        def log_note_mc(trx_key, message, status):
            """Tulis langsung ke Log Note MC (target). Pesan yang sama persis (key + isi +
            status) tidak ditulis ulang, supaya cron tidak membanjiri log."""
            print(message)
            try:
                exists = self.target_client.call_odoo(
                    'object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password,
                    'log.note', 'search_count',
                    [[['vit_trx_key', '=', trx_key], ['vit_sync_desc', '=', message], ['vit_sync_status', '=', status]]])
                if exists:
                    return
                now_utc = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
                self.target_client.call_odoo(
                    'object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password,
                    'log.note', 'create', [{
                        'vit_doc_type': 'Invoice',
                        'vit_trx_key': trx_key,
                        'vit_trx_date': now_utc,
                        'vit_sync_date': now_utc,
                        'vit_sync_status': status,
                        'vit_sync_desc': message,
                    }])
            except Exception as log_err:
                print(f"Gagal menulis log note: {log_err}")

        def doc_numbers(records, limit=20):
            """Nomor dokumen (nama order) untuk Transaction Key log note."""
            names = [str(r.get('name')) for r in records or [] if isinstance(r, dict) and r.get('name')]
            if len(names) > limit:
                return ', '.join(names[:limit]) + f" (+{len(names) - limit} lainnya)"
            return ', '.join(names)

        transaksi_posorder_invoice = []
        try:
            transaksi_posorder_invoice = search_read(
                self.source_client, model_name,
                [['state', '=', 'invoiced'], ['is_integrated', '=', False],
                 ['create_date', '>=', date_from], ['create_date', '<=', date_to]],
                fields)

            if not transaksi_posorder_invoice:
                log_note_mc(
                    f"Sync Invoice {store_name}",
                    f"Tidak ada PoS order di {store_name} yang memenuhi syarat sync: state = invoiced, "
                    f"is_integrated = False, create_date (UTC) antara {date_from} dan {date_to}. "
                    f"Kalau order lebih lama, isi tanggal dari/sampai di Manual Sync.",
                    'Info')
                return

            print(f"Found {len(transaksi_posorder_invoice)} PoS order invoice to transfer")

            # === Cek order yang sudah ada di MC (1 query per 1000 order, bukan 1 query per order) ===
            names = list({record['name'] for record in transaksi_posorder_invoice if record.get('name')})
            existing_keys = {}
            for chunk in chunked(names):
                for order in search_read(self.target_client, 'pos.order', [['vit_trxid', 'in', chunk]],
                                         ['id', 'vit_trxid', 'vit_id']):
                    existing_keys[(order.get('vit_trxid'), str(order.get('vit_id')))] = order['id']

            def backfill_salesperson(items):
                """Lengkapi Salesperson (pos.order.line.user_id -> hr.employee) pada line order
                yang sudah ada di MC tetapi salesperson-nya masih kosong. Line dicocokkan per
                order MC + default_code produk. Salesperson yang sudah terisi tidak ditimpa.
                Return {source_order_id: jumlah line yang diisi}."""
                filled = {}
                target_to_source = {target_id: record['id'] for record, target_id in items}
                src_lines = search_read(
                    self.source_client, 'pos.order.line',
                    [['order_id', 'in', list(target_to_source.values())], ['user_id', '!=', False]],
                    ['order_id', 'product_id', 'user_id'])
                if not src_lines:
                    return filled

                src_emp_ids = list({m2o_id(l['user_id']) for l in src_lines})
                src_prod_ids = list({m2o_id(l['product_id']) for l in src_lines if l.get('product_id')})
                src_info = run_parallel({
                    'emps': lambda: search_read(self.source_client, 'hr.employee',
                                                [['id', 'in', src_emp_ids]], ['id', 'id_mc']),
                    'prods': lambda: search_read(self.source_client, 'product.product',
                                                 [['id', 'in', src_prod_ids]], ['id', 'default_code']),
                    'mc_lines': lambda: search_read(self.target_client, 'pos.order.line',
                                                    [['order_id', 'in', list(target_to_source)],
                                                     ['user_id', '=', False]],
                                                    ['id', 'order_id', 'product_id']),
                })
                src_emp_mc = {}
                for emp in src_info['emps']:
                    try:
                        src_emp_mc[emp['id']] = int(emp['id_mc']) if emp.get('id_mc') else None
                    except (TypeError, ValueError):
                        pass
                src_prod_code = {pr['id']: pr.get('default_code') for pr in src_info['prods']}
                mc_lines = src_info['mc_lines']
                if not mc_lines:
                    return filled

                mc_prod_ids = list({m2o_id(l['product_id']) for l in mc_lines if l.get('product_id')})
                mc_emp_ids = list({v for v in src_emp_mc.values() if v})
                mc_info = run_parallel({
                    'prods': lambda: search_read(self.target_client, 'product.product',
                                                 [['id', 'in', mc_prod_ids]], ['id', 'default_code']),
                    'emps': lambda: search_read(self.target_client, 'hr.employee',
                                                [['id', 'in', mc_emp_ids]], ['id']) if mc_emp_ids else [],
                })
                mc_prod_code = {pr['id']: pr.get('default_code') for pr in mc_info['prods']}
                mc_emp_exists = {emp['id'] for emp in mc_info['emps']}

                # (order MC, default_code) -> antrian line MC yang salesperson-nya kosong
                mc_slots = {}
                for line in mc_lines:
                    code = mc_prod_code.get(m2o_id(line.get('product_id')))
                    if code:
                        mc_slots.setdefault((m2o_id(line['order_id']), code), []).append(line['id'])

                source_to_target = {v: k for k, v in target_to_source.items()}
                writes = {}  # employee MC -> [line MC]
                for line in src_lines:
                    src_order = m2o_id(line['order_id'])
                    emp_mc = src_emp_mc.get(m2o_id(line['user_id']))
                    code = src_prod_code.get(m2o_id(line.get('product_id')))
                    slots = mc_slots.get((source_to_target.get(src_order), code))
                    if not emp_mc or emp_mc not in mc_emp_exists or not code or not slots:
                        continue
                    writes.setdefault(emp_mc, []).append(slots.pop(0))
                    filled[src_order] = filled.get(src_order, 0) + 1

                for emp_mc, line_ids in writes.items():
                    call_with_retry(lambda emp_mc=emp_mc, line_ids=line_ids: self.target_client.call_odoo(
                        'object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'pos.order.line', 'write', [line_ids, {'user_id': emp_mc}]))
                return filled

            already_exists = []
            to_process = []
            for record in transaksi_posorder_invoice:
                target_id = existing_keys.get((record.get('name'), str(record.get('id'))))
                if target_id:
                    already_exists.append((record, target_id))
                else:
                    to_process.append(record)

            # Order yang sudah ada di MC tapi belum ditandai di SS (sisa sync yang gagal sebagian):
            # tandai sebagai integrated supaya tidak terus ditarik ulang setiap sync.
            if already_exists:
                print(f"{len(already_exists)} order sudah ada di MC, melengkapi salesperson & menandai is_integrated di store...")

                # Lengkapi salesperson yang masih kosong di MC (mis. order lama sebelum perbaikan mapping).
                # Untuk mengulang order lama: set is_integrated = False di store lalu jalankan sync lagi.
                try:
                    salesperson_filled = backfill_salesperson(already_exists)
                except Exception as e:
                    salesperson_filled = {}
                    log_note_mc(doc_numbers([rec for rec, _ in already_exists]) or f"Sync Invoice {store_name}",
                                f"Gagal melengkapi salesperson untuk order yang sudah ada di MC: {e}", 'Failed')

                def mark_integrated(item):
                    record, target_id = item
                    try:
                        self.source_client.call_odoo(
                            'object', 'execute_kw', self.source_client.db,
                            self.source_client.uid, self.source_client.password,
                            'pos.order', 'write', [[record['id']], {'is_integrated': True, 'id_mc': target_id}])
                        filled = salesperson_filled.get(record['id'])
                        extra = f" Salesperson dilengkapi pada {filled} line." if filled else ""
                        log_note_mc(record.get('name'),
                                    f"Order {record.get('name')} sudah ada di MC (ID {target_id}); "
                                    f"tidak dibuat ulang, hanya ditandai Integrated di {store_name}.{extra}",
                                    'Success')
                    except Exception as e:
                        log_note_mc(record.get('name'),
                                    f"Order {record.get('name')} sudah ada di MC (ID {target_id}) tetapi gagal "
                                    f"ditandai Integrated di {store_name}: {e}",
                                    'Failed')

                with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
                    list(executor.map(mark_integrated, already_exists))

            if not to_process:
                print("Tidak ada order baru yang perlu dibuat di MC.")
                return

            order_ids = [record['id'] for record in to_process]
            partner_ids = list({m2o_id(r.get('partner_id')) for r in to_process if r.get('partner_id')})
            session_ids = list({m2o_id(r.get('session_id')) for r in to_process if r.get('session_id')})
            employee_ids = list({m2o_id(r.get('employee_id')) for r in to_process if r.get('employee_id')})

            # === TAHAP 1: data store (paralel) ===
            stage1_tasks = {
                'lines': lambda: search_read(
                    self.source_client, 'pos.order.line', [['order_id', 'in', order_ids]],
                    ['order_id', 'product_id', 'full_product_name', 'qty', 'price_unit', 'tax_ids_after_fiscal_position',
                     'tax_ids', 'discount', 'price_subtotal', 'price_subtotal_incl', 'user_id', 'customer_note']),
                'payments': lambda: search_read(
                    self.source_client, 'pos.payment', [['pos_order_id', 'in', order_ids]],
                    ['pos_order_id', 'amount', 'payment_date', 'payment_method_id']
                    + self._optional_source_fields('pos.payment', ['vit_voucher_note'])),
            }
            if partner_ids:
                stage1_tasks['partners'] = lambda: search_read(
                    self.source_client, 'res.partner', [['id', 'in', partner_ids]], ['id', 'id_mc'])
            if session_ids:
                stage1_tasks['sessions'] = lambda: search_read(
                    self.source_client, 'pos.session', [['id', 'in', session_ids]], ['id', 'id_mc'])
            if employee_ids:
                stage1_tasks['employees'] = lambda: search_read(
                    self.source_client, 'hr.employee', [['id', 'in', employee_ids]], ['id', 'id_mc'])
            stage1 = run_parallel(stage1_tasks)

            pos_order_lines = stage1['lines']
            pos_payments = stage1['payments']
            partners_source_dict = {p['id']: p['id_mc'] for p in stage1.get('partners', [])}
            sessions_source_dict = {s['id']: s['id_mc'] for s in stage1.get('sessions', [])}
            employees_source_dict = {e['id']: e['id_mc'] for e in stage1.get('employees', [])}

            pos_order_lines_dict = {}
            for line in pos_order_lines:
                pos_order_lines_dict.setdefault(m2o_id(line['order_id']), []).append(line)

            pos_payments_dict = {}
            for payment in pos_payments:
                pos_payments_dict.setdefault(m2o_id(payment['pos_order_id']), []).append(payment)

            product_ids = list({m2o_id(line['product_id']) for line in pos_order_lines if line.get('product_id')})
            tax_ids = list({tax_id for line in pos_order_lines for tax_id in (line.get('tax_ids') or [])})
            payment_method_ids = list({m2o_id(p['payment_method_id']) for p in pos_payments if p.get('payment_method_id')})
            # pos.order.line.user_id (Salesperson) adalah Many2one ke hr.employee, bukan res.users
            salesperson_ids = list({m2o_id(line['user_id']) for line in pos_order_lines if line.get('user_id')})

            # === TAHAP 2: master data store (paralel) ===
            stage2_tasks = {}
            if product_ids:
                stage2_tasks['products'] = lambda: search_read(
                    self.source_client, 'product.product', [['id', 'in', product_ids]],
                    ['id', 'default_code', 'name', 'detailed_type'])
            if tax_ids:
                stage2_tasks['taxes'] = lambda: search_read(
                    self.source_client, 'account.tax', [['id', 'in', tax_ids]], ['id', 'id_mc'])
            if payment_method_ids:
                # active_test=False: payment method yang sudah diarsipkan (mis. duplikat yang
                # dibersihkan sync MC->Store) tetap terbaca, supaya transaksinya tetap masuk MC.
                stage2_tasks['payment_methods'] = lambda: self.source_client.call_odoo(
                    'object', 'execute_kw', self.source_client.db,
                    self.source_client.uid, self.source_client.password,
                    'pos.payment.method', 'search_read', [[['id', 'in', payment_method_ids]]],
                    {'fields': ['id', 'id_mc', 'name'], 'context': {'active_test': False}})
            if salesperson_ids:
                stage2_tasks['salespersons'] = lambda: search_read(
                    self.source_client, 'hr.employee', [['id', 'in', salesperson_ids]], ['id', 'name', 'id_mc'])
            stage2 = run_parallel(stage2_tasks)

            source_taxes_dict = {t['id']: t['id_mc'] for t in stage2.get('taxes', [])}
            # Payment method store -> payment method MC. Utama lewat id_mc; kalau id_mc kosong atau
            # tidak ada di MC, cocokkan lewat nama (di-trim, tanpa beda huruf besar/kecil) supaya
            # penjualan tetap masuk MC walaupun payment method store dobel / beda spasi / belum ter-mapping.
            payment_method_source_dict = {}
            source_pms = stage2.get('payment_methods', [])
            if source_pms:
                mc_pms = self.target_client.call_odoo(
                    'object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password,
                    'pos.payment.method', 'search_read', [[]],
                    {'fields': ['id', 'name', 'active', 'is_store'], 'context': {'active_test': False}}) or []
                mc_store = self.target_client.call_odoo(
                    'object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password,
                    'setting.config', 'search_read', [[['vit_config_server_name', '=', store_name]]],
                    {'fields': ['id'], 'limit': 1}) or []
                mc_store_id = mc_store[0]['id'] if mc_store else None
                mc_pm_ids = {pm['id'] for pm in mc_pms}

                def mc_pm_rank(pm):
                    # prioritas: milik store ini > tanpa store > store lain; aktif; id terkecil
                    owner = m2o_id(pm.get('is_store'))
                    owner_rank = 0 if (mc_store_id and owner == mc_store_id) else (1 if not owner else 2)
                    return (owner_rank, not pm.get('active'), pm['id'])

                mc_pm_by_name = {}
                for pm in sorted(mc_pms, key=mc_pm_rank):
                    mc_pm_by_name.setdefault((pm.get('name') or '').strip().lower(), pm['id'])
                for p in source_pms:
                    try:
                        id_mc = int(p.get('id_mc')) if p.get('id_mc') else None
                    except (TypeError, ValueError):
                        id_mc = None
                    if id_mc not in mc_pm_ids:
                        by_name = mc_pm_by_name.get((p.get('name') or '').strip().lower())
                        if by_name:
                            print(f"Payment method store '{p.get('name')}' (ID {p['id']}, id_mc {p.get('id_mc')}) "
                                  f"dicocokkan lewat nama ke MC ID {by_name}")
                        id_mc = by_name
                    payment_method_source_dict[p['id']] = id_mc

            product_source_dict = {}
            service_products = set()
            regular_products = set()
            for product in stage2.get('products', []):
                if product.get('detailed_type') == 'service':
                    # Produk service dicocokkan berdasarkan nama
                    product_source_dict[product['id']] = {
                        'identifier': product.get('name', ''), 'type': 'service', 'name': product.get('name', '')}
                    if product.get('name'):
                        service_products.add(product['name'])
                else:
                    # Produk biasa dicocokkan berdasarkan default_code
                    product_source_dict[product['id']] = {
                        'identifier': product.get('default_code', ''), 'type': 'regular', 'name': product.get('name', '')}
                    if product.get('default_code'):
                        regular_products.add(product['default_code'])

            # employee store -> id employee di MC (id_mc)
            source_emp_to_mc = {}
            salesperson_names = {}
            for emp in stage2.get('salespersons', []):
                salesperson_names[emp['id']] = emp.get('name')
                if emp.get('id_mc'):
                    try:
                        source_emp_to_mc[emp['id']] = int(emp['id_mc'])
                    except (TypeError, ValueError):
                        pass

            # === TAHAP 3: padanan di MC (paralel) ===
            stage3_tasks = {}
            if regular_products:
                stage3_tasks['products_regular'] = lambda: search_read(
                    self.target_client, 'product.product', [['default_code', 'in', list(regular_products)]],
                    ['id', 'default_code'])
            if service_products:
                stage3_tasks['products_service'] = lambda: search_read(
                    self.target_client, 'product.product',
                    [['name', 'in', list(service_products)], ['detailed_type', '=', 'service']], ['id', 'name'])
            if source_emp_to_mc:
                emp_mc_ids = list(set(source_emp_to_mc.values()))
                stage3_tasks['target_employees'] = lambda: search_read(
                    self.target_client, 'hr.employee', [['id', 'in', emp_mc_ids]], ['id'])
            stage3 = run_parallel(stage3_tasks)

            product_target_dict = {}
            for prod in stage3.get('products_regular', []):
                product_target_dict[prod['default_code']] = prod['id']
            for prod in stage3.get('products_service', []):
                product_target_dict[prod['name']] = prod['id']

            # Hanya pakai id_mc yang employee-nya benar-benar ada di MC
            target_emp_ids = {emp['id'] for emp in stage3.get('target_employees', [])}
            salesperson_source_dict = {src_id: mc_id for src_id, mc_id in source_emp_to_mc.items()
                                       if mc_id in target_emp_ids}
            print(f"Total salesperson mappings created: {len(salesperson_source_dict)}")

            def log_failed(record, message):
                print(message)
                write_date = self.get_write_date(model_name, record['id'])
                self.set_log_mc.create_log_note_failed(record, 'Invoice', message, write_date)
                self.set_log_ss.create_log_note_failed(record, 'Invoice', message, write_date)

            def process_record(record):
                pos_order_invoice_line_ids = []
                pos_order_payment_ids = []
                missing_products = []
                missing_users = []

                for line in pos_order_lines_dict.get(record['id'], []):
                    source_product_id = m2o_id(line.get('product_id'))
                    source_product_info = product_source_dict.get(source_product_id)
                    if not source_product_info:
                        missing_products.append(f"Product ID {source_product_id} not found in source")
                        continue

                    identifier = source_product_info.get('identifier')
                    target_product_id = product_target_dict.get(identifier)
                    if not target_product_id:
                        if source_product_info.get('type') == 'service':
                            missing_products.append(f"Service: {source_product_info.get('name', 'Unknown')}")
                        else:
                            missing_products.append(f"Product: {identifier or source_product_info.get('name', 'Unknown')}")
                        continue

                    source_sp_id = m2o_id(line.get('user_id')) if line.get('user_id') else None
                    target_user_id = salesperson_source_dict.get(source_sp_id) if source_sp_id else None
                    if source_sp_id and not target_user_id:
                        missing_users.append(
                            f"Salesperson {salesperson_names.get(source_sp_id) or source_sp_id} "
                            f"(ID store {source_sp_id}) belum punya ID MC / tidak ada di MC")

                    tax_ids_mc = [source_taxes_dict[tax_id] for tax_id in (line.get('tax_ids') or [])
                                  if tax_id in source_taxes_dict]

                    pos_order_line_data = {
                        'product_id': int(target_product_id),
                        'name': line.get('full_product_name'),
                        'discount': line.get('discount'),
                        'full_product_name': line.get('full_product_name'),
                        'qty': line.get('qty'),
                        'price_unit': line.get('price_unit'),
                        'price_subtotal': line.get('price_subtotal'),
                        'price_subtotal_incl': line.get('price_subtotal_incl'),
                        'tax_ids': [(6, 0, tax_ids_mc)],
                        'customer_note': line.get('customer_note') or False,
                    }
                    if target_user_id:
                        pos_order_line_data['user_id'] = int(target_user_id)

                    pos_order_invoice_line_ids.append((0, 0, pos_order_line_data))

                if missing_products:
                    log_failed(record, f"Terdapat produk tidak ditemukan dalam target database: {', '.join(map(str, missing_products))}")
                    return

                if missing_users:
                    print(f"Warning untuk order {record.get('name')}: {', '.join(missing_users)}")

                amount_paid = 0
                missing_payment_methods = []
                for payment in pos_payments_dict.get(record['id'], []):
                    amount_paid += payment.get('amount') or 0
                    source_pm_id = m2o_id(payment.get('payment_method_id'))
                    payment_method_id = payment_method_source_dict.get(source_pm_id)
                    if not payment_method_id:
                        missing_payment_methods.append(str(source_pm_id))
                        continue
                    pos_order_payment_ids.append((0, 0, {
                        'amount': payment.get('amount'),
                        'payment_date': payment.get('payment_date'),
                        'payment_method_id': int(payment_method_id),
                        'vit_voucher_note': payment.get('vit_voucher_note') or False,
                    }))

                if missing_payment_methods:
                    log_failed(record, f"Payment method belum ter-mapping ke MC (source ID: {', '.join(missing_payment_methods)}) untuk transaksi {record.get('name')}.")
                    return

                if not pos_order_payment_ids:
                    log_failed(record, f"Transaksi tidak memiliki metode pembayaran: {record.get('name')}.")
                    return

                partner_id = partners_source_dict.get(m2o_id(record.get('partner_id')))
                session_id = sessions_source_dict.get(m2o_id(record.get('session_id')))
                employee_id = employees_source_dict.get(m2o_id(record.get('employee_id')))

                if not partner_id or not session_id or not employee_id:
                    missing_fields = []
                    if not partner_id:
                        missing_fields.append(f"partner_id (source ID: {record.get('partner_id')})")
                    if not session_id:
                        missing_fields.append(f"session_id (source ID: {record.get('session_id')})")
                    if not employee_id:
                        missing_fields.append(f"employee_id (source ID: {record.get('employee_id')})")
                    log_failed(record, f"Tidak dapat membuat pos.order karena data tidak ditemukan: {', '.join(missing_fields)}")
                    return

                pos_order_data = {
                    'name': record.get('name'),
                    'pos_reference': record.get('pos_reference'),
                    'vit_trxid': record.get('name'),
                    'vit_id': record.get('id'),
                    'vit_pos_store': record.get('vit_pos_store'),
                    'partner_id': int(partner_id),
                    'session_id': int(session_id),
                    'employee_id': int(employee_id),
                    'date_order': record.get('date_order', False),
                    'amount_tax': record.get('amount_tax'),
                    'amount_total': amount_paid,
                    'amount_paid': amount_paid,
                    'amount_return': record.get('amount_return'),
                    'tracking_number': record.get('tracking_number'),
                    'margin': record.get('margin'),
                    'state': 'paid',
                    'is_integrated': True,
                    'lines': pos_order_invoice_line_ids,
                    'payment_ids': pos_order_payment_ids,
                }

                try:
                    start_time = time.time()
                    new_pos_order_id = self.target_client.call_odoo(
                        'object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'pos.order', 'create', [pos_order_data])
                    print(f"Pos Order baru telah dibuat dengan ID: {new_pos_order_id}")

                    # Tandai di store dulu supaya order tidak terbuat dobel walaupun invoice gagal
                    self.source_client.call_odoo(
                        'object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'pos.order', 'write',
                        [[record['id']], {'is_integrated': True, 'id_mc': new_pos_order_id}])
                except Exception as e:
                    log_failed(record, f"Terjadi kesalahan saat membuat invoice: {e}")
                    return

                # === Langsung buat invoice di MC (menggantikan Validate Invoice manual / vit_val_inv) ===
                # Pembuatan pos.order tetap paralel; invoice dibuat bergiliran supaya nomor
                # invoice tidak bentrok (invoice sebelumnya sudah ter-commit di MC).
                try:
                    with invoice_lock:
                        call_with_retry(lambda: self.target_client.call_odoo(
                            'object', 'execute_kw', self.target_client.db,
                            self.target_client.uid, self.target_client.password,
                            'pos.order', 'action_pos_order_invoice', [[new_pos_order_id]]))
                    print(f"Invoice dibuat untuk Pos Order MC ID {new_pos_order_id}")
                except Exception as e:
                    log_failed(record, f"Pos order {record.get('name')} berhasil dibuat di MC (ID {new_pos_order_id}) "
                                       f"tetapi gagal membuat invoice: {e}")
                    return

                end_time = time.time()
                duration = end_time - start_time
                write_date = self.get_write_date(model_name, record['id'])
                self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Invoice', write_date)
                self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Invoice', write_date)
                print(f"Successfully created & invoiced POS Order {record.get('name')} (MC ID: {new_pos_order_id})")

            def safe_process(record):
                try:
                    process_record(record)
                except Exception as e:
                    log_failed(record, f"Terjadi kesalahan saat memproses order {record.get('name')}: {e}")

            print(f"Starting parallel processing of {len(to_process)} orders...")
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                list(executor.map(safe_process, to_process))
            print(f"Finished processing all {len(to_process)} orders")

        except Exception as e:
            import traceback
            print(traceback.format_exc())
            log_note_mc(doc_numbers(transaksi_posorder_invoice) or f"Sync Invoice {store_name}",
                        f"Sync invoice dari {store_name} berhenti karena error: {e}", 'Failed')

    def transfer_pos_order_invoice_ss_to_mc_session_closed_before_inv(self, model_name, fields, description, date_from, date_to):
        try:
            # Fetching the data
            transaksi_posorder_invoice = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                    self.source_client.uid, self.source_client.password,
                                                                    model_name, 'search_read',
                                                                    [[['state', '=', 'invoiced'], ['is_integrated', '=', False], ['create_date', '>=', date_from], ['create_date', '<=', date_to]]],
                                                                    {'fields': fields})

            if not transaksi_posorder_invoice:
                print("Semua transaksi telah diproses.")
                return

            # Pre-fetch all necessary data
            partner_ids = [record.get('partner_id')[0] if isinstance(record.get('partner_id'), list) else record.get('partner_id') for record in transaksi_posorder_invoice]
            session_ids = [record.get('session_id')[0] if isinstance(record.get('session_id'), list) else record.get('session_id') for record in transaksi_posorder_invoice]
            employee_ids = [record.get('employee_id')[0] if isinstance(record.get('employee_id'), list) else record.get('employee_id') for record in transaksi_posorder_invoice]
            pricelist_id = [record.get('pricelist_id')[0] if isinstance(record.get('pricelist_id'), list) else record.get('pricelist_id') for record in transaksi_posorder_invoice]

            # Fetch partners
            partners_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'res.partner', 'search_read',
                                                        [[['id', 'in', partner_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            partners_source_dict = {partner['id']: partner['id_mc'] for partner in partners_source}

            # Fetch sessions
            sessions_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.session', 'search_read',
                                                        [[['id', 'in', session_ids], ['state', '=', 'closed'], ['is_updated', '=', False]]],
                                                        {'fields': ['id', 'id_mc']})
            sessions_source_dict = {session['id']: session['id_mc'] for session in sessions_source}

            # Fetch employees
            employees_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'hr.employee', 'search_read',
                                                            [[['id', 'in', employee_ids]]],
                                                            {'fields': ['id', 'id_mc']})
            employees_source_dict = {employee['id']: employee['id_mc'] for employee in employees_source}

            # Fetch pricelist
            pricelist_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.pricelist', 'search_read',
                                                            [[['id', 'in', pricelist_id]]],
                                                            {'fields': ['id', 'id_mc']})
            pricelist_source_dict = {pricelist['id']: pricelist['id_mc'] for pricelist in pricelist_source}

            # Pre-fetch all pos.order.line and pos.payment data
            order_ids = [record['id'] for record in transaksi_posorder_invoice]
            pos_order_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.order.line', 'search_read',
                                                        [[['order_id', 'in', order_ids]]],
                                                        {'fields': ['order_id', 'product_id', 'full_product_name', 'qty', 'price_unit', 'tax_ids_after_fiscal_position', 'tax_ids', 'discount', 'price_subtotal', 'price_subtotal_incl', 'customer_note']})
            pos_payments = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.payment', 'search_read',
                                                        [[['pos_order_id', 'in', order_ids]]],
                                                        {'fields': ['pos_order_id', 'amount', 'payment_date', 'payment_method_id'] + self._optional_source_fields('pos.payment', ['vit_voucher_note'])})

            # Create dictionaries for quick lookup
            pos_order_lines_dict = {}
            for line in pos_order_lines:
                order_id = line['order_id'][0]
                if order_id not in pos_order_lines_dict:
                    pos_order_lines_dict[order_id] = []
                pos_order_lines_dict[order_id].append(line)

            pos_payments_dict = {}
            for payment in pos_payments:
                order_id = payment['pos_order_id'][0]
                if order_id not in pos_payments_dict:
                    pos_payments_dict[order_id] = []
                pos_payments_dict[order_id].append(payment)

            # Pre-fetch existing pos orders in target
            existing_pos_order_invoice_dict = {}
            for record in transaksi_posorder_invoice:
                existing_pos_order_invoice = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                        self.target_client.uid, self.target_client.password,
                                                                        'pos.order', 'search_read',
                                                                        [[['vit_trxid', '=', record.get('name')], ['vit_id', '=', record.get('id')]]],
                                                                        {'fields': ['id'], 'limit': 1})
                if existing_pos_order_invoice:
                    existing_pos_order_invoice_dict[record['id']] = existing_pos_order_invoice[0]['id']

            product_ids = [line['product_id'][0] for line in pos_order_lines if line.get('product_id')]
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'product.product', 'search_read',
                                                        [[['id', 'in', product_ids]]],
                                                        {'fields': ['id', 'default_code', 'name', 'detailed_type']})
            # Produk biasa dicocokkan lewat default_code, produk service lewat nama (sama dengan
            # transfer_pos_order_invoice_ss_to_mc). Produk tanpa padanan di MC -> order tidak dibuat.
            product_source_dict = {}
            regular_codes, service_names = set(), set()
            for product in product_source:
                if product.get('detailed_type') == 'service':
                    product_source_dict[product['id']] = product.get('name') or False
                    if product.get('name'):
                        service_names.add(product['name'])
                else:
                    product_source_dict[product['id']] = product.get('default_code') or False
                    if product.get('default_code'):
                        regular_codes.add(product['default_code'])

            product_target_dict = {}
            if regular_codes:
                for prod in self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                         self.target_client.uid, self.target_client.password,
                                                         'product.product', 'search_read',
                                                         [[['default_code', 'in', list(regular_codes)]]],
                                                         {'fields': ['id', 'default_code']}):
                    product_target_dict[prod['default_code']] = prod['id']
            if service_names:
                for prod in self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                         self.target_client.uid, self.target_client.password,
                                                         'product.product', 'search_read',
                                                         [[['name', 'in', list(service_names)], ['detailed_type', '=', 'service']]],
                                                         {'fields': ['id', 'name']}):
                    product_target_dict[prod['name']] = prod['id']

            tax_ids = [tax_id for product in pos_order_lines for tax_id in product.get('tax_ids', [])]
            source_taxes = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'account.tax', 'search_read',
                                                        [[['id', 'in', tax_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            source_taxes_dict = {tax['id']: tax['id_mc'] for tax in source_taxes}

            # Pre-fetch payment methods
            payment_method_ids = [payment['payment_method_id'][0] for payment in pos_payments if payment.get('payment_method_id')]
            payment_method_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'pos.payment.method', 'search_read',
                                                                [[['id', 'in', payment_method_ids]]],
                                                                {'fields': ['id', 'id_mc', 'name'], 'context': {'active_test': False}})
            payment_method_source_dict = {payment['id']: payment['id_mc'] for payment in payment_method_source}
            pos_order_ids = []
            # Function to process each record

            def process_record(record):
                if record['id'] in existing_pos_order_invoice_dict:
                    print(f"Pos order {record['id']} already exists in target system. Skipping.")
                    return

                pos_order_invoice_lines = pos_order_lines_dict.get(record['id'], [])
                pos_order_invoice_line_ids = []
                pos_order_payment_ids = []
                missing_products = []

                # Check if all products exist in the target database
                for line in pos_order_invoice_lines:
                    source_product_code = product_source_dict.get(line.get('product_id')[0])
                    target_product_id = product_target_dict.get(source_product_code)

                    if not target_product_id:
                        missing_products.append(source_product_code or line.get('product_id')[1])
                        continue


                    tax_ids_mc = [source_taxes_dict.get(tax_id) for tax_id in line.get('tax_ids', []) if tax_id in source_taxes_dict]
                    pos_order_line_data = {
                        'product_id': int(target_product_id),
                        'name': line.get('full_product_name'),
                        'discount': line.get('discount'),
                        'full_product_name': line.get('full_product_name'),
                        'qty': line.get('qty'),
                        'price_unit': line.get('price_unit'),
                        'price_subtotal': line.get('price_subtotal'),
                        'price_subtotal_incl': line.get('price_subtotal_incl'),
                        'tax_ids': [(6, 0, tax_ids_mc)],
                        'customer_note': line.get('customer_note') or False,
                    }
                    pos_order_invoice_line_ids.append((0, 0, pos_order_line_data))

                    # print(pos_order_invoice_line_ids)


                # Satu produk saja tidak ada di MC -> seluruh order tidak dibuat (dicek setelah semua line).
                if missing_products:
                    missing_products_str = ", ".join(map(str, missing_products))
                    message = f"Terdapat produk tidak ditemukan di MC, order tidak dibuat: {missing_products_str}"
                    print(message)
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Invoice', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Invoice', message, write_date)
                    return

                # # # Fetch and process payments
                pos_order_payments = pos_payments_dict.get(record['id'], [])
                amount_paid = 0
                for payment in pos_order_payments:
                    amount_paid += payment.get('amount')
                    payment_method_id = payment_method_source_dict.get(payment.get('payment_method_id')[0] if isinstance(payment.get('payment_method_id'), list) else payment.get('payment_method_id'))
                    pos_order_payment_data = {
                        'amount': payment.get('amount'),
                        'payment_date': payment.get('payment_date'),
                        'payment_method_id': int(payment_method_id),
                        'vit_voucher_note': payment.get('vit_voucher_note') or False,
                    }
                    pos_order_payment_ids.append((0, 0, pos_order_payment_data))

                if not pos_order_payment_ids:
                    print(f"Tidak ada pembayaran untuk transaksi dengan ID {record.get('id')}. Tidak membuat dokumen.")
                    message_payment = f"Transaksi tidak memiliki metode pembayaran: {record.get('name')}."
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Invoice', message_payment, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Invoice', message_payment, write_date)
                    return

                partner_id = partners_source_dict.get(record.get('partner_id')[0] if isinstance(record.get('partner_id'), list) else record.get('partner_id'))
                session_id = sessions_source_dict.get(record.get('session_id')[0] if isinstance(record.get('session_id'), list) else record.get('session_id'))
                employee_id = employees_source_dict.get(record.get('employee_id')[0] if isinstance(record.get('employee_id'), list) else record.get('employee_id'))
                pricelist_id = pricelist_source_dict.get(record.get('pricelist_id')[0] if isinstance(record.get('pricelist_id'), list) else record.get('pricelist_id'), [])

                print(partner_id, session_id, employee_id, pricelist_id)

                pos_order_data = {
                    'name': record.get('name'),
                    'pos_reference': record.get('pos_reference'),
                    # 'pricelist_id': int(pricelist_id) if pricelist_id is not [] else [],  # Set to None if pricelist_id is None
                    'vit_trxid': record.get('name'),
                    'vit_id': record.get('id'),
                    'partner_id': int(partner_id),
                    'session_id': int(session_id),
                    'employee_id': int(employee_id),
                    'date_order': record.get('date_order', False),
                    'amount_tax': record.get('amount_tax'),
                    'amount_total': amount_paid,
                    'amount_paid': amount_paid,
                    'amount_return': record.get('amount_return'),
                    'tracking_number': record.get('tracking_number'),
                    'margin': record.get('margin'),
                    'state': 'paid',
                    'is_integrated': True,
                    'lines': pos_order_invoice_line_ids,
                    'payment_ids': pos_order_payment_ids,
                }

                print(pos_order_data)

                try:
                    start_time = time.time()
                    new_pos_order_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'pos.order', 'create',
                                                                    [pos_order_data])

                    print(f"Pos Order baru telah dibuat dengan ID: {new_pos_order_id}")

                    self.source_client.call_odoo(
                        'object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'pos.order', 'write',
                        [[record['id']], {'is_integrated': True, 'id_mc': new_pos_order_id}],
                    )

                    end_time = time.time()
                    duration = end_time - start_time

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Invoice', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Invoice', write_date)
                except Exception as e:
                    message_exception = f"Terjadi kesalahan saat membuat invoice: {e}"
                    self.set_log_mc.create_log_note_failed(record, 'Invoice', message_exception, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Invoice', message_exception, write_date)

            # Use ThreadPoolExecutor to process records in parallel
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_record, record) for record in transaksi_posorder_invoice]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"Error during processing: {e}")

    def transfer_pos_order_invoice_session_closed(self, model_name, fields, description, date_from, date_to):
        try:
            # Fetching the data
            transaksi_posorder_invoice = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                    self.source_client.uid, self.source_client.password,
                                                                    model_name, 'search_read',
                                                                    [[['state', '=', 'invoiced'], ['is_integrated', '=', False], ['create_date', '>=', date_from], ['create_date', '<=', date_to]]],
                                                                    {'fields': fields})

            if not transaksi_posorder_invoice:
                print("Semua transaksi telah diproses.")
                return

            # Pre-fetch all necessary data
            partner_ids = [record.get('partner_id')[0] if isinstance(record.get('partner_id'), list) else record.get('partner_id') for record in transaksi_posorder_invoice]
            session_ids = [record.get('session_id')[0] if isinstance(record.get('session_id'), list) else record.get('session_id') for record in transaksi_posorder_invoice]
            employee_ids = [record.get('employee_id')[0] if isinstance(record.get('employee_id'), list) else record.get('employee_id') for record in transaksi_posorder_invoice]
            pricelist_id = [record.get('pricelist_id')[0] if isinstance(record.get('pricelist_id'), list) else record.get('pricelist_id') for record in transaksi_posorder_invoice]

            # Fetch partners
            partners_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'res.partner', 'search_read',
                                                        [[['id', 'in', partner_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            partners_source_dict = {partner['id']: partner['id_mc'] for partner in partners_source}

            # Fetch sessions
            sessions_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.session', 'search_read',
                                                        [[['id', 'in', session_ids], ['state', '=', 'opened']]],
                                                        {'fields': ['id', 'id_mc']})
            sessions_source_dict = {session['id']: session['id_mc'] for session in sessions_source}

            # Fetch employees
            employees_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'hr.employee', 'search_read',
                                                            [[['id', 'in', employee_ids]]],
                                                            {'fields': ['id', 'id_mc']})
            employees_source_dict = {employee['id']: employee['id_mc'] for employee in employees_source}

            # Fetch pricelist
            pricelist_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.pricelist', 'search_read',
                                                            [[['id', 'in', pricelist_id]]],
                                                            {'fields': ['id', 'id_mc']})
            pricelist_source_dict = {pricelist['id']: pricelist['id_mc'] for pricelist in pricelist_source}

            # Pre-fetch all pos.order.line and pos.payment data
            order_ids = [record['id'] for record in transaksi_posorder_invoice]
            pos_order_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.order.line', 'search_read',
                                                        [[['order_id', 'in', order_ids]]],
                                                        {'fields': ['order_id', 'product_id', 'full_product_name', 'qty', 'price_unit', 'tax_ids_after_fiscal_position', 'tax_ids', 'discount', 'price_subtotal', 'price_subtotal_incl', 'customer_note']})
            pos_payments = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.payment', 'search_read',
                                                        [[['pos_order_id', 'in', order_ids]]],
                                                        {'fields': ['pos_order_id', 'amount', 'payment_date', 'payment_method_id'] + self._optional_source_fields('pos.payment', ['vit_voucher_note'])})

            # Create dictionaries for quick lookup
            pos_order_lines_dict = {}
            for line in pos_order_lines:
                order_id = line['order_id'][0]
                if order_id not in pos_order_lines_dict:
                    pos_order_lines_dict[order_id] = []
                pos_order_lines_dict[order_id].append(line)

            pos_payments_dict = {}
            for payment in pos_payments:
                order_id = payment['pos_order_id'][0]
                if order_id not in pos_payments_dict:
                    pos_payments_dict[order_id] = []
                pos_payments_dict[order_id].append(payment)

            # Pre-fetch existing pos orders in target
            existing_pos_order_invoice_dict = {}
            for record in transaksi_posorder_invoice:
                existing_pos_order_invoice = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                        self.target_client.uid, self.target_client.password,
                                                                        'pos.order', 'search_read',
                                                                        [[['vit_trxid', '=', record.get('name')], ['vit_id', '=', record.get('id')]]],
                                                                        {'fields': ['id'], 'limit': 1})
                if existing_pos_order_invoice:
                    existing_pos_order_invoice_dict[record['id']] = existing_pos_order_invoice[0]['id']

            product_ids = [line['product_id'][0] for line in pos_order_lines if line.get('product_id')]
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'product.product', 'search_read',
                                                        [[['id', 'in', product_ids]]],
                                                        {'fields': ['id', 'default_code', 'name', 'detailed_type']})
            # Produk biasa dicocokkan lewat default_code, produk service lewat nama (sama dengan
            # transfer_pos_order_invoice_ss_to_mc). Produk tanpa padanan di MC -> order tidak dibuat.
            product_source_dict = {}
            regular_codes, service_names = set(), set()
            for product in product_source:
                if product.get('detailed_type') == 'service':
                    product_source_dict[product['id']] = product.get('name') or False
                    if product.get('name'):
                        service_names.add(product['name'])
                else:
                    product_source_dict[product['id']] = product.get('default_code') or False
                    if product.get('default_code'):
                        regular_codes.add(product['default_code'])

            product_target_dict = {}
            if regular_codes:
                for prod in self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                         self.target_client.uid, self.target_client.password,
                                                         'product.product', 'search_read',
                                                         [[['default_code', 'in', list(regular_codes)]]],
                                                         {'fields': ['id', 'default_code']}):
                    product_target_dict[prod['default_code']] = prod['id']
            if service_names:
                for prod in self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                         self.target_client.uid, self.target_client.password,
                                                         'product.product', 'search_read',
                                                         [[['name', 'in', list(service_names)], ['detailed_type', '=', 'service']]],
                                                         {'fields': ['id', 'name']}):
                    product_target_dict[prod['name']] = prod['id']

            tax_ids = [tax_id for product in pos_order_lines for tax_id in product.get('tax_ids', [])]
            source_taxes = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'account.tax', 'search_read',
                                                        [[['id', 'in', tax_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            source_taxes_dict = {tax['id']: tax['id_mc'] for tax in source_taxes}

            # Pre-fetch payment methods
            payment_method_ids = [payment['payment_method_id'][0] for payment in pos_payments if payment.get('payment_method_id')]
            payment_method_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'pos.payment.method', 'search_read',
                                                                [[['id', 'in', payment_method_ids]]],
                                                                {'fields': ['id', 'id_mc', 'name'], 'context': {'active_test': False}})
            payment_method_source_dict = {payment['id']: payment['id_mc'] for payment in payment_method_source}
            pos_order_ids = []
            # Function to process each record

            def process_record(record):
                if record['id'] in existing_pos_order_invoice_dict:
                    print(f"Pos order {record['id']} already exists in target system. Skipping.")
                    return

                pos_order_invoice_lines = pos_order_lines_dict.get(record['id'], [])
                pos_order_invoice_line_ids = []
                pos_order_payment_ids = []
                missing_products = []

                # Check if all products exist in the target database
                for line in pos_order_invoice_lines:
                    source_product_code = product_source_dict.get(line.get('product_id')[0])
                    target_product_id = product_target_dict.get(source_product_code)

                    if not target_product_id:
                        missing_products.append(source_product_code or line.get('product_id')[1])
                        continue


                    tax_ids_mc = [source_taxes_dict.get(tax_id) for tax_id in line.get('tax_ids', []) if tax_id in source_taxes_dict]
                    pos_order_line_data = {
                        'product_id': int(target_product_id),
                        'name': line.get('full_product_name'),
                        'discount': line.get('discount'),
                        'full_product_name': line.get('full_product_name'),
                        'qty': line.get('qty'),
                        'price_unit': line.get('price_unit'),
                        'price_subtotal': line.get('price_subtotal'),
                        'price_subtotal_incl': line.get('price_subtotal_incl'),
                        'tax_ids': [(6, 0, tax_ids_mc)],
                        'customer_note': line.get('customer_note') or False,
                    }
                    pos_order_invoice_line_ids.append((0, 0, pos_order_line_data))

                    # print(pos_order_invoice_line_ids)


                # Satu produk saja tidak ada di MC -> seluruh order tidak dibuat (dicek setelah semua line).
                if missing_products:
                    missing_products_str = ", ".join(map(str, missing_products))
                    message = f"Terdapat produk tidak ditemukan di MC, order tidak dibuat: {missing_products_str}"
                    print(message)
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Invoice', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Invoice', message, write_date)
                    return

                # # # Fetch and process payments
                pos_order_payments = pos_payments_dict.get(record['id'], [])
                amount_paid = 0
                for payment in pos_order_payments:
                    amount_paid += payment.get('amount')
                    payment_method_id = payment_method_source_dict.get(payment.get('payment_method_id')[0] if isinstance(payment.get('payment_method_id'), list) else payment.get('payment_method_id'))
                    pos_order_payment_data = {
                        'amount': payment.get('amount'),
                        'payment_date': payment.get('payment_date'),
                        'payment_method_id': int(payment_method_id),
                        'vit_voucher_note': payment.get('vit_voucher_note') or False,
                    }
                    pos_order_payment_ids.append((0, 0, pos_order_payment_data))

                if not pos_order_payment_ids:
                    print(f"Tidak ada pembayaran untuk transaksi dengan ID {record.get('id')}. Tidak membuat dokumen.")
                    message_payment = f"Transaksi tidak memiliki metode pembayaran: {record.get('name')}."
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Invoice', message_payment, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Invoice', message_payment, write_date)
                    return

                partner_id = partners_source_dict.get(record.get('partner_id')[0] if isinstance(record.get('partner_id'), list) else record.get('partner_id'))
                session_id = sessions_source_dict.get(record.get('session_id')[0] if isinstance(record.get('session_id'), list) else record.get('session_id'))
                employee_id = employees_source_dict.get(record.get('employee_id')[0] if isinstance(record.get('employee_id'), list) else record.get('employee_id'))
                pricelist_id = pricelist_source_dict.get(record.get('pricelist_id')[0] if isinstance(record.get('pricelist_id'), list) else record.get('pricelist_id'), [])

                print(partner_id, session_id, employee_id, pricelist_id)

                pos_order_data = {
                    'name': record.get('name'),
                    'pos_reference': record.get('pos_reference'),
                    # 'pricelist_id': int(pricelist_id) if pricelist_id is not [] else [],  # Set to None if pricelist_id is None
                    'vit_trxid': record.get('name'),
                    'vit_id': record.get('id'),
                    'partner_id': int(partner_id),
                    'session_id': int(session_id),
                    'employee_id': int(employee_id),
                    'date_order': record.get('date_order', False),
                    'amount_tax': record.get('amount_tax'),
                    'amount_total': amount_paid,
                    'amount_paid': amount_paid,
                    'amount_return': record.get('amount_return'),
                    'tracking_number': record.get('tracking_number'),
                    'margin': record.get('margin'),
                    'state': 'paid',
                    'is_integrated': True,
                    'lines': pos_order_invoice_line_ids,
                    'payment_ids': pos_order_payment_ids,
                }

                print(pos_order_data)

                try:
                    start_time = time.time()
                    new_pos_order_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'pos.order', 'create',
                                                                    [pos_order_data])

                    print(f"Pos Order baru telah dibuat dengan ID: {new_pos_order_id}")

                    self.source_client.call_odoo(
                        'object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'pos.order', 'write',
                        [[record['id']], {'is_integrated': True, 'id_mc': new_pos_order_id}],
                    )

                    end_time = time.time()
                    duration = end_time - start_time

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Invoice', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Invoice', write_date)
                except Exception as e:
                    message_exception = f"Terjadi kesalahan saat membuat invoice: {e}"
                    self.set_log_mc.create_log_note_failed(record, 'Invoice', message_exception, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Invoice', message_exception, write_date)

            # Use ThreadPoolExecutor to process records in parallel
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_record, record) for record in transaksi_posorder_invoice]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"Error during processing: {e}")

    def transfer_pos_order_session(self, model_name, fields, description, date_from, date_to):
        try:
            # Ambil data dari sumber dengan offset dan limit
            transaksi_posorder_session = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                    self.source_client.uid, self.source_client.password,
                                                                    model_name, 'search_read',
                                                                    [['|',
                                                                      ['state', '=', 'opened'],
                                                                      '&', ['state', '=', 'closed'], ['id_mc', '=', False]]],
                                                                    {'fields': fields})

            if not transaksi_posorder_session:
                print("Semua transaksi telah diproses.")
                return

            # Pre-fetch all necessary data
            config_ids = [record.get('config_id')[0] if isinstance(record.get('config_id'), list) else record.get('config_id') for record in transaksi_posorder_session]
            user_ids = [record.get('user_id')[0] if isinstance(record.get('user_id'), list) else record.get('user_id') for record in transaksi_posorder_session]

            # Fetch pos.config
            config_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.config', 'search_read',
                                                        [[['id', 'in', config_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            config_source_dict = {config['id']: config['id_mc'] for config in config_source}

            # Fetch res.users
            user_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'res.users', 'search_read',
                                                        [[['id', 'in', user_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            user_source_dict = {user['id']: user['id_mc'] for user in user_source}

            # Opened By (user_id) session MC = user MC sesuai id_mc user kasir di store.
            # Dulu selalu diisi admin (id 2). Kalau id_mc kosong / user-nya tidak ada di MC,
            # tetap pakai admin supaya session tetap terbentuk.
            def to_int(value):
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return None
            mc_user_candidates = list({v for v in (to_int(x) for x in user_source_dict.values()) if v})
            mc_existing_user_ids = set()
            if mc_user_candidates:
                mc_existing_user_ids = {u['id'] for u in self.target_client.call_odoo(
                    'object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password,
                    'res.users', 'search_read', [[['id', 'in', mc_user_candidates]]],
                    {'fields': ['id'], 'context': {'active_test': False}})}

            def mc_user_of(record):
                store_user = record.get('user_id')
                store_user = store_user[0] if isinstance(store_user, list) else store_user
                mc_user = to_int(user_source_dict.get(store_user))
                return mc_user if mc_user in mc_existing_user_ids else None

            # Pre-fetch existing pos sessions in target
            existing_pos_order_session_dict = {}
            for record in transaksi_posorder_session:
                existing_pos_order_session = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                        self.target_client.uid, self.target_client.password,
                                                                        'pos.session', 'search_read',
                                                                        [[['name_session_pos', '=', record.get('name')]]],
                                                                        {'fields': ['id', 'user_id'], 'limit': 1})
                if existing_pos_order_session:
                    existing_pos_order_session_dict[record['id']] = existing_pos_order_session[0]

            def process_record(record):
                if record['id'] in existing_pos_order_session_dict:
                    # Session sudah ada di MC: betulkan Opened By kalau belum sesuai kasir store
                    existing = existing_pos_order_session_dict[record['id']]
                    mc_user = mc_user_of(record)
                    current = existing.get('user_id')
                    current = current[0] if isinstance(current, list) else current
                    if mc_user and current != mc_user:
                        try:
                            self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                         self.target_client.uid, self.target_client.password,
                                                         'pos.session', 'write',
                                                         [[existing['id']], {'user_id': mc_user}])
                            print(f"Opened By session {record.get('name')} di MC diubah ke user ID {mc_user}")
                        except Exception as e:
                            print(f"Gagal mengubah Opened By session {record.get('name')}: {e}")
                    return

                config_id = config_source_dict.get(record.get('config_id')[0] if isinstance(record.get('config_id'), list) else record.get('config_id'))
                user_id = user_source_dict.get(record.get('user_id')[0] if isinstance(record.get('user_id'), list) else record.get('user_id'))

                if config_id is None or user_id is None:
                    message_exception = (f"Data tidak lengkap untuk sesi {record.get('name')} (ID {record.get('id')}): "
                                         f"config id_mc={config_id}, user id_mc={user_id}. Tidak membuat dokumen.")
                    print(message_exception)
                    try:
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'POS Session', message_exception, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'POS Session', message_exception, write_date)
                    except Exception as log_err:
                        print(f"Gagal menulis log note [POS Session]: {log_err}")
                    return

                pos_session_data = {
                    'name_session_pos': record.get('name'),
                    'config_id': int(config_id),
                    'user_id': mc_user_of(record) or 2,
                    'start_at': record.get('start_at'),
                    'stop_at': record.get('stop_at'),
                    # Selalu dibuat 'opened' walau di store sudah closed: order yang masuk ke session
                    # terbuka otomatis dibuatkan delivery order oleh Odoo. Status closed ditulis oleh
                    # update_session_status setelah order di-sync (akhir transfer_pos_order_invoice).
                    'state': 'opened',
                }

                try:
                    start_time = time.time()
                    # onboarding_creation: lewati constraint 1 session terbuka per PoS Config, karena session
                    # lama di MC baru di-close setelah order-nya masuk.
                    new_session_pos_order_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'pos.session', 'create',
                                                                            [pos_session_data],
                                                                            {'context': {'onboarding_creation': True}})
                    print(f"Pos Order Session baru telah dibuat dengan ID: {new_session_pos_order_id}")

                    self.source_client.call_odoo(
                        'object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'pos.session', 'write',
                        [[record['id']], {'id_mc': new_session_pos_order_id}],
                    )

                    end_time = time.time()
                    duration = end_time - start_time

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'POS Session', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'POS Session', write_date)

                except Exception as e:
                    message_exception = f"Terjadi kesalahan saat membuat pos session baru: {e}"
                    try:
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'POS Session', message_exception, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'POS Session', message_exception, write_date)
                    except Exception as log_err:
                        print(f"Gagal menulis log note [POS Session]: {log_err}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_record, record) for record in transaksi_posorder_session]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"Terjadi kesalahan saat memproses batch: {e}")
            return

    def transfer_warehouse_master(self, model_name, fields, description, date_from, date_to):
        # Ambil data dari sumber
        transaksi_warehouse = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        model_name, 'search_read',
                                                        [[]],
                                                        {'fields': fields})

        # print(transaksi_warehouse)

        if not transaksi_warehouse:
            print("Tidak ada master yang ditemukan untuk ditransfer.")
            return

        location_transit_ids = [record.get('location_transit')[0] if isinstance(record.get('location_transit'), list) else record.get('location_transit') for record in transaksi_warehouse]
        # print(location_ids)

        location_transit = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        'stock.location', 'search_read',
                                                        [[['id', 'in', location_transit_ids]]],
                                                        {'fields': ['id', 'complete_name']})

        location_transit_name_dict = {record['id']: record['complete_name'] for record in location_transit}
        location_transit_id_dict = {record['id']: record['id'] for record in location_transit}

        lot_stock_ids = [record.get('lot_stock_id')[0] if isinstance(record.get('lot_stock_id'), list) else record.get('lot_stock_id') for record in transaksi_warehouse]
        lot_stock_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        'stock.location', 'search_read',
                                                        [[['id', 'in', lot_stock_ids]]],
                                                        {'fields': ['id', 'complete_name']})

        lot_stock_source_dict = {record['id']: record['complete_name'] for record in lot_stock_source}
        lot_stock_id_dict = {record['id']: record['id'] for record in lot_stock_source}

        def m2o_id(value):
            return value[0] if isinstance(value, list) else value

        # # Kirim data ke target
        for record in transaksi_warehouse:
            warehouse_name = record.get('name', False)
            transit_key = m2o_id(record.get('location_transit'))
            stock_key = m2o_id(record.get('lot_stock_id'))

            warehouse_data = {
                'warehouse_name': warehouse_name,
                'warehouse_code': str(lot_stock_source_dict.get(stock_key, False)),
                'warehouse_transit': str(location_transit_name_dict.get(transit_key, False)),
                'id_mc_location': str(lot_stock_id_dict.get(stock_key, False)),
                'id_mc_transit': str(location_transit_id_dict.get(transit_key, False)),
                # 'warehouse_company': [(6, 0, [1])]  # Many2many relation expects a list of IDs
            }

            write_date = None
            try:
                start_time = time.time()
                existing_master_warehouse = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                         self.source_client.uid, self.source_client.password,
                                                                         'master.warehouse', 'search_read',
                                                                         [[['warehouse_name', '=', warehouse_name]]],
                                                                         {'fields': list(warehouse_data), 'limit': 1})
                if existing_master_warehouse:
                    # Sudah ada -> update kalau data MC berubah (mis. Transit Location diganti)
                    existing = existing_master_warehouse[0]
                    changed = {k: v for k, v in warehouse_data.items() if str(existing.get(k)) != v}
                    if not changed:
                        continue
                    self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                 self.source_client.uid, self.source_client.password,
                                                 'master.warehouse', 'write',
                                                 [[existing['id']], changed])
                    print(f"Warehouse {warehouse_name} diupdate: {changed}")
                else:
                    existing_warehouse = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                      self.source_client.uid, self.source_client.password,
                                                                      'stock.warehouse', 'search_read',
                                                                      [[['name', '=', warehouse_name]]],
                                                                      {'fields': ['id'], 'limit': 1})
                    if existing_warehouse:
                        print(f"Warehouse dengan nama {warehouse_name} adalah warehouse milik Store, dilewati.")
                        continue

                    new_master_warehouse = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                        self.source_client.uid, self.source_client.password,
                                                                        'master.warehouse', 'create',
                                                                        [warehouse_data])
                    print(f"Warehouse baru telah dibuat dengan ID: {new_master_warehouse}")

                end_time = time.time()
                duration = end_time - start_time

                write_date = self.get_write_date(model_name, record['id'])
                self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Warehouse UDT', write_date)
                self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Warehouse UDT', write_date)
            except Exception as e:
                message_exception = f"An error occurred while creating/updating warehouse: {e}"
                self.set_log_mc.create_log_note_failed(record, 'Warehouse UDT', message_exception, write_date)
                self.set_log_ss.create_log_note_failed(record, 'Warehouse UDT', message_exception, write_date)

    def transfer_TSOUT_NEW(self, model_name, fields, description, date_from, date_to):
        def log_failed(record, message):
            """Catat error TS Out/TS In ke Log Note (Store & MC). Tidak pernah melempar error."""
            record = record or {'name': 'TS Out/TS In'}
            print(f"[TS Out/TS In] {record.get('name')}: {message}")
            write_date = None
            try:
                if record.get('id'):
                    write_date = self.get_write_date(model_name, record['id'])
            except Exception:
                pass
            for logger in (self.set_log_mc, self.set_log_ss):
                try:
                    logger.create_log_note_failed(record, 'TS Out/TS In', str(message), write_date)
                except Exception as log_err:
                    print(f"Gagal menulis log note TS Out/TS In: {log_err}")

        def error_text(err):
            """Ambil pesan singkat dari error RPC Odoo (bukan seluruh traceback)."""
            try:
                data = err.args[0]
                if isinstance(data, dict):
                    return (data.get('data') or {}).get('message') or data.get('message') or str(err)
            except Exception:
                pass
            return str(err)

        try:
            # Ambil data dari sumber
            Ts_Out_data_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            model_name, 'search_read',
                                                            [[['picking_type_id.name', '=', 'TS Out'], ['is_integrated', '=', False], ['state', '=', 'done'], ['create_date', '>=', date_from], ['create_date', '<=', date_to]]],
                                                            {'fields': fields})

            if not Ts_Out_data_source:
                print("Semua transaksi telah diproses.")
                return

            target_location_ids = [record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location') for record in Ts_Out_data_source]
            location_ids = [record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id') for record in Ts_Out_data_source]
            picking_type_ids = [record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id') for record in Ts_Out_data_source]

            target_location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'master.warehouse', 'search_read',
                                                                [[['id', 'in', target_location_ids]]],
                                                                {'fields': ['id', 'id_mc_location', 'id_mc_transit', 'warehouse_name', 'warehouse_code', 'warehouse_transit']})
            target_location_source_dict = {target['id']: target['id_mc_location'] for target in target_location_source}
            transit_location_id_dict = {target['id']: target['id_mc_transit'] for target in target_location_source}
            target_location_name_dict = {target['id']: target['warehouse_name'] for target in target_location_source}

            location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'stock.location', 'search_read',
                                                        [[['id', 'in', location_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            location_source_dict = {location['id']: location['id_mc'] for location in location_source}

            picking_type_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'stock.picking.type', 'search_read',
                                                            [[['id', 'in', picking_type_ids]]],
                                                            {'fields': ['id', 'id_mc']})
            picking_type_source_dict = {type['id']: type['id_mc'] for type in picking_type_source}

            picking_ids = [record['id'] for record in Ts_Out_data_source]

            # Transfer Type: Store vit_ts_transfer_type_id (vit.ts.transfer.type) -> MC
            # vit_transfer_type_id (transfer.type), dicocokkan lewat nama. Jenis yang belum ada di MC
            # dibuat (kebalikan dari sync MC -> Store yang juga membuat jenis yang belum ada di Store).
            transfer_type_by_picking = {}
            try:
                store_type_field = self.source_client.call_odoo(
                    'object', 'execute_kw', self.source_client.db,
                    self.source_client.uid, self.source_client.password,
                    'stock.picking', 'fields_get', [['vit_ts_transfer_type_id']], {'attributes': ['type']})
                if 'vit_ts_transfer_type_id' in store_type_field:
                    type_rows = self.source_client.call_odoo(
                        'object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'stock.picking', 'read', [picking_ids, ['vit_ts_transfer_type_id']])
                    store_type_name = {r['id']: r['vit_ts_transfer_type_id'][1] for r in type_rows
                                       if isinstance(r.get('vit_ts_transfer_type_id'), list)}
                    type_names = sorted(set(store_type_name.values()))
                    mc_type_map = {}
                    if type_names:
                        for tp in self.target_client.call_odoo(
                                'object', 'execute_kw', self.target_client.db,
                                self.target_client.uid, self.target_client.password,
                                'transfer.type', 'search_read',
                                [[['name', 'in', type_names], ['active', 'in', [True, False]]]],
                                {'fields': ['id', 'name']}):
                            mc_type_map[tp['name']] = tp['id']
                        for name in type_names:
                            if name in mc_type_map:
                                continue
                            try:
                                mc_type_map[name] = self.target_client.call_odoo(
                                    'object', 'execute_kw', self.target_client.db,
                                    self.target_client.uid, self.target_client.password,
                                    'transfer.type', 'create', [{'name': name}])
                            except Exception as e:
                                print(f"Gagal membuat Transfer Type '{name}' di MC: {error_text(e)}")
                    transfer_type_by_picking = {pid: mc_type_map[name] for pid, name in store_type_name.items()
                                                if name in mc_type_map}
            except Exception as e:
                print(f"Gagal mengambil Transfer Type TS Out dari Store: {error_text(e)}")

            tsout_transfer_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                        self.source_client.uid, self.source_client.password,
                                                                        'stock.move', 'search_read',
                                                                        [[['picking_id', 'in', picking_ids]]],
                                                                        {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

            existing_ts_out_invoice_dict = {}
            for record in Ts_Out_data_source:
                location_id_value = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                existing_ts_out = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                            self.target_client.uid, self.target_client.password,
                                                            'stock.picking', 'search_read',
                                                            [[['vit_trxid', '=', record.get('name')], ['location_id', '=', location_id_value]]],
                                                            {'fields': ['id'], 'limit': 1})
                if existing_ts_out:
                    existing_ts_out_invoice_dict[record['id']] = existing_ts_out[0]['id']

            tsout_transfer_inventory_lines_dict = {}
            for line in tsout_transfer_inventory_lines:
                if 'picking_id' in line:
                    picking_id = line['picking_id'][0]
                    if picking_id not in tsout_transfer_inventory_lines_dict:
                        tsout_transfer_inventory_lines_dict[picking_id] = []
                    tsout_transfer_inventory_lines_dict[picking_id].append(line)

            product_ids = [line['product_id'][0] for line in tsout_transfer_inventory_lines if line.get('product_id')]
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.product', 'search_read',
                                                            [[['id', 'in', product_ids]]],
                                                            {'fields': ['id', 'product_tmpl_id', 'default_code']})

            # Step 2: Create a dictionary to map product_id to default_code
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Step 3: Create a mapping from default_code to product_tmpl_id
            default_code_to_product_tmpl_id = {product['default_code']: product['product_tmpl_id'] for product in product_source if 'default_code' in product}

            # Step 4: Fetch product.template data from target_client using default_code
            product_template_target_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'product.product', 'search_read',
                                                                            [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                                                                            {'fields': ['id', 'default_code']})

            # Step 5: Create a mapping from default_code to id in target_client
            default_code_to_target_id = {template['default_code']: template['id'] for template in product_template_target_source}

            def process_record(record):
                step = 'menyiapkan data'
                try:
                    if record['id'] in existing_ts_out_invoice_dict:
                        return

                    tsout_transfer_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                                self.source_client.uid, self.source_client.password,
                                                                                'stock.move', 'search_read',
                                                                                [[['picking_id', '=', record['id']]]],
                                                                                {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

                    location_id = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                    target_location = target_location_source_dict.get(record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location'))
                    target_location_name = target_location_name_dict.get(record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location'))
                    picking_type_id = picking_type_source_dict.get(record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id'))
                    transit_location_id = transit_location_id_dict.get(record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location'))

                    if not location_id or not target_location or not picking_type_id or not transit_location_id:
                        kurang = [label for label, value in (
                            ('Source Location', location_id),
                            ('Target Location', target_location),
                            ('Operation Type', picking_type_id),
                            ('Transit Location', transit_location_id),
                        ) if not value]
                        log_failed(record, f"Data belum ada di MC (cek id_mc / master): {', '.join(kurang)}")
                        return

                    missing_products = []
                    tsout_transfer_inventory_line_ids = []
                    tsin_transfer_inventory_line_ids = []
                    should_skip_create = False
                    for line in tsout_transfer_inventory_lines:
                        source_product_code = product_source_dict.get(line.get('product_id')[0])

                        # Step 7: Get the target product ID using the default_code mapping
                        target_product_template_id = default_code_to_target_id.get(source_product_code)

                        if not target_product_template_id:
                            missing_products.append(source_product_code)
                            should_skip_create = True
                            continue

                        tsout_transfer_inventory_line_data = {
                            'product_id': int(target_product_template_id),
                            'product_uom_qty': line.get('product_uom_qty'),
                            'name': line.get('name'),
                            'quantity': line.get('quantity'),
                            'location_dest_id': int(transit_location_id),
                            'location_id': int(location_id),
                        }
                        tsout_transfer_inventory_line_ids.append((0, 0, tsout_transfer_inventory_line_data))

                        tsin_transfer_inventory_line_data = {
                            'product_id': int(target_product_template_id),
                            'product_uom_qty': line.get('product_uom_qty'),
                            'name': line.get('name'),
                            'quantity': line.get('quantity'),
                            'location_dest_id': int(target_location),
                            'location_id': int(transit_location_id),
                        }
                        tsin_transfer_inventory_line_ids.append((0, 0, tsin_transfer_inventory_line_data))

                    if should_skip_create:
                        missing_products_str = ", ".join(missing_products)
                        message = f"Terdapat produk tidak aktif dalam TS Out/TS In: {missing_products_str}"
                        print(message)
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'TS Out/TS In', message, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'TS Out/TS In', message, write_date)
                        return

                    tsout_transfer_data = {
                        'scheduled_date': record.get('scheduled_date', False),
                        'date_done': record.get('date_done', False),
                        'location_id': int(location_id),
                        'location_dest_id': int(transit_location_id),
                        'target_location': target_location_name,
                        'picking_type_id': int(picking_type_id),
                        'origin': record.get('origin', False),
                        # 'is_integrated': True,
                        'vit_trxid': record.get('name', False),
                        # nomor TS Out di MC harus sama dengan Store; note ikut dibawa
                        'name': record.get('name', False),
                        'note': record.get('note', False),
                        'move_ids_without_package': tsout_transfer_inventory_line_ids,
                    }
                    # Backdate (modul vit_backdate): TS Out bukan tipe outgoing, jadi
                    # backdate hanya jalan kalau "Backdate Date Done" dicentang. Picking yang dibuat
                    # lewat XML-RPC tidak dicentang otomatis, jadi diisi di sini supaya Date Done,
                    # stock move, dan jurnal persediaan mengikuti Scheduled Date dari Store
                    # (tanggal di masa depan tetap diabaikan oleh button_validate).
                    if tsout_transfer_data.get('scheduled_date'):
                        tsout_transfer_data['vit_backdate_done'] = True
                    if transfer_type_by_picking.get(record['id']):
                        tsout_transfer_data['vit_transfer_type_id'] = transfer_type_by_picking[record['id']]

                    # Source / Destination Warehouse (vit_transfer_request) = gudang dari lokasi MC:
                    # Source = gudang Source Location, Destination = gudang Target Location (tujuan akhir).
                    step = 'mengisi Source/Destination Warehouse'
                    wh_locations = self.target_client.call_odoo(
                        'object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'stock.location', 'read',
                        [[int(location_id), int(target_location)], ['warehouse_id']])
                    wh_by_location = {loc['id']: (loc.get('warehouse_id') or [False])[0] for loc in wh_locations}
                    source_warehouse_id = wh_by_location.get(int(location_id))
                    dest_warehouse_id = wh_by_location.get(int(target_location))
                    missing_wh = [label for label, value in (
                        ('Source Warehouse', source_warehouse_id),
                        ('Destination Warehouse', dest_warehouse_id),
                    ) if not value]
                    if missing_wh:
                        log_failed(record, f"{', '.join(missing_wh)} tidak ditemukan: lokasi MC "
                                           f"(Source Location ID {location_id} / Target Location ID "
                                           f"{target_location}) belum terhubung ke warehouse.")
                        return
                    tsout_transfer_data['vit_warehouse_id'] = source_warehouse_id
                    tsout_transfer_data['vit_warehouse_dest_id'] = dest_warehouse_id

                    # Nomor Store bisa bentrok dengan dokumen milik MC (sequence TSOT MC sendiri).
                    same_name = self.target_client.call_odoo(
                        'object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'stock.picking', 'search_read',
                        [[['name', '=', record.get('name')]]],
                        {'fields': ['id', 'vit_trxid', 'state'], 'limit': 1})
                    if same_name and same_name[0].get('vit_trxid') == record.get('name') and same_name[0].get('state') != 'done':
                        # Sisa sync lama: TS Out sudah dibuat di MC tapi belum Done (mis. gagal validasi stok).
                        # Hapus supaya dibuat & divalidasi ulang di bawah (TS In otomatis ikut terbentuk).
                        step = f"menghapus TS Out lama yang belum Done di MC (ID {same_name[0]['id']})"
                        self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                     self.target_client.uid, self.target_client.password,
                                                     'stock.picking', 'action_cancel', [[same_name[0]['id']]])
                        self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                     self.target_client.uid, self.target_client.password,
                                                     'stock.picking', 'unlink', [[same_name[0]['id']]])
                        same_name = []
                    if same_name and same_name[0].get('vit_trxid') == record.get('name'):
                        # TS Out ini sudah pernah masuk MC (Done) -> cukup tandai di Store
                        step = 'menandai TS Out di Store sebagai integrated'
                        self.source_client.call_odoo(
                            'object', 'execute_kw', self.source_client.db,
                            self.source_client.uid, self.source_client.password,
                            'stock.picking', 'write',
                            [[record['id']], {'is_integrated': True, 'vit_trxid': record['name']}])
                        print(f"TS Out {record.get('name')} sudah ada di MC (ID {same_name[0]['id']}), dilewati.")
                        return
                    if same_name:
                        # Dipakai dokumen lain di MC -> beri prefix kode gudang asal, mis. STKOKAS/TSOT/2026/00001.
                        # Nomor asli Store tetap tersimpan di vit_trxid.
                        src_loc = self.target_client.call_odoo(
                            'object', 'execute_kw', self.target_client.db,
                            self.target_client.uid, self.target_client.password,
                            'stock.location', 'read', [[int(location_id)], ['complete_name']])
                        prefix = (src_loc[0]['complete_name'] or '').split('/')[0] if src_loc else ''
                        prefix = prefix or (self.source_client.server_name or 'STORE').replace(' ', '')
                        tsout_transfer_data['name'] = f"{prefix}/{record.get('name')}"
                        print(f"Nomor {record.get('name')} sudah dipakai di MC, TS Out dibuat sebagai "
                              f"{tsout_transfer_data['name']}")

                    step = 'membuat TS Out di MC'
                    new_tsout_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                self.target_client.uid, self.target_client.password,
                                                                'stock.picking', 'create',
                                                                [tsout_transfer_data])
                    print(f"TS Out baru telah dibuat di target dengan ID: {new_tsout_id}")

                    step = f'validate TS Out di MC (ID {new_tsout_id})'
                    try:
                        self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                    self.target_client.uid, self.target_client.password,
                                                    'stock.picking', 'button_validate',
                                                    [[new_tsout_id]])
                    except Exception as validate_err:
                        # Gagal validasi (mis. stok Source Location di MC tidak cukup): hapus lagi TS Out di MC
                        # supaya tidak tertinggal setengah jadi; Store tetap belum integrated -> dicoba ulang.
                        try:
                            self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                         self.target_client.uid, self.target_client.password,
                                                         'stock.picking', 'action_cancel', [[new_tsout_id]])
                            self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                         self.target_client.uid, self.target_client.password,
                                                         'stock.picking', 'unlink', [[new_tsout_id]])
                            cleanup = 'TS Out di MC dihapus lagi, dicoba ulang pada sync berikutnya'
                        except Exception as cleanup_err:
                            cleanup = f'TS Out di MC (ID {new_tsout_id}) gagal dihapus: {error_text(cleanup_err)}'
                        log_failed(record, f"Gagal validate TS Out di MC: {error_text(validate_err)} ({cleanup})")
                        return
                    print(f"TS Out dengan ID {new_tsout_id} telah divalidasi.")

                    step = 'menandai TS Out di Store sebagai integrated'
                    self.source_client.call_odoo(
                        'object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'stock.picking', 'write',
                        [[record['id']], {'is_integrated': True, 'vit_trxid': record['name']}],
                    )

                    # vit_transfer_request di MC otomatis membuat TS In saat TS Out Done.
                    # Kalau sudah ada, jangan buat TS In kedua (stok transit bisa diambil dua kali).
                    start_time = time.time()
                    step = 'mengecek TS In otomatis di MC'
                    auto_ts_in = self.target_client.call_odoo(
                        'object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password,
                        'stock.picking', 'search_read',
                        [[['transfer_out_id', '=', new_tsout_id], ['state', '!=', 'cancel']]],
                        {'fields': ['id', 'name'], 'limit': 1})
                    if auto_ts_in:
                        print(f"TS In {auto_ts_in[0]['name']} sudah dibuat otomatis dari TS Out ID {new_tsout_id}.")
                        end_time = time.time()
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_success(record, start_time, end_time, end_time - start_time, 'TS Out/TS In', write_date)
                        self.set_log_ss.create_log_note_success(record, start_time, end_time, end_time - start_time, 'TS Out/TS In', write_date)
                        return

                    picking_type_name_ts_in = 'TS In'
                    picking_types_ts_in = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'stock.picking.type', 'search_read',
                                                                    [[['name', '=', picking_type_name_ts_in]]],
                                                                    {'fields': ['id'], 'limit': 1})

                    if not picking_types_ts_in:
                        log_failed(record, f"TS Out sudah masuk MC, tetapi TS In tidak dibuat: operation type "
                                           f"'{picking_type_name_ts_in}' tidak ditemukan di MC.")
                        return

                    picking_type_id_ts_in = picking_types_ts_in[0]['id']

                    ts_in_transfer_data = {
                        'scheduled_date': record.get('scheduled_date', False),
                        'date_done': record.get('date_done', False),
                        'location_id': int(transit_location_id),
                        'location_dest_id': int(target_location),
                        'origin': record.get('name', False),
                        'picking_type_id': picking_type_id_ts_in,
                        'transfer_out_id': new_tsout_id,  # TS Out Reference
                        'vit_warehouse_id': source_warehouse_id,
                        'vit_warehouse_dest_id': dest_warehouse_id,
                        'vit_transfer_type_id': transfer_type_by_picking.get(record['id'], False),
                        'note': record.get('note', False),
                        'move_ids_without_package': tsin_transfer_inventory_line_ids,
                    }

                    # print(ts_in_transfer_data)
                    step = 'membuat TS In di MC'
                    new_ts_in_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                self.target_client.uid, self.target_client.password,
                                                                'stock.picking', 'create',
                                                                [ts_in_transfer_data])
                    print(f"TS In baru telah dibuat di target dengan ID: {new_ts_in_id}")

                    end_time = time.time()
                    duration = end_time - start_time

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'TS Out/TS In', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'TS Out/TS In', write_date)
                except Exception as e:
                    log_failed(record, f"Gagal saat {step}: {error_text(e)}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_record, record) for record in Ts_Out_data_source]
                concurrent.futures.wait(futures)
            for future, record in zip(futures, Ts_Out_data_source):
                if future.exception():
                    log_failed(record, f"Error tak terduga: {error_text(future.exception())}")
        except Exception as e:
            log_failed(None, f"Sync TS Out/TS In gagal: {error_text(e)}")

    def validate_goods_receipts_mc(self, model_name, fields, description):
        # Retrieve TS Out records that match the specified criteria from the source database
        goods_receipts_validates = self.source_client.call_odoo(
            'object', 'execute_kw',
            self.source_client.db, self.source_client.uid, self.source_client.password,
            'stock.picking', 'search_read',
            [[
                ['picking_type_id.name', '=', 'Goods Receipts'],
                ['is_integrated', '=', True],
                ['state', '=', 'assigned'],
            ]],
            {'fields': ['id', 'name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'move_ids_without_package']},
        )

        # Check if any TS Out records are found
        if not goods_receipts_validates:
            print("Tidak ada Goods Receipts yang ditemukan di source.")
            return  # Exit if no records found

        # Process only the first 100 records
        for gr in goods_receipts_validates:
            try:
                start_time = time.time()
                self.source_client.call_odoo(
                    'object', 'execute_kw',
                    self.source_client.db, self.source_client.uid, self.source_client.password,
                    'stock.picking', 'button_validate',
                    [gr['id']],
                )
                print(f"Goods Receipts with ID {gr['id']} has been validated.")
                end_time = time.time()
                duration = end_time - start_time

                write_date = self.get_write_date(model_name, gr['id'])
                self.set_log_mc.create_log_note_success(gr, start_time, end_time, duration, 'Goods Receipts', write_date)
                self.set_log_ss.create_log_note_success(gr, start_time, end_time, duration, 'Goods Receipts', write_date)
            except Exception as e:
                message_exception = f"Failed to validate Goods Receipts with ID {gr['id']}: {e}"
                self.set_log_mc.create_log_note_failed(gr, 'Goods Receipts', message_exception, write_date)
                self.set_log_ss.create_log_note_failed(gr, 'Goods Receipts', message_exception, write_date)

    def validate_goods_receipts_store(self, model_name, fields, description, date_from, date_to):
        # Retrieve TS Out records that match the specified criteria from the source database
        goods_receipts_validates = self.source_client.call_odoo(
            'object', 'execute_kw',
            self.source_client.db, self.source_client.uid, self.source_client.password,
            'stock.picking', 'search_read',
            [[
                ['picking_type_id.name', '=', 'Goods Receipts'],
                ['is_integrated', '=', True],
                ['state', '=', 'assigned'],
            ]],
            {'fields': ['id', 'name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'move_ids_without_package']},
        )

        # Check if any TS Out records are found
        if not goods_receipts_validates:
            print("Tidak ada Goods Receipts yang ditemukan di source.")
        else:
            # Process in batches of 100
            for i in range(0, len(goods_receipts_validates), 100):
                batch = goods_receipts_validates[i:i + 100]
                for gr in batch:
                    try:
                        start_time = time.time()
                        self.source_client.call_odoo(
                            'object', 'execute_kw',
                            self.source_client.db, self.source_client.uid, self.source_client.password,
                            'stock.picking', 'button_validate',
                            [gr['id']],
                        )
                        print(f"Goods Receipts with ID {gr['id']} has been validated.")
                        end_time = time.time()
                        duration = end_time - start_time

                        write_date = self.get_write_date(model_name, gr['id'])
                        self.set_log_mc.create_log_note_success(gr, start_time, end_time, duration, 'Goods Receipts', write_date)
                        self.set_log_ss.create_log_note_success(gr, start_time, end_time, duration, 'Goods Receipts', write_date)
                    except Exception as e:
                        message_exception = f"Failed to validate Goods Receipts with ID {gr['id']}: {e}"
                        self.set_log_mc.create_log_note_failed(gr, 'Goods Receipts', message_exception, write_date)
                        self.set_log_ss.create_log_note_failed(gr, 'Goods Receipts', message_exception, write_date)

    def validate_goods_issue_store(self, model_name, fields, description, date_from, date_to):
        # Retrieve TS Out records that match the specified criteria from the source database
        goods_issue_validates = self.source_client.call_odoo(
            'object', 'execute_kw',
            self.source_client.db, self.source_client.uid, self.source_client.password,
            'stock.picking', 'search_read',
            [[
                ['picking_type_id.name', '=', 'Goods Issue'],
                ['is_integrated', '=', True],
                ['state', '=', 'assigned'],
            ]],
            {'fields': ['id', 'name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id', 'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'move_ids_without_package']},
        )

        # Check if any TS Out records are found
        if not goods_issue_validates:
            print("Tidak ada Goods Issue yang ditemukan di source.")
        else:
            # Process in batches of 100
            for i in range(0, len(goods_issue_validates), 100):
                batch = goods_issue_validates[i:i + 100]
                for gi in batch:
                    try:
                        start_time = time.time()
                        self.source_client.call_odoo(
                            'object', 'execute_kw',
                            self.source_client.db, self.source_client.uid, self.source_client.password,
                            'stock.picking', 'button_validate',
                            [gi['id']],
                        )
                        print(f"Goods Issue with ID {gi['id']} has been validated.")
                        end_time = time.time()
                        duration = end_time - start_time

                        write_date = self.get_write_date(model_name, gi['id'])
                        self.set_log_mc.create_log_note_success(gi, start_time, end_time, duration, 'Goods Issue', write_date)
                        self.set_log_ss.create_log_note_success(gi, start_time, end_time, duration, 'Goods Issue', write_date)
                    except Exception as e:
                        message_exception = f"Failed to validate Goods Issue with ID {gi['id']}: {e}"
                        self.set_log_mc.create_log_note_failed(gi, 'Goods Issue', message_exception, write_date)
                        self.set_log_ss.create_log_note_failed(gi, 'Goods Issue', message_exception, write_date)

    def validate_GRPO(self, model_name, fields, description, date_from, date_to):
        # Retrieve GRPO records that match the specified criteria from the source database
        GRPO_validates = self.source_client.call_odoo(
            'object', 'execute_kw',
            self.source_client.db, self.source_client.uid, self.source_client.password,
            'stock.picking', 'search_read',
            [[
                ['picking_type_id.name', '=', 'GRPO'],
                ['is_integrated', '=', True],
                ['is_updated', '=', False],
                ['write_date', '>=', date_from], ['write_date', '<=', date_to],
                ['state', '=', 'done'],
            ]],
            {'fields': ['id', 'name', 'move_ids_without_package', 'vit_trxid']},
        )

        # Check if any GRPO records are found
        if not GRPO_validates:
            print("Tidak ada GRPO yang ditemukan di target.")
            return

        # Collect all move_ids and vit_trxids
        all_source_move_ids = []
        all_vit_trxids = []
        for res in GRPO_validates:
            all_source_move_ids.extend(res['move_ids_without_package'])
            all_vit_trxids.append(res.get('vit_trxid', False))

        # Fetch all source move lines in one call
        source_move_lines = self.source_client.call_odoo(
            'object', 'execute_kw',
            self.source_client.db, self.source_client.uid, self.source_client.password,
            'stock.move', 'read',
            [all_source_move_ids],
            {'fields': ['id', 'product_id', 'quantity']},
        )

        # Fetch all source product codes in one call
        source_product_ids = list(set([move['product_id'][0] for move in source_move_lines]))
        source_products = self.source_client.call_odoo(
            'object', 'execute_kw',
            self.source_client.db, self.source_client.uid, self.source_client.password,
            'product.product', 'search_read',
            [[('id', 'in', source_product_ids)]],
            {'fields': ['id', 'default_code']},
        )
        source_product_dict = {product['id']: product['default_code'] for product in source_products}

        # Fetch all target GRPO records that need validation
        GRPO_needs_validate = self.target_client.call_odoo(
            'object', 'execute_kw',
            self.target_client.db, self.target_client.uid, self.target_client.password,
            'stock.picking', 'search_read',
            [[
                ['picking_type_id.name', '=', 'GRPO'],
                ['vit_trxid', 'in', all_vit_trxids],
                ['is_integrated', '=', False],
                ['state', '=', 'assigned'],
            ]],
            {'fields': ['id', 'move_ids_without_package', 'vit_trxid']},
        )

        # Create a dictionary to map vit_trxid to target GRPO records
        target_grpo_dict = {grpo['vit_trxid']: grpo for grpo in GRPO_needs_validate}

        for res in GRPO_validates:
            vit_trxid = res.get('vit_trxid', False)
            target_grpo = target_grpo_dict.get(vit_trxid)

            if not target_grpo:
                continue

            try:
                # Get source move lines for this GRPO
                grpo_source_move_lines = [move for move in source_move_lines if move['id'] in res['move_ids_without_package']]

                # Get source product codes and quantities
                source_product_info = {
                    source_product_dict.get(move['product_id'][0]): {
                        'product_id': move['product_id'][0],
                        'quantity': move['quantity'],
                    }
                    for move in grpo_source_move_lines
                }
                source_codes_set = set(source_product_info.keys())

                # Get target move_ids
                target_move_ids = target_grpo['move_ids_without_package']

                # Fetch all target move lines in one call
                target_move_lines = self.target_client.call_odoo(
                    'object', 'execute_kw',
                    self.target_client.db, self.target_client.uid, self.target_client.password,
                    'stock.move', 'read',
                    [target_move_ids],
                    {'fields': ['id', 'product_id', 'quantity']},
                )

                # Fetch all target product codes in one call
                target_product_ids = [move['product_id'][0] for move in target_move_lines]
                target_products = self.target_client.call_odoo(
                    'object', 'execute_kw',
                    self.target_client.db, self.target_client.uid, self.target_client.password,
                    'product.product', 'search_read',
                    [[('id', 'in', target_product_ids)]],
                    {'fields': ['id', 'default_code']},
                )
                target_product_dict = {product['id']: product['default_code'] for product in target_products}

                moves_to_remove = []
                moves_to_update = []

                for target_move in target_move_lines:
                    target_product_id = target_move['product_id'][0]
                    target_product_code = target_product_dict.get(target_product_id)

                    if target_product_code not in source_codes_set:
                        moves_to_remove.append(target_move['id'])
                    else:
                        source_quantity = source_product_info[target_product_code]['quantity']
                        target_quantity = target_move['quantity']

                        if source_quantity != target_quantity:
                            moves_to_update.append((1, target_move['id'], {
                                'quantity': source_quantity,
                            }))

                if moves_to_remove:
                    # Delete the target move lines for products that no longer exist in source
                    self.target_client.call_odoo(
                        'object', 'execute_kw',
                        self.target_client.db, self.target_client.uid, self.target_client.password,
                        'stock.move', 'unlink',
                        [moves_to_remove],
                    )
                    print(f"Deleted {len(moves_to_remove)} products from target_client for GRPO {target_grpo['id']}")

                if moves_to_update:
                    # Update the quantities of the target move lines
                    self.target_client.call_odoo(
                        'object', 'execute_kw',
                        self.target_client.db, self.target_client.uid, self.target_client.password,
                        'stock.picking', 'write',
                        [[target_grpo['id']], {'move_ids_without_package': moves_to_update}],
                    )
                    print(f"Updated quantities for {len(moves_to_update)} products in target_client for GRPO {target_grpo['id']}")

                self.target_client.call_odoo(
                    'object', 'execute_kw',
                    self.target_client.db, self.target_client.uid, self.target_client.password,
                    'stock.picking', 'write',
                    [[target_grpo['id']], {'is_integrated': True, 'is_closed': True}],
                )

                self.target_client.call_odoo(
                    'object', 'execute_kw',
                    self.target_client.db, self.target_client.uid, self.target_client.password,
                    'stock.picking', 'button_validate',
                    [[target_grpo['id']]],
                )
                print(f"Validated GRPO {target_grpo['id']} in target_client.")

                # Mark the GRPO as updated in the source system
                self.source_client.call_odoo(
                    'object', 'execute_kw',
                    self.source_client.db, self.source_client.uid, self.source_client.password,
                    'stock.picking', 'write',
                    [[res['id']], {'is_updated': True}],
                )

                message_success = f"Successfully validated and updated GRPO {target_grpo['id']}"
                self.set_log_mc.create_log_note_success(res, 'GRPO', message_success, write_date)
                self.set_log_ss.create_log_note_success(res, 'GRPO', message_success, write_date)
                write_date = self.get_write_date(model_name, res['id'])

            except Exception as e:
                message_exception = f"Failed to validate and update GRPO {target_grpo['id']}: {e}"
                # self.set_log_mc.create_log_note_failed(res, 'GRPO', message_exception, write_date)
                # self.set_log_ss.create_log_note_failed(res, 'GRPO', message_exception, write_date)

        print("GRPO validation and quantity update completed.")

    def transfer_internal_transfers_ss_to_mc(self, model_name, fields, description, date_from, date_to):
        try:
            # Ambil data dari sumber
            Ts_Out_data_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            model_name, 'search_read',
                                                            [[['picking_type_id.name', '=', 'Internal Transfers'], ['is_integrated', '=', False], ['state', '=', 'done'], ['create_date', '>=', date_from], ['create_date', '<=', date_to]]],
                                                            {'fields': fields})

            if not Ts_Out_data_source:
                print("Semua transaksi telah diproses.")
                return

            target_location_ids = [record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location') for record in Ts_Out_data_source]
            location_ids = [record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id') for record in Ts_Out_data_source]
            picking_type_ids = [record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id') for record in Ts_Out_data_source]

            target_location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'master.warehouse', 'search_read',
                                                                [[['id', 'in', target_location_ids]]],
                                                                {'fields': ['id', 'id_mc_location', 'id_mc_transit', 'warehouse_name', 'warehouse_code', 'warehouse_transit'], 'limit': 1})
            target_location_source_dict = {target['id']: target['id_mc_location'] for target in target_location_source}
            transit_location_id_dict = {target['id']: target['id_mc_transit'] for target in target_location_source}
            target_location_name_dict = {target['id']: target['warehouse_name'] for target in target_location_source}

            location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'stock.location', 'search_read',
                                                        [[['id', 'in', location_ids]]],
                                                        {'fields': ['id', 'id_mc'], 'limit': 1})
            location_source_dict = {location['id']: location['id_mc'] for location in location_source}

            picking_type_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'stock.picking.type', 'search_read',
                                                            [[['id', 'in', picking_type_ids]]],
                                                            {'fields': ['id', 'id_mc'], 'limit': 1})
            picking_type_source_dict = {type['id']: type['id_mc'] for type in picking_type_source}

            picking_ids = [record['id'] for record in Ts_Out_data_source]
            tsout_transfer_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                        self.source_client.uid, self.source_client.password,
                                                                        'stock.move', 'search_read',
                                                                        [[['picking_id', 'in', picking_ids]]],
                                                                        {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

            existing_ts_out_invoice_dict = {}
            for record in Ts_Out_data_source:
                location_id_value = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                existing_ts_out = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                            self.target_client.uid, self.target_client.password,
                                                            'stock.picking', 'search_read',
                                                            [[['vit_trxid', '=', record.get('name')], ['location_id', '=', location_id_value]]],
                                                            {'fields': ['id'], 'limit': 1})
                if existing_ts_out:
                    existing_ts_out_invoice_dict[record['id']] = existing_ts_out[0]['id']

            tsout_transfer_inventory_lines_dict = {}
            for line in tsout_transfer_inventory_lines:
                if 'picking_id' in line:
                    picking_id = line['picking_id'][0]
                    if picking_id not in tsout_transfer_inventory_lines_dict:
                        tsout_transfer_inventory_lines_dict[picking_id] = []
                    tsout_transfer_inventory_lines_dict[picking_id].append(line)

            product_ids = [line['product_id'][0] for line in tsout_transfer_inventory_lines if line.get('product_id')]
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.product', 'search_read',
                                                            [[['id', 'in', product_ids]]],
                                                            {'fields': ['id', 'product_tmpl_id', 'default_code']})

            # Step 2: Create a dictionary to map product_id to default_code
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Step 3: Create a mapping from default_code to product_tmpl_id
            default_code_to_product_tmpl_id = {product['default_code']: product['product_tmpl_id'] for product in product_source if 'default_code' in product}

            # Step 4: Fetch product.template data from target_client using default_code
            product_template_target_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'product.template', 'search_read',
                                                                            [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                                                                            {'fields': ['id', 'default_code']})

            # Step 5: Create a mapping from default_code to id in target_client
            default_code_to_target_id = {template['default_code']: template['id'] for template in product_template_target_source}

            def process_record(record):
                try:
                    if record['id'] in existing_ts_out_invoice_dict:
                        return

                    tsout_transfer_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                                self.source_client.uid, self.source_client.password,
                                                                                'stock.move', 'search_read',
                                                                                [[['picking_id', '=', record['id']]]],
                                                                                {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

                    location_id = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                    target_location = target_location_source_dict.get(record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location'))
                    target_location_name = target_location_name_dict.get(record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location'))
                    picking_type_id = picking_type_source_dict.get(record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id'))
                    transit_location_id = target_location_source_dict.get(record.get('target_location')[0] if isinstance(record.get('target_location'), list) else record.get('target_location'))

                    if not location_id or not target_location or not picking_type_id or not transit_location_id:
                        print(f"Missing required data for record ID {record['id']}. Skipping.")
                        return

                    missing_products = []
                    tsout_transfer_inventory_line_ids = []
                    tsin_transfer_inventory_line_ids = []
                    should_skip_create = False
                    for line in tsout_transfer_inventory_lines:
                        source_product_code = product_source_dict.get(line.get('product_id')[0])

                        # Step 7: Get the target product ID using the default_code mapping
                        target_product_template_id = default_code_to_target_id.get(source_product_code)

                        if not target_product_template_id:
                            missing_products.append(source_product_code)
                            should_skip_create = True
                            continue

                        tsout_transfer_inventory_line_data = {
                            'product_id': int(target_product_template_id),
                            'product_uom_qty': line.get('product_uom_qty'),
                            'name': line.get('name'),
                            'quantity': line.get('quantity'),
                            'location_dest_id': int(transit_location_id),
                            'location_id': int(location_id),
                        }
                        tsout_transfer_inventory_line_ids.append((0, 0, tsout_transfer_inventory_line_data))

                        tsin_transfer_inventory_line_data = {
                            'product_id': int(target_product_template_id),
                            'product_uom_qty': line.get('product_uom_qty'),
                            'name': line.get('name'),
                            'quantity': line.get('quantity'),
                            'location_dest_id': int(target_location),
                            'location_id': int(transit_location_id),
                        }
                        tsin_transfer_inventory_line_ids.append((0, 0, tsin_transfer_inventory_line_data))

                    if should_skip_create:
                        missing_products_str = ", ".join(missing_products)
                        message = f"Terdapat produk tidak aktif dalam Internal Transfers: {missing_products_str}"
                        print(message)
                        write_date = self.get_write_date(model_name, record['id'])
                        self.set_log_mc.create_log_note_failed(record, 'Internal Transfers', message, write_date)
                        self.set_log_ss.create_log_note_failed(record, 'Internal Transfers', message, write_date)
                        return

                    tsout_transfer_data = {
                        'scheduled_date': record.get('scheduled_date', False),
                        'date_done': record.get('date_done', False),
                        'location_id': int(location_id),
                        'location_dest_id': int(transit_location_id),
                        'target_location': target_location_name,
                        'picking_type_id': int(picking_type_id),
                        'is_integrated': True,
                        'vit_trxid': record.get('name', False),
                        'move_ids_without_package': tsout_transfer_inventory_line_ids,
                    }
                    try:
                        start_time = time.time()
                        new_tsout_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'stock.picking', 'create',
                                                                    [tsout_transfer_data])
                        print(f"Internal Transfers baru telah dibuat di target dengan ID: {new_tsout_id}")

                        self.source_client.call_odoo(
                            'object', 'execute_kw', self.source_client.db,
                            self.source_client.uid, self.source_client.password,
                            'stock.picking', 'write',
                            [[record['id']], {'is_integrated': True, 'vit_trxid': record['name']}],
                        )
                        end_time = time.time()
                        duration = end_time - start_time
                    except Exception as e:
                        write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Internal Transfers', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Internal Transfers', write_date)

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Internal Transfers', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Internal Transfers', write_date)
                except Exception as e:
                    message_exception = f"Gagal membuat atau memposting Internal Transfers di Source baru: {e}"
                    self.set_log_mc.create_log_note_failed(record, 'Internal Transfers', message_exception, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Internal Transfers', message_exception, write_date)

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_record, record) for record in Ts_Out_data_source]
                concurrent.futures.wait(futures)
        except Exception as e:
            print(f"Gagal membuat atau memposting Internal Transfers di Source baru: {e}")

    def transfer_goods_receipt(self, model_name, fields, description, date_from, date_to):
        try:
            # Ambil data dari sumber
            transaksi_goods_receipt = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                model_name, 'search_read',
                                                                [[['picking_type_id.name', '=', 'Goods Receipts'],
                                                                    ['is_integrated', '=', False], ['state', '=', 'done'],
                                                                    ['create_date', '>=', date_from], ['create_date', '<=', date_to],
                                                                    ]],
                                                                {'fields': fields})

            if not transaksi_goods_receipt:
                print("Semua transaksi telah diproses.")
                return

            # Persiapan dictionary untuk id source
            location_ids = [record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id') for record in transaksi_goods_receipt]
            location_dest_id = [record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id') for record in transaksi_goods_receipt]
            picking_type_ids = [record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id') for record in transaksi_goods_receipt]

            # Proses data lokasi
            location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'stock.location', 'search_read',
                                                        [[['id', 'in', location_ids]]],
                                                        {'fields': ['id', 'id_mc'], 'limit': 1})
            location_source_dict = {location['id']: location['id_mc'] for location in location_source}

            location_dest_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'stock.location', 'search_read',
                                                                [[['id', 'in', location_dest_id]]],
                                                                {'fields': ['id', 'id_mc'], 'limit': 1})
            location_dest_source_dict = {location_dest['id']: location_dest['id_mc'] for location_dest in location_dest_source}

            # Proses picking type
            picking_type_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'stock.picking.type', 'search_read',
                                                            [[['id', 'in', picking_type_ids]]],
                                                            {'fields': ['id', 'id_mc'], 'limit': 1})
            picking_type_source_dict = {type['id']: type['id_mc'] for type in picking_type_source}

            # Dapatkan data stock move (inventory lines)
            picking_ids = [record['id'] for record in transaksi_goods_receipt]
            goods_receipt_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                        self.source_client.uid, self.source_client.password,
                                                                        'stock.move', 'search_read',
                                                                        [[['picking_id', 'in', picking_ids]]],
                                                                        {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

            existing_goods_receipts_dict = {}
            for record in transaksi_goods_receipt:
                location_id_value = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                existing_gr = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        'stock.picking', 'search_read',
                                                        [[['vit_trxid', '=', record.get('name')], ['location_id', '=', location_id_value]]],
                                                        {'fields': ['id'], 'limit': 1})
                if existing_gr:
                    existing_goods_receipts_dict[record['id']] = existing_gr[0]['id']

            # Dictionary untuk goods_receipts_lines
            goods_receipts_lines_dict = {}
            for line in goods_receipt_inventory_lines:
                if 'picking_id' in line:
                    picking_id = line['picking_id'][0]
                    if picking_id not in goods_receipts_lines_dict:
                        goods_receipts_lines_dict[picking_id] = []
                    goods_receipts_lines_dict[picking_id].append(line)

            # Ambil data produk
            product_ids = [line['product_id'][0] for line in goods_receipt_inventory_lines if line.get('product_id')]
            # Step 1: Fetch product.product data from source_client using product_ids
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.product', 'search_read',
                                                            [[['id', 'in', product_ids]]],
                                                            {'fields': ['id', 'product_tmpl_id', 'default_code']})

            # Step 2: Create a dictionary to map product_id to default_code
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Step 3: Create a mapping from default_code to product_tmpl_id
            default_code_to_product_tmpl_id = {product['default_code']: product['product_tmpl_id'] for product in product_source if 'default_code' in product}

            # Step 4: Fetch product.template data from target_client using default_code
            product_template_target_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'product.product', 'search_read',
                                                                            [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                                                                            {'fields': ['id', 'default_code']})

            # Step 5: Create a mapping from default_code to id in target_client
            default_code_to_target_id = {template['default_code']: template['id'] for template in product_template_target_source}

            # Kumpulan ID untuk batch validate
            new_goods_receipts_ids = []

            def proces_goods_receipts_record(record):
                if record['id'] in existing_goods_receipts_dict:
                    return

                goods_receipt_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                            self.source_client.uid, self.source_client.password,
                                                                            'stock.move', 'search_read',
                                                                            [[['picking_id', '=', record['id']]]],
                                                                            {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

                # Check lokasi dan picking_type
                location_id = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                location_dest_id = location_dest_source_dict.get(record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id'))
                picking_type_id = picking_type_source_dict.get(record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id'))

                if location_id is None or location_dest_id is None or picking_type_id is None:
                    print(f"Data tidak lengkap untuk transaksi dengan ID {record.get('id')}. Tidak membuat dokumen.")
                    return

                missing_products = []
                goods_receipt_inventory_line_ids = []
                should_skip_create = False
                for line in goods_receipt_inventory_lines:
                    source_product_code = product_source_dict.get(line.get('product_id')[0])

                    # Step 7: Get the target product ID using the default_code mapping
                    target_product_template_id = default_code_to_target_id.get(source_product_code)

                    if not target_product_template_id:
                        missing_products.append(source_product_code)
                        should_skip_create = True
                        continue

                    goods_receipt_inventory_line_data = {
                        'product_id': int(target_product_template_id),
                        'product_uom_qty': line.get('product_uom_qty'),
                        'name': line.get('name'),
                        'quantity': line.get('quantity'),
                        'location_dest_id': int(location_dest_id),
                        'location_id': int(location_id),
                    }
                    goods_receipt_inventory_line_ids.append((0, 0, goods_receipt_inventory_line_data))

                if should_skip_create:
                    missing_products_str = ", ".join(missing_products)
                    message = f"Terdapat produk tidak ditemukan di target_client: {missing_products_str}. Stock.picking tidak dibuat."
                    print(message)
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Goods Receipts', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Goods Receipts', message, write_date)
                    return

                goods_receipts_transfer_data = {
                    'scheduled_date': record.get('scheduled_date', False),
                    'date_done': record.get('date_done', False),
                    'vit_trxid': record.get('name', False),
                    'origin': record.get('vit_trxid', False),
                    # 'is_integrated': True,
                    'location_id': int(location_id),
                    'location_dest_id': int(location_dest_id),
                    'picking_type_id': int(picking_type_id),
                    'move_ids_without_package': goods_receipt_inventory_line_ids,
                }

                try:
                    start_time = time.time()
                    # Buat Goods Receipt
                    new_goods_receipts_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                        self.target_client.uid, self.target_client.password,
                                                                        'stock.picking', 'create',
                                                                        [goods_receipts_transfer_data])
                    print(f"Goods Receipt baru telah dibuat dengan ID: {new_goods_receipts_id}")

                    self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                self.source_client.uid, self.source_client.password,
                                                'stock.picking', 'write',
                                                [[record['id']], {'is_integrated': True, 'vit_trxid': record['name']}])

                    end_time = time.time()
                    duration = end_time - start_time

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Goods Receipts', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Goods Receipts', write_date)
                except Exception as e:
                    message_exception = f"Gagal membuat atau memposting Goods Receipt baru: {e}"
                    self.set_log_mc.create_log_note_failed(record, 'Goods Receipts', message_exception, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Goods Receipts', message_exception, write_date)

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(proces_goods_receipts_record, record) for record in transaksi_goods_receipt]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"Gagal membuat atau memposting Goods Receipts di Source baru: {e}")

    def transfer_receipts_ss(self, model_name, fields, description, date_from, date_to):
        try:
            # Ambil data dari sumber
            transaksi_receipts = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                model_name, 'search_read',
                                                                [[['picking_type_id.name', '=', 'GRPO'],
                                                                    ['is_integrated', '=', True], ['state', '=', 'done'],
                                                                    ['create_date', '>=', date_from], ['create_date', '<=', date_to],
                                                                    ]],
                                                                {'fields': fields})

            if not transaksi_receipts:
                print("Semua transaksi telah diproses.")
                return

            # Persiapan dictionary untuk id source
            location_ids = [record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id') for record in transaksi_receipts]
            location_dest_id = [record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id') for record in transaksi_receipts]
            picking_type_ids = [record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id') for record in transaksi_receipts]

            # Proses data lokasi
            location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'stock.location', 'search_read',
                                                        [[['id', 'in', location_ids]]],
                                                        {'fields': ['id', 'id_mc'], 'limit': 1})
            location_source_dict = {location['id']: location['id_mc'] for location in location_source}

            location_dest_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'stock.location', 'search_read',
                                                                [[['id', 'in', location_dest_id]]],
                                                                {'fields': ['id', 'id_mc'], 'limit': 1})
            location_dest_source_dict = {location_dest['id']: location_dest['id_mc'] for location_dest in location_dest_source}

            # Proses picking type
            picking_type_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'stock.picking.type', 'search_read',
                                                            [[['id', 'in', picking_type_ids]]],
                                                            {'fields': ['id', 'id_mc'], 'limit': 1})
            picking_type_source_dict = {type['id']: type['id_mc'] for type in picking_type_source}

            # Dapatkan data stock move (inventory lines)
            picking_ids = [record['id'] for record in transaksi_receipts]
            goods_receipt_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                        self.source_client.uid, self.source_client.password,
                                                                        'stock.move', 'search_read',
                                                                        [[['picking_id', 'in', picking_ids]]],
                                                                        {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

            existing_goods_receipts_dict = {}
            for record in transaksi_receipts:
                location_id_value = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                existing_gr = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        'stock.picking', 'search_read',
                                                        [[['vit_trxid', '=', record.get('name')], ['location_id', '=', location_id_value]]],
                                                        {'fields': ['id'], 'limit': 1})
                if existing_gr:
                    existing_goods_receipts_dict[record['id']] = existing_gr[0]['id']

            # Dictionary untuk goods_receipts_lines
            goods_receipts_lines_dict = {}
            for line in goods_receipt_inventory_lines:
                if 'picking_id' in line:
                    picking_id = line['picking_id'][0]
                    if picking_id not in goods_receipts_lines_dict:
                        goods_receipts_lines_dict[picking_id] = []
                    goods_receipts_lines_dict[picking_id].append(line)

            # Ambil data produk
            product_ids = [line['product_id'][0] for line in goods_receipt_inventory_lines if line.get('product_id')]
            # Step 1: Fetch product.product data from source_client using product_ids
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.product', 'search_read',
                                                            [[['id', 'in', product_ids]]],
                                                            {'fields': ['id', 'product_tmpl_id', 'default_code']})

            # Step 2: Create a dictionary to map product_id to default_code
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Step 3: Create a mapping from default_code to product_tmpl_id
            default_code_to_product_tmpl_id = {product['default_code']: product['product_tmpl_id'] for product in product_source if 'default_code' in product}

            # Step 4: Fetch product.template data from target_client using default_code
            product_template_target_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'product.product', 'search_read',
                                                                            [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                                                                            {'fields': ['id', 'default_code']})

            # Step 5: Create a mapping from default_code to id in target_client
            default_code_to_target_id = {template['default_code']: template['id'] for template in product_template_target_source}

            # Kumpulan ID untuk batch validate
            new_goods_receipts_ids = []

            def proces_grpo_record(record):
                if record['id'] in existing_goods_receipts_dict:
                    return

                goods_receipt_inventory_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                            self.source_client.uid, self.source_client.password,
                                                                            'stock.move', 'search_read',
                                                                            [[['picking_id', '=', record['id']]]],
                                                                            {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

                # Check lokasi dan picking_type
                location_id = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                location_dest_id = location_dest_source_dict.get(record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id'))
                picking_type_id = picking_type_source_dict.get(record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id'))

                if location_id is None or location_dest_id is None or picking_type_id is None:
                    print(f"Data tidak lengkap untuk transaksi dengan ID {record.get('id')}. Tidak membuat dokumen.")
                    return

                missing_products = []
                goods_receipt_inventory_line_ids = []
                should_skip_create = False
                for line in goods_receipt_inventory_lines:
                    source_product_code = product_source_dict.get(line.get('product_id')[0])

                    # Step 7: Get the target product ID using the default_code mapping
                    target_product_template_id = default_code_to_target_id.get(source_product_code)

                    if not target_product_template_id:
                        missing_products.append(source_product_code)
                        should_skip_create = True
                        continue

                    goods_receipt_inventory_line_data = {
                        'product_id': int(target_product_template_id),
                        'product_uom_qty': line.get('product_uom_qty'),
                        'name': line.get('name'),
                        'quantity': line.get('quantity'),
                        'location_dest_id': int(location_dest_id),
                        'location_id': int(location_id),
                    }
                    goods_receipt_inventory_line_ids.append((0, 0, goods_receipt_inventory_line_data))

                if should_skip_create:
                    missing_products_str = ", ".join(missing_products)
                    message = f"Terdapat produk tidak ditemukan di target_client: {missing_products_str}"
                    print(message)
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'GRPO', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'GRPO', message, write_date)

                goods_receipts_transfer_data = {
                    'scheduled_date': record.get('scheduled_date', False),
                    'date_done': record.get('date_done', False),
                    'vit_trxid': record.get('name', False),
                    'origin': record.get('vit_trxid', False),
                    'is_integrated': True,
                    'location_id': int(location_id),
                    'location_dest_id': int(location_dest_id),
                    'picking_type_id': int(picking_type_id),
                    'move_ids_without_package': goods_receipt_inventory_line_ids,
                }

                try:
                    start_time = time.time()
                    # Buat Goods Receipt
                    new_goods_receipts_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                        self.target_client.uid, self.target_client.password,
                                                                        'stock.picking', 'create',
                                                                        [goods_receipts_transfer_data])
                    print(f"GRPO baru telah dibuat dengan ID: {new_goods_receipts_id}")

                    self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                self.source_client.uid, self.source_client.password,
                                                'stock.picking', 'write',
                                                [[record['id']], {'is_integrated': True, 'vit_trxid': record['name']}])

                    end_time = time.time()
                    duration = end_time - start_time

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'GRPO', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'GRPO', write_date)
                except Exception as e:
                    message_exception = f"Gagal membuat atau memposting GRPO baru: {e}"
                    self.set_log_mc.create_log_note_failed(record, 'GRPO', message_exception, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'GRPO', message_exception, write_date)

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(proces_grpo_record, record) for record in transaksi_receipts]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"Gagal membuat atau memposting Goods Receipts di Source baru: {e}")

    def transfer_goods_issue(self, model_name, fields, description, date_from, date_to):
        try:
            # Ambil data dari sumber
            transaksi_goods_issue = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            model_name, 'search_read',
                                                            [[['picking_type_id.name', '=', 'Goods Issue'], ['is_integrated', '=', False], ['state', '=', 'done'], ['create_date', '>=', date_from], ['create_date', '<=', date_to]]],
                                                            {'fields': fields})

            if not transaksi_goods_issue:
                print("Semua transaksi telah diproses.")
                return

            location_ids = [record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id') for record in transaksi_goods_issue]
            location_dest_id = [record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id') for record in transaksi_goods_issue]
            picking_type_ids = [record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id') for record in transaksi_goods_issue]

            location_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'stock.location', 'search_read',
                                                                [[['id', 'in', location_ids]]],
                                                                {'fields': ['id', 'id_mc'], 'limit': 1})
            location_source_dict = {location['id']: location['id_mc'] for location in location_source}

            location_dest_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'stock.location', 'search_read',
                                                                [[['id', 'in', location_dest_id]]],
                                                                {'fields': ['id', 'id_mc'], 'limit': 1})
            location_dest_source_dict = {location_dest['id']: location_dest['id_mc'] for location_dest in location_dest_source}

            picking_type_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                    self.source_client.uid, self.source_client.password,
                                                                    'stock.picking.type', 'search_read',
                                                                    [[['id', 'in', picking_type_ids]]],
                                                                    {'fields': ['id', 'id_mc'], 'limit': 1})
            picking_type_source_dict = {type['id']: type['id_mc'] for type in picking_type_source}

            picking_ids = [record['id'] for record in transaksi_goods_issue]
            goods_issue_transfer_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                        self.source_client.uid, self.source_client.password,
                                                                        'stock.move', 'search_read',
                                                                        [[['picking_id', 'in', picking_ids]]],
                                                                        {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

            existing_goods_issue_dict = {}
            for record in transaksi_goods_issue:
                location_id_value = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                existing_gi = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                            self.target_client.uid, self.target_client.password,
                                                            'stock.picking', 'search_read',
                                                            [[['vit_trxid', '=', record.get('name')], ['location_id', '=', location_id_value]]],
                                                            {'fields': ['id'], 'limit': 1})
                if existing_gi:
                    existing_goods_issue_dict[record['id']] = existing_gi[0]['id']

            goods_issue_lines_dict = {}
            for line in goods_issue_transfer_lines:
                if 'picking_id' in line:
                    picking_id = line['picking_id'][0]
                    if picking_id not in goods_issue_lines_dict:
                        goods_issue_lines_dict[picking_id] = []
                    goods_issue_lines_dict[picking_id].append(line)

            product_ids = [line['product_id'][0] for line in goods_issue_transfer_lines if line.get('product_id')]
            # Step 1: Fetch product.product data from source_client using product_ids
            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                            self.source_client.uid, self.source_client.password,
                                                            'product.product', 'search_read',
                                                            [[['id', 'in', product_ids]]],
                                                            {'fields': ['id', 'product_tmpl_id', 'default_code']})

            # Step 2: Create a dictionary to map product_id to default_code
            product_source_dict = {product['id']: product['default_code'] for product in product_source if 'default_code' in product}

            # Step 3: Create a mapping from default_code to product_tmpl_id
            default_code_to_product_tmpl_id = {product['default_code']: product['product_tmpl_id'] for product in product_source if 'default_code' in product}

            # Step 4: Fetch product.template data from target_client using default_code
            product_template_target_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                            self.target_client.uid, self.target_client.password,
                                                                            'product.product', 'search_read',
                                                                            [[['default_code', 'in', list(default_code_to_product_tmpl_id.keys())]]],
                                                                            {'fields': ['id', 'default_code']})

            # Step 5: Create a mapping from default_code to id in target_client
            default_code_to_target_id = {template['default_code']: template['id'] for template in product_template_target_source}

            new_goods_issues_ids = []

            def proces_goods_issue_record(record):
                if record['id'] in existing_goods_issue_dict:
                    return

                goods_issue_transfer_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                        self.source_client.uid, self.source_client.password,
                                                                        'stock.move', 'search_read',
                                                                        [[['picking_id', '=', record['id']]]],
                                                                        {'fields': ['product_id', 'product_uom_qty', 'quantity', 'name']})

                location_id = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                location_dest_id = location_dest_source_dict.get(record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id'))
                picking_type_id = picking_type_source_dict.get(record.get('picking_type_id')[0] if isinstance(record.get('picking_type_id'), list) else record.get('picking_type_id'))

                if location_id is None or location_dest_id is None or picking_type_id is None:
                    print(f"Data tidak lengkap untuk transaksi dengan ID {record.get('id')}. Tidak membuat dokumen.")
                    return

                missing_products = []
                goods_issue_inventory_line_ids = []
                should_skip_create = False
                for line in goods_issue_transfer_lines:
                    source_product_code = product_source_dict.get(line.get('product_id')[0])

                    # Step 7: Get the target product ID using the default_code mapping
                    target_product_template_id = default_code_to_target_id.get(source_product_code)

                    if not target_product_template_id:
                        missing_products.append(source_product_code)
                        should_skip_create = True
                        continue

                    goods_issue_inventory_line_data = {
                        'product_id': int(target_product_template_id),
                        'product_uom_qty': line.get('product_uom_qty'),
                        'name': line.get('name'),
                        'quantity': line.get('quantity'),
                        'location_dest_id': int(location_dest_id),
                        'location_id': int(location_id),
                    }
                    goods_issue_inventory_line_ids.append((0, 0, goods_issue_inventory_line_data))

                if should_skip_create:
                    missing_products_str = ", ".join(missing_products)
                    message = f"Terdapat produk tidak aktif dalam Goods Issue: {missing_products_str}"
                    print(message)
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Goods Issue', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Goods Issue', message, write_date)

                internal_transfer_data = {
                    # 'name': record.get('name', False) + ' - ' + datetime.now(pytz.timezone('Asia/Jakarta')).strftime("%Y-%m-%d %H:%M:%S"),
                    # 'partner_id': customer_target_id,
                    'scheduled_date': record.get('scheduled_date', False),
                    'date_done': record.get('date_done', False),
                    'vit_trxid': record.get('name', False),
                    'origin': record.get('vit_trxid', False),
                    # 'is_integrated': True,
                    'location_id': int(location_id),
                    'location_dest_id': int(location_dest_id),
                    'picking_type_id': int(picking_type_id),
                    'move_ids_without_package': goods_issue_inventory_line_ids,
                }

                try:
                    new_goods_issue_id = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'stock.picking', 'create',
                                                                    [internal_transfer_data])
                    print(f"Goods Issue baru telah dibuat dengan ID: {new_goods_issue_id}")

                    self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                self.target_client.uid, self.target_client.password,
                                                'stock.picking', 'button_validate',
                                                [[new_goods_issue_id]])
                    print(f"Goods Issue dengan ID {new_goods_issue_id} telah divalidasi.")

                    start_time = time.time()
                    self.source_client.call_odoo(
                        'object', 'execute_kw', self.source_client.db,
                        self.source_client.uid, self.source_client.password,
                        'stock.picking', 'write',
                        [[record['id']], {'is_integrated': True, 'vit_trxid': record['name']}],
                    )
                    end_time = time.time()
                    duration = end_time - start_time

                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Goods Issue', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Goods Issue', write_date)
                except Exception as e:
                    print(f"Gagal membuat atau memposting Goods Issue baru: {e}")
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'Goods Issue', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Goods Issue', message, write_date)

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(proces_goods_issue_record, record) for record in transaksi_goods_issue]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"Gagal membuat atau memposting Goods Issue di Source baru: {e}")

    def transfer_stock_adjustment(self, model_name, fields, description, date_from, date_to):
        start_time = datetime.now()
        write_date = start_time.strftime('%Y-%m-%d %H:%M:%S')

        try:
            transaksi_stock_adjustment = self.source_client.call_odoo(
                'object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password,
                model_name, 'search_read',
                [[['reference', 'ilike', 'Quantity Updated'], ['is_integrated', '=', False], ['state', '=', 'done']]],
                {'fields': fields},
            )

            if not transaksi_stock_adjustment:
                print("Tidak ada transaksi yang ditemukan untuk ditransfer.")
                return

            product_ids = {record.get('product_id')[0] if isinstance(record.get('product_id'), list) else record.get('product_id') for record in transaksi_stock_adjustment}
            location_ids = {record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id') for record in transaksi_stock_adjustment}
            location_dest_ids = {record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id') for record in transaksi_stock_adjustment}
            company_ids = {record.get('company_id')[0] if isinstance(record.get('company_id'), list) else record.get('company_id') for record in transaksi_stock_adjustment if record.get('company_id')}

            location_source_dict = {loc['id']: loc['id_mc'] for loc in self.source_client.call_odoo('object', 'execute_kw',
                self.source_client.db, self.source_client.uid, self.source_client.password,
                'stock.location', 'search_read', [[['id', 'in', list(location_ids)]]], {'fields': ['id', 'id_mc']})}

            location_dest_source_dict = {loc['id']: loc['id_mc'] for loc in self.source_client.call_odoo('object', 'execute_kw',
                self.source_client.db, self.source_client.uid, self.source_client.password,
                'stock.location', 'search_read', [[['id', 'in', list(location_dest_ids)]]], {'fields': ['id', 'id_mc']})}

            product_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db, self.source_client.uid,
                self.source_client.password, 'product.product', 'search_read', [[['id', 'in', list(product_ids)]]], {'fields': ['id', 'default_code']})
            product_source_dict = {p['id']: p['default_code'] for p in product_source}

            product_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db, self.target_client.uid,
                self.target_client.password, 'product.product', 'search_read', [[['default_code', 'in', list(product_source_dict.values())]]], {'fields': ['id', 'default_code']})
            product_target_dict = {p['default_code']: p['id'] for p in product_target}

            companies_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                self.source_client.uid, self.source_client.password, 'res.company', 'search_read',
                [[['id', 'in', list(company_ids)]]], {'fields': ['id', 'name']})
            company_source_dict = {c['id']: c['name'] for c in companies_source}

            companies_target = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password, 'res.company', 'search_read',
                [[['name', 'in', list(company_source_dict.values())]]], {'fields': ['id', 'name']})
            company_target_dict = {c['name']: c['id'] for c in companies_target}

            # Shared collections with lock
            batched_data = []
            data_lock = Lock()

            success_count = 0
            error_count = 0
            skipped_count = 0

            def _process_single_adjustment_record(record):
                nonlocal success_count, error_count, skipped_count
                try:
                    company_name = company_source_dict.get(record.get('company_id')[0] if isinstance(record.get('company_id'), list) else record.get('company_id'))
                    company_id = company_target_dict.get(company_name)
                    if not company_id:
                        raise Exception(f"Company {company_name} tidak ditemukan di target.")

                    product_id = record.get('product_id')[0] if isinstance(record.get('product_id'), list) else record.get('product_id')
                    product_code = product_source_dict.get(product_id)
                    target_product_id = product_target_dict.get(product_code)
                    if not target_product_id:
                        raise Exception(f"Product {product_code} tidak ditemukan di target system")

                    source_loc_id = location_source_dict.get(record.get('location_id')[0] if isinstance(record.get('location_id'), list) else record.get('location_id'))
                    dest_loc_id = location_dest_source_dict.get(record.get('location_dest_id')[0] if isinstance(record.get('location_dest_id'), list) else record.get('location_dest_id'))

                    existing_quant = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                        self.target_client.uid, self.target_client.password, 'stock.quant', 'search_read',
                        [[['product_id', '=', target_product_id], ['location_id', '=', int(source_loc_id)]]], {'fields': ['quantity']})

                    existing_quantity = existing_quant[0]['quantity'] if existing_quant else 0
                    adjusted_quantity = record.get('quantity') - existing_quantity

                    if adjusted_quantity <= 0:
                        with data_lock:
                            skipped_count += 1
                        print(f"[SKIP] Product {product_code} sudah cukup stoknya.")
                        return

                    move = {
                        'product_id': target_product_id,
                        'location_id': int(source_loc_id),
                        'location_dest_id': int(dest_loc_id),
                        'name': "Product Quantity Updated",
                        'state': 'done',
                        'company_id': int(company_id),
                    }

                    move_line = {
                        'product_id': target_product_id,
                        'location_id': int(source_loc_id),
                        'location_dest_id': int(dest_loc_id),
                        'quantity': adjusted_quantity,
                        'state': 'done',
                        'company_id': int(company_id),
                    }

                    with data_lock:
                        batched_data.append((move, move_line, record['id']))
                        success_count += 1

                    end_time = datetime.now()
                    duration = str(end_time - start_time)
                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'Physical Inventory', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'Physical Inventory', write_date)

                except Exception as e:
                    with data_lock:
                        error_count += 1

                    error_message = str(e)
                    self.set_log_mc.create_log_note_failed(record, 'Physical Inventory', error_message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'Physical Inventory', error_message, write_date)

                    print(f"[ERROR] Record ID {record.get('id')} gagal: {error_message}")

            # Parallel processing
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                executor.map(_process_single_adjustment_record, transaksi_stock_adjustment)

            # Grouping into chunks
            def chunked(data, size):
                for i in range(0, len(data), size):
                    yield data[i:i + size]

            for chunk in chunked(batched_data, 100):
                move_batch = [item[0] for item in chunk]
                line_batch = [item[1] for item in chunk]
                id_batch = [item[2] for item in chunk]

                move_ids = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password, 'stock.move', 'create', [move_batch])

                for i, move_id in enumerate(move_ids):
                    line_batch[i]['move_id'] = move_id

                self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password, 'stock.move.line', 'create', [line_batch])

                self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                    self.source_client.uid, self.source_client.password, model_name, 'write',
                    [[rec_id] for rec_id in id_batch], {'is_integrated': True})

            # Final summary
            print(f"[SUMMARY] Total: {len(transaksi_stock_adjustment)}, Sukses: {success_count}, Dilewati: {skipped_count}, Gagal: {error_count}")
            return True

        except Exception as e:
            end_time = datetime.now()
            duration = str(end_time - start_time)
            message_exception = str(e)

            # Jika error besar di level atas (global failure), log 1x saja (tanpa record)
            self.set_log_mc.create_log_note_failed("GLOBAL", 'Physical Inventory', message_exception, write_date)
            self.set_log_ss.create_log_note_failed("GLOBAL", 'Physical Inventory', message_exception, write_date)

            print(f"[FATAL ERROR] {message_exception}")
            return False

    def update_session_status(self, model_name, fields, description, date_from, date_to):
        pos_sessions = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                    self.source_client.uid, self.source_client.password,
                                                    model_name, 'search_read',
                                                    [[['state', '=', 'closed'], ['is_updated', '=', False]]],
                                                    {'fields': fields})

        if not pos_sessions:
            print("Tidak ada sesi yang ditemukan untuk ditransfer.")
            return

        # Pre-fetch config_id data
        config_ids = [record.get('config_id')[0] if isinstance(record.get('config_id'), list) else record.get('config_id') for record in pos_sessions]
        config_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                    self.source_client.uid, self.source_client.password,
                                                    'pos.config', 'search_read',
                                                    [[['id', 'in', config_ids]]],
                                                    {'fields': ['id', 'id_mc']})
        config_source_dict = {config['id']: config['id_mc'] for config in config_source}

        for sessions in pos_sessions:
            name = sessions.get('name')
            state = sessions.get('state')
            start_at = sessions.get('start_at')
            stop_at = sessions.get('stop_at')

            config_id = sessions.get('config_id')

            # Convert config_id to int if it's available
            config_id = int(config_id[0]) if isinstance(config_id, list) else int(config_id) if config_id else None
            # Use the mapping from config_source_dict for config_id
            config_id = config_source_dict.get(config_id) if config_id else None

            # print(config_id)

            if not state:
                print(f"Status sesi {name} tidak valid.")
                continue

            # Fetch the corresponding session on the target client based on the session name and config_id
            source_session = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        model_name, 'search_read',
                                                        [[['name_session_pos', '=', str(name)]]],  # Added config_id
                                                        {'fields': ['state'], 'limit': 1})

            if not source_session:
                print(f"Sesi dengan nama {name} dan config_id {config_id} tidak ditemukan di sumber.")
                continue

            # Update the state on the target client
            session_id = source_session[0]['id']

            update_result = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password,
                                                        model_name, 'write',
                                                        [[session_id], {'state': state, 'start_at': start_at, 'stop_at': stop_at,
                                                                        'is_updated': True}])

            self.source_client.call_odoo(
                    'object', 'execute_kw', self.source_client.db,
                    self.source_client.uid, self.source_client.password,
                    'pos.session', 'write',
                    [[sessions['id']], {'is_updated': True}],
            )

            # if update_result:
            #     message_succes = f"Berhasil mengupdate sesi {name} dengan status {state}."
            #     self.set_log_mc.create_log_note_success(sessions, 'Update Session', message_succes, sessions['write_date'])
            #     self.set_log_ss.create_log_note_success(sessions, 'Update Session', message_succes, sessions['write_date'])
            # else:
            #     message_exception = f"Gagal mengupdate sesi {name}."
            #     self.set_log_mc.create_log_note_failed(sessions, 'Update Session', message_exception, sessions['write_date'])
            #     self.set_log_ss.create_log_note_failed(sessions, 'Update Session', message_exception, sessions['write_date'])

    def create_loyalty_point_ss_to_mc(self, model_name, fields, description, date_from, date_to):
        id_program = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                self.source_client.uid, self.source_client.password,
                                                model_name, 'search_read',
                                                [[['program_type', '=', 'loyalty']]],
                                                {'fields': fields})

        for res in id_program:
            programs = res.get('id', False)

            loyalty_points = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'loyalty.card', 'search_read',
                                                        [[['program_id', '=', int(programs)]]],
                                                        {'fields': ['code', 'points_display', 'expiration_date', 'program_id', 'currency_id', 'partner_id', 'source_pos_order_id', 'points']})

            pos_order_ids = {record.get('source_pos_order_id')[0] for record in loyalty_points if record.get('source_pos_order_id')}
            pos_orders = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                    self.source_client.uid, self.source_client.password,
                                                    'pos.order', 'search_read',
                                                    [[['id', 'in', list(pos_order_ids)]]],
                                                    {'fields': ['id', 'vit_trxid', 'name']})

            pos_order_map = {order['id']: order['name'] for order in pos_orders}

            program_ids = {record.get('program_id')[0] for record in loyalty_points if record.get('program_id')}
            programs_data = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'loyalty.program', 'search_read',
                                                        [[['id', 'in', list(program_ids)]]],
                                                        {'fields': ['id', 'name']})

            program_map = {program['id']: program['name'] for program in programs_data}

            partner_ids = {record.get('partner_id')[0] for record in loyalty_points if record.get('partner_id')}
            partners_data = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'res.partner', 'search_read',
                                                        [[['id', 'in', list(partner_ids)]]],
                                                        {'fields': ['id', 'customer_code']})

            partner_map = {partner['id']: partner['customer_code'] for partner in partners_data}

            order_references = {}
            program_id_sets = {}
            partner_id_sets = {}

            for record in loyalty_points:
                source_pos_order_id = record.get('source_pos_order_id')
                if source_pos_order_id and source_pos_order_id[0] not in order_references:
                    order_ref = pos_order_map.get(source_pos_order_id[0])
                    if order_ref:
                        order_reference = self.target_client.call_odoo(
                            'object', 'execute_kw', self.target_client.db,
                            self.target_client.uid, self.target_client.password,
                            'pos.order', 'search_read',
                            [[['name', '=', order_ref]]],
                            {'fields': ['id'], 'limit': 1},
                        )
                        order_references[source_pos_order_id[0]] = order_reference[0]['id'] if order_reference else False

                program_id = record.get('program_id')
                if program_id and program_id[0] not in program_id_sets:
                    program_id_new = program_map.get(program_id[0])
                    program_id_set = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                self.target_client.uid, self.target_client.password,
                                                                'loyalty.program', 'search_read',
                                                                [[['name', '=', program_id_new]]],
                                                                {'fields': ['id'], 'limit': 1})
                    program_id_sets[program_id[0]] = program_id_set[0]['id'] if program_id_set else False

                partner_id = record.get('partner_id')
                if partner_id and partner_id[0] not in partner_id_sets:
                    partner_id_new = partner_map.get(partner_id[0])
                    partner_id_set = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                self.target_client.uid, self.target_client.password,
                                                                'res.partner', 'search_read',
                                                                [[['customer_code', '=', partner_id_new]]],
                                                                {'fields': ['id'], 'limit': 1})
                    partner_id_sets[partner_id[0]] = partner_id_set[0]['id'] if partner_id_set else False

            def process_loyalty_point(record):
                existing_loyalty_points_mc = self.target_client.call_odoo(
                    'object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password,
                    'loyalty.card', 'search_read',
                    [[['vit_trxid', '=', record['code']]]],
                    {'fields': ['id']},
                )
                if not existing_loyalty_points_mc:
                    code = record.get('code')
                    expiration_date = record.get('expiration_date')
                    points = record.get('points')
                    points_display = record.get('points_display')

                    order_id = order_references.get(record.get('source_pos_order_id')[0], False) if record.get('source_pos_order_id') else False
                    program_id = program_id_sets.get(record.get('program_id')[0], False) if record.get('program_id') else False
                    partner_id = partner_id_sets.get(record.get('partner_id')[0], False) if record.get('partner_id') else False

                    data_loyalty_mc = {
                        'expiration_date': expiration_date,
                        'points': points,
                        'points_display': points_display,
                        'source_pos_order_id': order_id,
                        'program_id': program_id,
                        'partner_id': partner_id,
                        'vit_trxid': record.get('code'),
                    }

                    try:
                        self.target_client.call_odoo(
                            'object', 'execute_kw', self.target_client.db,
                            self.target_client.uid, self.target_client.password,
                            'loyalty.card', 'create',
                            [data_loyalty_mc],
                        )
                        print(f"Loyalty dengan ID {record['code']} telah dibuat di target_client.")
                    except Exception as e:
                        print(f"Terjadi kesalahan saat memperbarui loyalty: {e}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                for i in range(0, len(loyalty_points), 100):
                    batch = loyalty_points[i:i + 100]
                    executor.map(process_loyalty_point, batch)

    def update_loyalty_point_ss_to_mc(self, model_name, fields, description, date_from, date_to):
        id_program = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                    self.source_client.uid, self.source_client.password,
                                                    model_name, 'search_read',
                                                    [[['program_type', 'in', ['loyalty', 'coupons']]]],
                                                    {'fields': fields})

        for res in id_program:
            programs = res.get('id', False)

            loyalty_points = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'loyalty.card', 'search_read',
                                                        [[['program_id', '=', int(programs)]]],
                                                        {'fields': ['code', 'points_display', 'expiration_date', 'program_id', 'currency_id', 'partner_id', 'source_pos_order_id', 'points']})

            pos_order_ids = {record.get('source_pos_order_id')[0] for record in loyalty_points if record.get('source_pos_order_id')}
            pos_orders = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                    self.source_client.uid, self.source_client.password,
                                                    'pos.order', 'search_read',
                                                    [[['id', 'in', list(pos_order_ids)]]],
                                                    {'fields': ['id', 'vit_trxid', 'name']})

            pos_order_map = {order['id']: order['name'] for order in pos_orders}

            program_ids = {record.get('program_id')[0] for record in loyalty_points if record.get('program_id')}
            programs_data = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'loyalty.program', 'search_read',
                                                        [[['id', 'in', list(program_ids)]]],
                                                        {'fields': ['id', 'name']})

            program_map = {program['id']: program['name'] for program in programs_data}

            partner_ids = {record.get('partner_id')[0] for record in loyalty_points if record.get('partner_id')}
            partners_data = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'res.partner', 'search_read',
                                                        [[['id', 'in', list(partner_ids)]]],
                                                        {'fields': ['id', 'customer_code']})

            partner_map = {partner['id']: partner['customer_code'] for partner in partners_data}

            order_references = {}
            program_id_sets = {}
            partner_id_sets = {}

            for record in loyalty_points:
                source_pos_order_id = record.get('source_pos_order_id')
                if source_pos_order_id and source_pos_order_id[0] not in order_references:
                    order_ref = pos_order_map.get(source_pos_order_id[0])

                    if order_ref:
                        order_reference = self.target_client.call_odoo(
                            'object', 'execute_kw', self.target_client.db,
                            self.target_client.uid, self.target_client.password,
                            'pos.order', 'search_read',
                            [[['name', '=', order_ref]]],
                            {'fields': ['id'], 'limit': 1},
                        )
                        order_references[source_pos_order_id[0]] = order_reference[0]['id'] if order_reference else False

                program_id = record.get('program_id')
                if program_id and program_id[0] not in program_id_sets:
                    program_id_new = program_map.get(program_id[0])
                    program_id_set = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'loyalty.program', 'search_read',
                                                                    [[['name', '=', program_id_new]]],
                                                                    {'fields': ['id'], 'limit': 1})
                    program_id_sets[program_id[0]] = program_id_set[0]['id'] if program_id_set else False

                partner_id = record.get('partner_id')
                if partner_id and partner_id[0] not in partner_id_sets:
                    partner_id_new = partner_map.get(partner_id[0])
                    partner_id_set = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                    self.target_client.uid, self.target_client.password,
                                                                    'res.partner', 'search_read',
                                                                    [[['customer_code', '=', partner_id_new]]],
                                                                    {'fields': ['id'], 'limit': 1})
                    partner_id_sets[partner_id[0]] = partner_id_set[0]['id'] if partner_id_set else False

            def process_loyalty_point(record):
                existing_loyalty_points_mc = self.target_client.call_odoo(
                    'object', 'execute_kw', self.target_client.db,
                    self.target_client.uid, self.target_client.password,
                    'loyalty.card', 'search_read',
                    [[['vit_trxid', '=', record['code']]]],
                    {'fields': ['id']},
                )
                if not existing_loyalty_points_mc:
                    loyalty_id = existing_loyalty_points_mc[0]['id']
                    code = record.get('code')
                    expiration_date = record.get('expiration_date')
                    points = record.get('points')
                    points_display = record.get('points_display')

                    order_id = order_references.get(record.get('source_pos_order_id')[0], False) if record.get('source_pos_order_id') else False
                    program_id = program_id_sets.get(record.get('program_id')[0], False) if record.get('program_id') else False
                    partner_id = partner_id_sets.get(record.get('partner_id')[0], False) if record.get('partner_id') else False

                    data_loyalty_mc = {
                        'expiration_date': expiration_date,
                        'points': points,
                        'points_display': points_display,
                        'source_pos_order_id': order_id,
                        'program_id': program_id,
                        'partner_id': partner_id,
                        'vit_trxid': record.get('code'),
                    }

                    try:
                        self.target_client.call_odoo(
                            'object', 'execute_kw', self.target_client.db,
                            self.target_client.uid, self.target_client.password,
                            'loyalty.card', 'write',
                            [[loyalty_id], data_loyalty_mc],
                        )
                        print(f"Loyalty dengan ID {loyalty_id} telah diperbarui di target_client.")
                    except Exception as e:
                        print(f"Terjadi kesalahan saat memperbarui loyalty: {e}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                for i in range(0, len(loyalty_points), 100):
                    batch = loyalty_points[i:i + 100]
                    executor.map(process_loyalty_point, batch)

    def validate_tsin_tsout(self, model_name, fields, description, date_from, date_to):
        """TS In yang sudah Done di Store -> samakan dokumen TS In di MC lalu validasi.

        Yang disamakan dari Store sebelum validate:
          stock.picking : scheduled_date, origin, note, Transfer Type (dicocokkan lewat nama),
                          vit_backdate_done (Date Done mengikuti Scheduled Date, lihat modul vit_backdate)
          stock.move    : product_uom_qty (Demand), quantity (Quantity), name, dicocokkan per produk
                          (default_code) sesuai urutan baris.
        Lokasi, gudang, dan operation type TIDAK disalin: ID-nya berbeda antara Store dan MC dan
        sudah benar sejak TS In dibuat di MC.
        """
        def call_src(model, method, args, kw=None):
            return self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                self.source_client.uid, self.source_client.password,
                                                model, method, args, kw or {})

        def call_mc(model, method, args, kw=None):
            return self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                self.target_client.uid, self.target_client.password,
                                                model, method, args, kw or {})

        def m2o_id(value):
            return value[0] if isinstance(value, (list, tuple)) and value else value

        def error_text(err):
            try:
                data = err.args[0]
                if isinstance(data, dict):
                    return (data.get('data') or {}).get('message') or data.get('message') or str(err)
            except Exception:
                pass
            return str(err)

        read_fields = ['name', 'partner_id', 'location_id', 'picking_type_id', 'location_dest_id',
                       'scheduled_date', 'date_done', 'origin', 'vit_trxid', 'note', 'move_ids_without_package']
        has_type_field = False
        try:
            has_type_field = 'vit_ts_transfer_type_id' in call_src(
                'stock.picking', 'fields_get', [['vit_ts_transfer_type_id']], {'attributes': ['type']})
        except Exception as e:
            print(f"Gagal cek field Transfer Type di Store: {error_text(e)}")
        if has_type_field:
            read_fields.append('vit_ts_transfer_type_id')

        TS_in_validates = call_src('stock.picking', 'search_read', [[
            ['picking_type_id.name', '=', 'TS In'],
            ['is_integrated', '=', True],
            ['is_updated', '=', False],
            ['state', '=', 'done'],
            ['write_date', '>=', date_from],
            ['write_date', '<=', date_to],
        ]], {'fields': read_fields})

        if not TS_in_validates:
            print("Tidak ada TS In yang ditemukan di target.")
            return

        # === Data pendukung sekali ambil ===
        store_moves = call_src('stock.move', 'search_read',
                               [[['picking_id', 'in', [ts['id'] for ts in TS_in_validates]], ['state', '!=', 'cancel']]],
                               {'fields': ['picking_id', 'product_id', 'product_uom_qty', 'quantity', 'name'],
                                'order': 'id'})
        store_moves_by_picking = {}
        for mv in store_moves:
            store_moves_by_picking.setdefault(m2o_id(mv['picking_id']), []).append(mv)

        store_product_ids = list({m2o_id(mv['product_id']) for mv in store_moves if mv.get('product_id')})
        store_code = {p['id']: p.get('default_code') for p in call_src(
            'product.product', 'search_read', [[['id', 'in', store_product_ids]]],
            {'fields': ['id', 'default_code'], 'context': {'active_test': False}})} if store_product_ids else {}

        mc_type_map = {}
        type_names = sorted({ts['vit_ts_transfer_type_id'][1] for ts in TS_in_validates
                             if isinstance(ts.get('vit_ts_transfer_type_id'), list)})
        if type_names:
            for tp in call_mc('transfer.type', 'search_read',
                              [[['name', 'in', type_names], ['active', 'in', [True, False]]]],
                              {'fields': ['id', 'name']}):
                mc_type_map[tp['name']] = tp['id']
            for name in type_names:
                if name not in mc_type_map:
                    try:
                        mc_type_map[name] = call_mc('transfer.type', 'create', [{'name': name}])
                    except Exception as e:
                        print(f"Gagal membuat Transfer Type '{name}' di MC: {error_text(e)}")

        for ts in TS_in_validates:
            vit_trxid = ts.get('vit_trxid', False)
            TS_in_needs_validate = call_mc('stock.picking', 'search_read', [[
                ['picking_type_id.name', '=', 'TS In'],
                ['name', '=', vit_trxid],
                ['state', '=', 'assigned'],
            ]], {'fields': ['id', 'name']})

            for ts_in in TS_in_needs_validate:
                ts_in_id = ts_in['id']
                write_date = None
                step = 'menyiapkan data'
                try:
                    start_time = time.time()

                    # --- stock.picking ---
                    step = 'update header TS In'
                    # Nilai kosong di Store tidak menghapus isi MC (mis. origin = nomor TS Out)
                    picking_vals = {key: ts[key] for key in ('origin', 'note') if ts.get(key)}
                    if ts.get('scheduled_date'):
                        picking_vals['scheduled_date'] = ts['scheduled_date']
                        picking_vals['vit_backdate_done'] = True
                    if has_type_field:
                        type_name = ts['vit_ts_transfer_type_id'][1] if isinstance(
                            ts.get('vit_ts_transfer_type_id'), list) else False
                        if type_name and mc_type_map.get(type_name):
                            picking_vals['vit_transfer_type_id'] = mc_type_map[type_name]
                    call_mc('stock.picking', 'write', [[ts_in_id], picking_vals])

                    # --- stock.move: cocokkan per default_code, urut baris ---
                    step = 'update baris produk TS In'
                    mc_moves = call_mc('stock.move', 'search_read',
                                       [[['picking_id', '=', ts_in_id], ['state', 'not in', ['done', 'cancel']]]],
                                       {'fields': ['id', 'product_id'], 'order': 'id'})
                    mc_product_ids = list({m2o_id(m['product_id']) for m in mc_moves})
                    mc_code = {p['id']: p.get('default_code') for p in call_mc(
                        'product.product', 'read', [mc_product_ids, ['default_code']])} if mc_product_ids else {}
                    mc_queue = {}
                    for m in mc_moves:
                        mc_queue.setdefault(mc_code.get(m2o_id(m['product_id'])), []).append(m['id'])

                    unmatched = []
                    for mv in store_moves_by_picking.get(ts['id'], []):
                        code = store_code.get(m2o_id(mv.get('product_id')))
                        queue = mc_queue.get(code)
                        if not code or not queue:
                            unmatched.append(code or (mv.get('product_id') or [None, '?'])[1])
                            continue
                        call_mc('stock.move', 'write', [[queue.pop(0)], {
                            'product_uom_qty': mv.get('product_uom_qty') or 0.0,
                            'quantity': mv.get('quantity') or 0.0,
                            'name': mv.get('name') or False,
                        }])
                    if unmatched:
                        raise Exception(f"produk di TS In Store tidak ada di TS In MC: {', '.join(map(str, unmatched))}")

                    step = 'validate TS In di MC'
                    call_mc('stock.picking', 'button_validate', [[ts_in_id]])

                    step = 'menandai TS In di Store sebagai updated'
                    call_src('stock.picking', 'write', [[ts['id']], {'is_updated': True}])

                    print(f"TS In with ID {ts_in_id} has been updated & validated.")
                    end_time = time.time()
                    write_date = self.get_write_date(model_name, ts_in_id)
                    self.set_log_mc.create_log_note_success(ts_in, start_time, end_time, end_time - start_time, 'TS Out/TS In', write_date)
                    self.set_log_ss.create_log_note_success(ts_in, start_time, end_time, end_time - start_time, 'TS Out/TS In', write_date)
                except Exception as e:
                    message_exception = f"Gagal {step} {ts_in.get('name')} (ID {ts_in_id}): {error_text(e)}"
                    print(message_exception)
                    self.set_log_mc.create_log_note_failed(ts_in, 'TS Out/TS In', message_exception, write_date)
                    self.set_log_ss.create_log_note_failed(ts_in, 'TS Out/TS In', message_exception, write_date)

    def transfer_end_shift_from_store(self, model_name, fields, description):
        try:
            # Fetching the data
            end_shift_store = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                    self.source_client.uid, self.source_client.password,
                                                                    model_name, 'search_read',
                                                                    [[['state', '=', 'finished'], ['is_integrated', '=', False]]],
                                                                    {'fields': fields})

            if not end_shift_store:
                print("Semua shift telah diproses.")
                return

            cashier_ids = [record.get('cashier_id')[0] if isinstance(record.get('cashier_id'), list) else record.get('cashier_id') for record in end_shift_store]
            session_ids = [record.get('session_id')[0] if isinstance(record.get('session_id'), list) else record.get('session_id') for record in end_shift_store]

            cashier_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'hr.employee', 'search_read',
                                                        [[['id', 'in', cashier_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            cashier_source_dict = {employee['id']: employee['id_mc'] for employee in cashier_source}

            # Fetch sessions
            sessions_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.session', 'search_read',
                                                        [[['id', 'in', session_ids]]],
                                                        {'fields': ['id', 'id_mc']})
            sessions_source_dict = {session['id']: session['id_mc'] for session in sessions_source}

            end_shift_ids = [record['id'] for record in end_shift_store]
            end_shift_lines = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'end.shift.line', 'search_read',
                                                        [[['end_shift_id', 'in', end_shift_ids]]],
                                                        {'fields': ['end_shift_id', 'payment_date', 'payment_method_id', 'amount', 'expected_amount', 'amount_difference']})

            # Create dictionaries for quick lookup
            end_shift_lines_dict = {}
            for line in end_shift_lines:
                end_shift_id = line['end_shift_id'][0]
                if end_shift_id not in end_shift_lines_dict:
                    end_shift_lines_dict[end_shift_id] = []
                end_shift_lines_dict[end_shift_id].append(line)

            # Pre-fetch existing end shifts in target
            existing_end_shift_dict = {}
            for record in end_shift_store:
                existing_end_shift = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                        self.target_client.uid, self.target_client.password,
                                                                        'end.shift', 'search_read',
                                                                        [[['doc_num', '=', record.get('doc_num')]]],
                                                                        {'fields': ['id'], 'limit': 1})
                if existing_end_shift:
                    existing_end_shift_dict[record['id']] = existing_end_shift[0]['id']

            payment_method_ids = [payment['payment_method_id'][0] for payment in end_shift_lines if payment.get('payment_method_id')]
            payment_method_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                                self.source_client.uid, self.source_client.password,
                                                                'pos.payment.method', 'search_read',
                                                                [[['id', 'in', payment_method_ids]]],
                                                                {'fields': ['id', 'id_mc', 'name'], 'context': {'active_test': False}})
            payment_method_source_dict = {payment['id']: payment['id_mc'] for payment in payment_method_source}

            def process_record_endshift(record):
                if record['id'] in existing_end_shift_dict:
                    print(f"End Shift {record['doc_num']} sudah diproses.")
                    return

                end_shift_lines = end_shift_lines_dict.get(record['id'], [])
                end_shift_line_ids = []
                missing_payment_methods = []

                for line in end_shift_lines:
                    payment_method_id_src = line.get('payment_method_id')
                    if not payment_method_id_src:
                        continue

                    payment_method_id = payment_method_source_dict.get(
                        payment_method_id_src[0] if isinstance(payment_method_id_src, list) else payment_method_id_src,
                    )
                    if not payment_method_id:
                        missing_payment_methods.append(str(payment_method_id_src))
                        continue

                    # ⬇️ Gunakan amount dari source (bukan expected saja)
                    end_shift_line_data = {
                        'payment_date': line.get('payment_date'),
                        'payment_method_id': int(payment_method_id),
                        'expected_amount': line.get('expected_amount'),
                        'amount': line.get('amount'),  # 👉 Injected from source
                    }
                    end_shift_line_ids.append((0, 0, end_shift_line_data))

                if missing_payment_methods:
                    message = f"Terdapat metode pembayaran tidak ditemukan: {', '.join(missing_payment_methods)}"
                    print(message)
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'End Shift', message, write_date)
                    self.set_log_ss.create_log_note_failed(record, 'End Shift', message, write_date)
                    return

                cashier_id = cashier_source_dict.get(
                    record.get('cashier_id')[0] if isinstance(record.get('cashier_id'), list) else record.get('cashier_id'))
                session_id = sessions_source_dict.get(
                    record.get('session_id')[0] if isinstance(record.get('session_id'), list) else record.get('session_id'))

                if not cashier_id or not session_id:
                    print(f"Data tidak lengkap untuk shift ID {record.get('id')} dilewati.")
                    return

                end_shift_data = {
                    'doc_num': record.get('doc_num'),
                    'cashier_id': int(cashier_id),
                    'session_id': int(session_id),
                    'start_date': record.get('start_date'),
                    'end_date': record.get('end_date'),
                    'modal': record.get('modal'),
                    # Field di MC bernama vit_notes (wajib diisi) -> fallback '-' kalau kosong di store
                    'vit_notes': record.get('vit_notes') or '-',
                    'line_ids': end_shift_line_ids,
                }

                try:
                    start_time = time.time()
                    print(f"Creating end.shift: {end_shift_data}")
                    new_end_shift_id = self.target_client.call_odoo('object', 'execute_kw',
                        self.target_client.db, self.target_client.uid, self.target_client.password,
                        'end.shift', 'create', [end_shift_data])

                    if not new_end_shift_id:
                        raise Exception("End Shift gagal dibuat.")

                    print(f"Created end.shift ID {new_end_shift_id}")

                    # 🔁 Call action_close
                    self.target_client.call_odoo('object', 'execute_kw',
                        self.target_client.db, self.target_client.uid, self.target_client.password,
                        'end.shift', 'action_close', [[new_end_shift_id]])

                    print(f"action_close executed for ID {new_end_shift_id}")

                    # 🔁 Call action_finish
                    self.target_client.call_odoo('object', 'execute_kw',
                        self.target_client.db, self.target_client.uid, self.target_client.password,
                        'end.shift', 'action_finish', [[new_end_shift_id]])

                    print(f"action_finish executed for ID {new_end_shift_id}")

                    self.source_client.call_odoo('object', 'execute_kw',
                        self.source_client.db, self.source_client.uid, self.source_client.password,
                        'end.shift', 'write', [[record['id']], {'is_integrated': True}])

                    print(f"Shift ID {record['id']} marked as integrated.")

                    end_time = time.time()
                    duration = end_time - start_time
                    write_date = self.get_write_date(model_name, record['id'])

                    self.set_log_mc.create_log_note_success(record, start_time, end_time, duration, 'End Shift', write_date)
                    self.set_log_ss.create_log_note_success(record, start_time, end_time, duration, 'End Shift', write_date)

                except Exception as e:
                    print(f"Error saat proses shift: {str(e)}")
                    write_date = self.get_write_date(model_name, record['id'])
                    self.set_log_mc.create_log_note_failed(record, 'End Shift', str(e), write_date)
                    self.set_log_ss.create_log_note_failed(record, 'End Shift', str(e), write_date)

            # Use ThreadPoolExecutor to process records in parallel
            with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
                futures = [executor.submit(process_record_endshift, record) for record in end_shift_store]
                concurrent.futures.wait(futures)

        except Exception as e:
            print(f"Error during processing: {e}")

    def debug_taxes(self, model_name, fields, description):
        tax_source = self.source_client.call_odoo(
            'object', 'execute_kw', self.source_client.db,
            self.source_client.uid, self.source_client.password,
            model_name, 'search_read',
            [[]],
            {'fields': fields},
        )

        tax_ids = []
        for rec in tax_source:
            name = rec.get('name')
            print(name)

            tax_target = self.target_client.call_odoo(
                'object', 'execute_kw', self.target_client.db,
                self.target_client.uid, self.target_client.password,
                'account.tax', 'search_read',
                [[['name', '=', name]]],
                {'fields': ['id']},
            )

            if tax_target:  # Check if the list is not empty
                tax_ids.append(tax_target[0]['id'])

                print(tax_ids)

    def debug_operatin_type(self, model_name, fields, description):
        operatin_type_source = self.source_client.call_odoo(
            'object', 'execute_kw', self.source_client.db,
            self.source_client.uid, self.source_client.password,
            model_name, 'search_read',
            [[['complete_name', '=', "JB/Stock"]]],
            {'fields': fields},
        )

        print(operatin_type_source)

    def update_integrated(self, model_name, fields, description):
        # Mengambil data dari Odoo
        config_source = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        model_name, 'search_read',
                                                        [[['is_integrated', '=', False]]],
                                                        {'fields': fields})

        # Mengambil ID dari data yang didapat
        ids_to_update = [record['id'] for record in config_source]

        # Memperbarui is_integrated menjadi True untuk semua ID yang didapat
        if ids_to_update:
            update_result = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password,
                                                        'pos.session', 'write',
                                                        [ids_to_update, {'is_integrated': True}])

            if update_result:
                print("Update successful for IDs:", ids_to_update)
            else:
                print("Failed to update records.")
        else:
            print("No records found to update.")

    def update_status_order_pos(self, model_name, fields, description):
        # Mengambil data dari Odoo
        config_source = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                    self.target_client.uid, self.target_client.password,
                                                    model_name, 'search_read',
                                                    [[['state', '=', 'paid']]],
                                                    {'fields': fields})

        # Mengambil ID dari data yang didapat
        ids_to_update = [record['id'] for record in config_source]

        # Memperbarui is_integrated menjadi True untuk semua ID yang didapat
        if ids_to_update:
            # Loop through each ID to update
            for order_id in ids_to_update:
                try:
                    update_result = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                                self.target_client.uid, self.target_client.password,
                                                                'pos.order', 'action_pos_order_invoice',
                                                                [[order_id]])

                    if update_result:
                        print(f"Update successful for ID: {order_id}")
                    else:
                        print(f"Failed to update record with ID: {order_id}")
                except Exception as e:
                    print(f"Error updating record with ID {order_id}: {e}")
        else:
            print("No records found to update.")

    def create_data_transaksi(self, model, record, modul):
        try:
            record['invoice_line_ids'] = self.transfer_invoice_lines(record['id'], 'account.move.line')
            start_time = time.time()
            self.source_client.call_odoo('object', 'execute_kw', self.source_client.db, self.source_client.uid,
                                         self.source_client.password, model, 'create', [record])
            end_time = time.time()
            duration = end_time - start_time

            self.set_log_mc.create_log_note_success(record, modul)
            self.set_log_mc.create_log_runtime_odoo(start_time, end_time, duration, modul)  # masih ngelooping belum dikeluarin
            self.set_log_ss.create_log_note_success(record, modul)
            self.set_log_ss.create_log_runtime_odoo(start_time, end_time, duration, modul)
        except Exception as e:
            sync_status = f"An error occurred while create data transaksi: {e}"
            print(sync_status)

    def get_write_uid_data(self, model):
        try:
            write_uid_data = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password, model,
                                                        'search_read', [[]], {'fields': ['write_uid']})
            return write_uid_data
        except Exception as e:
            print(f"An error occured while get write uid data: {e}")
            return None

    def get_write_date(self, model, id):
        try:
            write_date = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password, model,
                                                        'search_read', [[['id', '=', id]]], {'fields': ['write_date']})
            if write_date:
                write_date_value = write_date[0]['write_date']
                return write_date_value
        except Exception as e:
            print(f"Error occurred when get write date: {e}")


_LOG_KEY_FALLBACK_FIELDS = ('vit_trxid', 'name', 'code', 'complete_name', 'default_code', 'ref',
                            'display_name', 'login', 'barcode')
_LOG_KEY_M2O_FIELDS = ('product_id', 'product_tmpl_id', 'order_id', 'move_id', 'picking_id',
                       'session_id', 'pricelist_id', 'partner_id')


def log_doc_key(record, priority=('name', 'vit_trxid', 'code', 'complete_name')):
    """Nomor dokumen untuk field Transaction Key (vit_trx_key) di Log Note.
    record boleh string (dipakai apa adanya) atau dict hasil search_read."""
    if record is None or record is False:
        return None
    if not isinstance(record, dict):
        return str(record)
    for field in tuple(priority) + _LOG_KEY_FALLBACK_FIELDS:
        value = record.get(field)
        if isinstance(value, (list, tuple)):
            value = value[1] if len(value) > 1 else None
        if value not in (None, False, ''):
            return str(value)
    for field in _LOG_KEY_M2O_FIELDS:
        value = record.get(field)
        if isinstance(value, (list, tuple)) and len(value) > 1 and value[1]:
            return str(value[1])
    if record.get('id'):
        return f"id {record['id']}"
    return None


class SetLogMC:
    def __init__(self, source_client):
        self.source_client = source_client

    def log_record_success(self, record, start_time, end_time, duration, modul, write_date):
        gmt_7_now = datetime.now() - timedelta(hours=7)  # Odoo menggunakan UTC, belum diatur zona waktunya
        gmt_7_start_time = datetime.fromtimestamp(start_time) - timedelta(hours=7)
        gmt_7_end_time = datetime.fromtimestamp(end_time) - timedelta(hours=7)
        record_log_success = {
            'vit_doc_type': modul,
            'vit_trx_key': record.get('name'),
            'vit_trx_date': write_date,
            'vit_sync_date': gmt_7_now.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_sync_status': 'Success',
            'vit_sync_desc': f"Data yang masuk: {record}",
            'vit_start_sync': gmt_7_start_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_end_sync': gmt_7_end_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_duration': f"{duration:.2f} second",
        }
        return record_log_success

    def log_update_record_success(self, record, record_id, updated_fields, start_time, end_time, duration, modul, write_date):
        gmt_7_now = datetime.now() - timedelta(hours=7)  # Odoo menggunakan UTC, belum diatur zona waktunya
        gmt_7_start_time = datetime.fromtimestamp(start_time) - timedelta(hours=7)
        gmt_7_end_time = datetime.fromtimestamp(end_time) - timedelta(hours=7)
        record_log_success = {
            'vit_doc_type': f"Update: {modul}",
            'vit_trx_key': record.get('name'),
            'vit_trx_date': write_date,
            'vit_sync_date': gmt_7_now.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_sync_status': 'Success',
            'vit_sync_desc': f"Data yang diupdate: id {record_id},  {updated_fields}",
            'vit_start_sync': gmt_7_start_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_end_sync': gmt_7_end_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_duration': f"{duration:.2f} second",
        }
        return record_log_success

    def log_record_failed(self, record, modul, sync_status, write_date):
        gmt_7_now = datetime.now() - timedelta(hours=7)  # Odoo menggunakan UTC, belum diatur zona waktunya

        if isinstance(sync_status, str) is False:
            sync_status = sync_status.args[0]
            sync_status = sync_status['data']['message']

        record_log_failed = {
            'vit_doc_type': modul,
            'vit_trx_key': log_doc_key(record),
            'vit_trx_date': write_date,
            'vit_sync_date': gmt_7_now.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_sync_status': 'Failed',
            'vit_sync_desc': sync_status,
        }
        return record_log_failed

    def delete_data_log(self):
        try:
            filter_domain = [['vit_code_type', '=', 'Master']]
            data_logruntime = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                           self.source_client.uid, self.source_client.password,
                                                           'log.code.runtime', 'search_read', [filter_domain],
                                                           {'fields': ['id'], 'limit': 1})
            for record in data_logruntime:
                record_id = record['id']
                self.source_client.call_odoo('object', 'execute_kw', self.source_client.db, self.source_client.uid,
                                             self.source_client.password, 'log.code.runtime', 'unlink', [[record_id]])
                print(f"Deleted record with ID: {record_id}")
        except Exception as e:
            print(f"An error occurred while deleting data: {e}")

    def create_log_note_success(self, record, start_time, end_time, duration, modul, write_date):
        try:
            log_record = self.log_record_success(record, start_time, end_time, duration, modul, write_date)
            self.source_client.call_odoo('object', 'execute_kw', self.source_client.db, self.source_client.uid,
                                         self.source_client.password, 'log.note', 'create', [log_record])
            print(f"Data log note yang masuk: {log_record}")
        except Exception as e:
            print(f"An error occurred while creating log note: {e}")

    def create_log_note_update_success(self, record, record_id, updated_fields, start_time, end_time, duration, modul, write_date):
        try:
            log_record = self.log_update_record_success(record, record_id, updated_fields, start_time, end_time, duration, modul, write_date)
            self.source_client.call_odoo('object', 'execute_kw', self.source_client.db, self.source_client.uid,
                                         self.source_client.password, 'log.note', 'create', [log_record])
            print(f"Data log note yang masuk: {log_record}")
        except Exception as e:
            print(f"An error occurred while creating log note: {e}")

    def create_log_note_failed(self, record, modul, sync_status, write_date):
        try:
            log_record = self.log_record_failed(record, modul, sync_status, write_date)
            log_record_existing = self.get_log_note_failed(log_record['vit_trx_key'], log_record['vit_sync_desc'])
            if not log_record_existing:
                self.source_client.call_odoo('object', 'execute_kw', self.source_client.db, self.source_client.uid,
                                            self.source_client.password, 'log.note', 'create', [log_record])
                print(f"Data log note yang masuk: {log_record}")
        except Exception as e:
            print(f"An error occurred while creating log note: {e}")

    def get_log_note_failed(self, key, desc):
        log_note_failed = self.source_client.call_odoo('object', 'execute_kw', self.source_client.db,
                                                        self.source_client.uid, self.source_client.password, 'log.note',
                                                        'search_read', [[['vit_trx_key', '=', key], ['vit_sync_desc', '=', desc], ['vit_sync_status', '=', 'Failed']]])
        return log_note_failed


class SetLogSS:
    def __init__(self, target_client):
        self.target_client = target_client

    def log_record_success(self, record, start_time, end_time, duration, modul, write_date):
        gmt_7_now = datetime.now() - timedelta(hours=7)  # Odoo menggunakan UTC, belum diatur zona waktunya
        gmt_7_start_time = datetime.fromtimestamp(start_time) - timedelta(hours=7)
        gmt_7_end_time = datetime.fromtimestamp(end_time) - timedelta(hours=7)
        record_log_success = {
            'vit_doc_type': modul,
            'vit_trx_key': record.get('name'),
            'vit_trx_date': write_date,
            'vit_sync_date': gmt_7_now.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_sync_status': 'Success',
            'vit_sync_desc': f"Data yang masuk: {record}",
            'vit_start_sync': gmt_7_start_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_end_sync': gmt_7_end_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_duration': f"{duration:.2f} second",
        }
        return record_log_success

    def log_update_record_success(self, record, record_id, updated_fields, start_time, end_time, duration, modul, write_date):
        gmt_7_now = datetime.now() - timedelta(hours=7)  # Odoo menggunakan UTC, belum diatur zona waktunya
        gmt_7_start_time = datetime.fromtimestamp(start_time) - timedelta(hours=7)
        gmt_7_end_time = datetime.fromtimestamp(end_time) - timedelta(hours=7)
        record_log_success = {
            'vit_doc_type': f"Update: {modul}",
            'vit_trx_key': record.get('name'),
            'vit_trx_date': write_date,
            'vit_sync_date': gmt_7_now.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_sync_status': 'Success',
            'vit_sync_desc': f"Data yang diupdate: id {record_id},  {updated_fields}",
            'vit_start_sync': gmt_7_start_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_end_sync': gmt_7_end_time.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_duration': f"{duration:.2f} second",
        }
        return record_log_success

    def log_record_failed(self, record, modul, sync_status, write_date):
        gmt_7_now = datetime.now() - timedelta(hours=7)  # Odoo menggunakan UTC, belum diatur zona waktunya

        if isinstance(sync_status, str) is False:
            sync_status = sync_status.args[0]
            sync_status = sync_status['data']['message']

        record_log_failed = {
            'vit_doc_type': modul,
            'vit_trx_key': log_doc_key(record),
            'vit_trx_date': write_date,
            'vit_sync_date': gmt_7_now.strftime('%Y-%m-%d %H:%M:%S'),
            'vit_sync_status': 'Failed',
            'vit_sync_desc': sync_status,
        }
        return record_log_failed

    def delete_data_log(self):
        try:
            filter_domain = [['vit_code_type', '=', 'Master']]
            data_logruntime = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                           self.target_client.uid, self.target_client.password,
                                                           'log.code.runtime', 'search_read', [filter_domain],
                                                           {'fields': ['id'], 'limit': 1})
            for record in data_logruntime:
                record_id = record['id']
                self.target_client.call_odoo('object', 'execute_kw', self.target_client.db, self.target_client.uid,
                                             self.target_client.password, 'log.code.runtime', 'unlink', [[record_id]])
                print(f"Deleted record with ID: {record_id}")
        except Exception as e:
            print(f"An error occurred while deleting data: {e}")

    def create_log_note_success(self, record, start_time, end_time, duration, modul, write_date):
        try:
            log_record = self.log_record_success(record, start_time, end_time, duration, modul, write_date)
            self.target_client.call_odoo('object', 'execute_kw', self.target_client.db, self.target_client.uid,
                                         self.target_client.password, 'log.note', 'create', [log_record])
            print(f"Data log note yang masuk: {log_record}")
        except Exception as e:
            print(f"An error occurred while creating log note: {e}")

    def create_log_note_update_success(self, record, record_id, updated_fields, start_time, end_time, duration, modul, write_date):
        try:
            log_record = self.log_update_record_success(record, record_id, updated_fields, start_time, end_time, duration, modul, write_date)
            self.target_client.call_odoo('object', 'execute_kw', self.target_client.db, self.target_client.uid,
                                         self.target_client.password, 'log.note', 'create', [log_record])
            print(f"Data log note yang masuk: {log_record}")
        except Exception as e:
            print(f"An error occurred while creating log note: {e}")

    def create_log_note_failed(self, record, modul, sync_status, write_date):
        try:
            log_record = self.log_record_failed(record, modul, sync_status, write_date)
            log_record_existing = self.get_log_note_failed(log_record['vit_trx_key'], log_record['vit_sync_desc'])
            if not log_record_existing:
                self.target_client.call_odoo('object', 'execute_kw', self.target_client.db, self.target_client.uid,
                                            self.target_client.password, 'log.note', 'create', [log_record])
                print(f"Data log note yang masuk: {log_record}")
        except Exception as e:
            print(f"An error occurred while creating log note: {e}")

    def get_log_note_failed(self, key, desc):
        log_note_failed = self.target_client.call_odoo('object', 'execute_kw', self.target_client.db,
                                                        self.target_client.uid, self.target_client.password, 'log.note',
                                                        'search_read', [[['vit_trx_key', '=', key], ['vit_sync_desc', '=', desc], ['vit_sync_status', '=', 'Failed']]])
        return log_note_failed
