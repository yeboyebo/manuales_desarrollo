"""Adaptador de FacturaPlus (facturación) y ContaPlus (contabilidad).

"origenes" del .json: una carpeta por empresa de FacturaPlus, fac_01, fac_02... de la más antigua a la más reciente,
y una por ejercicio de ContaPlus, con_1999, con_2000... Cada programa abre una carpeta nueva al cambiar de año.
Lee los SQLite en bruto y rellena las tablas comunes. No sabe nada de PostgreSQL.
"""
import re
from collections import Counter, defaultdict
from datetime import date

from adaptadores.util import iban_valido, num, reparte, tipo_nif, txt

PESETAS = 'PTS'
TASA_PESETA = round(1 / 166.386, 8)
UE = set('AT BE BG CY CZ DE DK EE ES FI FR GR HR HU IE IT LT LU LV MT NL PL PT RO SE SI SK'.split())
RECARGOS = {4: 0.5, 5: 0.62, 7: 1, 8: 1, 10: 1.4, 16: 4, 18: 4, 21: 5.2}
# Tipos de IVA según la fecha: las compras no lo guardan y hay que sacarlo del artículo
VIGENTES = (('2012-09-01', {'G': 21, 'R': 10, 'S': 4}), ('2010-07-01', {'G': 18, 'R': 8, 'S': 4}), ('', {'G': 16, 'R': 7, 'S': 4}))
#        cabeceras, líneas, IVA, número, fecha, tercero, total
TABLAS = {'ALC': ('albclit', 'albclil', 'albclib', 'nnumalb', 'dfecalb', 'ccodcli', 'ntotfac'),
          'FAC': ('facclit', 'facclil', 'facclib', 'nnumfac', 'dfecfac', 'ccodcli', 'ntotfac'),
          'PEP': ('pedprot', 'pedprol', None, 'nnumped', 'dfecped', 'ccodpro', 'ntotped'),
          'ALP': ('albprot', 'albprol', None, 'nnumalb', 'dfecalb', 'ccodpro', 'ntotalb'),
          'FAP': ('facprot', 'facprol', 'facprob', 'nnumfac', 'dfecfac', 'ccodpro', 'ntotfac')}
VENTAS = ('ALC', 'FAC')
ESTADOS = {'P': 0, 'r': 1, 'R': 2}              # pedido pendiente, recibido en parte, recibido
SIN_TABLA = {'atipicas': 'precios especiales por cliente', 'zonas': 'zonas', 'transpor': 'transportistas', 'artcom': 'comentarios de artículos', 'clientec': 'comentarios de clientes'}
ESPECIALES = (('apertura', r'asiento\s+(de\s+)?apertura|apertura\s+\d'), ('regularizacion', r'asiento\s+de\s+regularizaci'), ('cierre', r'asiento\s+de\s+cierre'))
# 'ING. FRA A14617', 'ING. FRA A-15021', 'ING FRA 15021', 'ING. FRA.217/230/235' (un ingreso de varias facturas)
COBRO = re.compile(r'ING\.?\s*FRA\.?\s*[-.:/]?\s*([A-Za-z])?[-.:/ ]*(\d[\d/.\- ]*)', re.I)
CAMPOS_DIARIO = ('asien', 'fecha', 'subcta', 'contra', 'concepto', 'documento', 'serie', 'factura', 'iva', 'baseeuro', 'eurodebe', 'eurohaber')
DIAS_COBRO = 15                                 # margen para casar un cobro que no cita su factura


def dias(a, b):
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


class Adaptador:

    def __init__(self, origenes, comun, config):
        self.fac = [(n, origenes[n]) for n in sorted(origenes) if n.startswith('fac_')]
        self.con = {n[4:]: origenes[n] for n in sorted(origenes) if n.startswith('con_')}
        self.db, self.cfg = comun, config
        self.serie_pedidos = config.get('serie_pedidos_compra', 'A')      # FacturaPlus no pone serie a los pedidos de compra
        self.paises = {o: d for o, d in comun.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'pais'") if d}

    def filas(self, bd, sql, *args):
        cur = bd.execute(sql, args)
        nombres = [d[0] for d in cur.description]
        return [dict(zip(nombres, r)) for r in cur]

    def pon(self, tabla_, **datos):
        self.db.execute(f"INSERT INTO {tabla_} ({', '.join(datos)}) VALUES ({', '.join('?' * len(datos))})", list(datos.values()))

    def incidencia(self, tabla, id_origen, regla, gravedad, detalle=''):
        self.pon('incidencias', tabla=tabla, id_origen=str(id_origen), regla=regla, gravedad=gravedad, detalle=str(detalle))

    def ejecutar(self):
        self.lee_documentos()
        self.configuracion()
        self.articulos()
        self.terceros('C', 'clientes', 'ccodcli', 'cnomcli', 'cdnicif', 'cli')
        self.terceros('P', 'proveedo', 'ccodpro', 'cnompro', 'cnifdni', 'pro')
        self.contabilidad()
        self.facturas = defaultdict(list)           # (serie, número) -> cabeceras, para los enlaces
        self.regimenes = {}
        for tipo in ('FAC', 'ALC', 'PEP', 'ALP', 'FAP'):
            for doc in self.docs[tipo].values():
                self.documento(tipo, doc)
        self.origen_lineas('FAC', 'ALC')
        self.origen_lineas('FAP', 'ALP')
        self.origen_lineas('ALP', 'PEP')
        self.regimen_clientes()
        self.recibos('FAC', 'recibos', 'pagdev', 'csctacobro')
        self.recibos('FAP', 'recibosp', 'pagdevp', 'csctapago')
        self.enlaza_facturas()
        self.enlaza_cobros()
        for tabla, que in SIN_TABLA.items():
            n = self.fac[-1][1].execute(f'SELECT count(*) FROM {tabla}').fetchone()[0]
            if n:
                self.incidencia(tabla, '', 'sin tabla común: no se migra', 'descartado', f'{n} registros de {que}')

    def ultimos(self, tabla, *clave):
        """Un maestro repetido en todas las carpetas: la ficha buena es la de la carpeta más reciente. Devuelve (ficha, carpeta, está en la última)."""
        vistos = {}
        for n, bd in reversed(self.fac):
            for r in self.filas(bd, f'SELECT rowid AS _id, * FROM {tabla} ORDER BY rowid'):
                k = tuple(txt(r[c]) for c in clave)
                if k[0] and k not in vistos:
                    vistos[k] = r, n, n == self.fac[-1][0]
        return [vistos[k] for k in sorted(vistos)]

    # ---------- configuración ----------
    def lee_documentos(self):
        """Cabeceras, líneas y desglose de cada documento. Los pendientes al cambiar de año se copian a la carpeta siguiente."""
        self.docs = {}
        for tipo, (cab, lin, base, numero, fecha, tercero, total) in TABLAS.items():
            docs = self.docs[tipo] = {}
            for n, bd in self.fac:
                clave = lambda r: (txt(r['cserie']) if tipo in ('FAC', 'FAP') else '', r[numero])
                hijas = [defaultdict(list), defaultdict(list)]
                for tabla, grupo in ((lin, hijas[0]), (base, hijas[1])):
                    for r in self.filas(bd, f'SELECT rowid AS _id, * FROM {tabla} ORDER BY rowid') if tabla else ():
                        grupo[clave(r)].append(r)
                for r in self.filas(bd, f'SELECT rowid AS _id, * FROM {cab} ORDER BY rowid'):
                    if not r[numero] or not r[fecha]:
                        self.incidencia('documentos', f"{n}/{cab}:{r['_id']}", 'cabecera vacía', 'descartado')
                        continue
                    serie = self.serie_pedidos if tipo == 'PEP' else txt(r['cserie'])
                    doc = dict(cab=r, lineas=hijas[0][clave(r)], bases=hijas[1][clave(r)], carpeta=n, anio=r[fecha][:4], serie=serie, numero=int(r[numero]),
                               fecha=r[fecha], tercero=txt(r[tercero]), total=num(r[total]), ref=f'{serie}{int(r[numero])}')
                    k = f"{serie}-{doc['anio']}", doc['numero']
                    if k in docs:
                        doc = self.repetido(tipo, docs[k], doc)
                    docs[k] = doc

    def repetido(self, tipo, viejo, nuevo):
        if tipo == 'PEP':       # la segunda copia solo trae lo que faltaba por recibir: se conserva el pedido entero, con su estado final
            viejo['cab']['cestado'] = nuevo['cab']['cestado']
            return viejo
        if viejo['tercero'] != nuevo['tercero']:
            self.incidencia('documentos', f"{tipo} {nuevo['ref']}/{nuevo['anio']}", 'mismo número en dos carpetas', 'descartado',
                            f"{viejo['carpeta']}: {viejo['fecha']}, {viejo['tercero']}, {viejo['total']}; se queda el de {nuevo['carpeta']}")
        elif abs(viejo['total'] - nuevo['total']) > 0.005:
            self.incidencia('documentos', f"{tipo} {nuevo['ref']}/{nuevo['anio']}", 'cambiado en una carpeta posterior', 'aviso',
                            f"{viejo['carpeta']}: {viejo['total']}; {nuevo['carpeta']}: {nuevo['total']}")
        return nuevo

    def configuracion(self):
        anios = sorted({d['anio'] for docs in self.docs.values() for d in docs.values()} | set(self.con))
        for a in anios:
            self.pon('ejercicios', codejercicio=a, fecha_inicio=f'{a}-01-01', fecha_fin=f'{a}-12-31')
        self.series = set()
        for tipo, docs in self.docs.items():
            self.series |= {(tipo, k[0], d['serie']) for k, d in docs.items()}
        rectificativas = {d['serie'] for d in self.docs['FAC'].values() if txt(d['cab']['cnumfacrec'])}
        for tipo, codserie, serie in sorted(self.series):
            rect = serie in rectificativas and serie != self.cfg['serie_habitual_clientes']
            self.pon('series', codserie=codserie, tipo_doc=tipo, rectificativa=int(rect), descripcion=f"SERIE {serie}{' - RECTIFICATIVAS' if rect else ''}")
        # Los impuestos son los que tienen equivalencia
        for t in sorted(num(o) for o, in self.db.execute("SELECT origen FROM equivalencias WHERE tipo = 'impuesto'")):
            self.pon('impuestos', codimpuesto=f'{t:g}', iva=t, recargo=RECARGOS.get(t, 0))
        for r, *_ in self.ultimos('almacen', 'ccodalm'):
            self.pon('almacenes', codalmacen=txt(r['ccodalm']), nombre=txt(r['cnombre']))
        for r, *_ in self.ultimos('agentes', 'ccodage'):
            self.pon('agentes', codagente=txt(r['ccodage']), nombre=f"{txt(r['cnbrage'])} {txt(r['capeage'])}".strip() or txt(r['ccodage']), porcomision=num(r['ncom1']))
        grupos = {txt(r['ccodigo']): txt(r['cdescrip']) for r, *_ in self.ultimos('grupcli', 'ccodigo')}
        for r, *_ in self.ultimos('clientes', 'ccodgrup'):
            grupos.setdefault(txt(r['ccodgrup']), 'GRUPO ' + txt(r['ccodgrup']))
        for g, nombre in grupos.items():
            self.pon('grupos_clientes', codgrupo=g, nombre=nombre)
        for r, *_ in self.ultimos('fpago', 'ccodpago'):
            cod = txt(r['ccodpago'])
            self.pon('formas_pago', codpago=cod, descripcion=txt(r['cdespago']) or cod, pagado=int(bool(r['lpagado'])))
            plazos = [(int(num(r[f'napl{i}'])), num(r[f'nporc{i}'])) for i in range(1, 6) if num(r[f'nporc{i}'])]
            for i, (d, p) in enumerate(plazos or [(int(num(r['ndiasapl'])), 100)], 1):      # 'a X días vista' no reparte porcentajes
                self.pon('formas_pago_plazos', codpago=cod, orden=i, dias=d, porcentaje=p)
        self.bancos = {}
        for r, *_ in self.ultimos('cta_rem', 'cctarem'):
            iban = txt(r['ciban']).replace(' ', '')
            self.pon('bancos_empresa', codbanco=txt(r['cctarem']), nombre=txt(r['cnomcta']), iban=iban if iban_valido(iban) else None, codsubcuenta=txt(r['cctacont']) or None)
            self.bancos.setdefault(txt(r['cctacont']), txt(r['cctarem']))
        self.provincias = {}
        for r, *_ in self.ultimos('provinc', 'ccodprov'):
            nombre = txt(r['cnomprov']).strip('()').strip()
            self.provincias[txt(r['ccodprov']).lstrip('0')] = nombre + ')' * (nombre.count('(') - nombre.count(')'))

    # ---------- maestros ----------
    def pais(self, *valores):
        """El primero con equivalencia. Los códigos son de cada empresa ('ESPA', 'KAZJ'); sin ninguno, España."""
        return next((self.paises[txt(v)] for v in valores if txt(v) in self.paises), 'ES')

    def lugar(self, r, suf):
        return dict(codpostal=txt(r['cptl' + suf]) or None, ciudad=txt(r['cpob' + suf]) or None, provincia=self.provincias.get(txt(r['ccodprov']).lstrip('0')))

    def articulos(self):
        for r, *_ in self.ultimos('familias', 'ccodfam'):
            self.pon('familias', codfamilia=txt(r['ccodfam']), descripcion=txt(r['cnomfam']))
        familias = {f for f, in self.db.execute('SELECT codfamilia FROM familias')}
        self.refs = {}
        for r, n, vigente in self.ultimos('articulo', 'cref'):
            ref, tasa = txt(r['cref']), TASA_PESETA if txt(r['ccoddiv']) == PESETAS else 1
            self.refs[ref] = txt(r['ctipoiva'])
            if not vigente:
                self.incidencia('articulos', ref, 'ya no está en la última carpeta', 'aviso', f'se da de baja; ficha de {n}')
            self.pon('articulos', referencia=ref, descripcion=txt(r['cdetalle']) or ref, codfamilia=txt(r['ccodfam']) if txt(r['ccodfam']) in familias else None,
                     codimpuesto=f"{VIGENTES[0][1].get(txt(r['ctipoiva']), 0):g}", pvp=round(num(r['npvp']) * tasa, 6), coste=round(num(r['ncostediv']) * tasa, 6),
                     controla_stock=int(bool(r['lctrlstock'])), baja=int(not vigente), fecha_alta=txt(r['ctimestamp'])[:10] or None, id_origen=f"{n}/articulo:{r['_id']}")
        proveedores = {txt(r['ccodpro']) for r, *_ in self.ultimos('proveedo', 'ccodpro')}
        for r, n, _ in self.ultimos('precprov', 'cref', 'ccodpro'):
            ref, prov = txt(r['cref']), txt(r['ccodpro'])
            if ref not in self.refs or prov not in proveedores:
                self.incidencia('articulos_proveedor', f"{n}/precprov:{r['_id']}", 'sin artículo o sin proveedor', 'descartado', f'{ref} {prov}')
                continue
            self.pon('articulos_proveedor', referencia=ref, codproveedor=prov, ref_proveedor=txt(r['crefprov']) or None, principal=int(bool(r['lhabitual'])), dto=0,
                     coste=round(num(r['ncostediv']) * (TASA_PESETA if txt(r['ccoddiv']) == PESETAS else 1), 6))
        ultima, bd = self.fac[-1]
        for r in self.filas(bd, 'SELECT rowid AS _id, * FROM stocks'):
            if txt(r['cref']) in self.refs:
                self.pon('stocks', referencia=txt(r['cref']), codalmacen=txt(r['ccodalm']), cantidad=num(r['nstock']), fecha=txt(r['ctimestamp'])[:10] or None)
            elif num(r['nstock']):
                self.incidencia('stocks', f"{ultima}/stocks:{r['_id']}", 'existencias sin artículo', 'descartado', f"{txt(r['cref'])}: {r['nstock']}")

    def terceros(self, tipo, tabla, campo, nombre, nif, suf):
        cliente = tipo == 'C'
        fichas = self.fichas_cli if cliente and hasattr(self, 'fichas_cli') else {}
        direcciones, bancos = defaultdict(list), defaultdict(list)
        if cliente:
            for r, *_ in self.ultimos('dircli', 'ccodcli', 'cidendir'):
                direcciones[txt(r['ccodcli'])].append(r)
            for r, *_ in self.ultimos('bancoscl', 'ccodcli', 'ciban'):
                bancos[txt(r['ccodcli'])].append(r)
            self.direcciones = direcciones
        pagos = self.pagos = {p for p, in self.db.execute('SELECT codpago FROM formas_pago')}
        for r, n, vigente in self.ultimos(tabla, campo):
            cod, n_nif = txt(r[campo]), re.sub(r'[\s.-]', '', txt(r[nif])).upper()
            fichas[cod] = r
            if not vigente:
                self.incidencia(tabla, cod, 'ya no está en la última carpeta', 'aviso', f'se da de baja; ficha de {n}')
            if not n_nif:
                self.incidencia(tabla, cod, 'sin NIF', 'aviso', txt(r[nombre]))
            pago = txt(r['ccodpago'])
            if pago and pago not in pagos:
                self.incidencia(tabla, cod, 'forma de pago que no existe', 'aviso', pago)
                pago = ''
            obs = []
            if cliente:
                obs = [txt(r['cobscli']), ('BLOQUEADO: ' if r['lbloqueado'] else '') + txt(r['cdescbloqu']) if r['lbloqueado'] or txt(r['cdescbloqu']) else '']
                fijos = [str(int(num(r[c]))) for c in ('ndia1pago', 'ndia2pago', 'ndia3pago') if num(r[c])]
                obs.append('Días de pago: ' + ', '.join(fijos) if fijos else '')
            self.pon('terceros', tipo=tipo, codigo=cod, nombre=txt(r[nombre]) or cod, nombre_comercial=(txt(r['cnomcom']) if cliente else '') or None, nif=n_nif or None,
                     tipo_nif=tipo_nif(n_nif) if n_nif else 'NIF', telefono1=txt(r['ctfo1' + suf]) or None, telefono2=txt(r['ctfo2' + suf]) or None,
                     fax=txt(r['cfaxcli' if cliente else 'cfax']) or None, email=txt(r['email']) or None, contacto=txt(r['ccontacto' if cliente else 'cpercont']) or None,
                     codpago=pago or None, codagente=(txt(r['ccodage']) or None) if cliente else None, codgrupo=(txt(r['ccodgrup']) or None) if cliente else None,
                     recargo=int(bool(r['lreq'])) if cliente else 0, codsubcuenta=txt(r['csubcta']) or None, observaciones='\n'.join(o for o in obs if o) or None,
                     baja=int(not vigente), id_origen=f"{n}/{tabla}:{r['_id']}")
            suyas = sorted(direcciones.get(cod) or [r], key=lambda d: (txt(d.get('cidendir')).lstrip('0'), d['_id'])) if cliente else [r]
            principal = True
            for i, d in enumerate((d for d in suyas if txt(d['cdir' + suf])), 1):
                self.pon('terceros_direcciones', tipo=tipo, codigo=cod, orden=i, descripcion=txt(d['cdir' + suf]), direccion=txt(d['cdir' + suf]), **self.lugar(d, suf),
                         codpais=self.pais(d['cnac' + suf], r['cnac' + suf]), facturacion=int(principal), envio=int(not principal or len(suyas) == 1))
                principal = False
            orden = 0
            for b in sorted(bancos.get(cod, ()), key=lambda b: (not b['lpredet'], b['_id'])):
                iban = txt(b['ciban']).replace(' ', '')
                if not iban_valido(iban):
                    if iban:
                        self.incidencia('terceros_bancos', cod, 'IBAN no válido', 'descartado', iban)
                    continue
                orden += 1
                self.pon('terceros_bancos', tipo='C', codigo=cod, orden=orden, iban=iban)
        if cliente:
            self.fichas_cli = fichas
        else:
            self.fichas_pro = fichas

    def cliente_perdido(self, doc):
        """Factura o albarán sin cliente, o con uno sin ficha. Su asiento dice a qué subcuenta se cargó; con ella se crea una ficha de baja."""
        asiento = self.asiento_venta(doc)
        subcuenta = next((p['sub'] for p in self.apuntes.get(asiento, ()) if p['sub'][:2] == '43'), None)
        de_subcuenta = {txt(r['csubcta']): c for c, r in self.fichas_cli.items() if r}
        if not doc['tercero'] and subcuenta in de_subcuenta:
            cod = de_subcuenta[subcuenta]
        else:
            cod = doc['tercero'] or (subcuenta[3:].zfill(6) if subcuenta else '000000')
        if cod not in self.fichas_cli:
            cuenta = '430' + cod[-4:]
            nombre = self.titulos.get(cuenta) or 'CLIENTE SIN FICHA'
            self.pon('terceros', tipo='C', codigo=cod, nombre=nombre, tipo_nif='NIF', codsubcuenta=cuenta if cuenta in self.titulos else None, baja=1, id_origen='sin ficha')
            self.incidencia('clientes', cod, 'cliente creado: hay documentos suyos y no tiene ficha', 'aviso', nombre)
            self.fichas_cli[cod] = None
        self.incidencia('documentos', f"{doc['ref']}/{doc['anio']}", 'documento sin cliente en el origen', 'aviso', f'se asigna a {cod}, por su asiento' if asiento else f'se asigna a {cod}')
        return cod

    # ---------- documentos ----------
    def documento(self, tipo, doc):
        venta = tipo in VENTAS
        c, anio = doc['cab'], doc['anio']
        clave = dict(tipo_doc=tipo, codserie=f"{doc['serie']}-{anio}", numero=doc['numero'])
        ref = f"{tipo} {doc['ref']}/{anio}"
        fichas, suf = (self.fichas_cli, 'cli') if venta else (self.fichas_pro, 'pro')
        tercero = doc['tercero']
        if venta and not fichas.get(tercero):
            tercero = doc['tercero'] = self.cliente_perdido(doc)
        ficha = fichas.get(tercero) or {}
        # Las facturas llevan su dirección; los albaranes, solo cuál de las del cliente es
        propia = c.get('cdir' + suf) is not None
        dir_ = c if propia else ficha
        if venta and not propia:
            quiere = txt(c['cidendir']).lstrip('0')
            suyas = {txt(d['cidendir']).lstrip('0'): d for d in self.direcciones.get(tercero, ())}
            dir_ = suyas.get(quiere) or suyas.get('') or ficha
        pais = self.pais(c.get('cnac' + suf), dir_.get('cnac' + suf), ficha.get('cnac' + suf))
        pesetas = txt(c['ccoddiv']) == PESETAS
        neto, regimen, bases, lineas = self.importes(tipo, doc, pais, ref)
        iva, rec = round(sum(b[1] for b in bases.values()), 2), round(sum(b[2] for b in bases.values()), 2)
        irpf = num(c.get('ntotirpf'))
        total = doc['total'] if venta or tipo == 'FAP' else round(neto + iva, 2)      # pedidos y albaranes de compra: el origen no guarda el IVA
        numfac = re.match(r'([A-Z]*)\s*/?\s*(\d+)$', txt(c.get('cfactura') or ''))
        rect = re.match(r'([A-Z]*)\s*/\s*(\d+)$', txt(c.get('cnumfacrec') or ''))
        hora = txt(c.get('ctimestamp'))[11:19]
        self.pon('documentos', **clave, codejercicio=anio, numero_origen=doc['ref'], fecha=doc['fecha'], hora=hora if re.fullmatch(r'\d\d:\d\d:\d\d', hora) else None,
                 codtercero=tercero, numero_tercero=txt(c.get('csufac') or c.get('sualbaran')) or None,
                 nombre=txt(c.get('cnom' + suf)) or txt(ficha.get('cnom' + suf)) or self.db.execute(
                     'SELECT nombre FROM terceros WHERE tipo = ? AND codigo = ?', ('C' if venta else 'P', tercero)).fetchone()[0],
                 nif=txt(c.get('cdnicif' if venta else 'cnifdni')) or txt(ficha.get('cdnicif' if venta else 'cnifdni')) or None, direccion=txt(dir_.get('cdir' + suf)) or None,
                 **(self.lugar(dir_, suf) if dir_ else {}), codpais=pais, codpago=self.forma_pago(c, ficha), codagente=txt(c.get('ccodage')) or None,
                 codalmacen=txt(c['ccodalm']) or None, regimen_iva=regimen, coddivisa=PESETAS if pesetas else 'EUR', tasaconv=TASA_PESETA if pesetas else 1,
                 rectificativa=int(bool(rect) or doc['total'] < 0), dto_global=num(c.get('ndpp')), neto=neto, total_iva=iva, total_recargo=rec,
                 irpf=num(c.get('nirpf')), total_irpf=irpf, total=total, rect_serie=f"{rect[1]}-{(txt(c['dfecfacrec']) or doc['fecha'])[:4]}" if rect else None,
                 rect_numero=int(rect[2]) if rect else None, cerrado=ESTADOS.get(txt(c.get('cestado')), 0) if tipo == 'PEP' else 2 if tipo in ('ALC', 'ALP') and c.get('lfacturado') else 0,
                 observaciones=self.observaciones(c), id_origen=f"{doc['carpeta']}/{TABLAS[tipo][0]}:{c['_id']}")
        for (t, r), (base, cuota, cuota_rec) in bases.items():
            self.pon('documentos_iva', **clave, iva=t, recargo=r, base=base, cuota=cuota, cuota_recargo=cuota_rec)
        for i, l in enumerate(lineas, 1):
            self.pon('documentos_lineas', **clave, linea=i, codimpuesto=f"{l['iva']:g}", **l)
        if tipo in ('FAC', 'FAP'):
            self.facturas[tipo, doc['serie'], doc['numero']].append({**clave, 'doc': doc, 'fecha': doc['fecha'], 'tercero': tercero, 'euros': round(total * (TASA_PESETA if pesetas else 1), 2)})
        if tipo == 'FAC' or (tipo == 'ALC' and regimen != 'General'):
            fecha, actual = self.regimenes.get(tercero, ('', None))
            if doc['fecha'] >= fecha:
                self.regimenes[tercero] = doc['fecha'], regimen

    def forma_pago(self, c, ficha):
        """La del documento, la de la ficha o '-', que se da de alta solo si hace falta."""
        cod = next((p for p in (txt(c['ccodpago']), txt(ficha.get('ccodpago'))) if p in self.pagos and p), '-')
        if cod not in self.pagos:
            self.pagos.add(cod)
            self.pon('formas_pago', codpago=cod, descripcion='SIN FORMA DE PAGO')
            self.pon('formas_pago_plazos', codpago=cod, orden=1, dias=0, porcentaje=100)
        return cod

    def importes(self, tipo, doc, pais, ref):
        c, bases, lineas = doc['cab'], {}, []
        if TABLAS[tipo][2]:
            for b in doc['bases']:
                k = num(b['niva']), num(b['nrec'])
                bases[k] = tuple(round(x + num(b[campo]), 2) for x, campo in zip(bases.get(k, (0, 0, 0)), ('nbase', 'nimpiva', 'nimprec')))
            neto = num(c['ntotneto'])
            tipos = {k[0]: k[1] for k in bases}
            exento = bool(bases) and not any(tipos)
        else:
            neto, tipos, exento = doc['total'], None, False
        compra = tipo in ('PEP', 'ALP')
        cantidad, precio = ('ncanped' if tipo == 'PEP' else 'ncanent'), ('nprediv' if compra else 'npreunit')
        vigentes = next(t for desde, t in VIGENTES if doc['fecha'] >= desde)
        for l in doc['lineas']:
            ref_art = txt(l['cref'])
            if compra:
                iva = vigentes.get(self.refs.get(ref_art, 'G'), 0)
            else:       # en los exentos las líneas conservan el IVA del artículo, que no se cobra
                iva = 0.0 if exento or l.get('lsuplidos') else num(l['niva'])
                if iva not in tipos and not num(l['ntotlinea']):
                    iva = max(tipos, default=0.0)
            lineas.append(dict(referencia=ref_art if ref_art in self.refs else None, descripcion=txt(l['cdetalle']) or ref_art or '-', cantidad=num(l[cantidad]), precio=num(l[precio]),
                               dto=num(l['ndto']), importe=num(l['ntotlinea']), iva=iva, recargo=0 if compra else tipos.get(iva, 0), id_origen=f"{doc['carpeta']}/{TABLAS[tipo][1]}:{l['_id']}"))
        dtos = (1 - num(c.get('ndtoesp')) / 100) * (1 - num(c.get('ndpp')) / 100)
        importes = [l['importe'] * dtos for l in lineas]
        # Los portes y los suplidos van en la cabecera; en eneboo tienen que ser una línea
        for campo, texto in (('nportes', 'Portes'), ('nsuplidos', 'Suplidos')):
            valor = num(c.get(campo))
            if not valor:
                continue
            iva = 0.0
            if campo == 'nsuplidos':
                neto = round(neto + valor, 2)
                bases[0.0, 0.0] = tuple(round(x + y, 2) for x, y in zip(bases.get((0.0, 0.0), (0, 0, 0)), (valor, 0, 0)))
                self.incidencia('documentos', ref, 'suplidos: se suman al neto, al 0 %', 'aviso', valor)
                tipos.setdefault(0.0, 0.0)
                if any(l.get('lsuplidos') for l in doc['lineas']):      # ya tienen su línea
                    continue
            elif compra:
                iva = vigentes['G']
            elif not exento:
                iva = num(c['nivaportes']) if num(c['nivaportes']) in tipos else max(tipos, default=0.0)
            lineas.append(dict(referencia=None, descripcion=texto, cantidad=1, precio=valor, dto=0, importe=valor, iva=iva,
                               recargo=0 if compra else (tipos.get(iva, 0) if campo == 'nportes' else 0), id_origen=f"{doc['carpeta']}/{TABLAS[tipo][0]}:{c['_id']}:{campo}"))
            importes.append(valor)
        importes, dif = reparte(importes, neto)
        if abs(dif) > (1 if txt(c['ccoddiv']) == PESETAS else 0.05):
            self.incidencia('documentos', ref, 'las líneas no suman el neto', 'aviso', f'{dif} de diferencia, en la línea mayor')
        for l, importe in zip(lineas, importes):
            l['importe'] = importe
            l['dto_importe'] = round(l['cantidad'] * l['precio'] * (1 - l['dto'] / 100) - importe, 6)
        if compra:
            sumas = defaultdict(float)
            for l in lineas:
                sumas[l['iva'], 0.0] += l['importe']
            bases = {k: (round(b, 2), round(b * k[0] / 100, 2), 0) for k, b in sumas.items()}
        regimen = 'General'
        if exento:
            en_ue = pais in UE or (pais == 'GB' and doc['fecha'] < '2021-01-01')
            regimen = 'Exento' if pais == 'ES' else 'U.E.' if en_ue else 'Exportaciones'
        return neto, regimen, bases, lineas

    @staticmethod
    def observaciones(c):
        partes = []
        for etiqueta, campo in (('', 'cobserv'), ('Su pedido', 'csuped'), ('Condiciones de entrega', 'ccondent'), ('Expedición', 'cexped'), ('Portes', 'ctportes'),
                                ('Seguimiento', 'ctracking'), ('Transportista', 'ccodtran'), ('Causa de la rectificación', 'ccausarec'), ('Bultos', 'nbultos')):
            valor = txt(c.get(campo))
            if valor not in ('', '0', '0.0'):
                partes.append(f'{etiqueta}: {valor}' if etiqueta else valor)
        return '\n'.join(partes) or None

    def origen_lineas(self, tipo, tipo_origen):
        """Enlaza cada línea con el documento del que viene. El número de albarán se repite cada año: vale el del mismo tercero más cercano hacia atrás."""
        campo, campo_fecha = ('nnumped', 'dfecped') if tipo_origen == 'PEP' else ('nnumalb', 'dfecalb')
        por_numero = defaultdict(list)
        for (codserie, numero), d in self.docs[tipo_origen].items():
            por_numero[numero].append((codserie, d))

        def busca(numero, doc, fecha=None):
            candidatos = [(k, d) for k, d in por_numero.get(numero, ()) if d['tercero'] == doc['tercero'] and dias(d['fecha'], doc['fecha']) < 400
                          and (not fecha or d['fecha'] == fecha)]
            return min(candidatos, key=lambda x: dias(x[1]['fecha'], doc['fecha']), default=None)
        usados = {}         # albarán -> factura
        for (codserie, numero), doc in self.docs[tipo].items():
            actual = busca(int(num(doc['cab'].get(campo))), doc)
            for i, l in enumerate(doc['lineas'], 1):
                n = int(num(l.get(campo)))
                if n:       # en las agrupadas solo lo trae la línea separadora; las siguientes son del mismo
                    actual = busca(n, doc, txt(l.get(campo_fecha)) or None) or busca(n, doc)
                    if not actual:
                        self.incidencia('documentos_lineas', f"{tipo} {doc['ref']}/{doc['anio']}", f'cita un {tipo_origen} que no está', 'aviso', n)
                if not actual:
                    continue
                k = actual[0], actual[1]['numero']
                if tipo_origen != 'PEP' and usados.setdefault(k, (codserie, numero)) != (codserie, numero):
                    self.incidencia('documentos_lineas', f"{tipo} {doc['ref']}/{doc['anio']}", 'albarán que ya está en otra factura', 'aviso', f'{k} en {usados[k]}')
                    actual = None
                    continue
                self.db.execute('UPDATE documentos_lineas SET origen_tipo = ?, origen_serie = ?, origen_numero = ? WHERE tipo_doc = ? AND codserie = ? AND numero = ? AND linea = ?',
                                (tipo_origen, *k, tipo, codserie, numero, i))
        if tipo_origen == 'PEP':
            return
        # Los albaranes dicen además en qué factura están ('A    14617')
        for (codserie, numero), d in self.docs[tipo_origen].items():
            m = re.match(r'([A-Z]*)\s*/?\s*(\d+)$', txt(d['cab'].get('cfactura')))
            if not m:
                if d['cab'].get('lfacturado') and (codserie, numero) not in usados:
                    self.incidencia('documentos', f"{tipo_origen} {d['ref']}/{d['anio']}", 'facturado sin decir en qué factura', 'aviso', 'se carga sin factura y sin dejarlo pendiente')
                continue
            suyas = [f for f in self.facturas.get((tipo, m[1], int(m[2])), ()) if dias(f['fecha'], d['fecha']) < 400]
            factura = min(suyas, key=lambda f: dias(f['fecha'], d['fecha']), default=None)
            ref = f"{tipo_origen} {d['ref']}/{d['anio']}"
            if not factura:
                self.incidencia('documentos', ref, 'su factura no está', 'aviso', txt(d['cab']['cfactura']))
                continue
            k = factura['codserie'], factura['numero']
            if usados.get((codserie, numero), k) != k:
                self.incidencia('documentos', ref, 'dice una factura y sus líneas están en otra', 'aviso', f'{k} y {usados[codserie, numero]}')
                continue
            self.db.execute('UPDATE documentos SET factura_serie = ?, factura_numero = ? WHERE tipo_doc = ? AND codserie = ? AND numero = ?', (*k, tipo_origen, codserie, numero))

    def regimen_clientes(self):
        """FacturaPlus no lo guarda en la ficha: es el de su última factura. Los de Canarias que no han comprado, Exento."""
        for cod, (_, regimen) in self.regimenes.items():
            self.db.execute("UPDATE terceros SET regimen_iva = ? WHERE tipo = 'C' AND codigo = ?", (regimen, cod))
        for cod, cp, pais in self.db.execute("SELECT codigo, codpostal, codpais FROM terceros_direcciones WHERE tipo = 'C' AND orden = 1").fetchall():
            if cod not in self.regimenes:
                regimen = 'U.E.' if pais in UE - {'ES'} else 'Exportaciones' if pais != 'ES' else 'Exento' if re.match(r'(35|38)\d{3}$', cp or '') else 'General'
                self.db.execute("UPDATE terceros SET regimen_iva = ? WHERE tipo = 'C' AND codigo = ?", (regimen, cod))
        self.db.execute("UPDATE terceros SET tipo_nif = CASE regimen_iva WHEN 'U.E.' THEN 'NIF/IVA' WHEN 'Exportaciones' THEN 'Otro' ELSE tipo_nif END WHERE tipo = 'C'")

    # ---------- recibos y cobros ----------
    def recibos(self, tipo, tabla, tabla_pagos, campo_cuenta):
        self.cobros = getattr(self, 'cobros', [])
        for n, bd in self.fac:
            pagos, facturas, vistos = defaultdict(list), {}, set()
            for (codserie, numero), d in self.docs[tipo].items():
                if d['carpeta'] == n:
                    facturas[d['serie'], numero] = codserie, d
            clave = lambda r: (txt(r['cserie']), int(num(r['nnumfac'])), int(num(txt(r['ccontador'])) or 1))
            for p in self.filas(bd, f'SELECT rowid AS _id, * FROM {tabla_pagos} ORDER BY rowid'):
                pagos[clave(p)].append(p)
            for r in self.filas(bd, f'SELECT rowid AS _id, * FROM {tabla} WHERE nnumfac > 0 ORDER BY rowid'):
                k = serie, numero, orden = clave(r)
                ref = f'{serie}{numero}/{orden}'
                if (serie, numero) not in facturas or k in vistos:
                    self.incidencia('recibos', f'{n}/{ref}', 'recibo sin factura o repetido', 'descartado', r['nimporte'])
                    continue
                vistos.add(k)
                codserie, d = facturas[serie, numero]
                suyos, importe = pagos.pop(k, []), num(r['nimporte'])
                pagado = int(num(r['nestado'])) == 2
                fila = dict(tipo_doc=tipo, codserie=codserie, numero=numero, orden=orden)
                self.pon('recibos', **fila, fecha=r['dfecexped'] or d['fecha'], vencimiento=r['dfecvcto'] or r['dfecexped'] or d['fecha'], importe=importe,
                         pendiente=0 if pagado else importe, id_origen=f"{n}/{tabla}:{r['_id']}")
                if pagado and not suyos and importe:
                    self.incidencia('recibos', ref, 'pagado sin apunte de cobro', 'aviso', importe)
                for i, p in enumerate(suyos, 1):
                    if int(num(p['npagdev'])) != 2 and abs(num(p['nimporte']) - importe) > 0.01:
                        self.incidencia('recibos_pagos', ref, 'cobro distinto del recibo', 'aviso', f"{p['nimporte']} de {importe}")
                    cuenta = txt(p[campo_cuenta])
                    self.pon('recibos_pagos', **fila, pago=i, fecha=p['dfecha'] or r['dfecvcto'], importe=num(p['nimporte']), devolucion=int(num(p['npagdev']) == 2),
                             concepto=f'recibo {ref}', codbanco=self.bancos.get(cuenta), id_origen=f"{n}/{tabla_pagos}:{p['_id']}")
                    self.cobros.append({**fila, 'pago': i, 'fecha': p['dfecha'], 'tercero': d['tercero'], 'serie': serie, 'devolucion': num(p['npagdev']) == 2,
                                        'euros': round(num(p['nimporte']) * (TASA_PESETA if txt(p['ccoddiv']) == PESETAS else 1), 2)})
            for (serie, numero, orden), sobra in pagos.items():
                if numero:
                    self.incidencia('recibos_pagos', f'{n}/{serie}{numero}/{orden}', 'cobro sin recibo', 'descartado', num(sobra[0]['nimporte']))
            for (serie, numero), (_, d) in facturas.items():
                if d['total'] and not any(v[:2] == (serie, numero) for v in ((serie, numero, o) for o in range(1, 20)) if v in vistos):
                    self.incidencia('recibos', f"{d['ref']}/{d['anio']}", 'factura sin recibos', 'aviso', d['total'])

    # ---------- contabilidad ----------
    def contabilidad(self):
        equiv = dict(self.db.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'subcuenta' AND coalesce(destino, '') <> ''"))
        self.titulos, tipos, nifs = {}, {}, {}
        for ej, bd in sorted(self.con.items(), reverse=True):
            for r in self.filas(bd, 'SELECT cod, titulo, titulol, nif, tpc FROM subcta'):
                cod = txt(r['cod'])
                self.titulos[cod] = self.titulos.get(cod) or txt(r['titulol']) or txt(r['titulo'])
                tipos[cod] = tipos.get(cod) or num(r['tpc'])
                nifs[cod] = nifs.get(cod) or txt(r['nif'])
            for c, in bd.execute('SELECT DISTINCT subcta FROM diario'):
                if txt(c) not in self.titulos:
                    self.titulos[txt(c)] = ''
                    self.incidencia('subcuentas', txt(c), 'tiene apuntes y no está en el maestro', 'aviso', ej)
        for cod, nombre in self.db.execute('SELECT codsubcuenta, nombre FROM terceros WHERE codsubcuenta IS NOT NULL').fetchall():
            self.titulos.setdefault(cod, nombre)
        for cod, nombre in self.db.execute('SELECT codsubcuenta, nombre FROM bancos_empresa WHERE codsubcuenta IS NOT NULL').fetchall():
            self.titulos.setdefault(cod, nombre)
        self.titulos.pop('', None)
        impuestos = {t for t, in self.db.execute('SELECT iva FROM impuestos')}
        cuentas = {}
        for cod in sorted(self.titulos):
            if cod not in equiv:
                self.incidencia('subcuentas', cod, 'sin equivalencia', 'error', self.titulos[cod])
                continue
            cuentas.setdefault(equiv[cod][:3], self.titulos[cod] or cod)
        for c, d in cuentas.items():
            self.pon('cuentas', codcuenta=c, descripcion=d)
        for cod, titulo in sorted(self.titulos.items()):
            if cod in equiv:
                iva = tipos.get(cod, 0) if cod[:3] in ('472', '477') else 0
                self.pon('subcuentas', codsubcuenta=equiv[cod], descripcion=titulo or cod, codcuenta=equiv[cod][:3], nif=nifs.get(cod) or None, iva=iva if iva in impuestos else 0)

        self.apuntes, self.ventas = {}, defaultdict(set)        # ventas: (ejercicio, serie, factura) -> asientos
        for ej, bd in self.con.items():
            comentarios, grupos = defaultdict(list), defaultdict(list)
            for n, t in bd.execute('SELECT asien, ccoment FROM datasi ORDER BY rowid') if bd.execute("SELECT 1 FROM sqlite_master WHERE name = 'datasi'").fetchone() else ():
                if txt(t):
                    comentarios[int(n)].append(txt(t))
            columnas = {c[1] for c in bd.execute('PRAGMA table_info(diario)')} & {'ternif'}
            for r in self.filas(bd, f"SELECT {', '.join(('rowid AS _id', *CAMPOS_DIARIO, *columnas))} FROM diario ORDER BY asien, rowid"):
                grupos[int(num(r['asien']))].append(r)
            for n, filas in grupos.items():
                concepto = ' '.join(comentarios[n]) or next((txt(r['concepto']) for r in filas if txt(r['concepto'])), None)
                self.pon('asientos', codejercicio=ej, numero=n, fecha=filas[0]['fecha'], concepto=concepto, tipo=self.tipo_asiento(filas))
                if any(r['fecha'] != filas[0]['fecha'] for r in filas) or filas[0]['fecha'][:4] != ej:
                    self.incidencia('asientos', f'{ej}/{n}', 'fechas distintas o fuera del ejercicio', 'aviso', filas[0]['fecha'])
                lista = self.apuntes[ej, n] = []
                for orden, r in enumerate(filas, 1):
                    sub, contra = txt(r['subcta']), txt(r['contra'])
                    debe, haber = round(num(r['eurodebe']), 2), round(num(r['eurohaber']), 2)
                    factura, iva = self.factura_apunte(r), {}
                    if sub[:3] in ('472', '477') and (r['baseeuro'] or r['factura']):
                        tipo = num(r['iva'])
                        emitida = sub[:3] == '477'
                        if tipo not in impuestos:
                            self.incidencia('partidas', f'{ej}/{n}', 'tipo de IVA sin equivalencia', 'error', tipo)
                        iva = dict(libro='emitidas' if emitida else 'recibidas', documento=f'{factura[0]}{factura[1]}' if factura and emitida else txt(r['documento']) or (str(factura[1]) if factura else None),
                                   nif=txt(r.get('ternif')) or None, base=round(num(r['baseeuro']), 2), iva=tipo)
                        if emitida and factura:
                            self.ventas[ej, *factura].add((ej, n))
                    self.pon('partidas', codejercicio=ej, asiento=n, orden=orden, codsubcuenta=equiv.get(sub, sub), concepto=txt(r['concepto']) or None, debe=debe, haber=haber,
                             contrapartida=equiv.get(contra), id_origen=f"con_{ej}/diario:{r['_id']}", **iva)
                    lista.append(dict(sub=sub, concepto=txt(r['concepto']), debe=debe, haber=haber, fecha=r['fecha'], factura=factura))

    @staticmethod
    def tipo_asiento(filas):
        """Por el concepto. Uno o dos apuntes no bastan: serían un gasto ('COM. APERTURA CREDITO')."""
        for tipo, patron in ESPECIALES:
            if sum(bool(re.match(patron, txt(r['concepto']), re.I)) for r in filas) >= 5:
                return tipo
        return 'normal'

    def factura_apunte(self, r):
        """Serie y número. Manda el documento ('B000001062'): en las exentas ContaPlus pone en 'serie' una suya. Hasta 2004 la serie viene vacía."""
        m = re.match(r'([A-Za-z])0*(\d+)$', txt(r['documento']))
        if m:
            return m[1].upper(), int(m[2])
        if num(r['factura']):
            return (txt(r['serie']) or self.cfg['serie_habitual_clientes']).upper(), int(num(r['factura']))
        return None

    def importe_cliente(self, asiento):
        return round(sum(p['debe'] - p['haber'] for p in self.apuntes[asiento] if p['sub'][:2] == '43'), 2)

    def asiento_venta(self, doc):
        suyos = self.ventas.get((doc['anio'], doc['serie'], doc['numero']), set())
        if not suyos:
            return None
        euros = doc['total'] * (TASA_PESETA if txt(doc['cab']['ccoddiv']) == PESETAS else 1)
        return min(sorted(suyos), key=lambda a: round(abs(abs(self.importe_cliente(a)) - abs(euros)), 2))

    def enlaza_facturas(self):
        for (tipo, serie, numero), fs in self.facturas.items():
            for f in fs if tipo == 'FAC' and f'{fs[0]["fecha"][:4]}' in self.con else ():
                ref, asiento = f"{serie}{numero}/{f['fecha'][:4]}", self.asiento_venta(f['doc'])
                if not asiento:
                    if f['euros']:
                        self.incidencia('documentos', ref, 'factura sin asiento', 'aviso', f['euros'])
                    continue
                cargo = self.importe_cliente(asiento)
                if abs(abs(cargo) - abs(f['euros'])) > 0.021:       # en pesetas el cambio deja diferencias de un céntimo
                    self.incidencia('documentos', ref, 'importe distinto del asiento', 'aviso', f"{f['euros']}, asiento {asiento}: {cargo}")
                self.db.execute('UPDATE documentos SET asiento_ejercicio = ?, asiento_numero = ? WHERE tipo_doc = ? AND codserie = ? AND numero = ?', (*asiento, tipo, f['codserie'], numero))

    def enlaza_cobros(self):
        """El cobro no lleva el número de su asiento. Primero por la factura que cita el concepto; lo que quede, por cliente, importe y fecha."""
        cliente = {txt(r['csubcta']): c for c, r in self.fichas_cli.items() if r}
        libres, por_factura, por_cliente = set(), defaultdict(list), defaultdict(list)
        for i, c in enumerate(self.cobros):
            if c['tipo_doc'] == 'FAC' and not c['devolucion']:
                libres.add(i)
                por_factura[c['serie'], c['numero']].append(i)
                por_cliente[c['tercero']].append(i)
        ingresos, sin_factura = [], []
        for asiento, partidas in self.apuntes.items():
            if any(re.search('apertura|cierre|regulariza', p['concepto'], re.I) for p in partidas) or not any(p['sub'][:3] in ('570', '572') for p in partidas):
                continue
            for p in partidas:
                if p['haber'] <= 0 or p['sub'][:3] != '430':
                    continue
                m = COBRO.search(p['concepto'])
                serie = (m[1] or self.cfg['serie_habitual_clientes']).upper() if m else None
                citadas = [(serie, int(n)) for n in re.findall(r'\d+', m[2]) if int(n)] if m else []
                ingreso = dict(asiento=asiento, fecha=p['fecha'], importe=p['haber'], cliente=cliente.get(p['sub']), citadas=list(dict.fromkeys(citadas)))
                (ingresos if citadas else sin_factura).append(ingreso)

        def asigna(ingreso, elegidos):
            for i in elegidos:
                libres.discard(i)
                c = self.cobros[i]
                self.db.execute('UPDATE recibos_pagos SET asiento_ejercicio = ?, asiento_numero = ? WHERE tipo_doc = ? AND codserie = ? AND numero = ? AND orden = ? AND pago = ?',
                                (*ingreso['asiento'], *(c[x] for x in ('tipo_doc', 'codserie', 'numero', 'orden', 'pago'))))
        # Un número mal tecleado apunta a la factura de otro cliente: se descarta. Dos pasadas, para que uno aproximado no quite el sitio al exacto
        for exacto in (True, False):
            quedan = []
            for g in ingresos:
                suyos = [i for f in g['citadas'] for i in por_factura.get(f, ()) if i in libres and (not g['cliente'] or self.cobros[i]['tercero'] == g['cliente'])]
                iguales = [i for i in suyos if abs(self.cobros[i]['euros'] - g['importe']) < 0.011]
                if iguales:
                    asigna(g, [min(iguales, key=lambda i: dias(self.cobros[i]['fecha'], g['fecha']))])
                elif exacto:
                    quedan.append(g)
                elif len(suyos) == 1 or (suyos and abs(sum(self.cobros[i]['euros'] for i in suyos) - g['importe']) < 0.011):
                    asigna(g, suyos)
            ingresos = quedan
        for g in sin_factura:
            suyos = [i for i in por_cliente.get(g['cliente'], ()) if i in libres and abs(self.cobros[i]['euros'] - g['importe']) < 0.011 and dias(self.cobros[i]['fecha'], g['fecha']) <= DIAS_COBRO]
            if len(suyos) == 1:
                asigna(g, suyos)
        for i in sorted(libres):
            c = self.cobros[i]
            if c['fecha'][:4] in self.con:
                self.incidencia('recibos_pagos', f"{c['serie']}{c['numero']}/{c['orden']}", 'cobro sin asiento', 'aviso', f"{c['fecha']}: {c['euros']}")
