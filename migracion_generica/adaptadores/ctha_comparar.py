"""Compara los SQLite en bruto (no las tablas comunes) con lo que ha quedado en PostgreSQL."""
import re
from collections import defaultdict
from datetime import date

import psycopg2

# tipo, cabeceras, líneas, tabla de eneboo, líneas de eneboo, id, contador
DOCUMENTOS = (('PRC', 'efth300', 'efth301', 'presupuestoscli', 'lineaspresupuestoscli', 'idpresupuesto', 'npresupuestocli'),
              ('PEC', 'efth310', 'efth311', 'pedidoscli', 'lineaspedidoscli', 'idpedido', 'npedidocli'),
              ('ALC', 'efth320', 'efth321', 'albaranescli', 'lineasalbaranescli', 'idalbaran', 'nalbarancli'),
              ('FAC', 'efth330', 'efth331', 'facturascli', 'lineasfacturascli', 'idfactura', 'nfacturacli'),
              ('TIC', 'efth340', 'efth341', 'facturascli', 'lineasfacturascli', 'idfactura', 'nfacturacli'),
              ('PEP', 'efth210', 'efth211', 'pedidosprov', 'lineaspedidosprov', 'idpedido', 'npedidoprov'),
              ('ALP', 'efth220', 'efth221', 'albaranesprov', 'lineasalbaranesprov', 'idalbaran', 'nalbaranprov'),
              ('FAP', 'efth230', 'efth231', 'facturasprov', 'lineasfacturasprov', 'idfactura', 'nfacturaprov'))
MARCA = "observaciones LIKE 'Nº original: %'"
ORIGINAL = "substr(split_part(observaciones, E'\\n', 1), 14)"


def comparar(origenes, comun, dsn):
    fac = origenes['facturacion']
    pg = psycopg2.connect(dsn)
    pg.set_session(readonly=True)
    cur = pg.cursor()
    fallos = 0

    def pgq(sql):
        cur.execute(sql)
        return cur.fetchall()

    def linea(nombre, origen, destino, nota='', tolerancia=0.011):
        nonlocal fallos
        ok = all(abs(float(o or 0) - float(d or 0)) < tolerancia for o, d in zip(origen, destino)) and len(origen) == len(destino)
        fallos += not ok
        numeros = lambda v: ' / '.join(f'{float(x or 0):.2f}'.removesuffix('.00') for x in v)
        print(f"  {'OK   ' if ok else 'DISTINTO'} {nombre:38} {numeros(origen)}" + ('' if ok else f'  <>  {numeros(destino)}') + f' {nota}')

    def uno_a_uno(nombre, origen, destino):
        distintos = sorted(k for k in origen.keys() | destino.keys() if origen.get(k) != destino.get(k))
        linea(nombre, [len(origen), 0], [len(destino), len(distintos)], str([(k, origen.get(k), destino.get(k)) for k in distintos[:3]]) if distintos else '')

    uno = lambda sql: fac.execute(sql).fetchone()
    equiv = dict(comun.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'serie'"))
    # Tickets sin contabilizar cuyas líneas están en otro documento: se decidió no migrarlos
    canjeados = {f'{s}-{int(n)}' for s, n in fac.execute(
        "SELECT trim(serie), numero FROM efth340 t WHERE trim(coalesce(asiento, '')) = '' AND (" + ' OR '.join(
            f"EXISTS (SELECT 1 FROM {t} l WHERE l.tipo_o = 'TC' AND l.serie_o = t.serie AND l.numero_o = t.numero)" for t in ('efth321', 'efth331', 'efth341')) + ')')}
    print(f'Tickets canjeados que no se migran: {sorted(canjeados)}')

    for tabla in dict.fromkeys(v[3] for v in DOCUMENTOS):
        tipos = [v for v in DOCUMENTOS if v[3] == tabla]
        lineas, campo, contador = tipos[0][4:]
        compra = tabla.endswith('prov')
        print(tabla)
        series, origen, retocados, n_lineas = defaultdict(lambda: [0, 0.0]), {}, set(), 0
        for tipo, cab, lin, *_ in tipos:
            sumas = {(s, n): (c, t or 0) for s, n, c, t in fac.execute(f'SELECT serie, numero, count(*), sum(total) FROM {lin} GROUP BY 1, 2')}
            for r in fac.execute(f'SELECT serie, numero, base1, base2, base3, base4, cuota1, cuota2, cuota3, cuota4, total, fecha, trim(sujeto), falta'
                                 + (', impirpf, portes, datadi' if compra else '') + f' FROM {cab}'):
                k = f'{r[0].strip()}-{int(r[1])}'
                if k in canjeados or k in origen:     # cabecera repetida en el origen
                    continue
                neto, iva, total, fecha = round(sum(x or 0 for x in r[2:6]), 2), round(sum(x or 0 for x in r[6:10]), 2), round(r[10] or 0, 2), r[11]
                irpf, numero = 0, None
                n_lineas += sumas[r[0], r[1]][0]
                if compra:
                    irpf, numero = round(r[14] or 0, 2), re.sub(r'[ \t]+', ' ', r[16] or '').strip() or None
                    if tabla == 'pedidosprov' and numero:      # ahí solo caben 12; entero va en observaciones
                        numero = numero[:12].rstrip()
                    n_lineas += bool(r[15]) and abs(neto - sumas[r[0], r[1]][1] - r[15]) <= 0.03      # línea de portes
                    if (date.fromisoformat(fecha) - date.fromisoformat(r[13])).days > 60:
                        fecha = r[13]
                    if abs(neto + iva - total) > 0.011:
                        retocados.add(k)
                        neto = iva = None
                origen[k] = (neto, iva, irpf, round(total - irpf, 2), fecha, r[12], numero)
                acum = series[equiv[f'{tipo}:{r[0].strip()}'], '20' + r[0].strip()[-2:]]
                acum[0] += 1
                acum[1] += total - irpf
        destino, sdestino, sin_cuadrar = {}, defaultdict(lambda: [0, 0.0]), 0
        for k, neto, iva, irpf, total, fecha, tercero, numero, serie, ejercicio in pgq(
                f"SELECT {ORIGINAL}, neto, totaliva, totalirpf, total, fecha, {'codproveedor, numproveedor' if compra else 'codcliente, NULL'}, "
                f'codserie, codejercicio FROM {tabla} WHERE {MARCA}'):
            sin_cuadrar += abs(neto + iva - (irpf or 0) - total) > 0.011
            destino[k] = (*((None, None) if k in retocados else (round(neto, 2), round(iva, 2))), round(irpf or 0, 2), round(total, 2), str(fecha), tercero, numero)
            sdestino[serie, ejercicio][0] += 1
            sdestino[serie, ejercicio][1] += total
        for s in sorted(series.keys() | sdestino.keys()):
            linea(f"{' '.join(s)}: nº, total", series[s], sdestino[s])
        uno_a_uno('uno a uno (importes, fecha, tercero)', origen, destino)
        linea('neto + IVA - IRPF <> total', [0], [sin_cuadrar], f'({len(retocados)} con el total retocado en el origen)' if retocados else '')
        linea('líneas', [n_lineas], pgq(f'SELECT count(*) FROM {lineas} JOIN {tabla} USING ({campo}) WHERE {MARCA}')[0])
        linea('líneas <> neto', [0], pgq(f'SELECT count(*) FROM (SELECT f.{campo} FROM {tabla} f LEFT JOIN {lineas} l USING ({campo}) '
                                         f'GROUP BY f.{campo} HAVING abs(coalesce(sum(l.pvptotal), 0) - f.neto) > 0.005) x')[0])
        linea('contador por detrás', [0], pgq(f"SELECT count(*) FROM (SELECT codserie, codejercicio, max(numero::int) m FROM {tabla} GROUP BY 1, 2) f LEFT JOIN "
                                              f'secuenciasejercicios s USING (codserie, codejercicio) WHERE s.{contador} IS NULL OR s.{contador} <= f.m')[0])

    for lado, albaranes, facturas, cab, lin, tipos_o, tipos_d in (
            ('cli', 'albaranescli', 'lineasfacturascli', 'efth320', 'efth321', ('AC', ('efth331', 'efth341')), "'FC', 'TC'"),
            ('prov', 'albaranesprov', 'lineasfacturasprov', 'efth220', 'efth221', ('AP', ('efth231',)), "'FP'")):
        print(f'Albaranes y facturas ({lado})')
        o, tablas = tipos_o
        linea('líneas de factura con albarán', [sum(uno(f"SELECT count(*) FROM {t} WHERE tipo_o = '{o}'")[0] for t in tablas)],
              pgq(f'SELECT count(*) FROM {facturas} WHERE coalesce(idalbaran, 0) <> 0')[0])
        enlazado = ' OR '.join(f"EXISTS (SELECT 1 FROM {t} f WHERE f.tipo_o = '{o}' AND f.serie_o = h.serie AND f.numero_o = h.numero)" for t in tablas)
        linea('pendientes de facturar: nº, total', uno(
            f'SELECT count(*), round(sum(t), 2) FROM (SELECT max(coalesce(total, 0)) t FROM {cab} h WHERE NOT ({enlazado}) AND NOT EXISTS '
            f'(SELECT 1 FROM {lin} l WHERE l.serie = h.serie AND l.numero = h.numero AND l.tipo_d IN ({tipos_d})) GROUP BY serie, numero)'),
            pgq(f'SELECT count(*), round(sum(total)::numeric, 2) FROM {albaranes} WHERE ptefactura')[0])
        linea('albarán que no apunta a ninguna de sus facturas', [0], pgq(
            f'SELECT count(*) FROM {albaranes} a WHERE EXISTS (SELECT 1 FROM {facturas} l WHERE l.idalbaran = a.idalbaran) AND NOT EXISTS '
            f'(SELECT 1 FROM {facturas} l WHERE l.idalbaran = a.idalbaran AND l.idfactura = a.idfactura)')[0])

    for lado, recibos, pagos, facturas, cab, tpagos in (('cli', 'reciboscli', 'pagosdevolcli', 'facturascli', 'efth035', 'efth036'),
                                                       ('prov', 'recibosprov', 'pagosdevolprov', 'facturasprov', 'efth037', 'efth038')):
        print(f'Recibos y pagos ({lado})')
        # Por factura: nº de recibos con importe, suma, pendiente y último vencimiento. Así no dependen de cómo se numeraron
        origen, venc = defaultdict(lambda: [0, 0.0, 0.0]), defaultdict(list)
        for s, n, importe, pte, fecha in fac.execute(f'SELECT trim(serie), numero, coalesce(importe, 0), coalesce(pte, 0), fecha FROM {cab}'):
            k = f'{s}-{int(n)}'
            if k in canjeados:
                continue
            origen[k][0] += round(importe, 2) != 0
            origen[k][1] += importe
            origen[k][2] += pte
            if round(importe, 2):
                venc[k].append((fecha, round(importe, 2)))
        destino, vdest = defaultdict(lambda: [0, 0.0, 0.0]), defaultdict(list)
        for k, importe, estado, fecha in pgq(f'SELECT {ORIGINAL.replace("observaciones", "f.observaciones")}, r.importe, r.estado, r.fechav FROM {recibos} r JOIN {facturas} f USING (idfactura)'):
            destino[k][0] += round(importe, 2) != 0
            destino[k][1] += importe
            destino[k][2] += importe if estado == 'Emitido' else 0
            if round(importe, 2):
                vdest[k].append((str(fecha), round(importe, 2)))
        tot = lambda d: [sum(v[i] for v in d.values()) for i in range(3)]
        linea('nº, importe, pendiente', tot(origen), tot(destino))
        red = lambda d: {k: (v[0], round(v[1], 2) + 0, round(v[2], 2) + 0) for k, v in d.items() if v[0]}
        uno_a_uno('por factura', red(origen), red(destino))
        uno_a_uno('vencimientos e importes', {k: sorted(v) for k, v in venc.items()}, {k: sorted(v) for k, v in vdest.items()})
        apuntes = [f'{s}-{int(n)}' for s, n in fac.execute(f'SELECT trim(serie), numero FROM {tpagos} WHERE abs(coalesce(importe, 0)) >= 0.005')]
        sin_cargar = comun.execute("SELECT count(*) FROM incidencias WHERE regla = 'pendiente pero con cobro o pago' "
                                   f"AND id_origen {'' if lado == 'prov' else 'NOT '}LIKE 'FP%'").fetchone()[0]
        agrupados = sum(int(n) - 1 for (d,) in pgq(f"SELECT descripcion FROM {pagos} WHERE descripcion LIKE '%apuntes)'") for n in re.findall(r'\((\d+) apuntes\)$', d))
        linea('apuntes de cobro o pago', [sum(k not in canjeados for k in apuntes) - sin_cargar - agrupados], pgq(f'SELECT count(*) FROM {pagos}')[0],
              f'({len(apuntes)} en origen: {sin_cargar} contradicen la cartera, {agrupados} se unen a otro)')
        linea('último movimiento contradice el estado', [0], pgq(
            f'SELECT count(*) FROM {recibos} r LEFT JOIN LATERAL (SELECT tipo FROM {pagos} p WHERE p.idrecibo = r.idrecibo ORDER BY fecha DESC, idpagodevol DESC LIMIT 1) p '
            "ON true WHERE (r.estado = 'Pagado' AND r.importe <> 0 AND p.tipo IS DISTINCT FROM 'Pago') OR (r.estado = 'Emitido' AND p.tipo = 'Pago')")[0])
        margen = 20 if lado == 'prov' else 0
        linea('pagos anteriores a la factura', [0], pgq(f'SELECT count(*) FROM {pagos} p JOIN {recibos} r USING (idrecibo) WHERE p.fecha < r.fecha - {margen}')[0],
              '(más de 20 días)' if margen else '')

    print('Maestros')
    linea('clientes', uno("SELECT count(DISTINCT trim(cprvcod)) FROM efth010 WHERE trim(cprvcod) <> ''"), pgq('SELECT count(*) FROM clientes')[0])
    linea('proveedores', uno("SELECT count(DISTINCT trim(cprvcod)) FROM efth006 WHERE trim(cprvcod) <> ''"), pgq('SELECT count(*) FROM proveedores')[0])
    linea('artículos', uno("SELECT count(DISTINCT trim(cartcod)) FROM efth108 WHERE trim(cartcod) NOT IN ('', 'CODIGO') AND length(trim(cartcod)) <= 18"),
          pgq('SELECT count(*) FROM articulos')[0])
    linea('familias', uno('SELECT count(*) FROM efth004'), pgq('SELECT count(*) FROM familias')[0])

    con = origenes['contabilidad']
    corta = lambda c: c[:3] + c[-7:]        # 14 a 10 dígitos
    print('Contabilidad')
    asientos, saldos, sumas = defaultdict(lambda: [None, 0, 0.0, 0.0]), defaultdict(float), defaultdict(lambda: [0, 0.0, 0.0])
    for ej, n, fecha, cuenta, debe, haber in con.execute('SELECT ejercicio, asiento, fecha, trim(cuenta), coalesce(debe, 0), coalesce(haber, 0) FROM cfth100'):
        a = asientos[ej, int(n)]
        a[0], a[1], a[2], a[3] = fecha, a[1] + 1, a[2] + debe, a[3] + haber
        saldos[ej, corta(cuenta)] += debe - haber
        for i, v in enumerate((1, debe, haber)):
            sumas[ej][i] += v
    malos = sorted(k for k, v in asientos.items() if abs(v[2] - v[3]) > 0.005)      # un pago agrupado partido en 30
    if malos:
        partes = [asientos.pop(k) for k in malos]
        asientos[malos[0]] = [partes[0][0], *(sum(v[i] for v in partes) for i in (1, 2, 3))]
    ejercicios = "('" + "', '".join(sumas) + "')"
    red = lambda v: (str(v[0]), int(v[1]), round(v[2], 2) + 0, round(v[3], 2) + 0)
    pga = {(ej, n): red(v) for ej, n, *v in pgq('SELECT a.codejercicio, a.numero, a.fecha, count(*), sum(p.debe), sum(p.haber) FROM co_asientos a JOIN co_partidas p USING (idasiento) '
                                                'JOIN migracion_asientos USING (idasiento) GROUP BY 1, 2, 3')}
    pgs = {ej: v for ej, *v in pgq('SELECT a.codejercicio, count(*), sum(p.debe), sum(p.haber) FROM co_asientos a JOIN co_partidas p USING (idasiento) JOIN migracion_asientos USING (idasiento) GROUP BY 1')}
    for ej in sorted(sumas):
        linea(f'{ej}: apuntes, debe, haber', sumas[ej], pgs.get(ej, [0] * 3))
    uno_a_uno('asientos uno a uno', {k: red(v) for k, v in asientos.items()}, pga)
    uno_a_uno('saldos por subcuenta', {k: round(v, 2) + 0 for k, v in saldos.items() if abs(v) > 0.005},
              {(ej, s): round(v, 2) + 0 for ej, s, v in pgq(f'SELECT codejercicio, codsubcuenta, saldo FROM co_subcuentas WHERE codejercicio IN {ejercicios} AND abs(saldo) > 0.005')})
    for ej in sorted(sumas):
        for tipo, cuenta, signo in (('1', '477', 'haber - debe'), ('0', '472', 'debe - haber')):
            # Base y cuota por tipo; el 0 % no genera partida de IVA
            linea(f"IVA {ej} {'repercutido' if tipo == '1' else 'soportado'}: base, cuota", con.execute(
                'SELECT sum(base), sum(cuotaiva) FROM cfth102 d WHERE ejercicio = ? AND tipoiva = ? AND iva <> 0 AND EXISTS (SELECT 1 FROM cfth101 h '
                'WHERE h.ejercicio = d.ejercicio AND h.tipoiva = d.tipoiva AND h.orden = d.orden)', (ej, tipo)).fetchone(),
                (b := pgq(f"SELECT sum(baseimponible), sum({signo}) FROM co_partidas p JOIN co_asientos a USING (idasiento) WHERE a.codejercicio = '{ej}' AND p.iva <> 0 "
                          f"AND p.codsubcuenta LIKE '{cuenta}%'")[0]) and (b[0], b[1]), tolerancia=0.1)
    for nombre, sql in (
            ('partidas sin subcuenta de su ejercicio', 'SELECT count(*) FROM co_partidas p JOIN co_asientos a USING (idasiento) LEFT JOIN co_subcuentas s ON s.idsubcuenta = p.idsubcuenta '
                                                       'WHERE s.codejercicio IS DISTINCT FROM a.codejercicio OR s.codsubcuenta <> p.codsubcuenta'),
            ('subcuentas sin su cuenta', f'SELECT count(*) FROM co_subcuentas s LEFT JOIN co_cuentas c ON c.idcuenta = s.idcuenta WHERE s.codejercicio IN {ejercicios} '
                                         'AND (c.codejercicio IS DISTINCT FROM s.codejercicio OR c.codcuenta <> s.codcuenta)'),
            ('asientos descuadrados', 'SELECT count(*) FROM (SELECT idasiento FROM co_partidas GROUP BY 1 HAVING abs(sum(debe) - sum(haber)) > 0.005) x'),
            ('enlaces a asientos que no existen', ' + '.join(f'(SELECT count(*) FROM {t} x WHERE idasiento IS NOT NULL AND NOT EXISTS (SELECT 1 FROM co_asientos a WHERE a.idasiento = x.idasiento))'
                                                             for t in ('facturascli', 'facturasprov', 'pagosdevolcli', 'pagosdevolprov')).join(('SELECT ', ''))),
            ('siguiente asiento ya usado', "SELECT count(*) FROM co_secuencias s JOIN co_asientos a ON a.codejercicio = s.codejercicio AND a.numero = s.valorout WHERE s.nombre = 'nasiento'")):
        linea(nombre, [0], pgq(sql)[0])
    # Los enlaces se comprueban por contenido: el asiento carga o abona al tercero el total de la factura
    for lado, cuentas, signo in (('cli', "p.codsubcuenta LIKE '43%'", ''), ('prov', "(p.codsubcuenta LIKE '40%' OR p.codsubcuenta LIKE '41%')", '-')):
        total, enlazadas, mal = pgq(f'SELECT (SELECT count(*) FROM facturas{lado}), sum(n), count(*) FILTER (WHERE abs(t - {signo}i) > 0.011) FROM (SELECT f.idasiento, count(*) n, sum(f.total) t, '
                                    f'(SELECT coalesce(sum(p.debe - p.haber), 0) FROM co_partidas p WHERE p.idasiento = f.idasiento AND {cuentas}) i FROM facturas{lado} f '
                                    'WHERE idasiento IS NOT NULL GROUP BY 1) x')[0]
        avisadas = comun.execute(f"SELECT count(*) FROM incidencias WHERE regla = 'importe distinto del asiento' AND id_origen {'NOT ' if lado == 'cli' else ''}LIKE 'FP%'").fetchone()[0]
        linea(f'facturas <> su asiento ({lado})', [avisadas], [mal], f'({enlazadas} de {total} enlazadas)')
        pagos, con_asiento = pgq(f'SELECT count(*), count(idasiento) FROM pagosdevol{lado}')[0]
        print(f'        pagos enlazados ({lado}): {con_asiento} de {pagos}')

    print('Coherencia dentro de PostgreSQL')
    for lado, tercero, cod in (('cli', 'clientes', 'codcliente'), ('prov', 'proveedores', 'codproveedor')):
        for nombre, sql in (
                ('IVA <> cabecera', f'SELECT count(*) FROM (SELECT f.idfactura FROM facturas{lado} f LEFT JOIN lineasivafact{lado} l USING (idfactura) '
                                    'GROUP BY f.idfactura HAVING abs(coalesce(sum(l.totaliva), 0) - f.totaliva) > 0.011 OR abs(coalesce(sum(l.neto), 0) - f.neto) > 0.011) x'),
                ('facturas sin tercero', f'SELECT count(*) FROM facturas{lado} f WHERE NOT EXISTS (SELECT 1 FROM {tercero} c WHERE c.{cod} = f.{cod})'),
                ('facturas sin forma de pago', f'SELECT count(*) FROM facturas{lado} f WHERE NOT EXISTS (SELECT 1 FROM formaspago c WHERE c.codpago = f.codpago)'),
                ('líneas sin su artículo', f"SELECT count(*) FROM lineasfacturas{lado} l WHERE coalesce(referencia, '') <> '' AND NOT EXISTS (SELECT 1 FROM articulos a WHERE a.referencia = l.referencia)"),
                ('recibos o pagos huérfanos', f'SELECT (SELECT count(*) FROM recibos{lado} r WHERE NOT EXISTS (SELECT 1 FROM facturas{lado} f WHERE f.idfactura = r.idfactura)) + '
                                              f'(SELECT count(*) FROM pagosdevol{lado} p WHERE NOT EXISTS (SELECT 1 FROM recibos{lado} r WHERE r.idrecibo = p.idrecibo))')):
            linea(f'{nombre} ({lado})', [0], pgq(sql)[0])
    linea('artículos sin su familia', [0], pgq("SELECT count(*) FROM articulos a WHERE coalesce(codfamilia, '') <> '' AND NOT EXISTS (SELECT 1 FROM familias f WHERE f.codfamilia = a.codfamilia)")[0])
    print('TODO COINCIDE' if not fallos else f'{fallos} DIFERENCIAS')
    return fallos
