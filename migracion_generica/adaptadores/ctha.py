"""Adaptador del programa CTHA (facturación, tablas efth*) y vcontha (contabilidad, cfth*).

Configuración, maestros, documentos de venta y de compra, recibos, cobros y pagos.
Lee los SQLite en bruto y rellena las tablas comunes. No sabe nada de PostgreSQL.
"""
import re
from collections import Counter, defaultdict
from datetime import date

IVA_INCLUIDO = {'TIC'}
VENTAS = {'PRC': ('efth300', 'efth301'), 'PEC': ('efth310', 'efth311'), 'ALC': ('efth320', 'efth321'),
          'FAC': ('efth330', 'efth331'), 'TIC': ('efth340', 'efth341')}
COMPRAS = {'PEP': ('efth210', 'efth211'), 'ALP': ('efth220', 'efth221'), 'FAP': ('efth230', 'efth231')}
DOCUMENTOS = {**VENTAS, **COMPRAS}
# Nombres del origen. 'XX' son líneas de facturas electrónicas importadas: no vienen de un albarán
TIPOS = {'OC': 'PRC', 'PC': 'PEC', 'AC': 'ALC', 'FC': 'FAC', 'TC': 'TIC', 'PP': 'PEP', 'AP': 'ALP', 'FP': 'FAP', 'XX': None, '': None}
SERIES = {'TIC': 'TICKETS', 'PRC': 'PRESUPUESTOS', 'PEC': 'PEDIDOS', 'ALC': 'ALBARANES', 'FAC': 'FACTURAS',
          'PEP': 'PEDIDOS COMPRA', 'ALP': 'ALBARANES COMPRA', 'FAP': 'FACTURAS COMPRA'}


def txt(v):
    return re.sub(r'[ \t]+', ' ', str(v).replace('\x00', '')).strip() if v is not None else ''


def num(v):
    if v is None or v == '':
        return 0.0
    return float(str(v).replace(',', '.'))


def descuento(v):
    """'80+10' es un 80 % y sobre el resto un 10 %: 82 %. '0,5' es 0.5.
    Hay erratas: ',' es sin descuento y '40,00,00' es 40."""
    resto = 1.0
    for parte in txt(v).split('+'):
        n = re.match(r'\d*(?:[.,]\d+)?', parte.strip()).group()
        if n:
            resto *= 1 - num(n) / 100
    return round((1 - resto) * 100, 6)


def iban_valido(iban):
    if not re.fullmatch(r'[A-Z]{2}\d{2}[A-Z0-9]{10,30}', iban) or (iban[:2] == 'ES' and len(iban) != 24):
        return False
    return int(''.join(str(int(c, 36)) for c in iban[4:] + iban[:4])) % 97 == 1


def reparte(importes, objetivo):
    """Ajusta los importes (2 decimales) para que sumen el objetivo; el redondeo va a la línea mayor."""
    res = [round(i, 2) for i in importes]
    dif = round(objetivo - sum(res), 2)
    if dif and res:
        mayor = max(range(len(res)), key=lambda i: abs(res[i]))
        res[mayor] = round(res[mayor] + dif, 2)
    return res, dif


class Adaptador:

    def __init__(self, origenes, comun, config):
        self.fac = origenes['facturacion']
        self.con = origenes['contabilidad']
        self.db = comun
        self.cfg = config

    def filas(self, bd, sql, *args):
        cur = bd.execute(sql, args)
        nombres = [d[0] for d in cur.description]
        return [dict(zip(nombres, r)) for r in cur]

    def pon(self, tabla_, **datos):
        cols = ', '.join(datos)
        self.db.execute(f"INSERT INTO {tabla_} ({cols}) VALUES ({', '.join('?' * len(datos))})", list(datos.values()))

    def incidencia(self, tabla, id_origen, regla, gravedad, detalle=''):
        self.pon('incidencias', tabla=tabla, id_origen=str(id_origen), regla=regla, gravedad=gravedad, detalle=str(detalle))

    def ejecutar(self):
        self.configuracion()
        self.familias()
        self.terceros('C', 'efth010', 'clientes')
        self.terceros('P', 'efth006', 'proveedores')
        self.direcciones_envio()
        self.bancos_clientes()
        self.articulos()
        self.contabilidad()
        self.omitidos = set()
        for tipo in DOCUMENTOS:
            self.documentos(tipo)
        for r in self.filas(self.fac, 'SELECT rowid AS _id, * FROM efth200'):
            self.incidencia('documentos', f"presupuesto {txt(r['numero'])} de {txt(r['sujeto'])}", 'presupuesto de proveedor', 'descartado', 'eneboo no tiene ese documento')
        self.origenes()
        self.facturas_compra_repetidas()
        self.recibos('efth035', 'efth036', ('FAC', 'TIC'), 0)
        self.recibos('efth037', 'efth038', ('FAP',), 20)
        self.enlaza_facturas()
        self.enlaza_pagos()

    # ---------- configuración ----------
    def configuracion(self):
        for r in self.filas(self.con, 'SELECT * FROM cfth001'):
            self.pon('ejercicios', codejercicio=txt(r['ejercicio']), fecha_inicio=r['fecha1'], fecha_fin=r['fecha2'],
                     cerrado=int(bool(r['cerrado'])))
        rectif = {txt(r['serie']) for r in self.filas(self.fac, 'SELECT * FROM efth299') if r['rectificat']}
        self.rectificativas = rectif
        for tipo, (cab, _) in DOCUMENTOS.items():
            for r in self.filas(self.fac, f'SELECT DISTINCT trim(serie) s FROM {cab}'):
                self.pon('series', codserie=r['s'], tipo_doc=tipo, rectificativa=int(r['s'] in rectif),
                         simplificada=int(tipo == 'TIC'),
                         descripcion=('RECTIFICATIVAS' if r['s'] in rectif else SERIES[tipo])
                         + ' ' + r['s'].rstrip('0123456789'))
        for r in self.filas(self.fac, 'SELECT * FROM efth001 WHERE iva > 0'):
            self.pon('impuestos', codimpuesto=txt(r['tipo']), iva=r['iva'], recargo=r['re'] or 0)
        self.pon('impuestos', codimpuesto='0', iva=0, recargo=0)
        for r in self.filas(self.fac, 'SELECT * FROM efth009'):
            self.pon('almacenes', codalmacen=txt(r['ccodalm']), nombre=txt(r['cnomalm']))
        for r in self.filas(self.fac, 'SELECT * FROM efth011'):
            self.pon('agentes', codagente=txt(r['cprvcod']), nombre=txt(r['cprvnom']), porcomision=num(r['comision']))
        # '**' es un código desbordado (más de 99 grupos en 2 caracteres): agrupa actividades distintas, no sirve
        grupos = {'**'}
        for r in self.filas(self.fac, "SELECT * FROM efth002 ORDER BY trim(coalesce(nombre, '')) = '', rowid"):
            if not txt(r['codigo']) or txt(r['codigo']) in grupos:
                self.incidencia('grupos_clientes', txt(r['codigo']), 'repetido o sin código', 'descartado', txt(r['nombre']))
                continue
            grupos.add(txt(r['codigo']))
            self.pon('grupos_clientes', codgrupo=txt(r['codigo']), nombre=txt(r['nombre']) or 'GRUPO ' + txt(r['codigo']))
        for r in self.filas(self.fac, 'SELECT * FROM efth008'):
            iban = re.sub(r'\s', '', txt(r['iban']) + txt(r['ctacte'])).upper()
            self.pon('bancos_empresa', codbanco=txt(r['codigo']), nombre=txt(r['nombre']), iban=iban if iban_valido(iban) else None)
        self.formas_pago()

    def formas_pago(self):
        plazos = {o: d for o, d in self.db.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'plazos'")}
        medios = {txt(r['codigo']): r for r in self.filas(self.fac, 'SELECT * FROM efth018')}
        for origen, desc in self.db.execute(
                "SELECT origen, descripcion FROM equivalencias WHERE tipo = 'forma_pago'").fetchall():
            termino, _, medio = ('', '', '') if origen == '-' else origen.partition('|')
            m = medios[medio or '0']
            self.pon('formas_pago', codpago=origen, descripcion=desc, domiciliado=int(bool(m['n19'])),
                     pagado=int(txt(m['cobrado']).lower() == 'si'))
            dias = plazos[termino or '00'].split(',')
            pct = [round(100 / len(dias), 2)] * len(dias)
            pct[-1] = round(100 - sum(pct[:-1]), 2)
            for i, d in enumerate(dias):
                self.pon('formas_pago_plazos', codpago=origen, orden=i + 1, dias=int(d), porcentaje=pct[i])

    @staticmethod
    def codpago(termino, medio):
        termino, medio = txt(termino), txt(medio)
        return f'{termino}|{medio}' if termino or medio else '-'

    def familias(self):
        for r in self.filas(self.fac, 'SELECT * FROM efth004'):
            self.pon('familias', codfamilia=txt(r['codigo']), descripcion=txt(r['descripcio']), codpadre=txt(r['padre']))

    # ---------- terceros ----------
    @staticmethod
    def direccion(r, *campos):
        return ' '.join(p for p in (txt(r.get(c)) for c in campos) if p)

    def subcuentas_por_codigo(self, cuentas):
        res = defaultdict(list)
        for (c,) in self.con.execute('SELECT codigo FROM cfth003 WHERE length(codigo) = 14 ORDER BY codigo'):
            if c.isdigit() and c[:3] in cuentas:
                res[int(c[3:])].append(c)
        return res

    def terceros(self, tipo, tabla, nombre_tabla):
        subcuentas = self.subcuentas_por_codigo({'430'} if tipo == 'C' else {'400', '410'})
        usadas = {c for (c,) in self.con.execute('SELECT DISTINCT cuenta FROM cfth100')}
        agentes = {a for (a,) in self.db.execute('SELECT codagente FROM agentes')}
        for r in self.filas(self.fac, f'SELECT rowid AS _id, * FROM {tabla}'):
            cod = txt(r['cprvcod'])
            if not cod:
                self.incidencia(nombre_tabla, r['_id'], 'sin código', 'descartado', txt(r['cprvnom']))
                continue
            if re.fullmatch(r'CAMPO_\d+', txt(r['cprvnom'])):   # cabecera de una importación antigua
                self.incidencia(nombre_tabla, cod, 'fila de cabecera importada', 'descartado', txt(r['cprvnom']))
                continue
            cambios = self.cfg['clientes_corregidos'].get(cod, {}) if tipo == 'C' else {}
            nif = re.sub(r'[\s.\-/]', '', txt(r['cprvnif'])).upper()
            candidatas = subcuentas.get(int(cod), []) if cod.isdigit() else []
            candidatas = sorted(candidatas, key=lambda c: c not in usadas)  # primero la que tiene movimientos
            if len([c for c in candidatas if c in usadas]) > 1:
                self.incidencia(nombre_tabla, cod, 'varias subcuentas con movimientos', 'aviso', ', '.join(candidatas))
            datos = dict(
                nombre=txt(r['cprvnom']), nombre_comercial=txt(r['cprvome']) or None, nif=nif or None,
                tipo_nif=self.tipo_nif(nif), telefono1=txt(r['cprvtel']) or None, telefono2=txt(r['cprvtel1']) or None,
                fax=txt(r['cprvfax']) or None, email=txt(r['cprvemai']) or None, web=txt(r['web']) or None,
                contacto=txt(r['cprvcont']) or None, codpago=self.codpago(r['ccodfpg'], r['tipfpago']),
                observaciones=(r['observa'] or '').strip() or None, fecha_alta=r['falta'],
                codsubcuenta=candidatas[0] if candidatas else None, baja=int(bool(r.get('obsoleto'))))
            agente = txt(r.get('agente'))
            datos['codagente'] = agente if agente in agentes else None
            if agente and agente not in agentes:
                self.incidencia(nombre_tabla, cod, 'agente inexistente', 'aviso', agente)
            grupo = txt(r['codtipo']) if tipo == 'C' else ''
            if grupo == '**':
                self.incidencia(nombre_tabla, cod, 'grupo desbordado (**)', 'aviso', 'se deja sin grupo')
                grupo = ''
            datos['codgrupo'] = grupo or None
            direccion = self.direccion(r, 'sigla', 'calle', 'num', 'piso', 'letra', 'ampliacion')
            if cambios:
                self.incidencia(nombre_tabla, cod, 'ficha corregida por configuración', 'aviso', f"{datos['nombre']} -> {cambios['nombre']}")
                direccion = cambios.get('direccion', direccion)
                datos.update({k: v for k, v in cambios.items() if k != 'direccion'})
            if not datos['nif']:
                self.incidencia(nombre_tabla, cod, 'sin NIF', 'aviso', datos['nombre'])
            self.pon('terceros', tipo=tipo, codigo=cod, id_origen=f"{tabla}:{r['_id']}", **datos)
            self.pon('terceros_direcciones', tipo=tipo, codigo=cod, orden=1, descripcion='Principal', direccion=direccion,
                     codpostal=txt(r['cprvc_p']), ciudad=txt(r['cprvpob']), provincia=txt(r['provinci']),
                     codpais=txt(r['codpais']) or 'ES', facturacion=1, envio=1)

    @staticmethod
    def tipo_nif(nif):
        if re.fullmatch(r'[0-9A-Z]\d{7}[0-9A-Z]', nif):
            return 'NIF'
        return 'NIF/IVA' if re.match(r'[A-Z]{2}[0-9A-Z]{6}', nif) else 'Otro'

    def direcciones_envio(self):
        existen = {c for (c,) in self.db.execute("SELECT codigo FROM terceros WHERE tipo = 'C'")}
        siguiente = Counter()
        for r in self.filas(self.fac, 'SELECT rowid AS _id, * FROM efth0101'):
            cod = txt(r['cprvcod'])
            direccion = self.direccion(r, 'cprvdir', 'cprvdir1')
            if cod not in existen or not direccion:
                self.incidencia('direcciones', r['_id'], 'sin cliente o vacía', 'descartado', f'{cod} {direccion}')
                continue
            siguiente[cod] += 1
            self.pon('terceros_direcciones', tipo='C', codigo=cod, orden=1 + siguiente[cod], descripcion=direccion,
                     direccion=direccion, codpostal=txt(r['cprvc_p']), ciudad=txt(r['cprvpob']), provincia='',
                     codpais=txt(r['codpais']) or 'ES', facturacion=0, envio=1)
        # Si hay direcciones de envío propias, la principal queda solo para facturar
        self.db.execute("UPDATE terceros_direcciones SET envio = 0 WHERE orden = 1 AND EXISTS (SELECT 1 FROM "
                        "terceros_direcciones d WHERE d.tipo = terceros_direcciones.tipo AND d.codigo = terceros_direcciones.codigo AND d.orden > 1)")

    def bancos_clientes(self):
        # efth010s guarda los mandatos SEPA; tipo 2 = cliente (coinciden con la cuenta de su ficha)
        mandato = {txt(r['cprvcod']): r for r in self.filas(self.fac, "SELECT * FROM efth010s WHERE tipo = 2")}
        for r in self.filas(self.fac, "SELECT cprvcod, iban, cctacte FROM efth010 WHERE trim(coalesce(cprvcod,'')) <> ''"):
            cod = txt(r['cprvcod'])
            m = mandato.get(cod, {})
            limpia = lambda v: re.sub(r'[\s\-]', '', txt(v)).upper()
            opciones = [limpia(m.get('iban')), limpia(r['iban']) + limpia(r['cctacte'])]
            opciones = [o for o in opciones if o]
            bueno = next((o for o in opciones if iban_valido(o)), None)
            if bueno:
                self.pon('terceros_bancos', tipo='C', codigo=cod, orden=1, iban=bueno, bic=txt(m.get('swift')) or None)
            elif opciones:
                self.incidencia('bancos', cod, 'IBAN no válido', 'descartado', 'termina en ' + opciones[0][-4:])

    # ---------- artículos ----------
    def articulos(self):
        excluir, a_mano = set(self.cfg['articulos_a_excluir']), self.cfg['articulos_repetidos_a_mano']
        familias = {f for (f,) in self.db.execute('SELECT codfamilia FROM familias')}
        grupos = defaultdict(list)
        for r in self.filas(self.fac, 'SELECT rowid AS _id, * FROM efth108'):
            grupos[txt(r['cartcod'])].append(r)
        for ref, regs in grupos.items():
            if ref in excluir:
                for r in regs:
                    self.incidencia('articulos', r['_id'], 'referencia vacía o de relleno', 'descartado', txt(r['cartdes']))
                continue
            r = regs[0]
            if len(regs) > 1:
                con_alta = [x for x in regs if x['falta']]
                if ref in a_mano:
                    r = next(x for x in regs if txt(x['cartdes']) == a_mano[ref])
                elif len(con_alta) == 1:
                    r = con_alta[0]
                else:
                    self.incidencia('articulos', ref, 'repetido sin regla para elegir', 'error', '')
                for x in regs:
                    if x is not r:
                        self.incidencia('articulos', ref, 'repetido', 'descartado', txt(x['cartdes']))
            familia = txt(r['cfamcod'])
            if familia and familia not in familias:
                self.incidencia('articulos', ref, 'familia inexistente', 'aviso', familia)
                familia = ''
            desc = ' '.join(p for p in (txt(r['cartdes']), txt(r['cartdes2'])) if p)
            iva = txt(r['iva'])
            if iva not in ('1', '2', '3'):
                self.incidencia('articulos', ref, 'sin tipo de IVA', 'aviso', 'se deja vacío')
            self.pon('articulos', referencia=ref, descripcion=desc or ref, codfamilia=familia or None, codimpuesto=iva or None,
                     pvp=num(r['nartven1']), coste=num(r['nartcost']), baja=int(bool(r['obsoleto'])),
                     fecha_alta=r['falta'], id_origen=f"efth108:{r['_id']}")
        refs = {a for (a,) in self.db.execute('SELECT referencia FROM articulos')}
        self.refs = refs

        codigos = defaultdict(dict)
        for r in self.filas(self.fac, 'SELECT * FROM efth108c'):
            ref, cb = txt(r['cartcod']), txt(r['c_barra'])
            if ref in refs and cb:
                codigos[ref][cb] = codigos[ref].get(cb) or bool(r['predeter'])
        for ref, cbs in codigos.items():
            principal = next((c for c, p in cbs.items() if p), next(iter(cbs)))
            for cb in cbs:
                self.pon('articulos_codbarras', referencia=ref, codbarras=cb, principal=int(cb == principal))

        proveedores = {c for (c,) in self.db.execute("SELECT codigo FROM terceros WHERE tipo = 'P'")}
        vistos = set()
        for r in self.filas(self.fac, 'SELECT rowid AS _id, * FROM efth108p ORDER BY coalesce(prodef, 0) DESC, rowid'):
            ref, pro = txt(r['codart']), txt(r['codpro'])
            if ref in excluir or ref not in refs or pro not in proveedores or (ref, pro) in vistos:
                self.incidencia('articulos_proveedor', r['_id'], 'repetido' if (ref, pro) in vistos else 'sin artículo o proveedor',
                                'descartado', f'{ref} / {pro}')
                continue
            vistos.add((ref, pro))
            self.pon('articulos_proveedor', referencia=ref, codproveedor=pro, ref_proveedor=txt(r['referencia']) or None,
                     coste=num(r['coste']), dto=descuento(r['dto']), principal=int(bool(r['prodef'])))

    # ---------- documentos de venta y de compra ----------
    def documentos(self, tipo):
        cab, lin = DOCUMENTOS[tipo]
        terceros = {c: (n, f) for c, n, f in self.db.execute('SELECT codigo, nombre, nif FROM terceros WHERE tipo = ?', 'P' if tipo in COMPRAS else 'C')}
        agentes = {a for (a,) in self.db.execute('SELECT codagente FROM agentes')}
        regimenes = dict(self.db.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'tipo_iva_doc'"))
        divisas = dict(self.db.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'divisa'"))
        lineas = defaultdict(list)
        for r in self.filas(self.fac, f'SELECT rowid AS _id, * FROM {lin} ORDER BY serie, numero, c_interno'):
            lineas[r['serie'], r['numero']].append(r)
        vistos = set()
        for r in self.filas(self.fac, f'SELECT rowid AS _id, * FROM {cab} ORDER BY serie, numero, rowid DESC'):
            if (r['serie'], r['numero']) in vistos:
                self.incidencia('documentos', f"{txt(r['serie'])}-{txt(r['numero'])}", 'cabecera repetida', 'descartado', num(r['total']))
                continue
            vistos.add((r['serie'], r['numero']))
            serie, numero, tercero = txt(r['serie']), int(r['numero']), txt(r['sujeto'])
            clave = dict(tipo_doc=tipo, codserie=serie, numero=numero)
            idorigen = f'{serie}-{numero}'
            regimen = regimenes[txt(r['tipo_iva']) or '1']
            base = sum(num(r[f'base{i}']) for i in range(1, 5))
            neto = round(base, 2)
            suyas = lineas[r['serie'], r['numero']]
            iva = round(sum(num(r[f'cuota{i}']) for i in range(1, 5)), 2)
            total, irpf = round(num(r['total']), 2), 0
            fecha, ajuste = r['fecha'], 0
            if tipo in COMPRAS:
                irpf = round(num(r['impirpf']), 2)      # en compras el total del origen no lo descuenta
                if abs(neto + iva - total) > 0.011:
                    neto, iva, ajuste = self.total_retocado(r, idorigen, neto, iva, total)
                total = round(total - irpf, 2)
                if fecha > r['falta'] and (date.fromisoformat(fecha) - date.fromisoformat(r['falta'])).days > 60:
                    self.incidencia('documentos', idorigen, 'fecha futura', 'aviso', f"{fecha} -> {r['falta']}")
                    fecha = r['falta']
                portes = num(r['portes'])
                falta = base - sum(num(l['total']) for l in suyas)
                if portes and abs(falta - portes) <= 0.03:
                    suyas = suyas + [dict.fromkeys(suyas[0], None) | dict(
                        c_interno=max(int(l['c_interno']) for l in suyas) + 1, nombre='PORTES', cantidad=1, precio=portes, total=portes,
                        iva=next(r[f'iva{i}'] for i in range(1, 5) if num(r[f'base{i}'])), _id=f'portes:{cab}')]
                elif portes:
                    self.incidencia('documentos', idorigen, 'portes que no están en el total', 'aviso', portes)
            pasadas = [l for l in suyas if TIPOS[txt(l['tipo_d'])]]
            en_factura = next((l for l in pasadas if tipo == 'ALP' and txt(l['tipo_d']) == 'FP'), None)
            nombre_ficha, nif_ficha = terceros[tercero]
            agente = txt(r['agente'])
            self.pon('documentos', **clave, codejercicio='20' + serie[-2:], numero_origen=idorigen, fecha=fecha,
                     fecha_operacion=r['fechaope'], hora=txt(r['hora']) or None, codtercero=tercero,
                     numero_tercero=(txt(r['datadi']) or None) if tipo in COMPRAS else None,
                     nombre=txt(r['nombre']) or nombre_ficha, nif=txt(r['nif']) or nif_ficha,
                     direccion=self.direccion(r, 'sigla', 'calle', 'num', 'piso', 'letra', 'ampliacion'),
                     codpostal=txt(r['c_postal']), ciudad=txt(r['poblacion']), provincia=txt(r['provinci']),
                     codpais=txt(r['codpais']) or 'ES', codpago=self.codpago(r['fpago'], r['tfpago']),
                     codagente=agente if agente in agentes else None, codalmacen=txt(r['almacen']), regimen_iva=regimen,
                     coddivisa=divisas[txt(r['moneda']) or '-'], rectificativa=int(serie in self.rectificativas),
                     dto_global=descuento(r['descuento']), neto=neto,
                     total_iva=iva, irpf=num(r['irpf']) if irpf else 0, total_irpf=irpf,
                     total_recargo=round(sum(num(r[f'cuota_re{i}']) for i in range(1, 5)), 2),
                     total=total, asiento_numero=int(r['asiento']) if txt(r['asiento']).isdigit() else None,
                     cerrado=0 if not pasadas else 2 if len(pasadas) == len(suyas) else 1,
                     factura_serie=txt(en_factura['serie_d']) if en_factura else None, factura_numero=int(en_factura['numero_d']) if en_factura else None,
                     observaciones=(r['observacio'] or '').strip() or None, id_origen=f"{cab}:{r['_id']}")
            if tipo == 'FAC' and serie in self.rectificativas:
                self.incidencia('documentos', idorigen, 'rectificativa sin factura de origen', 'aviso', 'el origen no guarda cuál rectifica')
            sin_ajustar = [neto - round(base, 2), iva - round(sum(num(r[f'cuota{i}']) for i in range(1, 5)), 2)]
            for i in range(1, 5):
                if num(r[f'base{i}']):
                    self.pon('documentos_iva', **clave, iva=0 if regimen != 'General' else num(r[f'iva{i}']),
                             recargo=num(r[f're{i}']) if num(r[f'cuota_re{i}']) else 0, base=round(num(r[f'base{i}']) + sin_ajustar[0], 2),
                             cuota=round(num(r[f'cuota{i}']) + sin_ajustar[1], 2), cuota_recargo=round(num(r[f'cuota_re{i}']), 2))
                    sin_ajustar = [0, 0]
            self.lineas(tipo, clave, idorigen, suyas, neto, descuento(r['descuento']), regimen, 0.05 + abs(ajuste))

    def total_retocado(self, r, idorigen, neto, iva, total):
        """Facturas de compra con el total corregido a mano para igualar el papel. Manda el total, que es lo que se
        contabilizó y se pagó; la diferencia va a la base o al IVA según hizo el asiento."""
        partidas = self.con.execute('SELECT trim(cuenta), coalesce(debe, 0) - coalesce(haber, 0) FROM cfth100 WHERE asiento = ? AND ejercicio = ?',
                                    (r['asiento'], '20' + txt(r['serie'])[-2:])).fetchall() if txt(r['asiento']) else []
        soportado = round(sum(i for c, i in partidas if c.startswith('472')), 2)
        acreedor = round(-sum(i for c, i in partidas if c.startswith(('40', '41', '4751'))), 2)
        nuevo = soportado if soportado and abs(acreedor - total) < 0.011 else iva
        self.incidencia('documentos', idorigen, 'total retocado a mano', 'aviso',
                        f'{neto} + {iva} <> {total}; queda {round(total - nuevo, 2)} + {nuevo}' + ('' if soportado else ' (sin asiento que lo confirme)'))
        return round(total - nuevo, 2), nuevo, round(total - neto - iva, 2)

    def lineas(self, tipo, clave, idorigen, lineas, neto, dto_global, regimen, tolerancia):
        brutos = []                       # importe de línea sin IVA, antes del descuento global
        for l in lineas:
            importe = num(l['total'])
            brutos.append(importe / (1 + num(l['iva']) / 100) if tipo in IVA_INCLUIDO else importe)
        importes, redondeo = reparte([b * (1 - dto_global / 100) for b in brutos], neto)
        if abs(redondeo) > tolerancia:
            # Alguna línea tiene mal el importe: si cantidad x precio sí da el neto, se usa eso
            calculados = [num(l['cantidad']) * num(l['precio']) * (1 - descuento(l['descuento']) / 100) for l in lineas]
            otros, dif = reparte([b * (1 - dto_global / 100) for b in calculados], neto)
            if abs(dif) <= tolerancia:
                self.incidencia('documentos_lineas', idorigen, 'importe de línea recalculado', 'aviso', f'sumaban {redondeo:+.2f} respecto al neto')
                brutos, importes, redondeo = calculados, otros, dif
        if abs(redondeo) > tolerancia:
            self.incidencia('documentos_lineas', idorigen, 'las líneas no suman el neto', 'error', redondeo)
        for l, importe, bruto in zip(lineas, importes, brutos):
            ref = txt(l['articulo'])
            if ref and ref not in self.refs:
                self.incidencia('documentos_lineas', idorigen, 'artículo inexistente', 'aviso', ref)
                ref = ''
            iva = num(l['iva'])
            cantidad, precio, dto = num(l['cantidad']), num(l['precio']), descuento(l['descuento'])
            sin_dto = cantidad * precio * (1 - dto / 100)
            dto_importe = round(sin_dto - importe, 6)
            if abs(dto_importe) < 0.01:      # solo es redondeo: no es un descuento
                dto_importe = 0
            esperado = bruto * (1 - dto_global / 100)
            if abs(sin_dto * (1 - dto_global / 100) - esperado) > 0.02:
                self.incidencia('documentos_lineas', idorigen, 'cantidad x precio - dto no da el importe', 'aviso',
                                f'{cantidad:g} x {precio:g} - {dto:g} % = {sin_dto:.2f}, el origen dice {esperado:.2f}')
            self.pon('documentos_lineas', **clave, linea=int(l['c_interno']), referencia=ref or None, descripcion=txt(l['nombre']),
                     cantidad=cantidad, precio=precio, dto=dto, dto_importe=dto_importe, importe=importe,
                     codimpuesto='0' if regimen != 'General' else {21: '1', 10: '2', 4: '3', 0: '0'}[int(iva)],
                     iva=0 if regimen != 'General' else iva, origen_tipo=TIPOS[txt(l['tipo_o'])],
                     **(dict(origen_serie=txt(l['serie_o']), origen_numero=int(l['numero_o']), origen_linea=int(l['interno_o'])) if TIPOS[txt(l['tipo_o'])] else {}), id_origen=str(l['_id']))

    def origenes(self):
        """Enlaces a documentos borrados en el origen y tickets sustituidos por otro documento."""
        for t, s, n, ot, os_, on in self.db.execute(
                'SELECT DISTINCT l.tipo_doc, l.codserie, l.numero, l.origen_tipo, l.origen_serie, l.origen_numero FROM documentos_lineas l '
                'LEFT JOIN documentos d ON d.tipo_doc = l.origen_tipo AND d.codserie = l.origen_serie AND d.numero = l.origen_numero '
                'WHERE l.origen_tipo IS NOT NULL AND d.numero IS NULL').fetchall():
            self.incidencia('documentos_lineas', f'{s}-{n}', 'documento de origen borrado', 'aviso', f'{os_}-{on}')
            self.db.execute('UPDATE documentos_lineas SET origen_tipo = NULL, origen_serie = NULL, origen_numero = NULL, origen_linea = NULL '
                            'WHERE tipo_doc = ? AND codserie = ? AND numero = ? AND origen_tipo = ? AND origen_serie = ? AND origen_numero = ?',
                            (t, s, n, ot, os_, on))
        for s, n, total, destino in self.db.execute(
                "SELECT d.codserie, d.numero, d.total, l.codserie || '-' || l.numero FROM documentos d JOIN documentos_lineas l ON l.origen_tipo = 'TIC' "
                "AND l.origen_serie = d.codserie AND l.origen_numero = d.numero WHERE d.tipo_doc = 'TIC' AND d.asiento_numero IS NULL "
                'GROUP BY d.codserie, d.numero').fetchall():
            omitir = self.cfg.get('tickets_canjeados') == 'no_cargar'
            self.incidencia('documentos', f'{s}-{n}', 'ticket canjeado por otro documento', 'descartado' if omitir else 'aviso', f'{total} está también en {destino}')
            if omitir:
                self.omitidos.add(('TIC', s, n))
                for t, s2, n2 in self.db.execute("SELECT DISTINCT tipo_doc, codserie, numero FROM documentos_lineas WHERE origen_tipo = 'TIC' "
                                                 'AND origen_serie = ? AND origen_numero = ?', (s, n)).fetchall():
                    self.db.execute("UPDATE documentos SET observaciones = 'Canjea el ticket ' || ? || coalesce(char(10) || observaciones, '') "
                                    'WHERE tipo_doc = ? AND codserie = ? AND numero = ?', (f'{s}-{n}', t, s2, n2))
                self.db.execute('UPDATE documentos_lineas SET origen_tipo = NULL, origen_serie = NULL, origen_numero = NULL, origen_linea = NULL '
                                "WHERE origen_tipo = 'TIC' AND origen_serie = ? AND origen_numero = ?", (s, n))
                for tabla in ('documentos_iva', 'documentos_lineas', 'documentos'):
                    self.db.execute(f"DELETE FROM {tabla} WHERE tipo_doc = 'TIC' AND codserie = ? AND numero = ?", (s, n))
        for s, n, facturas in self.db.execute(
                "SELECT origen_serie, origen_numero, group_concat(DISTINCT codserie || '-' || numero) FROM documentos_lineas WHERE tipo_doc = 'FAP' "
                "AND origen_tipo = 'ALP' GROUP BY 1, 2 HAVING count(DISTINCT codserie || numero) > 1").fetchall():
            self.incidencia('documentos', f'{s}-{n}', 'albarán de compra en dos facturas', 'aviso', facturas)

    def facturas_compra_repetidas(self):
        for a, b, nombre, total in self.db.execute(
                "SELECT a.numero_origen, b.numero_origen, a.nombre, a.total FROM documentos a JOIN documentos b ON a.tipo_doc = 'FAP' AND b.tipo_doc = 'FAP' "
                'AND a.codtercero = b.codtercero AND a.numero_tercero = b.numero_tercero AND a.total = b.total AND a.id_origen < b.id_origen').fetchall():
            self.incidencia('documentos', a, 'posible factura de compra repetida', 'aviso', f'{b}: {nombre}, {total}')

    # ---------- recibos, cobros y pagos ----------
    def fecha_pago(self, p, factura, margen, idorigen):
        """Muchas fechas tienen mal el año (2000-02-03, 0255-06-01): se conserva día y mes y se busca el año
        que la deja más cerca del día en que se anotó, sin ser anterior a la factura."""
        fecha, alta = p['fecha'], p['falta']
        if fecha and abs(int(fecha[:4]) - int(alta[:4])) <= 1:
            return fecha
        dia = lambda f: date.fromisoformat(f).toordinal()
        opciones = []
        for anno in range(int(alta[:4]) - 1, int(alta[:4]) + 2):
            try:
                opciones.append(date(anno, int(fecha[5:7]), int(fecha[8:10])).isoformat())
            except (TypeError, ValueError):     # sin fecha, o 29 de febrero
                pass
        opciones = [f for f in opciones if dia(f) >= dia(factura) - margen and -200 <= dia(f) - dia(alta) <= 45]
        buena = min(opciones, key=lambda f: abs(dia(f) - dia(alta)), default=alta)
        self.incidencia('recibos_pagos', idorigen, 'fecha de cobro o pago errónea', 'aviso', f'{fecha} -> {buena} (anotado el {alta})')
        return buena

    def recibos(self, tabla, tabla_pagos, tipos, margen):
        """margen: días que un pago puede ser anterior a su factura (en compras se paga antes de recibirla)."""
        pagos = defaultdict(list)
        for p in self.filas(self.fac, f'SELECT rowid AS _id, * FROM {tabla_pagos} ORDER BY rowid'):
            if round(num(p['importe']), 2):
                pagos[p['serie'], p['numero'], int(num(p['orden']))].append(p)
        facturas = defaultdict(list)
        for r in self.filas(self.fac, f'SELECT rowid AS _id, * FROM {tabla} ORDER BY serie, numero, orden, rowid'):
            r.update(orden=int(num(r['orden'])), importe=round(num(r['importe']), 2), pte=round(num(r['pte']), 2))
            facturas[r['serie'], r['numero']].append(r)
        con_recibos = set()
        for (serie, numero), recibos in facturas.items():
            tipo = TIPOS[txt(recibos[0]['tipdoc'])] if tipos == ('FAC', 'TIC') else tipos[0]
            if (tipo, txt(serie), int(numero)) in self.omitidos:
                for k in [k for k in pagos if k[:2] == (serie, numero)]:
                    for p in pagos.pop(k):
                        self.incidencia('recibos_pagos', f'{txt(serie)}-{int(numero)}', 'cobro de ticket canjeado', 'descartado', num(p['importe']))
                continue
            if tipos == ('FAP',):
                recibos = self.ordena_recibos(recibos, pagos)
            for r in recibos:
                clave = dict(tipo_doc=tipo, codserie=txt(serie), numero=int(numero), orden=r['orden'])
                idorigen = f"{clave['codserie']}-{clave['numero']}/{clave['orden']:02d}"
                con_recibos.add((tipo, clave['codserie'], clave['numero']))
                ccc = re.sub(r'\D', '', txt(r['ccc']))
                self.pon('recibos', **clave, fecha=r['fechafra'], vencimiento=r['fecha'] or r['fechafra'], importe=r['importe'],
                         pendiente=r['pte'], ccc=ccc if len(ccc) == 20 else None, id_origen=f"{tabla}:{r['_id']}")
                suyos = pagos.pop((serie, numero, r['orden']), [])
                if r['pte'] and suyos:
                    # La cartera dice que se debe y a la vez hay un pago: manda la cartera
                    self.incidencia('recibos', idorigen, 'pendiente pero con cobro o pago', 'aviso',
                                    f"pendiente {r['pte']}, apunte de {num(suyos[0]['importe']):.2f} del {suyos[0]['fecha']} no cargado")
                    suyos = []
                elif not r['pte'] and not suyos and r['importe']:
                    self.incidencia('recibos', idorigen, 'cerrado sin cobro ni pago', 'aviso', r['importe'])
                suyos = sorted(((self.fecha_pago(p, r['fechafra'], margen, idorigen), p) for p in suyos), key=lambda x: (x[0], x[1]['_id']))
                for i, (fecha, p) in enumerate(suyos, 1):
                    remesa, banco = txt(p.get('remesa')), txt(p['cbanco'])
                    # El signo contrario al del primer apunte es una devolución, salvo que sea un ajuste de menos importe
                    self.pon('recibos_pagos', **clave, pago=i, fecha=fecha, importe=round(num(p['importe']), 2),
                             devolucion=int(num(p['importe']) * num(suyos[0][1]['importe']) < 0 and abs(num(p['importe'])) >= abs(r['importe']) - 0.02),
                             concepto=txt(p['tipo']) + (f' - remesa {int(remesa)}' if remesa.isdigit() else ''), codbanco=banco or None,
                             asiento_ejercicio=fecha[:4], asiento_numero=int(p['asiento']) if txt(p['asiento']).isdigit() else None,
                             id_origen=f"{tabla_pagos}:{p['_id']}")
        for k in pagos:
            self.incidencia('recibos_pagos', f'{txt(k[0])}-{txt(k[1])}/{k[2]}', 'cobro o pago sin recibo', 'error', '')
        marcas = ', '.join('?' * len(tipos))
        for t, s, n, total in self.db.execute(f'SELECT tipo_doc, codserie, numero, total FROM documentos WHERE tipo_doc IN ({marcas})', tipos).fetchall():
            if (t, s, n) not in con_recibos:
                self.incidencia('recibos', f'{s}-{n}', 'factura sin recibos', 'aviso', total)
        for s, n, total, suma in self.db.execute(
                'SELECT codserie, numero, d.total, round(sum(r.importe), 2) FROM documentos d JOIN recibos r USING (tipo_doc, codserie, numero) '
                f'WHERE tipo_doc IN ({marcas}) GROUP BY tipo_doc, codserie, numero HAVING abs(sum(r.importe) - d.total) > 0.011', tipos).fetchall():
            self.incidencia('recibos', f'{s}-{n}', 'los recibos no suman la factura', 'aviso', f'factura {total}, recibos {suma}')

    def ordena_recibos(self, recibos, pagos):
        """Cada recibo con su orden. En compras hay recibos vacíos, órdenes repetidos y alguno sin orden."""
        clave = recibos[0]['serie'], recibos[0]['numero']
        idorigen = f'{txt(clave[0])}-{txt(clave[1])}'
        grupos = defaultdict(list)
        for r in recibos:
            grupos[r['orden']].append(r)
        buenos = {}
        for orden, grupo in grupos.items():
            con_importe = sorted((r for r in grupo if r['importe']), key=lambda r: r['fecha'], reverse=True)
            pte = round(sum(r['pte'] for r in grupo), 2)
            for r in grupo:
                if not r['importe']:
                    self.incidencia('recibos', f'{idorigen}/{orden:02d}', 'recibo a cero', 'descartado', f"pendiente {r['pte']}")
            if not con_importe:
                if pte:
                    self.incidencia('recibos', f'{idorigen}/{orden:02d}', 'recibo a cero con saldo', 'error', pte)
                continue
            if len(con_importe) == 1 or not pte:      # lo pagado de más en uno salda el otro
                for r in con_importe:
                    r['pte'] = pte
            buenos[orden] = con_importe[0]
            for r in con_importe[1:]:
                sueltos = [k[2] for k in pagos if k[:2] == clave and k[2] not in grupos and k[2] not in buenos]
                r['orden'] = min(sueltos) if sueltos else max([*grupos, *buenos]) + 1
                self.incidencia('recibos', f'{idorigen}/{orden:02d}', 'orden de recibo repetido', 'aviso', f"uno pasa a ser el {r['orden']:02d}")
                buenos[r['orden']] = r
        if 0 in buenos and 1 not in buenos:
            buenos[1] = buenos.pop(0)
            buenos[1]['orden'] = 1
            if (*clave, 0) in pagos:
                pagos[(*clave, 1)] += pagos.pop((*clave, 0))     # puede estar anotado en los dos
        return [buenos[o] for o in sorted(buenos)]

    # ---------- contabilidad ----------
    def contabilidad(self):
        subcuentas = dict(self.db.execute("SELECT origen, destino FROM equivalencias WHERE tipo = 'subcuenta' AND coalesce(destino, '') <> ''"))
        nombres = {txt(r['codigo']): r for r in self.filas(self.con, 'SELECT * FROM cfth003')}
        for cod, r in nombres.items():
            if len(cod) == 3:
                self.pon('cuentas', codcuenta=cod, descripcion=txt(r['descripcio']) or cod)
        vistas = set()
        for origen, destino in subcuentas.items():
            if destino in vistas:
                self.incidencia('subcuentas', origen, 'repetida al pasar a 10 dígitos', 'descartado', destino)
                continue
            vistas.add(destino)
            tipo = int(destino[-2:]) if destino[:3] in ('472', '477') and destino[-2:] in ('21', '10', '04') else 0
            self.pon('subcuentas', codsubcuenta=destino, descripcion=txt(nombres[origen]['descripcio']) or destino, codcuenta=destino[:3],
                     nif=txt(nombres[origen]['nif']) or None, iva=tipo)

        # Libro de IVA: 'tipoiva' 1 emitidas, 0 recibidas. Cada partida de IVA lleva el orden de su registro
        libros = {'1': 'emitidas', '0': 'recibidas'}
        registro = {(r['ejercicio'], r['tipoiva'], txt(r['orden'])): r for r in self.filas(self.con, 'SELECT * FROM cfth101')}
        desglose = defaultdict(list)
        for r in self.filas(self.con, 'SELECT rowid AS _id, * FROM cfth102 ORDER BY rowid'):
            clave = r['ejercicio'], r['tipoiva'], txt(r['orden'])
            if clave not in registro:
                self.incidencia('registro_iva', f'{clave[0]}/{libros[clave[1]]}/{clave[2]}', 'desglose sin factura', 'descartado', f"{r['base']} + {r['cuotaiva']}")
                continue
            desglose[clave].append(r)

        grupos = defaultdict(list)
        for r in self.filas(self.con, 'SELECT rowid AS _id, * FROM cfth100 ORDER BY ejercicio, asiento, orden, rowid'):
            grupos[r['ejercicio'], int(r['asiento'])].append(r)
        self.unidos = self.une_descuadrados(grupos)
        self.partidas, asiento_de = defaultdict(list), {}
        tipos = {'A': 'apertura', 'P': 'regularizacion', 'Z': 'cierre'}
        for (ejercicio, numero), filas in sorted(grupos.items()):
            juntos = [k[1] for k, v in self.unidos.items() if v == (ejercicio, numero)]
            concepto = next((txt(r['concepto']) for r in filas if txt(r['concepto'])), None)
            self.pon('asientos', codejercicio=ejercicio, numero=numero, fecha=filas[0]['fecha'], tipo=tipos.get(filas[0]['tipo'], 'normal'),
                     concepto=f'Pago agrupado (asientos {numero} a {max(juntos)} del origen)' if juntos else concepto)
            for orden, r in enumerate(filas, 1):
                cuenta, debe, haber = txt(r['cuenta']), round(num(r['debe']), 2), round(num(r['haber']), 2)
                clave, iva = (ejercicio, r['tipoiva'], txt(r['ordenfac'])), {}
                if clave in registro:
                    asiento_de[clave] = numero
                    if cuenta[:3] in ('472', '477'):
                        reg, sumas = registro[clave], defaultdict(lambda: [0.0, 0.0])
                        for d in desglose[clave]:
                            sumas[num(d['iva'])][0] += num(d['base'])
                            sumas[num(d['iva'])][1] += num(d['cuotaiva'])
                        importe = debe - haber if cuenta[:3] == '472' else haber - debe
                        tipo = min((t for t in sumas if t), key=lambda t: abs(sumas[t][1] - importe), default=None)
                        if tipo is None or abs(sumas[tipo][1] - importe) > 0.015:
                            self.incidencia('partidas', f'{ejercicio}/{numero}', 'IVA que no cuadra con el libro', 'error', f'{importe} y {dict(sumas)}')
                        else:
                            iva = dict(libro=libros[clave[1]], documento=txt(reg['factura']), nif=txt(reg['nif']) or None, iva=tipo,
                                       base=round(sumas[tipo][0], 2), contrapartida=subcuentas[txt(reg['cuentasuj'])])
                self.pon('partidas', codejercicio=ejercicio, asiento=numero, orden=orden, codsubcuenta=subcuentas[cuenta], concepto=txt(r['concepto']) or None,
                         debe=debe, haber=haber, id_origen=f"cfth100:{r['_id']}", **iva)
                self.partidas[ejercicio, numero].append((cuenta, txt(r['concepto']), round(debe - haber, 2), r['fecha']))

        self.registro = defaultdict(set)
        for clave, r in registro.items():
            ejercicio, tipo, orden = clave
            idorigen, fecha = f'{ejercicio}/{libros[tipo]}/{orden}', r['fechafac']
            if abs(int(fecha[:4]) - int(ejercicio)) > 1:
                self.incidencia('registro_iva', idorigen, 'fecha errónea', 'aviso', f'{fecha} -> {ejercicio}{fecha[4:]}')
                fecha = ejercicio + fecha[4:]
            self.registro[libros[tipo], txt(r['factura'])].add((ejercicio, asiento_de[clave]))
            for i, d in enumerate(desglose[clave], 1):
                if not num(d['iva']):
                    self.incidencia('registro_iva', idorigen, 'línea al 0 %, sin partida de IVA', 'aviso', f"{txt(r['factura'])}: base {d['base']}")
                self.pon('registro_iva', codejercicio=ejercicio, libro=libros[tipo], orden=int(orden), linea=i, asiento=asiento_de[clave], fecha=fecha,
                         factura=txt(r['factura']), codsubcuenta=subcuentas[txt(r['cuentasuj'])], nif=txt(r['nif']) or None, nombre=txt(r['nombre']),
                         base=round(num(d['base']), 2), iva=num(d['iva']), cuota=round(num(d['cuotaiva']), 2))

    def une_descuadrados(self, grupos):
        """Asientos seguidos del mismo día que por separado no cuadran y juntos suman cero son uno solo."""
        unidos, racha = {}, []

        def cierra():
            if not racha:
                return
            suma = round(sum(num(r['debe']) - num(r['haber']) for k in racha for r in grupos[k]), 2)
            nombre = f'{racha[0][0]}/{racha[0][1]}-{racha[-1][1]}'
            if len(racha) > 1 and not suma:
                self.incidencia('asientos', nombre, 'asientos descuadrados unidos en uno', 'aviso', f'{len(racha)} asientos')
                for k in racha[1:]:
                    grupos[racha[0]] += grupos.pop(k)
                    unidos[k] = racha[0]
            else:
                self.incidencia('asientos', nombre, 'asiento descuadrado', 'error', suma)
            racha.clear()

        for k in sorted(grupos):
            mal = abs(sum(num(r['debe']) - num(r['haber']) for r in grupos[k])) > 0.005
            if racha and (not mal or k != (racha[-1][0], racha[-1][1] + 1) or grupos[k][0]['fecha'] != grupos[racha[-1]][0]['fecha']):
                cierra()
            if mal:
                racha.append(k)
        cierra()
        return unidos

    def importe_tercero(self, asiento, venta, tercero=None):
        """Lo que el asiento carga (+) o abona (-) a clientes o proveedores."""
        prefijos = ('43',) if venta else ('40', '41')
        return [i for cuenta, _, i, _ in self.partidas[asiento] if cuenta.startswith(prefijos) and (tercero is None or cuenta[-4:] == tercero)]

    def enlaza_facturas(self):
        # Los tickets de un día van juntos: 'N/TICKETS DESDE TC25-1 HASTA TC25-4'
        tickets = defaultdict(list)
        for asiento, partidas in self.partidas.items():
            m = re.match(r'N/TICKETS? (?:DESDE )?(TC\d\d)-(\d+)(?: HASTA TC\d\d-(\d+))?', partidas[0][1])
            if m:
                for n in range(int(m[2]), int(m[3] or m[2]) + 1):
                    tickets[m[1], n].append(asiento)
        self.asientos_factura = set()
        for tipo, serie, numero, ref, total, tercero, suya, n, fecha in self.db.execute(
                'SELECT tipo_doc, codserie, numero, numero_origen, total, codtercero, numero_tercero, asiento_numero, fecha FROM documentos '
                "WHERE tipo_doc IN ('FAC', 'TIC', 'FAP')").fetchall():
            venta, texto = tipo != 'FAP', suya if tipo == 'FAP' else ref
            cuadra = lambda a: abs(sum(self.importe_tercero(a, venta)) - (total if venta else -total)) < 0.011
            cita = lambda a: bool(texto) and any(texto in p[1] for p in self.partidas[a])
            asiento = ('20' + serie[-2:], n) if n else None
            asiento = self.unidos.get(asiento, asiento)
            if tipo == 'TIC':
                # Los rangos pueden solaparse: manda el número que lleva el ticket, si está entre los suyos, y si no el del mismo día
                suyos = tickets[serie, numero]
                if asiento not in suyos and len(suyos) > 1:
                    suyos = [a for a in suyos if self.partidas[a][0][3] == fecha]
                bueno = asiento if asiento in suyos else suyos[0] if len(suyos) == 1 else None
            elif asiento in self.partidas and (cita(asiento) or cuadra(asiento)):
                bueno = asiento
            else:       # sin número, o con uno que ya no es el suyo: se busca en el libro de IVA
                candidatos = [a for a in self.registro.get(('emitidas' if venta else 'recibidas', texto), ())
                              if cuadra(a) and self.importe_tercero(a, venta, None if tipo == 'FAC' else tercero)]
                bueno = candidatos[0] if len(candidatos) == 1 else None
            if bueno and bueno != asiento:
                self.incidencia('documentos', ref, 'asiento localizado por el libro de IVA', 'aviso', f'{asiento} -> {bueno}')
            elif not bueno:
                self.incidencia('documentos', ref, 'factura sin asiento', 'aviso', f'{total}, asiento {n}')
            elif tipo != 'TIC' and not cuadra(bueno):
                self.incidencia('documentos', ref, 'importe distinto del asiento', 'aviso', f'{total}, asiento {bueno}: {sum(self.importe_tercero(bueno, venta)):.2f}')
            if bueno:
                self.asientos_factura.add(bueno)
            self.db.execute('UPDATE documentos SET asiento_ejercicio = ?, asiento_numero = ? WHERE tipo_doc = ? AND codserie = ? AND numero = ?',
                            (*(bueno or (None, None)), tipo, serie, numero))

    def enlaza_pagos(self):
        por_importe, por_concepto = defaultdict(set), defaultdict(set)
        for asiento, partidas in self.partidas.items():
            for cuenta, concepto, importe, fecha in partidas:
                if cuenta[:2] in ('40', '41', '43'):
                    por_importe[cuenta[:2] == '43', cuenta[-4:], importe, fecha].add(asiento)
                    for ref in re.findall(r'[A-Z]+\d\d-\d+/\d\d', concepto):
                        por_concepto[ref, importe].add(asiento)
        usados, sin_enlace = set(), []
        pagos = self.db.execute('SELECT p.tipo_doc, p.codserie, p.numero, p.orden, p.pago, p.fecha, p.importe, p.asiento_ejercicio, p.asiento_numero, d.codtercero, '
                                'd.numero_origen FROM recibos_pagos p JOIN documentos d USING (tipo_doc, codserie, numero) ORDER BY 1, 2, 3, 4, 5').fetchall()

        def guarda(p, asiento):
            usados.add(asiento)
            self.db.execute('UPDATE recibos_pagos SET asiento_ejercicio = ?, asiento_numero = ? WHERE tipo_doc = ? AND codserie = ? AND numero = ? AND orden = ? AND pago = ?',
                            (*asiento, *p[:5]))
        for p in pagos:
            tipo, _, _, orden, _, fecha, importe, ejercicio, n, tercero, ref = p
            venta, ref = tipo != 'FAP', f'{ref}/{orden:02d}'
            esperado = round(-importe if venta else importe, 2)
            for e in (ejercicio, str(int(ejercicio) + 1), str(int(ejercicio) - 1)) if n else ():
                a = self.unidos.get((e, n), (e, n))
                if a in self.partidas and (esperado in self.importe_tercero(a, venta, tercero) or any(ref in x[1] for x in self.partidas[a])
                                           or (tipo == 'TIC' and self.importe_tercero(a, True, '9999') and self.partidas[a][0][1].startswith('Cobro'))):
                    guarda(p, a)
                    break
            else:
                sin_enlace.append((p, ref, venta, esperado))
        # Sin número, o con uno que ya no vale: primero por el recibo que cita el concepto y luego por tercero, importe y fecha
        for p, ref, venta, esperado in sin_enlace:
            candidatos = por_concepto.get((ref, esperado)) or por_importe.get((venta, p[9], esperado, p[5]), set()) - self.asientos_factura - usados
            if len(candidatos) == 1:
                (a,) = candidatos
                self.incidencia('recibos_pagos', ref, 'asiento localizado por concepto o importe', 'aviso', f'{p[8]} -> {a}')
                guarda(p, a)
            else:
                self.incidencia('recibos_pagos', ref, 'cobro o pago sin asiento', 'aviso', f'{p[5]}: {p[6]}, asiento {p[8]}')
                self.db.execute('UPDATE recibos_pagos SET asiento_ejercicio = NULL, asiento_numero = NULL WHERE tipo_doc = ? AND codserie = ? AND numero = ? '
                                'AND orden = ? AND pago = ?', p[:5])
