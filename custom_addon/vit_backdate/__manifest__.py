{
    'name': 'VIT Backdate',
    'version': '17.0.1.0.0',
    'category': 'Inventory',
    'summary': 'Backdate SO, Delivery, Invoice, dan picking manual (opt-in) mengikuti tanggal dokumen',
    'description': """
Backdate (port dari versi Odoo 19 ke Odoo 17):

- Sale Order: Confirm tidak menimpa Order Date; Delivery & Invoice ikut Order Date.
- Delivery dari SO: Date Done, stock move, dan jurnal persediaan = Scheduled Date.
- Picking lain (Receipt, Internal, TS, Goods Receipt/Issue): opt-in lewat
  "Backdate Date Done" (otomatis tercentang kalau Scheduled Date diubah ke hari yang
  sudah lewat dari form).
""",
    'author': 'VISI',
    'depends': ['sale_stock', 'stock_account', 'account'],
    'data': [
        'views/stock_picking_views.xml',
    ],
    'installable': True,
    'application': False,
    'auto_install': False,
    'license': 'LGPL-3',
}
