"""Comprobaciones sobre las tablas comunes, iguales para cualquier origen."""

REGLAS = [
    ('cabecera: neto + IVA + recargo - IRPF = total',
     "SELECT numero_origen, round(neto + total_iva + total_recargo - total_irpf - total, 2) FROM documentos "
     "WHERE abs(neto + total_iva + total_recargo - total_irpf - total) > 0.011"),
    ('las líneas suman el neto',
     "SELECT d.numero_origen, round(coalesce(sum(l.importe), 0) - d.neto, 2) FROM documentos d LEFT JOIN documentos_lineas l "
     "USING (tipo_doc, codserie, numero) GROUP BY d.tipo_doc, d.codserie, d.numero HAVING abs(coalesce(sum(l.importe), 0) - d.neto) > 0.005"),
    ('el desglose de IVA cuadra con la cabecera',
     "SELECT d.numero_origen, d.neto FROM documentos d LEFT JOIN documentos_iva i USING (tipo_doc, codserie, numero) "
     "GROUP BY d.tipo_doc, d.codserie, d.numero HAVING abs(coalesce(sum(i.base), 0) - d.neto) > 0.011 OR abs(coalesce(sum(i.cuota), 0) - d.total_iva) > 0.011"),
    ('cantidad x precio - descuentos = importe',
     "SELECT tipo_doc || codserie || '-' || numero, linea FROM documentos_lineas "
     "WHERE abs(cantidad * precio * (1 - dto / 100) - dto_importe - importe) > 0.01"),
    ('el tercero del documento existe',
     "SELECT numero_origen, codtercero FROM documentos d WHERE NOT EXISTS (SELECT 1 FROM terceros t WHERE t.codigo = d.codtercero "
     "AND t.tipo = CASE WHEN d.tipo_doc IN ('PRP','PEP','ALP','FAP') THEN 'P' ELSE 'C' END)"),
    ('cada línea de albarán está en una sola factura',
     "SELECT origen_serie, origen_numero, origen_linea FROM documentos_lineas WHERE tipo_doc IN ('FAC', 'TIC', 'FAP') AND origen_tipo IN ('ALC', 'ALP') "
     "AND origen_linea IS NOT NULL GROUP BY origen_tipo, 1, 2, 3 HAVING count(*) > 1"),
    ('el documento de origen de cada línea existe',
     "SELECT l.codserie || '-' || l.numero, l.origen_serie || '-' || l.origen_numero FROM documentos_lineas l LEFT JOIN documentos d "
     "ON d.tipo_doc = l.origen_tipo AND d.codserie = l.origen_serie AND d.numero = l.origen_numero WHERE l.origen_tipo IS NOT NULL AND d.numero IS NULL"),
    ('un albarán de venta no va a dos facturas',
     "SELECT origen_serie, origen_numero FROM documentos_lineas WHERE tipo_doc IN ('FAC', 'TIC') AND origen_tipo = 'ALC' "
     "GROUP BY 1, 2 HAVING count(DISTINCT tipo_doc || codserie || numero) > 1"),
    ('fechas de cobro no anteriores a su factura (en compras, 20 días)',
     "SELECT p.codserie, p.numero, p.fecha FROM recibos_pagos p JOIN recibos r USING (tipo_doc, codserie, numero, orden) WHERE p.fecha < CASE tipo_doc WHEN 'FAP' THEN date(r.fecha, '-20 days') ELSE r.fecha END"),
    ('cada asiento cuadra',
     "SELECT codejercicio, asiento, round(sum(debe) - sum(haber), 2) FROM partidas GROUP BY 1, 2 HAVING abs(sum(debe) - sum(haber)) > 0.005"),
    ('las partidas de IVA suman lo mismo que el libro',
     "SELECT r.codejercicio, r.libro, r.cuota, p.cuota FROM (SELECT codejercicio, libro, sum(cuota) cuota, count(DISTINCT asiento) n FROM registro_iva GROUP BY 1, 2) r "
     "LEFT JOIN (SELECT codejercicio, libro, sum(CASE libro WHEN 'emitidas' THEN haber - debe ELSE debe - haber END) cuota FROM partidas "
     "WHERE libro IS NOT NULL GROUP BY 1, 2) p USING (codejercicio, libro) WHERE abs(r.cuota - coalesce(p.cuota, 0)) > 0.1"),
    ('el asiento de facturas y pagos existe',
     "SELECT x.* FROM (SELECT asiento_ejercicio e, asiento_numero n FROM documentos UNION SELECT asiento_ejercicio, asiento_numero FROM recibos_pagos) x "
     "LEFT JOIN asientos a ON a.codejercicio = x.e AND a.numero = x.n WHERE x.n IS NOT NULL AND a.numero IS NULL"),
    ('fechas dentro de un rango razonable',
     "SELECT numero_origen, fecha FROM documentos WHERE fecha NOT BETWEEN '1990-01-01' AND '2100-01-01'"),
    ('serie con equivalencia',
     "SELECT DISTINCT d.tipo_doc || ':' || d.codserie, '' FROM documentos d LEFT JOIN equivalencias e ON e.tipo = 'serie' "
     "AND e.origen = d.tipo_doc || ':' || d.codserie WHERE coalesce(e.destino, '') = ''"),
    ('dos documentos no acaban con el mismo código',
     "SELECT substr(d.tipo_doc, 3) || codejercicio || e.destino || numero, count(*) FROM documentos d JOIN equivalencias e ON e.tipo = 'serie' "
     "AND e.origen = d.tipo_doc || ':' || d.codserie GROUP BY CASE WHEN d.tipo_doc IN ('FAC','TIC') THEN 'FAC' ELSE d.tipo_doc END, "
     "codejercicio, e.destino, numero HAVING count(*) > 1"),
    ('dos familias no acaban con el mismo código',
     "SELECT destino, count(*) FROM equivalencias WHERE tipo = 'familia' GROUP BY destino HAVING count(*) > 1"),
]


def validar(bd):
    """Devuelve el número de reglas incumplidas más las incidencias de gravedad error."""
    fallos = 0
    for nombre, sql in REGLAS:
        malas = bd.execute(sql).fetchall()
        fallos += bool(malas)
        print(f"  {'OK   ' if not malas else 'ERROR'} {nombre}" + (f': {len(malas)} casos, p. ej. {malas[:3]}' if malas else ''))
    huerfanas = bd.execute('PRAGMA foreign_key_check').fetchall()
    fallos += bool(huerfanas)
    print(f"  {'OK   ' if not huerfanas else 'ERROR'} referencias entre tablas" + (f': {len(huerfanas)}, p. ej. {huerfanas[:3]}' if huerfanas else ''))
    print('Incidencias:')
    for g, t, r, n in bd.execute('SELECT gravedad, tabla, regla, count(*) FROM incidencias GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC'):
        print(f'  {g:10} {t:20} {r:38} {n:6}')
    return fallos + bd.execute("SELECT count(*) FROM incidencias WHERE gravedad = 'error'").fetchone()[0]
