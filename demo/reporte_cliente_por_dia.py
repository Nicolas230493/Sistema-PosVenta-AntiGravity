"""
Cuánto se lleva un cliente por día (pedidos, unidades e importe), con el detalle de productos de un día.

Uso:
    python3 demo/reporte_cliente_por_dia.py ~/impulso-demo/impulso_demo.sqlite3
    python3 demo/reporte_cliente_por_dia.py ~/impulso-demo/impulso_demo.sqlite3 --dia 2026-11-02
    python3 demo/reporte_cliente_por_dia.py BASE --cliente "Bar El Trébol"
"""
import argparse
import sqlite3

# Las fechas se guardan en UTC; el comercio opera en Argentina (UTC-3)
LOCAL_DAY = "date(s.fecha_hora, '-3 hours')"

parser = argparse.ArgumentParser()
parser.add_argument('base')
parser.add_argument('--cliente', default='PedidosYa')
parser.add_argument('--dia', help='AAAA-MM-DD: muestra los productos que se llevó ese día')
args = parser.parse_args()

db = sqlite3.connect(args.base)
base = f"""FROM sales_sale s JOIN customers_customer c ON c.id = s.customer_id
           WHERE c.full_name = ? AND s.status != 'CANCELLED'"""

if args.dia:
    rows = db.execute(f"""SELECT p.name, p.unit, SUM(d.quantity), SUM(d.subtotal)
                          FROM sales_saledetail d JOIN products_product p ON p.id = d.product_id
                          JOIN sales_sale s ON s.id = d.sale_id JOIN customers_customer c ON c.id = s.customer_id
                          WHERE c.full_name = ? AND s.status != 'CANCELLED' AND {LOCAL_DAY} = ?
                          GROUP BY p.id ORDER BY SUM(d.subtotal) DESC""", (args.cliente, args.dia)).fetchall()
    print(f'{args.cliente} - productos del {args.dia}\n')
    print(f"{'Producto':55} {'Cantidad':>10} {'Importe':>14}")
    for name, unit, qty, sub in rows:
        print(f'{name[:55]:55} {qty:>10g} {sub:>14,.2f}')
    print(f"\n{'TOTAL':55} {sum(r[2] for r in rows):>10g} {sum(r[3] for r in rows):>14,.2f}")
else:
    rows = db.execute(f"""SELECT {LOCAL_DAY}, COUNT(*), SUM(s.total_amount),
                                 (SELECT SUM(d.quantity) FROM sales_saledetail d JOIN sales_sale s2 ON s2.id = d.sale_id
                                  WHERE s2.customer_id = c.id AND s2.status != 'CANCELLED'
                                    AND date(s2.fecha_hora, '-3 hours') = {LOCAL_DAY})
                          {base} GROUP BY 1 ORDER BY 1""", (args.cliente,)).fetchall()
    print(f'{args.cliente} - lo que se llevó por día\n')
    print(f"{'Día':12} {'Pedidos':>8} {'Unidades':>10} {'Importe':>14}")
    for day, n, total, units in rows:
        print(f'{day:12} {n:>8} {units:>10g} {total:>14,.2f}')
    print(f"\n{'TOTAL':12} {sum(r[1] for r in rows):>8} {sum(r[3] for r in rows):>10g} {sum(r[2] for r in rows):>14,.2f}")
    bal = db.execute('SELECT balance FROM customers_customer WHERE full_name = ?', (args.cliente,)).fetchone()
    print(f'Saldo pendiente en cuenta corriente: {bal[0]:,.2f}')
