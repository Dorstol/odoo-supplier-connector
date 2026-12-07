-- a copy of a production database must not send orders to real suppliers
UPDATE supplier_connection
   SET active = false;
