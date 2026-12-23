"""Convierte una carpeta de tablas Visual FoxPro (.dbf + .fpt) a una base SQLite.

Uso: python3 migrar.py extraer <config.json>  (o extraer_dbf.py <carpeta_dbf> <salida.sqlite>)

- Una tabla SQLite por cada .dbf, con el nombre del fichero en minúsculas.
- Los registros marcados como borrados en FoxPro se omiten.
- Texto en Windows-1252 (codepage 0x03 de todas las tablas).
"""
import datetime
import os
import sqlite3
import struct
import sys

CODIF = 'cp1252'


def leer_memo(fpt, bloque_tam, bloque, binario):
    if fpt is None or bloque <= 0:
        return None
    fpt.seek(bloque * bloque_tam)
    cab = fpt.read(8)
    if len(cab) < 8:
        return None
    tipo, largo = struct.unpack('>II', cab)
    datos = fpt.read(largo)
    if binario or tipo == 0:   # 0 = imagen / objeto (campos G)
        return datos
    return datos.decode(CODIF, errors='replace')


def convertir_tabla(ruta_dbf, con):
    nombre = os.path.splitext(os.path.basename(ruta_dbf))[0].lower()
    with open(ruta_dbf, 'rb') as f:
        cab = f.read(32)
        nreg, = struct.unpack('<I', cab[4:8])
        hl, rl = struct.unpack('<HH', cab[8:12])
        campos = []
        pos = 1                            # el primer byte es la marca de borrado
        while f.tell() < hl:
            c = f.read(32)
            if not c or c[0] == 0x0D:
                break
            # En los textos de más de 255 caracteres el byte de los decimales es la parte alta de la longitud
            largo = c[16] + 256 * c[17] if c[11:12] == b'C' else c[16]
            campos.append({
                'nombre': c[:11].split(b'\0')[0].decode('latin1'),
                'tipo': chr(c[11]),
                # La posición se calcula: la de la cabecera viene a cero en los ficheros que no ha escrito FoxPro
                'pos': pos,
                'largo': largo,
                'dec': c[17],
                'flags': c[18],
            })
            pos += largo
        if pos != rl:
            raise ValueError(f'los campos ocupan {pos} bytes y el registro {rl}')
        # _NullFlags: campo de sistema con los bits de nulo de los campos que los admiten.
        nullflags = next((c for c in campos if c['tipo'] == '0'), None)
        bit = 0
        for c in campos:
            if c['tipo'] == '0':
                continue
            if c['flags'] & 0x02:          # admite nulos
                c['bit_nulo'] = bit
                bit += 1
            if c['tipo'] in 'VQ':          # longitud variable: un bit más
                c['bit_var'] = bit
                bit += 1
        visibles = [c for c in campos if c['tipo'] != '0']

        ruta_fpt = None
        for ext in ('.fpt', '.FPT', '.Fpt'):
            p = os.path.splitext(ruta_dbf)[0] + ext
            if os.path.exists(p):
                ruta_fpt = p
                break
        fpt = open(ruta_fpt, 'rb') if ruta_fpt else None
        bloque_tam = 64
        if fpt:
            bloque_tam = struct.unpack('>H', fpt.read(8)[6:8])[0] or 64

        tipo_sql = {'C': 'TEXT', 'V': 'TEXT', 'M': 'TEXT', 'N': 'NUMERIC', 'F': 'REAL',
                    'B': 'REAL', 'Y': 'REAL', 'I': 'INTEGER', 'L': 'INTEGER', 'D': 'TEXT',
                    'T': 'TEXT', 'G': 'BLOB', 'Q': 'BLOB', 'W': 'BLOB'}
        columnas = ', '.join(f'"{c["nombre"].lower()}" {tipo_sql.get(c["tipo"], "TEXT")}'
                             for c in visibles)
        con.execute(f'DROP TABLE IF EXISTS "{nombre}"')
        con.execute(f'CREATE TABLE "{nombre}" ({columnas})')

        f.seek(hl)
        filas, borrados = [], 0
        for _ in range(nreg):
            r = f.read(rl)
            if len(r) < rl:
                break
            if r[0:1] == b'*':
                borrados += 1
                continue
            nf = 0
            if nullflags:
                nf = int.from_bytes(r[nullflags['pos']:nullflags['pos'] + nullflags['largo']], 'little')
            fila = []
            for c in visibles:
                b = r[c['pos']:c['pos'] + c['largo']]
                if 'bit_nulo' in c and nf >> c['bit_nulo'] & 1:
                    fila.append(None)
                    continue
                t = c['tipo']
                binario = bool(c['flags'] & 0x04)
                if t == 'C':
                    v = b.decode(CODIF, errors='replace').rstrip()
                elif t in 'VQ':
                    if 'bit_var' in c and nf >> c['bit_var'] & 1:
                        b = b[:b[-1]]
                    v = b if t == 'Q' else b.decode(CODIF, errors='replace').rstrip()
                elif t in 'NF':
                    s = b.decode('ascii', errors='replace').strip()
                    try:
                        v = (float(s) if (c['dec'] or '.' in s) else int(s)) if s and s != '.' else None
                    except ValueError:
                        v = None
                elif t == 'B':
                    v = struct.unpack('<d', b)[0]
                elif t == 'I':
                    v = struct.unpack('<i', b)[0]
                elif t == 'Y':
                    v = struct.unpack('<q', b)[0] / 10000
                elif t == 'L':
                    v = {b'T': 1, b't': 1, b'Y': 1, b'y': 1, b'F': 0, b'f': 0, b'N': 0, b'n': 0}.get(b[:1])
                elif t == 'D':
                    s = b.decode('ascii', errors='replace').strip()
                    v = f'{s[0:4]}-{s[4:6]}-{s[6:8]}' if len(s) == 8 and s.isdigit() else None
                elif t == 'T':
                    dia, ms = struct.unpack('<ii', b)
                    if dia <= 0:
                        v = None
                    else:
                        fecha = datetime.date.fromordinal(dia - 1721425)
                        v = (datetime.datetime.combine(fecha, datetime.time())
                             + datetime.timedelta(milliseconds=ms)).isoformat(sep=' ')
                elif t in 'MGW':
                    bloque = struct.unpack('<i', b)[0] if c['largo'] == 4 else \
                        int(b.decode('ascii', errors='replace').strip() or 0)
                    v = leer_memo(fpt, bloque_tam, bloque, binario or t in 'GW')
                else:
                    v = b.decode(CODIF, errors='replace').rstrip()
                fila.append(v)
            filas.append(fila)
        if fpt:
            fpt.close()

        if visibles and filas:
            marcas = ', '.join('?' * len(visibles))
            con.executemany(f'INSERT INTO "{nombre}" VALUES ({marcas})', filas)
        return nombre, len(filas), borrados


def extraer(carpeta, salida, omitir=()):
    """Devuelve el número de tablas con error."""
    omitir = {o.lower() for o in omitir}
    if os.path.exists(salida):
        os.remove(salida)
    con = sqlite3.connect(salida)
    total = errores = 0
    for fichero in sorted(os.listdir(carpeta), key=str.lower):
        if not fichero.lower().endswith('.dbf') or os.path.splitext(fichero)[0].lower() in omitir:
            continue
        try:
            convertir_tabla(os.path.join(carpeta, fichero), con)
            total += 1
        except Exception as e:
            errores += 1
            print(f'ERROR {fichero}: {e!r}')
    con.commit()
    con.close()
    print(f'-- {total} tablas convertidas, {errores} con error -> {salida}')
    return errores


if __name__ == '__main__':
    sys.exit(1 if extraer(sys.argv[1], sys.argv[2]) else 0)
