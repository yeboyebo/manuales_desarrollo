"""Adaptador de ejemplo: el mínimo para llevar clientes, artículos, facturas y cobros. Sirve de plantilla.

Copia este fichero como adaptadores/<programa>.py y cambia las tablas y campos de origen por los del programa.
Solo escribe en las tablas comunes (esquema_comun.sql): aquí no hay nada de PostgreSQL ni códigos de eneboo.
"""


class Adaptador:

    def __init__(self, origenes, comun, config):
        self.fac = origenes['facturacion']      # un SQLite por cada carpeta de "origenes" del .json
        self.db = comun
        self.cfg = config

    def filas(self, bd, sql, *args):
        cur = bd.execute(sql, args)
        nombres = [d[0] for d in cur.description]
        return [dict(zip(nombres, r)) for r in cur]

    def pon(self, tabla_, **datos):
        self.db.execute(f"INSERT INTO {tabla_} ({', '.join(datos)}) VALUES ({', '.join('?' * len(datos))})", list(datos.values()))

    def incidencia(self, tabla, id_origen, regla, gravedad, detalle=''):
        """gravedad: 'aviso' (se carga), 'descartado' (no se carga) o 'error' (impide cargar)."""
        self.pon('incidencias', tabla=tabla, id_origen=str(id_origen), regla=regla, gravedad=gravedad, detalle=str(detalle))

    def ejecutar(self):
        self.configuracion()
        self.maestros()
        self.facturas()
        self.recibos()

    def configuracion(self):
        # Una serie por año: así el número no se repite dentro de la serie. La equivalencia las une en la misma serie de eneboo
        self.anios = [a for (a,) in self.fac.execute('SELECT DISTINCT substr(fecha, 1, 4) FROM factura ORDER BY 1')]
        for a in self.anios:
            self.pon('ejercicios', codejercicio=a, fecha_inicio=f'{a}-01-01', fecha_fin=f'{a}-12-31')
            self.pon('series', codserie=f'A-{a}', tipo_doc='FAC', descripcion='FACTURAS')
        self.pon('impuestos', codimpuesto='21', iva=21, recargo=5.2)
        self.pon('almacenes', codalmacen='1', nombre='ALMACEN GENERAL')
        self.pon('formas_pago', codpago='30D', descripcion='30 DIAS')
        self.pon('formas_pago_plazos', codpago='30D', orden=1, dias=30, porcentaje=100)
        self.pon('bancos_empresa', codbanco='1', nombre='BANCO DE EJEMPLO')

    def maestros(self):
        for r in self.filas(self.fac, 'SELECT rowid AS _id, * FROM clientes'):
            if not r['codigo']:
                self.incidencia('clientes', r['_id'], 'sin código', 'descartado', r['nombre'])
                continue
            if not r['nif']:
                self.incidencia('clientes', r['codigo'], 'sin NIF', 'aviso', r['nombre'])
            self.pon('terceros', tipo='C', codigo=r['codigo'], nombre=r['nombre'], nif=r['nif'] or None, tipo_nif='NIF', codpago='30D', id_origen=f"clientes:{r['_id']}")
            self.pon('terceros_direcciones', tipo='C', codigo=r['codigo'], orden=1, descripcion='Principal', direccion=r['direccion'], codpostal=r['cp'],
                     ciudad=r['ciudad'], provincia='', codpais='ES', facturacion=1, envio=1)
        for r in self.filas(self.fac, 'SELECT rowid AS _id, * FROM articulo'):
            self.pon('articulos', referencia=r['ref'], descripcion=r['descrip'], codimpuesto='21', pvp=r['precio'], id_origen=f"articulo:{r['_id']}")

    def facturas(self):
        clientes = {r['codigo']: r for r in self.filas(self.fac, 'SELECT * FROM clientes')}
        for f in self.filas(self.fac, 'SELECT rowid AS _id, * FROM factura'):
            cli = clientes[f['cliente']]
            clave = dict(tipo_doc='FAC', codserie='A-' + f['fecha'][:4], numero=f['numero'])
            # Los totales son los del origen, no se recalculan: si no cuadran, lo dirá la validación
            self.pon('documentos', **clave, codejercicio=f['fecha'][:4], numero_origen=f"A{f['numero']}/{f['fecha'][:4]}", fecha=f['fecha'], codtercero=f['cliente'],
                     nombre=cli['nombre'], nif=cli['nif'], direccion=cli['direccion'], codpostal=cli['cp'], ciudad=cli['ciudad'], provincia='', codpais='ES',
                     codpago='30D', codalmacen='1', neto=f['neto'], total_iva=f['iva'], total=f['total'], id_origen=f"factura:{f['_id']}")
            self.pon('documentos_iva', **clave, iva=21, base=f['neto'], cuota=f['iva'])
            for i, l in enumerate(self.filas(self.fac, 'SELECT rowid AS _id, * FROM lineafac WHERE numero = ? AND anio = ? ORDER BY rowid', f['numero'], int(f['fecha'][:4])), 1):
                self.pon('documentos_lineas', **clave, linea=i, referencia=l['ref'], descripcion=l['descrip'], cantidad=l['cantidad'], precio=l['precio'],
                         importe=round(l['cantidad'] * l['precio'], 2), codimpuesto='21', iva=21, id_origen=f"lineafac:{l['_id']}")

    def recibos(self):
        for f in self.filas(self.fac, 'SELECT rowid AS _id, * FROM factura'):
            clave = dict(tipo_doc='FAC', codserie='A-' + f['fecha'][:4], numero=f['numero'], orden=1)
            self.pon('recibos', **clave, fecha=f['fecha'], vencimiento=f['vence'], importe=f['total'], pendiente=0 if f['cobrada'] else f['total'], id_origen=f"factura:{f['_id']}")
            if f['cobrada']:
                self.pon('recibos_pagos', **clave, pago=1, fecha=f['cobrada'], importe=f['total'], concepto='recibo', codbanco='1', id_origen=f"factura:{f['_id']}")
