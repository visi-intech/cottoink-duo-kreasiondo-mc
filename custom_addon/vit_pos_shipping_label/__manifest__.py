{
    'name': 'VIT PoS Shipping Label',
    'version': '17.0.1.0.0',
    'category': 'Sales/Point of Sale',
    'summary': """Label Pengiriman untuk PoS Order""",
    'description': """
Menu Point of Sale > Orders > Label Pengiriman.

Pilih PoS Order, data pengirim (gudang store) dan penerima (customer / alamat
pengiriman) terisi otomatis, bisa diedit, lalu dicetak (PDF A6) sebanyak Jumlah
Copy, satu label per halaman.
    """,
    'author': 'Visi Intech',
    'company': 'Visi Intech',
    'maintainer': 'Visi Intech',
    'website': "https://www.Visi-Intech.com",
    'depends': ['point_of_sale'],
    'data': [
        'security/ir.model.access.csv',
        'reports/pos_order_shipping_label.xml',
        'views/pos_shipping_label_view.xml',
    ],
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
}
