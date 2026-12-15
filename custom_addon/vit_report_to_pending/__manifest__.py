{
    'name': 'Report TO Pending',
    'version': '17.0.1.0.1',
    'category': 'Inventory',
    'summary': 'Report Transfer Out Pending to Excel',
    'author': 'arybowo',
    'depends': ['stock', 'vit_transfer_request', 'report_xlsx'],
    'data': [
        'security/ir.model.access.csv',
        'data/status_data.xml',
        'views/wizard_view.xml',
    ],
    'installable': True,
    'auto_install': ['vit_transfer_request'],
}
