{
    'name': 'Supplier Connector',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Purchase',
    'summary': "Send purchase orders to a supplier's API, get prices, stock and order status back",
    'depends': ['purchase_stock'],
    'data': [
        'security/ir.model.access.csv',
        'security/supplier_connector_security.xml',
        'data/ir_cron_data.xml',
        'views/supplier_message_views.xml',
        'views/supplier_connection_views.xml',
        'views/product_supplierinfo_views.xml',
        'views/purchase_order_views.xml',
    ],
    'author': 'Oleh Sofronov',
    'website': 'https://github.com/Dorstol/odoo-supplier-connector',
    'license': 'LGPL-3',
}
