"""Migración genérica a eneboo/olula.

  python3 migrar.py extraer  cliente.json             DBF -> SQLite en bruto
  python3 migrar.py adaptar  cliente.json             SQLite en bruto -> tablas comunes, y las valida
  python3 migrar.py cargar   cliente.json  --bd DSN   tablas comunes -> PostgreSQL (--simular para no guardar)
  python3 migrar.py comparar cliente.json  --bd DSN   origen frente a destino

DSN es una cadena de libpq: "dbname=mi_bd" o "dbname=x host=y user=z" (la contraseña, en ~/.pgpass).
"""
import argparse
import csv
import importlib
import json
import os
import sqlite3
import sys
from concurrent.futures import ProcessPoolExecutor


def abre(ruta):
    if not os.path.exists(ruta):
        sys.exit(f'No existe {ruta}: falta ejecutar el paso anterior')
    return sqlite3.connect(f'file:{ruta}?mode=ro', uri=True)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('paso', choices=['extraer', 'adaptar', 'cargar', 'comparar'])
    p.add_argument('config')
    p.add_argument('--bd', help='cadena de conexión')
    p.add_argument('--simular', action='store_true')
    a = p.parse_args()
    if a.paso in ('cargar', 'comparar') and not a.bd:
        p.error('--bd es obligatorio en este paso')
    cfg = json.load(open(a.config, encoding='utf-8'))
    raiz = os.path.dirname(os.path.abspath(a.config))
    salida = os.path.join(raiz, cfg['salida'])
    os.makedirs(salida, exist_ok=True)
    bruto = {n: os.path.join(salida, f'bruto_{n}.sqlite') for n in cfg['origenes']}
    comun = os.path.join(salida, 'comun.sqlite')

    if a.paso == 'extraer':
        from extraer_dbf import extraer
        # Cada carpeta va a su propio fichero: se hacen varias a la vez
        with ProcessPoolExecutor(min(8, os.cpu_count() or 1)) as procesos:
            tareas = [procesos.submit(extraer, os.path.join(raiz, carpeta), bruto[n], cfg.get('omitir', ())) for n, carpeta in cfg['origenes'].items()]
            errores = sum(t.result() for t in tareas)
        sys.exit(1 if errores else 0)

    if a.paso == 'adaptar':
        from validar import validar
        origenes = {n: abre(r) for n, r in bruto.items()}
        if os.path.exists(comun):
            os.remove(comun)
        bd = sqlite3.connect(comun)
        bd.executescript(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'esquema_comun.sql'), encoding='utf-8').read())
        bd.execute('PRAGMA foreign_keys = OFF')   # se comprueban todas juntas al validar
        for f in cfg['equivalencias']:
            with open(os.path.join(raiz, f), encoding='utf-8-sig', newline='') as fich:
                for r in csv.DictReader(fich, delimiter=';'):
                    bd.execute('INSERT INTO equivalencias VALUES (?, ?, ?, ?, ?)', (r['tipo'], r['origen'], r['destino'], r['descripcion'], r['nota']))
        bd.executemany('INSERT INTO lote VALUES (?, ?)', [('adaptador', cfg['adaptador']), ('serie_habitual_clientes', cfg['serie_habitual_clientes']), *((f'origen_{n}', c) for n, c in cfg['origenes'].items())])
        importlib.import_module('adaptadores.' + cfg['adaptador']).Adaptador(origenes, bd, cfg).ejecutar()
        bd.commit()
        print('Validaciones:')
        fallos = validar(bd)
        print('Listo para cargar' if not fallos else f'NO CARGAR: {fallos} errores')
        bd.execute("INSERT INTO lote VALUES ('errores', ?)", (str(fallos),))
        bd.commit()
        sys.exit(1 if fallos else 0)

    if a.paso == 'cargar':
        from cargar import Cargador
        bd = abre(comun)
        errores = bd.execute("SELECT valor FROM lote WHERE clave = 'errores'").fetchone()
        if not errores or errores[0] != '0':
            sys.exit('Las validaciones no pasaron: corrige y vuelve a lanzar "adaptar"')
        Cargador(bd, a.bd, a.simular).ejecutar()

    if a.paso == 'comparar':
        mod = importlib.import_module('adaptadores.' + cfg['adaptador'] + '_comparar')
        sys.exit(1 if mod.comparar({n: abre(r) for n, r in bruto.items()}, abre(comun), a.bd) else 0)


if __name__ == '__main__':
    main()
