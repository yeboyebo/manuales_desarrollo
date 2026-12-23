"""Compara los SQLite en bruto de FacturaPlus y ContaPlus (no las tablas comunes) con lo que ha quedado en PostgreSQL."""
from collections import defaultdict

import psycopg2

PESETA = round(1 / 166.386, 8)
MARCA = "observaciones LIKE 'Nº original: %'"
#           cabecera, líneas, número, fecha, tercero, tabla de eneboo, líneas, id, contador
DOCUMENTOS = (('FAC', 'facclit', 'facclil', 'nnumfac', 'dfecfac', 'ccodcli', 'facturascli', 'lineasfacturascli', 'idfactura', 'nfacturacli'),
              ('ALC', 'albclit', 'albclil', 'nnumalb', 'dfecalb', 'ccodcli', 'albaranescli', 'lineasalbaranescli', 'idalbaran', 'nalbarancli'),
              ('PEP', 'pedprot', 'pedprol', 'nnumped', 'dfecped', 'ccodpro', 'pedidosprov', 'lineaspedidosprov', 'idpedido', 'npedidoprov'),
              ('ALP', 'albprot', 'albprol', 'nnumalb', 'dfecalb', 'ccodpro', 'albaranesprov', 'lineasalbaranesprov', 'idalbaran', 'nalbaranprov'),
              ('FAP', 'facprot', 'facprol', 'nnumfac', 'dfecfac', 'ccodpro', 'facturasprov', 'lineasfacturasprov', 'idfactura', 'nfacturaprov'))


def comparar(origenes, comun, dsn):
    """Devuelve el número de diferencias."""
    fac = [(n, origenes[n]) for n in sorted(origenes) if n.startswith('fac_')]
    con = {n[4:]: origenes[n] for n in sorted(origenes) if n.startswith('con_')}
    pg = psycopg2.connect(dsn)
    pg.set_session(readonly=True)
    cur = pg.cursor()
    fallos = 0
    serie_de = dict(comun.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'serie'"))
    (habitual,), = comun.execute("SELECT valor FROM lote WHERE clave = 'serie_habitual_clientes'")

    def pgq(sql, *args):
        cur.execute(sql, args or None)
        return cur.fetchall()

    def mira(nombre, origen, destino, nota=''):
        nonlocal fallos
        if isinstance(origen, dict):
            malos = [k for k in origen.keys() | destino.keys() if origen.get(k) != destino.get(k)]
            ok, texto = not malos, f'{len(origen)}' + (f' <> {len(destino)}, {len(malos)} distintos: {[(k, origen.get(k), destino.get(k)) for k in sorted(malos)[:3]]}' if malos else '')
        else:
            ok, texto = origen == destino, f'{origen}' + ('' if origen == destino else f' <> {destino}')
        fallos += not ok
        print(f"  {'OK      ' if ok else 'DISTINTO'} {nombre:46} {texto} {nota}")

    def codigo(tipo, serie, fecha, numero):
        return f"{fecha[:4]}{serie_de[f'{tipo}:{serie}-{fecha[:4]}'].zfill(2)}{int(numero):06d}"

    r2 = lambda v: round(float(v or 0), 2) + 0
    codigos = {}            # (carpeta, serie, número) de factura -> código de eneboo
    for tipo, cab, lin, num, fecha, tercero, tabla, tlineas, campo, contador in DOCUMENTOS:
        print(tabla)
        venta, factura = tabla.endswith('cli'), tipo in ('FAC', 'FAP')
        serie = "'A'" if tipo == 'PEP' else 'trim(cserie)'
        origen, lineas = {}, {}
        for n, bd in fac:
            campos = {'FAC': 'ntotneto + coalesce(nsuplidos, 0), ntotaliva, ntotfac, coalesce(nportes, 0), coalesce(nsuplidos, 0)',
                      'ALC': 'ntotneto, ntotaliva, ntotfac, coalesce(nportes, 0), 0', 'FAP': 'ntotneto, ntotaliva, ntotfac, coalesce(nportes, 0), 0',
                      'PEP': 'ntotped, NULL, NULL, 0, 0', 'ALP': 'ntotalb, NULL, NULL, 0, 0'}[tipo]
            une = 'l.nnumfac = h.nnumfac AND l.cserie = h.cserie' if factura else f'l.{num} = h.{num}'
            for s, f, x, t, divisa, neto, iva, total, portes, supl, nl, nsupl in bd.execute(
                    f'SELECT {serie}, {fecha}, {num}, trim({tercero}), trim(ccoddiv), {campos}, (SELECT count(*) FROM {lin} l WHERE {une}), '
                    f"{f'(SELECT count(*) FROM {lin} l WHERE {une} AND l.lsuplidos = 1)' if tipo == 'FAC' else '0'} FROM {cab} h WHERE {num} > 0 AND {fecha} IS NOT NULL"):
                k = codigo(tipo, s, f, x)
                if factura:
                    codigos[tipo, n, s, int(x)] = k
                if tipo == 'PEP' and k in origen:       # la copia de la carpeta siguiente solo trae lo pendiente
                    continue
                origen[k] = (f, t, 'PTS' if divisa == 'PTS' else 'EUR', r2(neto), None if iva is None and not venta else r2(iva), None if total is None and not venta else r2(total))
                lineas[k] = nl + bool(portes) + (bool(supl) and not nsupl)
        destino, dlineas = {}, {}
        for k, f, t, d, neto, iva, total, nl, suma in pgq(
                f"SELECT d.codigo, d.fecha, {'d.codcliente' if venta else 'd.codproveedor'}, d.coddivisa, d.neto, d.totaliva, d.total, count(l.idlinea), coalesce(sum(l.pvptotal), 0) "
                f'FROM {tabla} d LEFT JOIN {tlineas} l USING ({campo}) WHERE d.{MARCA} GROUP BY d.{campo}'):
            destino[k] = (str(f), t, d, r2(neto), r2(iva) if venta or factura else None, r2(total) if venta or factura else None)
            dlineas[k] = nl
            if abs(suma - neto) > 0.005:
                mira(f'líneas <> neto en {k}', r2(neto), r2(suma))
        # Sin cliente en el origen: se ha puesto el de su asiento, y solo se compara lo demás
        clientes = {c for _, bd in fac for c, in bd.execute(f"SELECT trim({tercero}) FROM {'clientes' if venta else 'proveedo'}")} - {''}
        for k, v in origen.items():
            if v[1] not in clientes and k in destino and (not v[1] or destino[k][1] == v[1]):
                origen[k] = (v[0], destino[k][1], *v[2:])
        mira('uno a uno: fecha, tercero, divisa e importes', origen, destino)
        mira('líneas de cada uno', lineas, dlineas)
        mira('contador por detrás', 0, pgq(f'SELECT count(*) FROM (SELECT codserie, codejercicio, max(numero::int) m FROM {tabla} GROUP BY 1, 2) f LEFT JOIN secuenciasejercicios s '
                                          f'USING (codserie, codejercicio) WHERE s.{contador} IS NULL OR s.{contador} <= f.m')[0][0])

    print('Recibos y cobros')
    for tipo, tabla, tpagos, recibos, pagos in (('FAC', 'recibos', 'pagdev', 'reciboscli', 'pagosdevolcli'), ('FAP', 'recibosp', 'pagdevp', 'recibosprov', 'pagosdevolprov')):
        origen, opagos = {}, defaultdict(list)
        for n, bd in fac:
            suyos = set()
            for s, x, c, importe, estado, vto in bd.execute(f'SELECT trim(cserie), nnumfac, trim(ccontador), nimporte, nestado, dfecvcto FROM {tabla} WHERE nnumfac > 0'):
                k = f"{codigos[tipo, n, s, int(x)]}-{int(c or 1):02d}"
                origen[k] = (r2(importe), estado == 2, vto)
                suyos.add(k)
            for s, x, c, f, tipo_pago in bd.execute(f'SELECT trim(cserie), nnumfac, trim(ccontador), dfecha, npagdev FROM {tpagos} WHERE nnumfac > 0 ORDER BY dfecha, rowid'):
                k = f"{codigos.get((tipo, n, s, int(x)))}-{int(c or 1):02d}"
                if k in suyos:
                    opagos[k].append((f, 'Devolución' if tipo_pago == 2 else 'Pago'))
        mira(f'{recibos}: importe, estado, vencimiento', origen, {k: (r2(i), e == 'Pagado', str(v)) for k, i, e, v in pgq(
            f'SELECT r.codigo, r.importe, r.estado, r.fechav FROM {recibos} r JOIN facturas{"cli" if tipo == "FAC" else "prov"} f USING (idfactura) WHERE f.{MARCA}')})
        dpagos = defaultdict(list)
        for k, f, t in pgq(f"SELECT r.codigo, p.fecha, p.tipo FROM {pagos} p JOIN {recibos} r USING (idrecibo) WHERE p.descripcion LIKE '%%migrado%%' ORDER BY p.fecha, p.idpagodevol"):
            dpagos[k].append((str(f), t))
        mira(f'{pagos}: fecha y tipo', dict(opagos), dict(dpagos))

    print('Maestros')
    for nombre, tabla, campo, destino, clave in (('clientes', 'clientes', 'ccodcli', 'clientes', 'codcliente'), ('proveedores', 'proveedo', 'ccodpro', 'proveedores', 'codproveedor'),
                                                 ('artículos', 'articulo', 'cref', 'articulos', 'referencia')):
        nom, dato, pgdato = {'clientes': ('cnomcli', 'cdnicif', 'cifnif'), 'proveedo': ('cnompro', 'cnifdni', 'cifnif'), 'articulo': ('cdetalle', 'npvp', 'pvp')}[tabla]
        limpia = lambda v: r2(v) if tabla == 'articulo' else ''.join(c for c in str(v or '').upper() if c.isalnum())
        origen = {}
        for _, bd in fac:           # manda la carpeta más reciente
            suyos = {}
            for c, x, d in bd.execute(f'SELECT trim({campo}), {nom}, {dato} FROM {tabla}'):
                if c:
                    suyos.setdefault(c, (' '.join((x or '').split())[:100].strip() or c, limpia(d)))
            origen.update(suyos)
        mira(nombre, origen, {k: (v[0], limpia(v[1])) for k, *v in pgq(f'SELECT {clave}, {"descripcion" if tabla == "articulo" else "nombre"}, {pgdato} FROM {destino} WHERE {clave} = ANY(%s)', list(origen))})

    print('Contabilidad')
    larga = lambda c: c[:3] + c[3:].zfill(7)
    saldos, asientos = defaultdict(float), defaultdict(lambda: ['', 0, 0.0, 0.0])
    iva = defaultdict(lambda: [0.0, 0.0])
    for ej, bd in con.items():
        for n, f, c, d, h, base, t in bd.execute('SELECT asien, fecha, trim(subcta), coalesce(eurodebe, 0), coalesce(eurohaber, 0), coalesce(baseeuro, 0), coalesce(iva, 0) FROM diario'):
            a = asientos[ej, int(n)]
            a[0], a[1], a[2], a[3] = max(a[0], f), a[1] + 1, a[2] + d, a[3] + h
            saldos[ej, larga(c)] += d - h
            if c[:3] in ('472', '477') and base:
                iva[ej, c[:3], float(t)][0] += base
                iva[ej, c[:3], float(t)][1] += d - h
    ejercicios = list(con)
    mira('asientos: fecha, apuntes, debe y haber', {k: (v[0], v[1], r2(v[2]), r2(v[3])) for k, v in asientos.items()}, {
        (e, n): (str(f), c, r2(d), r2(h)) for e, n, f, c, d, h in pgq('SELECT a.codejercicio, a.numero, a.fecha, count(*), sum(p.debe), sum(p.haber) FROM co_asientos a JOIN co_partidas p '
                                                                      'USING (idasiento) JOIN migracion_asientos USING (idasiento) GROUP BY a.idasiento')})
    mira('saldo de cada subcuenta', {k: r2(v) for k, v in saldos.items() if abs(v) > 0.005}, {
        (e, s): r2(v) for e, s, v in pgq('SELECT codejercicio, codsubcuenta, saldo FROM co_subcuentas WHERE codejercicio = ANY(%s) AND abs(saldo) > 0.005', ejercicios)})
    mira('IVA por año, cuenta y tipo: base y cuota', {k: (r2(b), r2(c)) for k, (b, c) in iva.items()}, {
        (e, c, float(t)): (r2(b), r2(i)) for e, c, t, b, i in pgq('SELECT a.codejercicio, left(p.codsubcuenta, 3), p.iva, sum(p.baseimponible), sum(p.debe - p.haber) FROM co_partidas p JOIN co_asientos a '
                                                                  "USING (idasiento) JOIN migracion_asientos USING (idasiento) WHERE p.baseimponible <> 0 AND left(p.codsubcuenta, 3) IN ('472', '477') GROUP BY 1, 2, 3")})
    for nombre, sql in (
            ('asientos descuadrados', 'SELECT count(*) FROM (SELECT idasiento FROM co_partidas GROUP BY 1 HAVING abs(sum(debe) - sum(haber)) > 0.005) x'),
            ('partidas sin subcuenta de su ejercicio', 'SELECT count(*) FROM co_partidas p JOIN co_asientos a USING (idasiento) LEFT JOIN co_subcuentas s ON s.idsubcuenta = p.idsubcuenta '
                                                       'WHERE s.codejercicio IS DISTINCT FROM a.codejercicio OR s.codsubcuenta <> p.codsubcuenta'),
            ('siguiente asiento ya usado', "SELECT count(*) FROM co_secuencias s JOIN co_asientos a ON a.codejercicio = s.codejercicio AND a.numero = s.valorout WHERE s.nombre = 'nasiento'"),
            ('facturas sin cliente', 'SELECT count(*) FROM facturascli f WHERE NOT EXISTS (SELECT 1 FROM clientes c WHERE c.codcliente = f.codcliente)'),
            ('desglose de IVA <> cabecera', 'SELECT count(*) FROM (SELECT f.idfactura FROM facturascli f LEFT JOIN lineasivafactcli l USING (idfactura) GROUP BY f.idfactura '
                                            'HAVING abs(coalesce(sum(l.totaliva), 0) - f.totaliva) > 0.011 OR abs(coalesce(sum(l.neto), 0) - f.neto) > 0.011) x')):
        mira(nombre, 0, pgq(sql)[0][0])

    print('Enlaces')
    # Factura - asiento: por contenido. El asiento carga al cliente el total de la factura, y cita su número
    malas = [c for c, t, i in pgq("SELECT f.codigo, f.totaleuros, coalesce(p.i, 0) FROM facturascli f LEFT JOIN (SELECT idasiento, sum(debe - haber) i FROM co_partidas "
                                  f"WHERE codsubcuenta LIKE '43%%' GROUP BY 1) p USING (idasiento) WHERE f.idasiento IS NOT NULL AND f.{MARCA}") if abs(abs(t) - abs(i)) > 0.021]
    avisadas = comun.execute("SELECT count(*) FROM incidencias WHERE regla = 'importe distinto del asiento'").fetchone()[0]
    n, con_asiento = pgq(f'SELECT count(*), count(idasiento) FROM facturascli WHERE {MARCA}')[0]
    mira('facturas con importe distinto del asiento', avisadas, len(malas), f'({con_asiento} de {n} enlazadas)')
    citan = {(ej, (s or habitual).strip().upper() or habitual, int(f)) for ej, bd in con.items() for s, f in bd.execute("SELECT serie, factura FROM diario WHERE substr(subcta, 1, 3) = '477' AND factura > 0")}
    sueltas = [c for c, e, s, x in pgq(f'SELECT codigo, codejercicio, codserie, numero FROM facturascli WHERE idasiento IS NULL AND total <> 0 AND {MARCA}') if (e, s, int(x)) in citan]
    mira('facturas sin enlazar que el diario cita', [], sueltas)
    n, con_asiento, mal = pgq("SELECT count(*), count(p.idasiento), count(*) FILTER (WHERE p.idasiento IS NOT NULL AND x.idasiento IS NULL) FROM pagosdevolcli p LEFT JOIN "
                              "(SELECT DISTINCT idasiento FROM co_partidas WHERE haber > 0 AND codsubcuenta LIKE '430%%') x USING (idasiento)")[0]
    mira('cobros cuyo asiento no abona a un cliente', 0, mal, f'({con_asiento} de {n} enlazados)')
    ultima = {}
    for n, bd in fac:           # el albarán dice en qué factura está; en la carpeta siguiente puede haberse facturado
        for s, f, x, facturado in bd.execute("SELECT trim(cserie), dfecalb, nnumalb, coalesce(lfacturado, 0) OR trim(coalesce(cfactura, '')) <> '' FROM albclit WHERE nnumalb > 0"):
            ultima[codigo('ALC', s, f, x)] = bool(facturado)
    destino = dict(pgq(f'SELECT codigo, NOT ptefactura FROM albaranescli WHERE {MARCA}'))
    raros = [k for k, v in ultima.items() if v != destino.get(k)]
    mira('albaranes facturados', sum(ultima.values()), sum(destino.values()), f'({len(raros)} con distinto estado: {sorted(raros)[:3]})' if raros else '')
    print('TODO COINCIDE' if not fallos else f'{fallos} DIFERENCIAS')
    return fallos
