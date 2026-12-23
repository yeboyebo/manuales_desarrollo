"""Propone los CSV de equivalencias de un cliente con FacturaPlus y ContaPlus, a partir de lo extraído.

  python3 -m adaptadores.facturaplus_equivalencias <cliente.json>      (desde la carpeta de migrar.py, después de "extraer")

El primer CSV del .json lleva series, impuestos, almacenes, formas de pago...; el segundo, las subcuentas.
No pisa los que ya existan: hay que repasarlos a mano (sobre todo almacen, impuesto y pais) y no se deben perder los cambios.
"""
import csv
import json
import os
import sqlite3
import sys

from adaptadores.util import num, txt

LARGO_SUBCUENTA = 10
IMPUESTOS = {0: 'EXE', 4: 'SRED', 10: 'RED', 21: 'GEN'}         # los de eneboo; los tipos antiguos se crean como IVA16, IVA18...
PAISES = {'ESPA': 'ES', 'PORT': 'PT', 'FRAN': 'FR', 'ALEM': 'DE', 'ITAL': 'IT', 'GBR': 'GB'}
DOCUMENTOS = (('FAC', 'facclit', 'dfecfac', 'nnumfac'), ('ALC', 'albclit', 'dfecalb', 'nnumalb'), ('PEP', 'pedprot', 'dfecped', 'nnumped'),
              ('ALP', 'albprot', 'dfecalb', 'nnumalb'), ('FAP', 'facprot', 'dfecfac', 'nnumfac'))


def subcuenta(cod):
    """4300116 -> 4300000116: los ceros van detrás de la cuenta, que son los 3 primeros dígitos."""
    return cod[:3] + cod[3:].zfill(LARGO_SUBCUENTA - 3)


def propone(fac, con):
    filas, nombres = {}, {}

    def pon(tipo, origen, destino, descripcion='', nota=''):
        if origen:
            filas.setdefault((tipo, origen), (descripcion, destino, nota))
    pon('forma_pago', '-', 'SIN', 'Documentos sin forma de pago')
    recientes = fac[::-1]
    for tipo, tabla, fecha, numero in DOCUMENTOS:
        serie = "'A'" if tipo == 'PEP' else 'trim(cserie)'       # los pedidos de compra no llevan serie
        for bd in fac:
            for s, anio in bd.execute(f'SELECT DISTINCT {serie}, substr({fecha}, 1, 4) FROM {tabla} WHERE {numero} > 0 ORDER BY 2, 1'):
                pon('serie', f'{tipo}:{s}-{anio}', s, f'Serie {s} de {anio}')
    tipos = {num(v) for bd in fac for t in ('facclib', 'facprob') for v, in bd.execute(f'SELECT DISTINCT niva FROM {t}')}
    tipos |= {num(v) for bd in con for v, in bd.execute("SELECT DISTINCT iva FROM diario WHERE substr(subcta, 1, 3) IN ('472', '477')")}
    for t in sorted(tipos | {0.0}):
        pon('impuesto', f'{t:g}', IMPUESTOS.get(t, f'IVA{t:g}'), f'I.V.A. {t:g} %')
    for bd in recientes:
        for tipo, tabla, codigo, nombre in (('almacen', 'almacen', 'ccodalm', 'cnombre'), ('forma_pago', 'fpago', 'ccodpago', 'cdespago'),
                                            ('agente', 'agentes', 'ccodage', 'cnbrage'), ('familia', 'familias', 'ccodfam', 'cnomfam')):
            for c, n in bd.execute(f'SELECT {codigo}, {nombre} FROM {tabla}'):
                pon(tipo, txt(c), txt(c), txt(n))
        for c, n, s in bd.execute('SELECT cctarem, cnomcta, cctacont FROM cta_rem'):
            pon('banco', txt(c), subcuenta(txt(s)) if txt(s) else '', txt(n), '' if txt(s) else 'FALTA la subcuenta')
        for tabla, campo in (('clientes', 'cnaccli'), ('dircli', 'cnaccli'), ('facclit', 'cnaccli'), ('proveedo', 'cnacpro')):
            for p, in bd.execute(f'SELECT DISTINCT {campo} FROM {tabla}'):
                pon('pais', txt(p), PAISES.get(txt(p), ''), '', '' if txt(p) in PAISES else 'SIN IDENTIFICAR: vacío se toma como España')
        for tabla, nombre in (('clientes', 'cnomcli'), ('proveedo', 'cnompro')):
            for c, n in bd.execute(f'SELECT csubcta, {nombre} FROM {tabla}'):
                nombres.setdefault(txt(c), txt(n))
    titulos = {}
    for bd in reversed(con):
        for c, t, tl in bd.execute('SELECT cod, titulo, titulol FROM subcta'):
            titulos.setdefault(txt(c), txt(tl) or txt(t))
        for c, in bd.execute('SELECT DISTINCT subcta FROM diario'):
            titulos.setdefault(txt(c), '')
    titulos = {**nombres, **titulos}
    return ([(t, o, d, x, n) for (t, o), (d, x, n) in sorted(filas.items())],
            [('subcuenta', c, t, subcuenta(c), '') for c, t in sorted(titulos.items()) if c.isdigit()])


def main():
    ruta = os.path.abspath(sys.argv[1])
    cfg, raiz = json.load(open(ruta, encoding='utf-8')), os.path.dirname(ruta)
    abre = lambda n: sqlite3.connect(f"file:{os.path.join(raiz, cfg['salida'], f'bruto_{n}.sqlite')}?mode=ro", uri=True)
    grupos = propone(*([abre(n) for n in sorted(cfg['origenes']) if n.startswith(p)] for p in ('fac_', 'con_')))
    for fichero, filas in zip(cfg['equivalencias'], grupos):
        destino = os.path.join(raiz, fichero)
        if os.path.exists(destino):
            print(f'{fichero}: ya existe, no se toca')
            continue
        with open(destino, 'w', encoding='utf-8', newline='') as f:
            w = csv.writer(f, delimiter=';')
            w.writerow(['tipo', 'origen', 'descripcion', 'destino', 'nota'])
            w.writerows(filas)
        print(f'{fichero}: {len(filas)} equivalencias')


if __name__ == '__main__':
    main()
