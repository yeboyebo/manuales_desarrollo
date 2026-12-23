"""Compara el origen de ejemplo con lo cargado. Lee el origen en bruto, no las tablas comunes: si el adaptador se equivoca, aquí se ve."""
import psycopg2


def comparar(origenes, comun, dsn):
    """Devuelve el número de diferencias."""
    fac, pg = origenes['facturacion'], psycopg2.connect(dsn).cursor()
    diferencias = 0

    def mira(nombre, origen, destino):
        nonlocal diferencias
        igual = origen == destino
        diferencias += not igual
        print(f"  {'OK      ' if igual else 'DISTINTO'} {nombre:28} {len(origen)}" + ('' if igual else f'  p. ej. {sorted(set(origen) ^ set(destino))[:3]}'))

    codigos = [c for (c,) in fac.execute("SELECT codigo FROM clientes WHERE codigo <> ''")]
    pg.execute('SELECT codcliente FROM clientes WHERE codcliente = ANY(%s)', (codigos,))
    mira('clientes', sorted(codigos), sorted(c for (c,) in pg))
    # Factura a factura: total y si está cobrada
    pg.execute("SELECT f.codigo, round(f.total::numeric, 2)::float8, r.estado = 'Pagado' FROM facturascli f JOIN reciboscli r USING (idfactura) WHERE f.observaciones LIKE 'Nº original: A%%/%%'")
    destino = sorted(pg.fetchall())
    mira('facturas, total y cobro', sorted((f'{fecha[:4]}0A{n:06d}', round(t, 2), bool(cobrada)) for n, fecha, t, cobrada in fac.execute('SELECT numero, fecha, total, cobrada FROM factura')), destino)
    print('TODO COINCIDE' if not diferencias else f'{diferencias} DIFERENCIAS')
    return diferencias
