"""Carga las tablas comunes en una base eneboo/olula (PostgreSQL). Igual para cualquier origen.

- Todo va en UNA transacción: si algo falla no queda nada a medias. Con simular=True se deshace al final.
- Relanzable: los maestros se actualizan por código; los documentos, recibos y cobros migrados se rehacen por código.
- Nunca toca documentos que no creó la migración (los suyos llevan 'Nº original:' en observaciones) ni facturas que no estén
  en estado PRE_Verifactu: serían documentos reales de eneboo.
- Los asientos migrados se apuntan en la tabla migracion_asientos, que eneboo no usa: así se distinguen de los hechos en eneboo.
- Solo rellena columnas que existan en el destino, porque cambian según las extensiones instaladas.
"""
import collections

import psycopg2
from psycopg2.extras import execute_values

# Campos que son claves: si no caben hay que parar, no recortar
CLAVES = {'codcliente', 'codproveedor', 'referencia', 'codfamilia', 'codpago', 'codserie', 'codigo', 'codagente', 'codalmacen',
          'codimpuesto', 'codejercicio', 'numero', 'codgrupo', 'cifnif', 'codsubcuenta', 'iban', 'codgrupoivaneg', 'codbarras'}
# Valores para columnas obligatorias que solo tienen algunas instalaciones (303, 340, 349...): los que Eneboo pone por defecto
DACHSER = dict(entregadom='', requieredni='', segconductor='')
FIJOS = {'facturascli': dict(manual340=False, excluir303=False, clavemodelo349='Auto', desglose340=1),
         'facturasprov': dict(manual340=False, excluir303=False, clavemodelo349='Auto', desglose340=1, tratamientoivaimport='Total', criteriocaja=False),
         'almacenes': dict(trazabilidad=True),       # extensión de trazabilidad: su valor por defecto
         'articulos': dict(stockcomp=False, diasprodenvio=0, tipostock='Granel'),
         'clientes': dict(pordtoesp=0, **DACHSER),
         'pedidoscli': DACHSER,
         'albaranescli': dict(etiquetasadr=False, **DACHSER),
         'recibosprov': dict(gastos='Ordenante', situacion='En cartera', tipooperacion='Nóminas y Transferencias')}

MARCA = 'Nº original: '
# tipo común -> tabla, id, tabla de líneas, contador
DOCUMENTOS = {'PRC': ('presupuestoscli', 'idpresupuesto', 'lineaspresupuestoscli', 'npresupuestocli'),
              'PEC': ('pedidoscli', 'idpedido', 'lineaspedidoscli', 'npedidocli'),
              'ALC': ('albaranescli', 'idalbaran', 'lineasalbaranescli', 'nalbarancli'),
              'FAC': ('facturascli', 'idfactura', 'lineasfacturascli', 'nfacturacli'),
              'TIC': ('facturascli', 'idfactura', 'lineasfacturascli', 'nfacturacli'),
              'PEP': ('pedidosprov', 'idpedido', 'lineaspedidosprov', 'npedidoprov'),
              'ALP': ('albaranesprov', 'idalbaran', 'lineasalbaranesprov', 'nalbaranprov'),
              'FAP': ('facturasprov', 'idfactura', 'lineasfacturasprov', 'nfacturaprov')}
FACTURAS, ALBARANES = ('FAC', 'TIC', 'FAP'), ('ALC', 'ALP')
# tabla de facturas -> recibos, pagos, desglose de IVA
TESORERIA = {'facturascli': ('reciboscli', 'pagosdevolcli', 'lineasivafactcli'),
             'facturasprov': ('recibosprov', 'pagosdevolprov', 'lineasivafactprov')}
NOMBRES = {'PRC': 'Presupuesto', 'PEC': 'Pedido', 'ALC': 'Albarán', 'TIC': 'Ticket', 'FAC': 'Factura', 'PEP': 'Pedido', 'ALP': 'Albarán', 'FAP': 'Factura'}


class Cargador:

    def __init__(self, comun, dsn, simular=False):
        self.c, self.simular = comun, simular
        self.pg = psycopg2.connect(dsn)
        self.cur = self.pg.cursor()
        self.columnas, self.recortes, self.cuenta, self.nuevas = {}, collections.Counter(), [], collections.Counter()
        self.equiv = {(t, o): d for t, o, d in comun.execute('SELECT tipo, origen, destino FROM equivalencias')}

    def eq(self, tipo, origen):
        if origen is None:
            return None
        destino = self.equiv.get((tipo, origen))
        if not destino:
            raise ValueError(f'Falta la equivalencia {tipo}: {origen!r}')
        return destino

    def filas(self, sql, *args):
        cur = self.c.execute(sql, args)
        nombres = [d[0] for d in cur.description]
        return [dict(zip(nombres, r)) for r in cur]

    def esquema(self, tabla):
        if tabla not in self.columnas:
            self.cur.execute('SELECT column_name, character_maximum_length, is_nullable, column_default FROM information_schema.columns '
                             "WHERE table_schema = 'public' AND table_name = %s", (tabla,))
            self.columnas[tabla] = {n: (largo, nulo == 'YES' or defecto is not None) for n, largo, nulo, defecto in self.cur}
        return self.columnas[tabla]

    def prepara(self, tabla, filas):
        """Quita columnas que no existen, recorta textos largos y comprueba las obligatorias."""
        esq = self.esquema(tabla)
        fijos = FIJOS.get(tabla, {})
        cols = [c for c in {**filas[0], **fijos} if c in esq]
        faltan = [c for c, (_, opcional) in esq.items() if not opcional and c not in cols]
        if faltan:
            raise ValueError(f'{tabla}: columnas obligatorias sin rellenar {faltan}')
        salida = []
        for f in filas:
            f = {**fijos, **f}
            for c in cols:
                v, (largo, opcional) = f[c], esq[c]
                if v is None and not opcional:
                    raise ValueError(f'{tabla}.{c} es obligatoria y viene vacía: {f}')
                if largo and isinstance(v, str) and len(v) > largo:
                    if c in CLAVES:
                        raise ValueError(f'{tabla}.{c}: {v!r} no cabe en {largo}')
                    f[c] = v[:largo].rstrip()
                    self.recortes[f'{tabla}.{c} ({largo})'] += 1
            salida.append(tuple(f[c] for c in cols))
        return cols, salida

    def inserta(self, tabla, filas, clave=None, conservar=()):
        """clave: columna única; si ya existe se actualiza (salvo las de 'conservar')."""
        if not filas:
            self.cuenta.append((tabla, 0))
            return
        cols, valores = self.prepara(tabla, filas)
        sql = f"INSERT INTO {tabla} ({', '.join(cols)}) VALUES %s"
        if clave:
            cambia = [c for c in cols if c != clave and c not in conservar]
            sql += f' ON CONFLICT ({clave}) DO ' + ('UPDATE SET ' + ', '.join(f'{c} = EXCLUDED.{c}' for c in cambia) if cambia else 'NOTHING')
        execute_values(self.cur, sql, valores, page_size=1000)
        self.nuevas[tabla] += len(filas)
        if self.nuevas[tabla] > 2000:       # sin estadísticas de lo recién insertado, las consultas que vienen detrás tardan minutos
            self.cur.execute(f'ANALYZE {tabla}')
            self.nuevas[tabla] = 0
        self.cuenta.append((tabla, len(filas)))

    def borra_hijas(self, tabla, campo, valores):
        if not valores:
            return
        self.cur.execute(f'DELETE FROM {tabla} WHERE {campo} IN (SELECT unnest(%s))', (list(valores),))

    def ids(self, tabla, campo, n):
        # pg_get_serial_sequence no sirve: en eneboo la secuencia no siempre pertenece a la columna
        (defecto,), = self.consulta("SELECT column_default FROM information_schema.columns WHERE table_schema = 'public' "
                                    'AND table_name = %s AND column_name = %s', tabla, campo)
        self.cur.execute(f'SELECT {defecto} FROM generate_series(1, %s)', (n,))
        return [r[0] for r in self.cur]

    def consulta(self, sql, *args):
        self.cur.execute(sql, args)
        return self.cur.fetchall()

    def ejecutar(self):
        try:
            self.cur.execute("SELECT pg_advisory_xact_lock(hashtext('migracion_generica'))")
            self.configuracion()
            self.maestros()
            self.plan_contable()
            self.documentos()
            self.recibos('facturascli', ('FAC', 'TIC'))
            self.recibos('facturasprov', ('FAP',))
            self.contabilidad()
            self.secuencias()
            if self.simular:
                self.pg.rollback()
            else:
                self.pg.commit()
        except Exception:
            self.pg.rollback()
            raise
        totales = collections.Counter()
        for t, n in self.cuenta:
            totales[t] += n
        for t, n in totales.items():
            print(f'  {t:28} {n:7}')
        for t, n in self.recortes.items():
            print(f'  recortado {t}: {n}')
        print('SIMULACIÓN: no se ha guardado nada' if self.simular else 'Carga confirmada')

    # ---------- configuración ----------
    def configuracion(self):
        (idempresa,), = self.consulta('SELECT min(id) FROM empresa')
        divisas = {d for d, in self.consulta('SELECT coddivisa FROM divisas')}
        faltan = [d for d, in self.c.execute('SELECT DISTINCT coddivisa FROM documentos') if d not in divisas]
        if faltan:
            raise ValueError(f'Divisas sin dar de alta en el destino: {faltan}')
        for e in self.filas('SELECT * FROM ejercicios'):
            extra = ', plancontable' if 'plancontable' in self.esquema('ejercicios') else ''
            self.cur.execute(f"INSERT INTO ejercicios (codejercicio, nombre, fechainicio, fechafin, estado, idempresa, longsubcuenta{extra}) "
                             f"SELECT %s, %s, %s, %s, 'ABIERTO', %s, longsubcuenta{extra} FROM ejercicios ORDER BY codejercicio LIMIT 1 "
                             'ON CONFLICT (codejercicio) DO NOTHING',
                             (e['codejercicio'], 'EJERCICIO ' + e['codejercicio'], e['fecha_inicio'], e['fecha_fin'], idempresa))
        self.inserta('impuestos', [dict(codimpuesto=self.eq('impuesto', i['codimpuesto']), iva=i['iva'], recargo=i['recargo'],
                                        descripcion=f"I.V.A. {i['iva']:g} %", habilitartipos=False)
                                   for i in self.filas('SELECT * FROM impuestos')], 'codimpuesto', conservar=('descripcion', 'habilitartipos'))
        self.impuesto_iva = {i['iva']: self.eq('impuesto', i['codimpuesto']) for i in self.filas('SELECT * FROM impuestos')}
        series = {}
        for s in self.filas('SELECT * FROM series ORDER BY codserie'):
            cod = self.eq('serie', f"{s['tipo_doc']}:{s['codserie']}")
            series[cod] = dict(codserie=cod, descripcion=s['descripcion'], rectificativa=bool(s['rectificativa']),
                               simplificada=bool(s['simplificada']), siniva=False, irpf=0)
        self.inserta('series', list(series.values()), 'codserie')
        self.inserta('almacenes', [dict(codalmacen=self.eq('almacen', a['codalmacen']), nombre=a['nombre'], idempresa=idempresa)
                                   for a in self.filas('SELECT * FROM almacenes')], 'codalmacen')
        self.inserta('agentes', [dict(codagente=self.eq('agente', a['codagente']), nombre=a['nombre'], apellidos='', nombreap=a['nombre'],
                                      dnicif='', porcomision=a['porcomision'] or 0) for a in self.filas('SELECT * FROM agentes')], 'codagente')
        # Los bancos sin IBAN (tarjetas) también se dan de alta: hay cobros hechos por ellos
        self.inserta('cuentasbanco', [dict(codcuenta=b['codbanco'], descripcion=b['nombre'], codsubcuenta=self.eq('banco', b['codbanco']),
                                           idempresa=idempresa, obsoleta=False, **self.cuenta_bancaria(b['iban']))
                                      for b in self.filas('SELECT * FROM bancos_empresa')], 'codcuenta')
        self.inserta('gruposclientes', self.filas('SELECT codgrupo, nombre FROM grupos_clientes'), 'codgrupo')
        # Varias formas del origen pueden acabar en la misma de eneboo
        pagos = {}
        for p in self.filas('SELECT * FROM formas_pago ORDER BY codpago DESC'):
            cod = self.eq('forma_pago', p['codpago'])
            if cod not in pagos or p['codpago'] != '-':
                pagos[cod] = (p['codpago'], dict(codpago=cod, descripcion=p['descripcion'], domiciliado=bool(p['domiciliado']),
                                                 genrecibos='Pagados' if p['pagado'] else 'Emitidos'))
        self.inserta('formaspago', [d for _, d in pagos.values()], 'codpago')
        self.borra_hijas('plazos', 'codpago', pagos)
        self.inserta('plazos', [dict(codpago=cod, dias=z['dias'], aplazado=z['porcentaje']) for cod, (origen, _) in pagos.items()
                                for z in self.filas('SELECT * FROM formas_pago_plazos WHERE codpago = ? ORDER BY orden', origen)])
        self.grupos_iva = {}
        for cod, regimen in self.consulta("SELECT codgrupoivaneg, regimeniva FROM gruposcontablesivaneg "
                                          "ORDER BY (codgrupoivaneg IN ('NACIONAL', 'EXENTO', 'EXPORT', 'U.E.')) DESC"):
            self.grupos_iva.setdefault(regimen, cod)
        self.provincias = {c: (i, p) for i, c, p in self.consulta("SELECT idprovincia, codigo, provincia FROM provincias WHERE codpais = 'ES'")}

    @staticmethod
    def cuenta_bancaria(iban):
        ccc = (iban or '')[4:]
        partes = (ccc[:4], ccc[4:8], ccc[8:10], ccc[10:]) if (iban or '')[:2] == 'ES' else (None,) * 4
        return dict(iban=iban, codpais=(iban or 'ES')[:2], codigocuenta=ccc, **dict(zip(('ctaentidad', 'ctaagencia', 'ctadc', 'cuenta'), partes)))

    # ---------- maestros ----------
    def lugar(self, r):
        """La provincia sale del código postal, que es más fiable que el texto."""
        cp = r['codpostal'] or ''
        idprov, prov = self.provincias.get(cp[:2], (None, None)) if r['codpais'] == 'ES' and len(cp) == 5 and cp.isdigit() else (None, None)
        return dict(codpostal=cp or None, ciudad=r['ciudad'], idprovincia=idprov, provincia=prov or r['provincia'] or None, codpais=r['codpais'])

    def maestros(self):
        (serie_habitual,), = self.c.execute("SELECT valor FROM lote WHERE clave = 'serie_habitual_clientes'").fetchall()
        self.inserta('familias', [dict(codfamilia=self.eq('familia', f['codfamilia']), descripcion=f['descripcion'])
                                  for f in self.filas('SELECT * FROM familias')], 'codfamilia')
        for tipo, tabla, campo, tdir in (('C', 'clientes', 'codcliente', 'dirclientes'), ('P', 'proveedores', 'codproveedor', 'dirproveedores')):
            terceros = self.filas('SELECT * FROM terceros WHERE tipo = ?', tipo)
            filas = [{campo: t['codigo'], 'nombre': t['nombre'], 'nombrecomercial': t['nombre_comercial'], 'cifnif': t['nif'] or '',
                      'tipoidfiscal': t['tipo_nif'], 'telefono1': t['telefono1'], 'telefono2': t['telefono2'], 'fax': t['fax'],
                      'email': t['email'], 'web': t['web'], 'contacto': t['contacto'], 'observaciones': t['observaciones'],
                      'codpago': self.eq('forma_pago', t['codpago']), 'codsubcuenta': self.eq('subcuenta', t['codsubcuenta']),
                      'regimeniva': t['regimen_iva'], 'codgrupoivaneg': self.grupos_iva[t['regimen_iva']], 'coddivisa': 'EUR',
                      'debaja': bool(t['baja']), 'fechaalta': t['fecha_alta'],
                      **({'recargo': bool(t['recargo']), 'codagente': self.eq('agente', t['codagente']), 'codgrupo': t['codgrupo'],
                          'codserie': serie_habitual, 'ivaincluido': False} if tipo == 'C' else {})} for t in terceros]
            self.inserta(tabla, filas, campo)
            self.borra_hijas(tdir, campo, [t['codigo'] for t in terceros])
            self.inserta(tdir, [{campo: d['codigo'], 'descripcion': d['descripcion'], 'direccion': d['direccion'], **self.lugar(d),
                                 **(dict(domfacturacion=bool(d['facturacion']), domenvio=bool(d['envio'])) if tipo == 'C'
                                    else dict(direccionppal=d['orden'] == 1))}
                                for d in self.filas('SELECT * FROM terceros_direcciones WHERE tipo = ? ORDER BY codigo, orden', tipo)])
        self.bancos_clientes()
        principal = dict(self.c.execute('SELECT referencia, codbarras FROM articulos_codbarras WHERE principal = 1'))
        largo_cb = self.esquema('articulos')['codbarras'][0]
        articulos = self.filas('SELECT * FROM articulos')
        self.inserta('articulos', [dict(
            referencia=a['referencia'], descripcion=a['descripcion'], codfamilia=self.eq('familia', a['codfamilia']),
            codimpuesto=self.eq('impuesto', a['codimpuesto']), pvp=a['pvp'], costemedio=a['coste'], fechaalta=a['fecha_alta'],
            codbarras=cb if (cb := principal.get(a['referencia'])) and len(cb) <= largo_cb else None,
            secompra=not a['baja'], sevende=not a['baja'], controlstock=True, nostock=not a['controla_stock'], variable=False)
            for a in articulos if len(a['referencia']) <= 18], 'referencia')
        largas = [a['referencia'] for a in articulos if len(a['referencia']) > 18]
        if largas:
            print('  AVISO artículos no cargados por referencia de más de 18 caracteres:', largas)
        self.borra_hijas('articulosprov', 'referencia', [a['referencia'] for a in articulos])
        self.inserta('articulosprov', [dict(referencia=p['referencia'], codproveedor=p['codproveedor'], nombre=p['nombre'],
                                            refproveedor=p['ref_proveedor'], coste=p['coste'], dto=p['dto'], coddivisa='EUR',
                                            pordefecto=bool(p['principal']), requiereembalajes=False)
                                       for p in self.filas("SELECT p.*, t.nombre FROM articulos_proveedor p JOIN terceros t ON t.tipo = 'P' "
                                                           'AND t.codigo = p.codproveedor WHERE length(p.referencia) <= 18')])

    def bancos_clientes(self):
        bancos = self.filas("SELECT * FROM terceros_bancos WHERE tipo = 'C' ORDER BY codigo, orden")
        self.borra_hijas('cuentasbcocli', 'codcliente', [t for (t,) in self.c.execute("SELECT codigo FROM terceros WHERE tipo = 'C'")])
        (ultimo,), = self.consulta("SELECT coalesce(max(codcuenta::int), 0) FROM cuentasbcocli WHERE codcuenta ~ '^[0-9]+$'")
        filas = [dict(codcuenta=str(i).zfill(6), codcliente=b['codigo'], bic=b['bic'], descripcion='CUENTA PRINCIPAL',
                      **self.cuenta_bancaria(b['iban'])) for i, b in enumerate(bancos, ultimo + 1)]
        self.inserta('cuentasbcocli', filas)
        self.cur.execute('UPDATE clientes c SET codcuentadom = b.codcuenta FROM cuentasbcocli b WHERE b.codcliente = c.codcliente '
                         'AND c.codcliente = ANY(%s)', ([b['codigo'] for b in bancos],))

    # ---------- documentos de venta y de compra ----------
    def prepara_destino(self, tabla, campo_id, lineas, docs):
        """Comprueba que los códigos no pertenecen a documentos ajenos y borra los migrados antes en esas series,
        incluidos los que ya no están en las tablas comunes."""
        existen = self.consulta(f"SELECT {campo_id}, codigo, coalesce(observaciones, '') LIKE %s"
                                + (", coalesce(estado_firma, '')" if tabla == 'facturascli' else ", 'PRE_Verifactu'")
                                + f' FROM {tabla} WHERE codigo = ANY(%s) OR codejercicio || codserie = ANY(%s)', MARCA + '%',
                                [d['codigo'] for d in docs], sorted({d['codejercicio'] + d['serie'] for d in docs}))
        nuestros = {d['codigo'] for d in docs}
        existen = [e for e in existen if e[1] in nuestros or (e[2] and e[3] == 'PRE_Verifactu')]
        ajenos = [e[1] for e in existen if not e[2] or e[3] != 'PRE_Verifactu']
        if ajenos:
            raise ValueError(f'{tabla}: hay {len(ajenos)} documentos con el mismo código que no vienen de una migración o ya se firmaron, p. ej. {ajenos[:3]}')
        viejos = [e[0] for e in existen]
        if tabla in TESORERIA:
            recibos, pagos, desglose = TESORERIA[tabla]
            self.cur.execute(f'DELETE FROM {pagos} WHERE idrecibo IN (SELECT idrecibo FROM {recibos} WHERE idfactura = ANY(%s))', (viejos,))
            self.borra_hijas(recibos, campo_id, viejos)
            self.borra_hijas(desglose, campo_id, viejos)
        self.borra_hijas(lineas, campo_id, viejos)
        self.borra_hijas(tabla, campo_id, viejos)

    def documentos(self):
        if 'estado_firma' not in self.esquema('facturascli'):
            raise ValueError('facturascli no tiene estado_firma: sin él no se puede marcar que las facturas migradas no se envían a la AEAT')
        self.coddir = dict(self.consulta('SELECT codcliente, min(id) FROM dirclientes WHERE domfacturacion GROUP BY 1'))
        porclave = ('tipo_doc', 'codserie', 'numero')
        self.docs = {}
        tablas = collections.defaultdict(list)
        for d in self.filas('SELECT * FROM documentos ORDER BY fecha, tipo_doc, codserie, numero'):
            if d['tipo_doc'] not in DOCUMENTOS:
                continue
            d['serie'] = self.eq('serie', f"{d['tipo_doc']}:{d['codserie']}")
            d['codigo'] = f"{d['codejercicio']}{d['serie'].zfill(2)}{d['numero']:06d}"
            self.docs[tuple(d[c] for c in porclave)] = d
            tablas[DOCUMENTOS[d['tipo_doc']][:3]].append(d)
        # Primero todos los id, porque unos documentos apuntan a otros
        for (tabla, campo_id, lineas), docs in tablas.items():
            self.prepara_destino(tabla, campo_id, lineas, docs)
            for d, i in zip(docs, self.ids(tabla, campo_id, len(docs))):
                d['id'] = i
        for d in self.docs.values():
            d['idasiento'] = self.idasiento.get((d['asiento_ejercicio'], d['asiento_numero']))
            factura = self.docs.get(('FAP' if d['tipo_doc'] == 'ALP' else 'FAC', d['factura_serie'], d['factura_numero']))
            if factura:
                d['idfactura'] = factura['id']
        filas_lineas = collections.defaultdict(list)
        for l in self.filas('SELECT * FROM documentos_lineas ORDER BY tipo_doc, codserie, numero, linea'):
            d = self.docs.get(tuple(l[c] for c in porclave))
            if not d:
                continue
            origen = self.docs[l['origen_tipo'], l['origen_serie'], l['origen_numero']] if l['origen_tipo'] else None
            if origen:
                d.setdefault('origenes', {})[l['origen_tipo'], l['origen_serie'], l['origen_numero']] = origen
                if l['origen_tipo'] == 'TIC':
                    origen.setdefault('sustitutos', {})[d['numero_origen']] = True
                if d['tipo_doc'] in FACTURAS and l['origen_tipo'] in ALBARANES:
                    origen.setdefault('idfactura', d['id'])
            tabla, campo_id, tabla_lineas, _ = DOCUMENTOS[d['tipo_doc']]
            fila = {campo_id: d['id'], 'numlinea': l['linea'], 'referencia': l['referencia'] if len(l['referencia'] or '') <= 18 else None,
                    'descripcion': l['descripcion'], 'cantidad': l['cantidad'], 'pvpunitario': l['precio'], 'pvpunitarioiva': round(l['precio'] * (1 + (l['iva'] or 0) / 100), 6),
                    'pvpsindto': round(l['cantidad'] * l['precio'], 6), 'dtopor': l['dto'], 'dtolineal': l['dto_importe'], 'pvptotal': l['importe'],
                    'codimpuesto': self.eq('impuesto', l['codimpuesto']), 'iva': l['iva'], 'recargo': l['recargo'], 'irpf': d['irpf'], 'porcomision': 0}
            if tabla in TESORERIA:
                fila['idalbaran'] = origen['id'] if origen and l['origen_tipo'] in ALBARANES else None
            elif campo_id == 'idpedido':
                fila.update(totalenalbaran=l['cantidad'] if d['cerrado'] == 2 else 0, cerrada=d['cerrado'] == 2)
            elif tabla == 'presupuestoscli':
                fila['totalenpedido'] = l['cantidad'] if d['cerrado'] == 2 else 0
            filas_lineas[tabla_lineas].append(fila)
        for (tabla, campo_id, lineas), docs in tablas.items():
            self.inserta(tabla, [self.cabecera(tabla, campo_id, d) for d in docs])
            self.inserta(lineas, filas_lineas[lineas])
        impuesto = {i['iva']: self.eq('impuesto', i['codimpuesto']) for i in self.filas('SELECT * FROM impuestos')}
        for tabla, tipos in (('facturascli', ('FAC', 'TIC')), ('facturasprov', ('FAP',))):
            self.inserta(TESORERIA[tabla][2], [dict(
                idfactura=self.docs[i['tipo_doc'], i['codserie'], i['numero']]['id'], codimpuesto=impuesto[i['iva']], iva=i['iva'], recargo=i['recargo'],
                neto=i['base'], totaliva=i['cuota'], totalrecargo=i['cuota_recargo'], totallinea=round(i['base'] + i['cuota'] + i['cuota_recargo'], 2))
                for i in self.filas('SELECT * FROM documentos_iva') if i['tipo_doc'] in tipos])

    def cabecera(self, tabla, campo_id, d):
        obs = [MARCA + d['numero_origen']]
        # El enlace albarán-factura va por id; los demás no tienen campo en eneboo y se anotan
        obs += [f"{NOMBRES[o['tipo_doc']]}: {o['numero_origen']}" for o in d.get('origenes', {}).values() if not (tabla in TESORERIA and o['tipo_doc'] in ALBARANES)]
        obs += [f'Sustituido por: {s}' for s in d.get('sustitutos', {}) if d['asiento_numero'] is None]
        if len(d['numero_tercero'] or '') > (self.esquema(tabla).get('numproveedor') or (99,))[0]:
            obs.append(f"Referencia del proveedor: {d['numero_tercero']}")
        if d['observaciones']:
            obs.append(d['observaciones'])
        fila = dict(
            codigo=d['codigo'], numero=str(d['numero']), codserie=d['serie'], codejercicio=d['codejercicio'], fecha=d['fecha'],
            codcliente=d['codtercero'], nombrecliente=d['nombre'], codproveedor=d['codtercero'], nombre=d['nombre'], numproveedor=d['numero_tercero'],
            cifnif=d['nif'] or '', coddir=self.coddir.get(d['codtercero']),
            direccion=d['direccion'] or '', **self.lugar(d), codpago=self.eq('forma_pago', d['codpago']),
            codagente=self.eq('agente', d['codagente']), porcomision=0, codalmacen=self.eq('almacen', d['codalmacen']),
            coddivisa=d['coddivisa'], tasaconv=d['tasaconv'], neto=d['neto'], totaliva=d['total_iva'], totalrecargo=d['total_recargo'],
            irpf=d['irpf'], totalirpf=d['total_irpf'], recfinanciero=0, total=d['total'], totaleuros=round(d['total'] * d['tasaconv'], 2),
            regimeniva=d['regimen_iva'], codgrupoivaneg=self.grupos_iva[d['regimen_iva']], observaciones='\n'.join(obs))
        fila[campo_id] = d['id']
        fila['idasiento'] = d['idasiento']
        if tabla == 'facturascli':
            fila.update(fechaoperacion=d['fecha_operacion'], hora=d['hora'] or '00:00:00', simplificada=d['tipo_doc'] == 'TIC',
                        deabono=bool(d['rectificativa']), estado_firma='PRE_Verifactu', nogenerarasiento=True, editable=True,
                        automatica=any(o['tipo_doc'] == 'ALC' for o in d.get('origenes', {}).values()), servicios=False, tpv=False)
        elif tabla == 'facturasprov':
            fila.update(hora=d['hora'] or '00:00:00', deabono=False, nogenerarasiento=True, editable=True, servicios=False,
                        automatica=any(o['tipo_doc'] == 'ALP' for o in d.get('origenes', {}).values()))
        elif d['tipo_doc'] in ALBARANES:
            # En eneboo un albarán sin facturar lleva idfactura 0 en ventas y vacío en compras
            fila.update(hora=d['hora'] or '00:00:00', deabono=False, ptefactura='idfactura' not in d and d['cerrado'] != 2,
                        idfactura=d.get('idfactura', 0 if d['tipo_doc'] == 'ALC' else None))
        elif campo_id == 'idpedido':
            fila.update(fechasalida=d['fecha'], fechaentrada=d['fecha'], editable=d['cerrado'] != 2, servido=('No', 'Parcial', 'Sí')[d['cerrado']])
        else:
            fila.update(fechasalida=d['fecha'], editable=not d['cerrado'], servido=('No', 'Parcial', 'Sí')[d['cerrado']])
        return fila

    # ---------- recibos, cobros y pagos ----------
    def recibos(self, facturas, tipos):
        t_recibos, t_pagos, _ = TESORERIA[facturas]
        cliente = facturas == 'facturascli'
        (idempresa,), = self.consulta('SELECT min(id) FROM empresa')
        recibos = [r for r in self.filas('SELECT * FROM recibos ORDER BY vencimiento, tipo_doc, codserie, numero, orden') if r['tipo_doc'] in tipos]
        pagos = collections.defaultdict(list)
        for p in self.filas('SELECT * FROM recibos_pagos ORDER BY fecha, pago'):
            pagos[p['tipo_doc'], p['codserie'], p['numero'], p['orden']].append(p)
        filas, filas_pagos = [], []
        for r, idr in zip(recibos, self.ids(t_recibos, 'idrecibo', len(recibos))):
            d = self.docs[r['tipo_doc'], r['codserie'], r['numero']]
            suyos = self.movimientos(pagos[r['tipo_doc'], r['codserie'], r['numero'], r['orden']], r['importe'])
            pagado = abs(r['pendiente']) < 0.005
            ccc = r['ccc'] or ''
            filas.append(dict(
                idrecibo=idr, codigo=f"{d['codigo']}-{r['orden']:02d}", numero=r['orden'], idfactura=d['id'], fecha=r['fecha'], fechav=r['vencimiento'],
                fechapago=suyos[-1]['fecha'] if pagado and suyos else None, importe=r['importe'], importeeuros=round(r['importe'] * d['tasaconv'], 2),
                estado='Pagado' if pagado else 'Emitido', situacion='En cartera', coddivisa=d['coddivisa'],
                **(dict(codcliente=d['codtercero'], nombrecliente=d['nombre'], coddir=self.coddir.get(d['codtercero'])) if cliente
                   else dict(codproveedor=d['codtercero'], nombreproveedor=d['nombre'])),
                cifnif=d['nif'] or '', direccion=d['direccion'] or '', **self.lugar(d), codpago=self.eq('forma_pago', d['codpago']),
                codagente=self.eq('agente', d['codagente']), idempresa=idempresa, idremesa=0,
                ctaentidad=ccc[:4] or None, ctaagencia=ccc[4:8] or None, dc=ccc[8:10] or None, cuenta=ccc[10:] or None))
            filas_pagos += [dict(
                idrecibo=idr, fecha=p['fecha'], tipo='Devolución' if p['devolucion'] else 'Pago', tasaconv=d['tasaconv'],
                descripcion=('Cobro' if cliente else 'Pago') + ' migrado: ' + p['concepto'], codcuenta=p['codbanco'], codsubcuenta=self.eq('banco', p['codbanco']),
                idsubcuenta=self.idsubcuenta.get((p['fecha'][:4], self.eq('banco', p['codbanco']))), idasiento=self.idasiento.get((p['asiento_ejercicio'], p['asiento_numero'])),
                editable=True, nogenerarasiento=True, tpv=False) for p in suyos]
        self.inserta(t_recibos, filas)
        self.inserta(t_pagos, filas_pagos)
        # Igual que la tesorería de eneboo al cobrar o pagar: la factura con algún recibo pagado deja de ser editable
        self.cur.execute(f"UPDATE {facturas} f SET editable = false WHERE f.idfactura = ANY(%s) AND EXISTS (SELECT 1 FROM {t_recibos} r "
                         "WHERE r.idfactura = f.idfactura AND r.estado = 'Pagado')", ([r['idfactura'] for r in filas],))

    @staticmethod
    def movimientos(apuntes, importe):
        """eneboo cobra el recibo entero: sus pagos no llevan importe y alternan Pago / Devolución. Varios apuntes seguidos
        del mismo signo quedan en uno, con la fecha en que se completó el importe."""
        grupos = []
        for p in apuntes:
            if not grupos or grupos[-1][0]['devolucion'] != p['devolucion']:
                grupos.append([])
            grupos[-1].append(p)
        res = []
        for g in grupos:
            suma = 0
            for p in g:
                suma += abs(p['importe'])
                if suma >= abs(importe) - 0.02:
                    break
            res.append(p if len(g) == 1 else {**p, 'concepto': f"{p['concepto']} ({len(g)} apuntes)"})
        return res

    # ---------- contabilidad ----------
    def plan_contable(self):
        """Plan de cada ejercicio, subcuentas y números internos de los asientos, que hacen falta para enlazar facturas y pagos."""
        self.ejercicios = [e['codejercicio'] for e in self.filas('SELECT * FROM ejercicios ORDER BY codejercicio')]
        self.subcuentas = self.filas('SELECT s.*, c.descripcion AS cuenta FROM subcuentas s JOIN cuentas c USING (codcuenta)')
        self.idsubcuenta, self.idasiento = {}, {}
        avisos = collections.defaultdict(list)
        for ej in self.ejercicios:
            if not self.consulta('SELECT 1 FROM co_cuentas WHERE codejercicio = %s LIMIT 1', ej):
                self.copia_plan(ej)
            cuentas = {c: (i, e) for c, i, e in self.consulta('SELECT codcuenta, idcuenta, idcuentaesp FROM co_cuentas WHERE codejercicio = %s', ej)}
            existen = dict(self.consulta('SELECT codsubcuenta, idsubcuenta FROM co_subcuentas WHERE codejercicio = %s', ej))
            nuevas, cambios, creadas = [], [], []
            for s in self.subcuentas:
                cod = s['codsubcuenta']
                # Cuelga de la cuenta más larga del plan, como en eneboo: 4300001716 de la 4300
                cuenta = next((cod[:n] for n in (5, 4, 3) if cod[:n] in cuentas), None)
                if not cuenta:
                    cuenta = cod[:3]
                    cuentas[cuenta] = (self.crea_cuenta(ej, cuenta, s['cuenta']), None)
                    creadas.append(cuenta)
                impuesto = self.impuesto_iva.get(s['iva']) if s['iva'] else None
                if cod in existen:
                    cambios.append((existen[cod], s['descripcion'], s['iva'], impuesto))
                else:
                    nuevas.append(dict(codsubcuenta=cod, codejercicio=ej, codcuenta=cuenta, idcuenta=cuentas[cuenta][0], idcuentaesp=cuentas[cuenta][1],
                                       descripcion=s['descripcion'], iva=s['iva'], codimpuesto=impuesto, recargo=0, debe=0, haber=0, saldo=0, coddivisa='EUR'))
            if creadas:
                avisos[' '.join(sorted(creadas))].append(ej)
            if nuevas:
                self.inserta('co_subcuentas', nuevas)
            if cambios:
                execute_values(self.cur, 'UPDATE co_subcuentas s SET descripcion = v.d, iva = v.iva, codimpuesto = v.imp FROM (VALUES %s) AS v (id, d, iva, imp) '
                                         'WHERE s.idsubcuenta = v.id', cambios, template='(%s, %s, %s::float8, %s::varchar)', page_size=2000)
            self.idsubcuenta.update({(ej, c): i for c, i in self.consulta('SELECT codsubcuenta, idsubcuenta FROM co_subcuentas WHERE codejercicio = %s', ej)})
        for cuentas, ejs in avisos.items():
            print(f"  AVISO cuentas creadas en {ejs[0]}{f' a {ejs[-1]} ({len(ejs)} ejercicios)' if len(ejs) > 1 else ''}, no estaban en el plan: {cuentas}")
        for lado, tabla, campo in (('C', 'co_subcuentascli', 'codcliente'), ('P', 'co_subcuentasprov', 'codproveedor')):
            terceros = [(t['codigo'], self.eq('subcuenta', t['codsubcuenta'])) for t in self.filas('SELECT codigo, codsubcuenta FROM terceros WHERE tipo = ?', lado) if t['codsubcuenta']]
            self.cur.execute(f'DELETE FROM {tabla} WHERE codejercicio = ANY(%s) AND {campo} = ANY(%s)', (self.ejercicios, [t[0] for t in terceros]))
            self.inserta(tabla, [{campo: c, 'codejercicio': ej, 'codsubcuenta': s, 'idsubcuenta': self.idsubcuenta[ej, s]} for ej in self.ejercicios for c, s in terceros])
        # Las fichas apuntan a la subcuenta del ejercicio en curso
        (actual,), = self.consulta('SELECT codejercicio FROM empresa ORDER BY id LIMIT 1')
        actual = actual if actual in self.ejercicios else self.ejercicios[-1]
        for tabla in ('clientes', 'proveedores', 'cuentasbanco'):
            if 'idsubcuenta' in self.esquema(tabla):
                self.cur.execute(f'UPDATE {tabla} t SET idsubcuenta = s.idsubcuenta FROM co_subcuentas s WHERE s.codejercicio = %s AND s.codsubcuenta = t.codsubcuenta', (actual,))

        self.cur.execute('CREATE TABLE IF NOT EXISTS migracion_asientos (idasiento integer PRIMARY KEY)')
        self.asientos = self.filas('SELECT * FROM asientos ORDER BY codejercicio, numero')
        viejos = [i for (i,) in self.consulta('SELECT m.idasiento FROM migracion_asientos m JOIN co_asientos a USING (idasiento) WHERE a.codejercicio = ANY(%s)', self.ejercicios)]
        self.borra_hijas('co_partidas', 'idasiento', viejos)
        self.borra_hijas('co_asientos', 'idasiento', viejos)
        self.borra_hijas('migracion_asientos', 'idasiento', viejos)
        nuestros = {(a['codejercicio'], a['numero']) for a in self.asientos}
        ajenos = [f'{e}/{n}' for e, n in self.consulta('SELECT codejercicio, numero FROM co_asientos WHERE codejercicio = ANY(%s)', self.ejercicios) if (e, n) in nuestros]
        if ajenos:
            raise ValueError(f'co_asientos: hay {len(ajenos)} asientos con el mismo número que no vienen de una migración, p. ej. {ajenos[:3]}')
        for a, i in zip(self.asientos, self.ids('co_asientos', 'idasiento', len(self.asientos))):
            self.idasiento[a['codejercicio'], a['numero']] = i

    def copia_plan(self, ej):
        """Copia grupos, epígrafes y cuentas del ejercicio con plan más reciente."""
        fuente = self.consulta('SELECT max(codejercicio) FROM co_cuentas')[0][0]
        if not fuente:
            raise ValueError('La base no tiene plan contable en ningún ejercicio: créalo antes en eneboo')
        p = dict(n=ej, o=fuente)
        self.cur.execute('INSERT INTO co_gruposepigrafes (codejercicio, codgrupo, descripcion) SELECT %(n)s, codgrupo, descripcion FROM co_gruposepigrafes WHERE codejercicio = %(o)s', p)
        self.cur.execute('INSERT INTO co_epigrafes (codejercicio, codepigrafe, descripcion, idgrupo) SELECT %(n)s, o.codepigrafe, o.descripcion, n.idgrupo FROM co_epigrafes o '
                         'LEFT JOIN co_gruposepigrafes og ON og.idgrupo = o.idgrupo LEFT JOIN co_gruposepigrafes n ON n.codgrupo = og.codgrupo AND n.codejercicio = %(n)s '
                         'WHERE o.codejercicio = %(o)s', p)
        self.cur.execute('UPDATE co_epigrafes d SET idpadre = np.idepigrafe FROM co_epigrafes o JOIN co_epigrafes op ON op.idepigrafe = o.idpadre JOIN co_epigrafes np '
                         'ON np.codepigrafe = op.codepigrafe AND np.codejercicio = %(n)s WHERE d.codejercicio = %(n)s AND o.codejercicio = %(o)s AND o.codepigrafe = d.codepigrafe', p)
        self.cur.execute('INSERT INTO co_cuentas (codejercicio, codcuenta, descripcion, codepigrafe, idepigrafe, codbalance, idcuentaesp) SELECT %(n)s, c.codcuenta, c.descripcion, '
                         'c.codepigrafe, n.idepigrafe, c.codbalance, c.idcuentaesp FROM co_cuentas c LEFT JOIN co_epigrafes n ON n.codepigrafe = c.codepigrafe AND n.codejercicio = %(n)s '
                         'WHERE c.codejercicio = %(o)s', p)
        self.cuenta.append((f'co_cuentas (copia de {fuente})', self.cur.rowcount))

    def crea_cuenta(self, ej, cod, descripcion):
        epigrafe = self.consulta('SELECT idepigrafe FROM co_epigrafes WHERE codejercicio = %s AND codepigrafe = %s', ej, cod[:2])
        if not epigrafe:
            grupo = self.consulta('SELECT idgrupo FROM co_gruposepigrafes WHERE codejercicio = %s AND codgrupo = %s', ej, cod[:1])
            if not grupo:
                raise ValueError(f'No hay grupo {cod[:1]} en el plan de {ej} para la cuenta {cod}')
            epigrafe = self.consulta('INSERT INTO co_epigrafes (codejercicio, codepigrafe, descripcion, idgrupo) VALUES (%s, %s, %s, %s) RETURNING idepigrafe',
                                     ej, cod[:2], descripcion, grupo[0][0])
        return self.consulta('INSERT INTO co_cuentas (codejercicio, codcuenta, descripcion, codepigrafe, idepigrafe) VALUES (%s, %s, %s, %s, %s) RETURNING idcuenta',
                             ej, cod, descripcion, cod[:2], epigrafe[0][0])[0][0]

    def contabilidad(self):
        facturas = collections.defaultdict(list)
        for d in self.docs.values():
            if d['idasiento']:
                facturas[d['idasiento']].append(d)
        por_numero = {d['numero_origen']: d for d in self.docs.values() if d['tipo_doc'] in FACTURAS}
        partidas, importes, tipos = [], collections.Counter(), {}
        for p in self.filas('SELECT * FROM partidas ORDER BY codejercicio, asiento, orden'):
            ida = self.idasiento[p['codejercicio'], p['asiento']]
            importes[ida] += p['debe']
            fila = dict(idasiento=ida, codsubcuenta=p['codsubcuenta'], idsubcuenta=self.idsubcuenta[p['codejercicio'], p['codsubcuenta']], concepto=p['concepto'],
                        debe=p['debe'], haber=p['haber'], saldo=0, subsaldo=0, debeme=0, haberme=0, coddivisa='EUR', tasaconv=1, recargo=0,
                        baseimponible=p['base'] or 0, iva=p['iva'] or 0, codimpuesto=self.impuesto_iva[p['iva']] if p['iva'] else None, cifnif=p['nif'],
                        codcontrapartida=p['contrapartida'], idcontrapartida=self.idsubcuenta.get((p['codejercicio'], p['contrapartida'])),
                        documento=None, tipodocumento=None, codserie=None, factura=None)
            if p['libro']:
                # Con factura en eneboo se pone su código; si no, el número tal como está en el libro
                suyas = facturas[ida]
                f = suyas[0] if len(suyas) == 1 else por_numero.get(p['documento'])
                fila.update(tipodocumento='Factura de cliente' if p['libro'] == 'emitidas' else 'Factura de proveedor',
                            documento=f['codigo'] if f else p['documento'], codserie=f['serie'] if f else None, factura=f['numero'] if f else None)
                tipos[ida] = fila['tipodocumento'], fila['documento']
            partidas.append(fila)
        self.inserta('co_asientos', [dict(
            idasiento=(i := self.idasiento[a['codejercicio'], a['numero']]), numero=a['numero'], codejercicio=a['codejercicio'], fecha=a['fecha'], concepto=a['concepto'],
            importe=round(importes[i], 2), tipodocumento=tipos.get(i, (None, None))[0], documento=tipos.get(i, (None, None))[1], editable=i not in facturas)
            for a in self.asientos])
        self.inserta('co_partidas', partidas)
        execute_values(self.cur, 'INSERT INTO migracion_asientos VALUES %s', [(i,) for i in self.idasiento.values()], page_size=5000)
        self.cur.execute('UPDATE co_subcuentas s SET debe = coalesce(t.debe, 0), haber = coalesce(t.haber, 0), saldo = coalesce(t.debe, 0) - coalesce(t.haber, 0) '
                         'FROM co_subcuentas x LEFT JOIN (SELECT idsubcuenta, round(sum(debe)::numeric, 2)::float8 debe, round(sum(haber)::numeric, 2)::float8 haber '
                         'FROM co_partidas GROUP BY 1) t USING (idsubcuenta) WHERE x.idsubcuenta = s.idsubcuenta AND s.codejercicio = ANY(%s)', (self.ejercicios,))
        campos = {'apertura': 'idasientoapertura', 'regularizacion': 'idasientopyg', 'cierre': 'idasientocierre'}
        for a in self.asientos:
            if a['tipo'] in campos:
                self.cur.execute(f"UPDATE ejercicios SET {campos[a['tipo']]} = %s WHERE codejercicio = %s", (self.idasiento[a['codejercicio'], a['numero']], a['codejercicio']))
        for e in self.filas('SELECT * FROM ejercicios WHERE cerrado = 1'):
            self.cur.execute("UPDATE ejercicios SET estado = 'CERRADO' WHERE codejercicio = %s", (e['codejercicio'],))
        # Los balances suman por la cuenta de la subcuenta; las que no empiezan por ninguna de co_cuentascb se quedan fuera
        if self.esquema('co_cuentascb'):
            for ej, cta, saldo in self.consulta(
                    "SELECT s.codejercicio, s.codcuenta, round(sum(s.debe - s.haber)::numeric, 2) FROM co_subcuentas s WHERE s.codejercicio = ANY(%s) AND NOT EXISTS "
                    "(SELECT 1 FROM co_cuentascb b WHERE s.codcuenta LIKE b.codcuenta || '%%') GROUP BY 1, 2 HAVING abs(sum(s.debe - s.haber)) > 0.005 ORDER BY 1, 2", self.ejercicios):
                print(f'  AVISO cuenta con saldo que no recoge ningún balance de eneboo: {ej} {cta} {saldo}')
        # Siguiente asiento: detrás del último normal. Los de regularización y cierre pueden llevar números altos (900000) o los siguientes: esos se saltan
        for ej in self.ejercicios:
            numeros = {a['numero'] for a in self.asientos if a['codejercicio'] == ej}
            siguiente = max((a['numero'] for a in self.asientos if a['codejercicio'] == ej and a['tipo'] not in ('regularizacion', 'cierre')), default=0) + 1
            while siguiente in numeros:
                siguiente += 1
            self.cur.execute("UPDATE co_secuencias SET valorout = greatest(valorout, %s) WHERE codejercicio = %s AND nombre = 'nasiento'", (siguiente, ej))
            if not self.cur.rowcount:
                self.cur.execute("INSERT INTO co_secuencias (codejercicio, nombre, valorout) VALUES (%s, 'nasiento', %s)", (ej, siguiente))

    def secuencias(self):
        """El siguiente documento de cada serie continúa la numeración migrada. Nunca baja un contador."""
        for tabla, contador in sorted({(v[0], v[3]) for v in DOCUMENTOS.values()}):
            self.cur.execute('INSERT INTO secuenciasejercicios (codserie, codejercicio, npedidoprov, nalbaranprov, nfacturaprov, npresupuestocli, '
                             f'npedidocli, nalbarancli, nfacturacli) SELECT DISTINCT f.codserie, f.codejercicio, 1, 1, 1, 1, 1, 1, 1 FROM {tabla} f '
                             'WHERE NOT EXISTS (SELECT 1 FROM secuenciasejercicios s WHERE s.codserie = f.codserie AND s.codejercicio = f.codejercicio)')
            maximos = f"(SELECT codserie, codejercicio, max(numero::int) + 1 AS siguiente FROM {tabla} WHERE numero ~ '^[0-9]+$' GROUP BY 1, 2) m"
            self.cur.execute(f'UPDATE secuenciasejercicios s SET {contador} = m.siguiente FROM {maximos} '
                             f'WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio AND s.{contador} < m.siguiente')
            self.cur.execute(f"UPDATE secuencias q SET valor = m.siguiente, valorout = m.siguiente FROM secuenciasejercicios s, {maximos} "
                             f"WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio AND q.nombre = '{contador}' AND q.id = s.id "
                             'AND coalesce(q.valor, 0) < m.siguiente')
