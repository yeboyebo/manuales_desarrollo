import collections
import os
import re
import sys

import dbf
import psycopg2
from psycopg2.extras import execute_values

# Carga la contabilidad de una BD de contaplus (ficheros DBASE) en la BD
# postgres de eneboo, sobre la que previamente se ha pasado migrate.py con los
# ficheros de facturaplus.
# Usage: migrate_conta.py ruta_carpeta_EmpNN datos_conexion_postgres [opciones]
# * ruta_carpeta_EmpNN. Carpeta de contaplus del ejercicio a migrar
#   (Copias/copiaConta/CON2012/EMP02 ... Emp32).
# * datos-conexion_postgres. Datos de conexión separado por comas. usuario,
#   password, dbname, hostname, puerto (hostname y puerto opcionales)
# * --ejercicio (-e) AAAA. Fuerza el ejercicio destino. Por defecto se deduce
#   de las fechas del diario y se comprueba contra la tabla EMPRESAS.
# * --plan-desde AAAA. Ejercicio del que se copia el plan contable
#   (grupos, epígrafes y cuentas). Por defecto 2026.
# * --sin-enlaces. No toca facturascli, pagosdevolcli ni clientes/proveedores:
#   solo carga la contabilidad.
# * --solo-enlaces. Al reves: no toca la contabilidad ya cargada y solo rehace
#   los enlaces (facturas, cobros e idsubcuenta) de ese ejercicio, que tiene
#   que estar ya migrado. Sirve para reaplicar una mejora de los enlaces sin
#   recargar los asientos.
# * --no-rehacer. Aborta si el ejercicio ya tiene asientos, en lugar de
#   borrarlos y volver a cargarlos.
# * --sin-enlace-cliente. No intenta enlazar por cliente + importe + fecha los
#   cobros cuyo concepto no cita ninguna factura (TPV, recaudaciones).
# * --dry-run (-n). Ejecuta todo y deshace al final, para probar sin dejar
#   rastro. Ojo: los contadores del resumen sí son los reales.
# * --verbose (-v). Imprime cada sentencia SQL. Va bastante más lento, así que
#   solo para depurar.
# Ejemplo:
# python3 migrate_conta.py Copias/copiaConta/CON2012/Emp32 USER,PASS,DBNAME
#
# Cada ejercicio de contaplus es una carpeta distinta (EMP02, EMP04... Emp32) y
# hay que lanzar la migración una vez por carpeta, de la MAS ANTIGUA A LA MAS
# RECIENTE.
#
# BORRADO: cada ejecución rehace por completo SU ejercicio (plan contable,
# subcuentas, asientos y partidas) y no toca ninguno de los demás: nada se
# duplica al relanzarla. Si no quieres que lo rehaga, usa --no-rehacer (aborta)
# o --solo-enlaces (deja la contabilidad y solo repasa los enlaces).
#
# Contaplus no tiene tabla de cabeceras de asiento: el asiento se obtiene
# agrupando Diario.dbf por ASIEN. Los importes válidos son los de las columnas
# EURODEBE/EUROHABER/BASEEURO; PTADEBE/PTAHABER son el mismo apunte en pesetas
# y solo se conservan como importe en divisa (debeme/haberme con coddivisa PTS).


class MigratorConta:

    _cursor = None
    _conn = None

    # Carpetas de contaplus de ELYPLAST y su ejercicio. Las que no están aquí
    # son de otras empresas (EMPRESA DE PRUEBAS, DATACOM MULTIMEDIA, GESTORA
    # BAR INDIANA) y no deben migrarse. Ver Copias/copiaConta/_INFORME.TXT
    EMPRESAS = {
        "EMP02": "1999", "EMP04": "2000", "EMP05": "2001", "EMP06": "2002",
        "EMP08": "2003", "EMP10": "2004", "EMP12": "2005", "EMP13": "2006",
        "EMP14": "2007", "EMP15": "2008", "EMP16": "2009", "EMP17": "2010",
        "EMP18": "2011", "EMP19": "2012", "EMP20": "2013", "EMP21": "2014",
        "EMP22": "2015", "EMP23": "2016", "EMP24": "2017", "EMP25": "2018",
        "EMP26": "2019", "EMP27": "2020", "EMP28": "2021", "EMP29": "2022",
        "EMP30": "2023", "EMP31": "2024", "EMP32": "2025",
    }
    # Los ejercicios anteriores a 2002 se llevaron en pesetas, y esa divisa la
    # da de alta migrate.py
    PESETAS = "PTS"
    # Cuentas de IVA, que son las que llevan el desglose de la factura
    CUENTA_IVA_REPERCUTIDO = "477"
    CUENTA_IVA_SOPORTADO = "472"
    # Cuentas de clientes y proveedores, para enlazar con los maestros
    CUENTA_CLIENTES = "430"
    CUENTA_PROVEEDORES = "400"
    # Concepto con el que contaplus marca el asiento de apertura, que unos
    # años es "Asiento de Apertura" y otros "ASIENTO APERTURA 1999"
    CONCEPTO_APERTURA = "%asiento%apertura%"
    # En los cobros el número de factura viene dentro del concepto del apunte
    # y es el único enlace con el recibo de eneboo. Se escribe de muchas
    # formas: "ING. FRA A14617", "ING. FRA A-15021", "ING FRA 15021" y
    # "ING. FRA.217/230/235" (un ingreso que salda varias facturas)
    RE_COBRO = re.compile(
        r"ING\.?\s*FRA\.?\s*[-.:/]?\s*([A-Za-z])?[-.:/ ]*(\d[\d/.\- ]*)", re.I)
    RE_NUMERO = re.compile(r"\d+")
    # Asientos que no son movimientos del ejercicio: el de cierre cancela los
    # saldos de clientes contra tesorería y se colaría como si fuera un cobro
    RE_ESPECIAL = re.compile(r"apertura|cierre|regulariza", re.I)
    # Subcuentas de bancos y caja: un cobro va de la subcuenta del cliente a
    # una de estas
    CUENTAS_TESORERIA = ("570", "572")
    # Margen de días para el enlace por cliente, cuando no hay nº de factura
    DIAS_ENLACE_CLIENTE = 15
    # Documento de contaplus: serie + número de factura ("A000014617")
    RE_DOCUMENTO = re.compile(r"^([A-Za-z])0*(\d+)$")
    # Serie que se asume cuando contaplus no la informa (hasta 2004 el campo
    # SERIE viene vacío y todas las facturas de esos años son de la serie A)
    SERIE_POR_DEFECTO = "A"
    # Filas por sentencia en las cargas masivas
    TAMANO_LOTE = 500

    def __init__(self, folder, config_sql, ejercicio=None, plan_desde="2026",
                 sin_enlaces=False, solo_enlaces=False, no_rehacer=False,
                 enlace_por_cliente=True, dry_run=False, verbose=False):
        self.folder = folder.rstrip("/")
        self.config_sql = config_sql
        self.ejercicio_forzado = ejercicio
        self.plan_desde = plan_desde
        self.sin_enlaces = sin_enlaces
        # Rehace solo los enlaces, sin tocar la contabilidad ya cargada
        self.solo_enlaces = solo_enlaces
        # Aborta en vez de rehacer un ejercicio que ya tenga contabilidad
        self.no_rehacer = no_rehacer
        self.enlace_por_cliente = enlace_por_cliente
        self.dry_run = dry_run
        self.verbose = verbose
        self.codejercicio = None
        self.longsubcuenta = 10
        # codsubcuenta de 10 dígitos -> idsubcuenta, para las partidas
        self._subcuentas = {}
        # codcuenta -> datos de co_cuentas del ejercicio
        self._cuentas = {}
        # %iva -> codimpuesto de la tabla impuestos
        self._impuestos = {}
        # numero de asiento -> idasiento
        self._asientos = {}
        # numero de asiento -> (serie, numero de factura) de venta
        self._facturas = {}
        # apuntes de cobro candidatos a enlazar con pagosdevolcli
        self._cobros = []
        # Recuentos para el resumen final
        self._resumen = []
        self._avisos = []

        self.migrate()

    # ------------------------------------------------------------------
    # Conexión y utilidades
    # ------------------------------------------------------------------

    def connection(self):
        if self._conn is None:
            self._conn = psycopg2.connect(**self.config_sql)
        return self._conn

    def cursor(self):
        if self._cursor is None:
            self._cursor = self.connection().cursor()
        return self._cursor

    def commit(self):
        # Un commit por paso: fila a fila iba muy lento. Con --dry-run no se
        # confirma nada y se deshace todo al terminar
        if self.dry_run:
            return
        self.connection().commit()

    def execute(self, sql, params=None):
        if self.verbose:
            print(sql, params if params else "")
        self.cursor().execute(sql, params)
        return self.cursor()

    def execute_values(self, sql, rows):
        if not rows:
            return
        for i in range(0, len(rows), self.TAMANO_LOTE):
            lote = rows[i:i + self.TAMANO_LOTE]
            if self.verbose:
                print(sql, "(%s filas)" % (len(lote)))
            execute_values(self.cursor(), sql, lote)

    def valor(self, sql, params=None, defecto=None):
        self.execute(sql, params)
        row = self.cursor().fetchone()
        if row is None or row[0] is None:
            return defecto
        return row[0]

    def anota(self, titulo, valor):
        self._resumen.append((titulo, valor))

    def avisa(self, texto):
        self._avisos.append(texto)

    def ceros_izquierda(self, length, number):
        number = str(number)
        while len(number) < length:
            number = "0" + number
        return number

    def normaliza_codsubcuenta(self, codigo, estricto=True):
        """Pasa el código de contaplus (7 dígitos) al de eneboo (longsubcuenta,
        10 dígitos en esta empresa). Los ceros se meten DETRAS del código de
        cuenta, que son los 3 primeros dígitos: 4300116 -> 4300000116,
        7000001 -> 7000000001. No vale buscar el primer "0" del código, porque
        en cuentas tipo 102 o 407 los ceros se colarían dentro de la cuenta."""
        codigo = self.texto(codigo)
        if not codigo:
            return None
        if not codigo.isdigit() or len(codigo) > self.longsubcuenta:
            # En las contrapartidas contaplus escribe a veces un texto
            # ("REGULARIZACI") en lugar de una subcuenta
            if estricto:
                raise Exception("Subcuenta no válida: %s" % (codigo))
            return None
        return codigo[:3] + "0" * (self.longsubcuenta - len(codigo)) + codigo[3:]

    def texto(self, value):
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("cp1252", "replace")
        # Algún fichero antiguo trae bytes nulos y postgres no los admite
        return str(value).replace("\x00", "").strip()

    def recorta(self, value, longitud):
        value = self.texto(value)
        if not value:
            return None
        return value[:longitud]

    def campo(self, record, nombre, defecto=None):
        # Los ficheros de los ejercicios antiguos no siempre traen todos los
        # campos que tiene el formato de contaplus 2012
        try:
            value = record[nombre]
        except Exception:
            return defecto
        return defecto if value is None else value

    def numero(self, record, nombre):
        value = self.campo(record, nombre, 0)
        try:
            return round(float(value), 2)
        except (TypeError, ValueError):
            return 0.0

    # ------------------------------------------------------------------
    # Lectura de los ficheros de contaplus
    # ------------------------------------------------------------------

    def ruta_dbf(self, fichero):
        # Cada carpeta de contaplus escribe los nombres a su manera
        # ("SubCta.dbf", "Subcta.dbf", "DatAsi.dbf", "Datasi.dbf")
        if not hasattr(self, "_ficheros"):
            self._ficheros = {nombre.lower(): nombre
                              for nombre in os.listdir(self.folder)}
        nombre = self._ficheros.get(fichero.lower())
        return os.path.join(self.folder, nombre) if nombre else None

    def lee_dbf(self, fichero, extrae):
        # Los datos se extraen con la tabla abierta: al cerrarla los registros
        # dejan de ser accesibles. Ademas del diario solo interesan 17 de los
        # 85 campos, asi que se quedan en memoria como dicts pequeños
        ruta = self.ruta_dbf(fichero)
        if not ruta:
            raise Exception("No existe el fichero %s en %s"
                            % (fichero, self.folder))
        table = dbf.Table(ruta, codepage="cp1252")
        # Es una copia de seguridad: no hay que tocarla
        table.open(mode=dbf.READ_ONLY)
        datos = []
        for record in table:
            # Los dbf conservan los registros borrados marcados
            if dbf.is_deleted(record):
                continue
            datos.append(extrae(record))
        table.close()
        return datos

    def abre_origen(self):
        print("Leyendo", self.folder)
        self.diario = self.lee_diario()
        self.subctas = self.lee_subcuentas()
        self.comentarios = self.lee_comentarios()
        print("   %s apuntes, %s subcuentas" % (len(self.diario),
                                                len(self.subctas)))

    def lee_diario(self):
        def extrae(record):
            return {
                "asiento": int(self.numero(record, "ASIEN")),
                "fecha": self.campo(record, "FECHA"),
                "subcuenta": self.texto(self.campo(record, "SUBCTA")),
                "contrapartida": self.texto(self.campo(record, "CONTRA")),
                "concepto": self.texto(self.campo(record, "CONCEPTO")),
                "documento": self.texto(self.campo(record, "DOCUMENTO")),
                "debe": self.numero(record, "EURODEBE"),
                "haber": self.numero(record, "EUROHABER"),
                "debepta": self.numero(record, "PTADEBE"),
                "haberpta": self.numero(record, "PTAHABER"),
                "moneda": self.texto(self.campo(record, "MONEDAUSO")),
                "base": self.numero(record, "BASEEURO"),
                "iva": self.numero(record, "IVA"),
                "recargo": self.numero(record, "RECEQUIV"),
                "factura": int(self.numero(record, "FACTURA")),
                "serie": self.texto(self.campo(record, "SERIE")),
                "cifnif": self.texto(self.campo(record, "TERNIF")),
            }
        return self.lee_dbf("Diario.dbf", extrae)

    def lee_subcuentas(self):
        def extrae(record):
            return {
                "codigo": self.texto(self.campo(record, "COD")),
                "descripcion": (self.texto(self.campo(record, "TITULOL"))
                                or self.texto(self.campo(record, "TITULO"))),
                "iva": self.numero(record, "TPC"),
                "recargo": self.numero(record, "RECEQUIV"),
            }
        return self.lee_dbf("SubCta.dbf", extrae)

    def lee_comentarios(self):
        # Los conceptos largos de asiento van en DatAsi.dbf, una línea por fila
        comentarios = collections.defaultdict(list)
        if not self.ruta_dbf("DatAsi.dbf"):
            return comentarios

        def extrae(record):
            return (int(self.numero(record, "ASIEN")),
                    self.texto(self.campo(record, "CCOMENT")))
        for asiento, texto in self.lee_dbf("DatAsi.dbf", extrae):
            if texto:
                comentarios[asiento].append(texto)
        return comentarios

    # ------------------------------------------------------------------
    # Ejercicio destino
    # ------------------------------------------------------------------

    def resuelve_ejercicio(self):
        carpeta = os.path.basename(self.folder).upper()
        esperado = self.EMPRESAS.get(carpeta)
        if esperado is None and not self.ejercicio_forzado:
            raise Exception(
                "La carpeta %s no es de ELYPLAST (o no está en EMPRESAS)."
                " Si aún así quieres migrarla, usa --ejercicio AAAA"
                % (carpeta))

        anios = collections.Counter(a["fecha"].year for a in self.diario
                                    if a["fecha"])
        if not anios:
            raise Exception("El diario no tiene ninguna fecha")
        deducido = str(anios.most_common(1)[0][0])
        if esperado and deducido != esperado:
            raise Exception(
                "La carpeta %s debería ser del ejercicio %s pero sus apuntes"
                " son de %s" % (carpeta, esperado, deducido))

        self.codejercicio = self.ejercicio_forzado or deducido
        if self.codejercicio == self.plan_desde:
            raise Exception(
                "El ejercicio %s es el que se usa como plan contable de"
                " referencia (--plan-desde): migrarlo lo borraría"
                % (self.codejercicio))

        row = self.execute(
            "SELECT longsubcuenta, estado FROM ejercicios"
            " WHERE codejercicio = %s", (self.codejercicio,)).fetchone()
        if row is None:
            raise Exception("El ejercicio %s no existe en eneboo"
                            % (self.codejercicio))
        self.longsubcuenta = row[0]
        if row[1] != "ABIERTO":
            self.avisa("El ejercicio %s está %s" % (self.codejercicio, row[1]))

        asientos = self.valor("SELECT count(*) FROM co_asientos"
                              " WHERE codejercicio = %s",
                              (self.codejercicio,), 0)
        if asientos and self.no_rehacer and not self.solo_enlaces:
            raise Exception(
                "El ejercicio %s ya tiene %s asientos migrados. Quita"
                " --no-rehacer para volver a cargarlo, o usa --solo-enlaces"
                " para rehacer solo los enlaces" % (self.codejercicio, asientos))

        # Todos los apuntes tienen que caer dentro del ejercicio: un asiento
        # fuera de rango no lo admite ni la propia aplicación
        fuera = [a for a in self.diario
                 if not a["fecha"] or str(a["fecha"].year) != self.codejercicio]
        if fuera:
            raise Exception(
                "%s apuntes con fecha fuera del ejercicio %s (el primero, el"
                " asiento %s del %s)" % (len(fuera), self.codejercicio,
                                         fuera[0]["asiento"], fuera[0]["fecha"]))

    # ------------------------------------------------------------------
    # 1. Limpieza del ejercicio (idempotencia)
    # ------------------------------------------------------------------

    def limpia_ejercicio(self):
        # Solo se limpia el ejercicio que se está migrando: el resto de la
        # contabilidad no se toca nunca
        print("LIMPIANDO EJERCICIO", self.codejercicio)
        ej = (self.codejercicio,)
        asientos_ej = ("SELECT idasiento FROM co_asientos"
                       " WHERE codejercicio = %s")
        subcuentas_ej = ("SELECT idsubcuenta FROM co_subcuentas"
                         " WHERE codejercicio = %s")

        self.execute("UPDATE facturascli SET idasiento = NULL"
                     " WHERE idasiento IN (" + asientos_ej + ")", ej)
        self.execute("UPDATE facturasprov SET idasiento = NULL"
                     " WHERE idasiento IN (" + asientos_ej + ")", ej)
        self.execute("UPDATE pagosdevolcli SET idasiento = NULL"
                     " WHERE idasiento IN (" + asientos_ej + ")", ej)
        if self.solo_enlaces:
            # Los enlaces ya están sueltos: la contabilidad se queda como está
            self.commit()
            return
        self.execute("UPDATE ejercicios SET idasientoapertura = NULL,"
                     " idasientopyg = NULL, idasientocierre = NULL"
                     " WHERE codejercicio = %s", ej)
        self.execute("UPDATE clientes SET idsubcuenta = NULL"
                     " WHERE idsubcuenta IN (" + subcuentas_ej + ")", ej)
        self.execute("UPDATE proveedores SET idsubcuenta = NULL"
                     " WHERE idsubcuenta IN (" + subcuentas_ej + ")", ej)

        self.execute("DELETE FROM co_partidas"
                     " WHERE idasiento IN (" + asientos_ej + ")", ej)
        for tabla in ["co_asientos", "co_subcuentascli", "co_subcuentasprov",
                      "co_subcuentas", "co_cuentas", "co_epigrafes",
                      "co_gruposepigrafes", "co_secuencias"]:
            self.execute("DELETE FROM %s WHERE codejercicio = %%s" % (tabla), ej)
        self.commit()

    # ------------------------------------------------------------------
    # 2. Plan general contable del ejercicio
    # ------------------------------------------------------------------

    def copia_plan_contable(self):
        print("PLAN CONTABLE (copiado de %s)" % (self.plan_desde))
        cuentas = self.valor("SELECT count(*) FROM co_cuentas"
                             " WHERE codejercicio = %s", (self.plan_desde,), 0)
        if not cuentas:
            raise Exception(
                "El ejercicio %s no tiene plan contable que copiar"
                % (self.plan_desde))

        params = (self.codejercicio, self.plan_desde)
        self.execute(
            "INSERT INTO co_gruposepigrafes (codejercicio, codgrupo,"
            " descripcion)"
            " SELECT %s, codgrupo, descripcion FROM co_gruposepigrafes"
            " WHERE codejercicio = %s", params)
        self.execute(
            "INSERT INTO co_epigrafes (codejercicio, codepigrafe, descripcion,"
            " idgrupo)"
            " SELECT %s, o.codepigrafe, o.descripcion, n.idgrupo"
            " FROM co_epigrafes o"
            " LEFT JOIN co_gruposepigrafes og ON og.idgrupo = o.idgrupo"
            " LEFT JOIN co_gruposepigrafes n ON n.codgrupo = og.codgrupo"
            "  AND n.codejercicio = %s"
            " WHERE o.codejercicio = %s", (self.codejercicio, self.codejercicio,
                                           self.plan_desde))
        # La jerarquía de epígrafes se repunta por código, ya con los ids nuevos
        self.execute(
            "UPDATE co_epigrafes d SET idpadre = np.idepigrafe"
            " FROM co_epigrafes o"
            " JOIN co_epigrafes op ON op.idepigrafe = o.idpadre"
            " JOIN co_epigrafes np ON np.codepigrafe = op.codepigrafe"
            "  AND np.codejercicio = %s"
            " WHERE d.codejercicio = %s AND o.codejercicio = %s"
            "  AND o.codepigrafe = d.codepigrafe AND o.idpadre IS NOT NULL",
            (self.codejercicio, self.codejercicio, self.plan_desde))
        self.execute(
            "INSERT INTO co_cuentas (codejercicio, codcuenta, descripcion,"
            " codepigrafe, idepigrafe, codbalance, idcuentaesp)"
            " SELECT %s, c.codcuenta, c.descripcion, c.codepigrafe,"
            " n.idepigrafe, c.codbalance, c.idcuentaesp"
            " FROM co_cuentas c"
            " LEFT JOIN co_epigrafes o ON o.idepigrafe = c.idepigrafe"
            " LEFT JOIN co_epigrafes n ON n.codepigrafe = o.codepigrafe"
            "  AND n.codejercicio = %s"
            " WHERE c.codejercicio = %s", (self.codejercicio,
                                           self.codejercicio, self.plan_desde))
        self.commit()
        self.anota("cuentas", self.valor(
            "SELECT count(*) FROM co_cuentas WHERE codejercicio = %s",
            (self.codejercicio,), 0))
        self.carga_cuentas()

    def carga_cuentas(self):
        self._cuentas = {}
        self.execute("SELECT codcuenta, idcuenta, idcuentaesp, idepigrafe"
                     " FROM co_cuentas WHERE codejercicio = %s",
                     (self.codejercicio,))
        for codcuenta, idcuenta, idcuentaesp, idepigrafe in self.cursor():
            self._cuentas[codcuenta] = {
                "idcuenta": idcuenta,
                "idcuentaesp": idcuentaesp,
                "idepigrafe": idepigrafe,
            }

    def cuenta_de_subcuenta(self, codsubcuenta, descripcion):
        """Cuenta de la que cuelga la subcuenta: el prefijo más largo que
        exista en el plan, como hace eneboo (las subcuentas de cliente cuelgan
        de 4300 y las de proveedor de 4000)."""
        for longitud in (5, 4, 3):
            cuenta = self._cuentas.get(codsubcuenta[:longitud])
            if cuenta:
                return codsubcuenta[:longitud], cuenta
        return self.crea_cuenta(codsubcuenta[:3], descripcion)

    def crea_cuenta(self, codcuenta, descripcion):
        # Contaplus puede tener cuentas que no estén en el PGC 2008 de eneboo,
        # sobre todo en los ejercicios antiguos, que se llevaron con el de 1990
        idepigrafe = self.valor(
            "SELECT idepigrafe FROM co_epigrafes"
            " WHERE codejercicio = %s AND codepigrafe = %s",
            (self.codejercicio, codcuenta[:2]))
        if idepigrafe is None:
            idepigrafe = self.crea_epigrafe(codcuenta[:2], descripcion)
        idcuenta = self.execute(
            "INSERT INTO co_cuentas (codejercicio, codcuenta, descripcion,"
            " codepigrafe, idepigrafe) VALUES (%s, %s, %s, %s, %s)"
            " RETURNING idcuenta",
            (self.codejercicio, codcuenta, descripcion, codcuenta[:2],
             idepigrafe)).fetchone()[0]
        self.avisa("Cuenta %s (%s) creada: no está en el plan de %s"
                   % (codcuenta, descripcion, self.plan_desde))
        self._cuentas[codcuenta] = {"idcuenta": idcuenta, "idcuentaesp": None,
                                    "idepigrafe": idepigrafe}
        return codcuenta, self._cuentas[codcuenta]

    def crea_epigrafe(self, codepigrafe, descripcion):
        idgrupo = self.valor(
            "SELECT idgrupo FROM co_gruposepigrafes"
            " WHERE codejercicio = %s AND codgrupo = %s",
            (self.codejercicio, codepigrafe[:1]))
        if idgrupo is None:
            raise Exception("No hay grupo %s para crear el epígrafe %s"
                            % (codepigrafe[:1], codepigrafe))
        self.avisa("Epígrafe %s creado: no está en el plan de %s"
                   % (codepigrafe, self.plan_desde))
        return self.execute(
            "INSERT INTO co_epigrafes (codejercicio, codepigrafe, descripcion,"
            " idgrupo) VALUES (%s, %s, %s, %s) RETURNING idepigrafe",
            (self.codejercicio, codepigrafe,
             self.recorta(descripcion, 255), idgrupo)).fetchone()[0]

    # ------------------------------------------------------------------
    # 3. Subcuentas
    # ------------------------------------------------------------------

    def migra_subcuentas(self):
        print("SUBCUENTAS")
        subcuentas = {}
        for subcta in self.subctas:
            codigo = self.normaliza_codsubcuenta(subcta["codigo"])
            if not codigo:
                continue
            subcuentas[codigo] = {
                "descripcion": subcta["descripcion"],
                "iva": subcta["iva"],
                "recargo": subcta["recargo"],
            }
        # En algún ejercicio hay apuntes contra subcuentas que ya no están en
        # el maestro: si no se crean, las partidas se quedarían colgadas
        huerfanas = 0
        for apunte in self.diario:
            for campo in ("subcuenta", "contrapartida"):
                codigo = self.normaliza_codsubcuenta(
                    apunte[campo], estricto=(campo == "subcuenta"))
                if codigo and codigo not in subcuentas:
                    subcuentas[codigo] = {"descripcion": None, "iva": 0,
                                          "recargo": 0}
                    huerfanas += 1
        if huerfanas:
            self.avisa("%s subcuentas creadas por aparecer en el diario y no"
                       " en SubCta.dbf" % (huerfanas))

        filas = []
        for codigo in sorted(subcuentas):
            datos = subcuentas[codigo]
            descripcion = datos["descripcion"]
            codcuenta, cuenta = self.cuenta_de_subcuenta(codigo, descripcion)
            filas.append((codigo, self.codejercicio, codcuenta,
                          cuenta["idcuenta"], cuenta["idcuentaesp"],
                          self.recorta(descripcion, 255), datos["iva"],
                          datos["recargo"], 0, 0, 0, "EUR"))

        self.execute_values(
            "INSERT INTO co_subcuentas (codsubcuenta, codejercicio, codcuenta,"
            " idcuenta, idcuentaesp, descripcion, iva, recargo, debe, haber,"
            " saldo, coddivisa) VALUES %s", filas)
        self.commit()

        self._subcuentas = {}
        self.execute("SELECT codsubcuenta, idsubcuenta FROM co_subcuentas"
                     " WHERE codejercicio = %s", (self.codejercicio,))
        for codsubcuenta, idsubcuenta in self.cursor():
            self._subcuentas[codsubcuenta] = idsubcuenta
        self.anota("subcuentas", len(self._subcuentas))
        print("   %s subcuentas" % (len(self._subcuentas)))

    def migra_subcuentas_cliprov(self):
        print("SUBCUENTAS DE CLIENTES Y PROVEEDORES")
        self.execute(
            "INSERT INTO co_subcuentascli (codejercicio, codcliente,"
            " codsubcuenta, idsubcuenta)"
            " SELECT s.codejercicio, c.codcliente, s.codsubcuenta,"
            " s.idsubcuenta FROM co_subcuentas s"
            " JOIN clientes c ON c.codsubcuenta = s.codsubcuenta"
            " WHERE s.codejercicio = %s", (self.codejercicio,))
        clientes = self.cursor().rowcount
        self.execute(
            "INSERT INTO co_subcuentasprov (codejercicio, codproveedor,"
            " codsubcuenta, idsubcuenta)"
            " SELECT s.codejercicio, p.codproveedor, s.codsubcuenta,"
            " s.idsubcuenta FROM co_subcuentas s"
            " JOIN proveedores p ON p.codsubcuenta = s.codsubcuenta"
            " WHERE s.codejercicio = %s", (self.codejercicio,))
        proveedores = self.cursor().rowcount
        self.commit()

        # Las subcuentas de cliente/proveedor sin titular en eneboo son bajas
        # antiguas: se quedan solo en la contabilidad
        sin_titular = self.valor(
            "SELECT count(*) FROM co_subcuentas s WHERE s.codejercicio = %s"
            " AND (s.codcuenta LIKE %s OR s.codcuenta LIKE %s)"
            " AND NOT EXISTS (SELECT 1 FROM co_subcuentascli c"
            "  WHERE c.idsubcuenta = s.idsubcuenta)"
            " AND NOT EXISTS (SELECT 1 FROM co_subcuentasprov p"
            "  WHERE p.idsubcuenta = s.idsubcuenta)",
            (self.codejercicio, self.CUENTA_CLIENTES + "%",
             self.CUENTA_PROVEEDORES + "%"), 0)
        self.anota("subcuentas de cliente", clientes)
        self.anota("subcuentas de proveedor", proveedores)
        self.anota("subcuentas 430/400 sin titular en eneboo", sin_titular)
        print("   %s de cliente, %s de proveedor, %s sin titular"
              % (clientes, proveedores, sin_titular))

    # ------------------------------------------------------------------
    # 4. Asientos y partidas
    # ------------------------------------------------------------------

    def carga_impuestos(self):
        self._impuestos = {}
        self._sin_impuesto = collections.Counter()
        self.execute("SELECT codimpuesto, iva FROM impuestos")
        for codimpuesto, iva in self.cursor():
            self._impuestos[round(float(iva), 2)] = codimpuesto

    def migra_asientos(self):
        print("ASIENTOS Y PARTIDAS")
        self.carga_impuestos()
        apuntes = collections.defaultdict(list)
        for apunte in self.diario:
            apuntes[apunte["asiento"]].append(apunte)

        filas = []
        for numero in sorted(apuntes):
            lineas = apuntes[numero]
            # Aunque no se vuelva a cargar, hay que recorrerlos: de aquí salen
            # las facturas y los cobros que después se enlazan
            filas.append(self.datos_asiento(numero, lineas))
        if not self.solo_enlaces:
            self.execute_values(
                "INSERT INTO co_asientos (numero, fecha, codejercicio,"
                " concepto, documento, tipodocumento, importe, editable)"
                " VALUES %s", filas)
            self.commit()

        self._asientos = {}
        self.execute("SELECT numero, idasiento FROM co_asientos"
                     " WHERE codejercicio = %s", (self.codejercicio,))
        for numero, idasiento in self.cursor():
            self._asientos[numero] = idasiento

        if self.solo_enlaces:
            faltan = [numero for numero in apuntes
                      if numero not in self._asientos]
            if faltan:
                raise Exception(
                    "Con --solo-enlaces el ejercicio %s tiene que estar ya"
                    " migrado, y le faltan %s asientos (el primero, el %s)"
                    % (self.codejercicio, len(faltan), min(faltan)))
            self.anota("asientos", len(self._asientos))
            print("   %s asientos ya cargados" % (len(self._asientos)))
            return

        filas = []
        for numero in sorted(apuntes):
            idasiento = self._asientos[numero]
            for apunte in apuntes[numero]:
                filas.append(self.datos_partida(idasiento, apunte))
        self.execute_values(
            "INSERT INTO co_partidas (idasiento, codsubcuenta, idsubcuenta,"
            " concepto, debe, haber, saldo, subsaldo, debeme, haberme,"
            " coddivisa, tasaconv, baseimponible, iva, recargo, codimpuesto,"
            " codserie, factura, cifnif, documento, tipodocumento,"
            " codcontrapartida, idcontrapartida) VALUES %s", filas)
        self.commit()
        for iva, veces in sorted(self._sin_impuesto.items()):
            self.avisa("%s partidas al %s%% de I.V.A.: ese tipo no está en la"
                       " tabla de impuestos" % (veces, iva))
        self.anota("asientos", len(self._asientos))
        self.anota("partidas", len(filas))
        print("   %s asientos, %s partidas" % (len(self._asientos), len(filas)))

    def datos_asiento(self, numero, lineas):
        concepto = None
        for apunte in lineas:
            if apunte["concepto"]:
                concepto = apunte["concepto"]
                break
        comentario = self.comentarios.get(numero)
        if comentario:
            concepto = " ".join(comentario)
        importe = round(sum(apunte["debe"] for apunte in lineas), 2)
        documento = None
        tipodocumento = None
        for apunte in lineas:
            tipo = self.tipo_documento(apunte)
            if tipo:
                documento = apunte["documento"] or None
                tipodocumento = tipo
                if tipo == "Factura de cliente":
                    self._facturas[numero] = self.serie_numero(apunte)
                break
        self.recoge_cobros(numero, lineas, concepto)
        return (numero, lineas[0]["fecha"], self.codejercicio,
                self.recorta(concepto, 255), self.recorta(documento, 30),
                tipodocumento, importe, True)

    def recoge_cobros(self, numero, lineas, concepto):
        """Apunta los cobros de cliente del asiento para enlazarlos luego con
        los pagos ya migrados. Un cobro es un apunte al haber de una subcuenta
        de cliente en un asiento que mueve bancos o caja."""
        if self.RE_ESPECIAL.search(concepto or ""):
            return
        if not any(apunte["subcuenta"]
                   and apunte["subcuenta"].startswith(self.CUENTAS_TESORERIA)
                   for apunte in lineas):
            return
        for apunte in lineas:
            if not (apunte["haber"] and apunte["subcuenta"]
                    and apunte["subcuenta"].startswith(self.CUENTA_CLIENTES)):
                continue
            if self.RE_ESPECIAL.search(apunte["concepto"] or ""):
                continue
            self._cobros.append({
                "asiento": numero,
                "subcuenta": self.normaliza_codsubcuenta(apunte["subcuenta"]),
                "facturas": self.facturas_del_concepto(apunte["concepto"]),
                "importe": apunte["haber"],
                "fecha": lineas[0]["fecha"],
            })

    def facturas_del_concepto(self, concepto):
        """Facturas a las que se refiere el concepto de un cobro. Puede citar
        varias ("ING. FRA.217/230/235"), y la serie es común a todas."""
        cobro = self.RE_COBRO.search(concepto or "")
        if not cobro:
            return []
        serie = (cobro.group(1) or self.SERIE_POR_DEFECTO).upper()
        return [(serie, int(numero))
                for numero in self.RE_NUMERO.findall(cobro.group(2))
                if int(numero)]

    def serie_numero(self, apunte):
        """Serie y número de factura del apunte. El documento ('B000001062')
        manda sobre el campo SERIE porque en las facturas exentas contaplus
        guarda su propia serie ('E') y en eneboo son de la serie B."""
        documento = self.RE_DOCUMENTO.match(apunte["documento"] or "")
        if documento:
            return documento.group(1).upper(), int(documento.group(2))
        if apunte["factura"]:
            return ((apunte["serie"] or self.SERIE_POR_DEFECTO).upper(),
                    apunte["factura"])
        return None, None

    def tipo_documento(self, apunte):
        # El desglose de la factura va en la partida de IVA, igual que en los
        # asientos que genera la propia aplicación
        if not apunte["subcuenta"] or not self.serie_numero(apunte)[1]:
            return None
        if apunte["subcuenta"].startswith(self.CUENTA_IVA_REPERCUTIDO):
            return "Factura de cliente"
        if apunte["subcuenta"].startswith(self.CUENTA_IVA_SOPORTADO):
            return "Factura de proveedor"
        return None

    def datos_partida(self, idasiento, apunte):
        codsubcuenta = self.normaliza_codsubcuenta(apunte["subcuenta"])
        codcontrapartida = self.normaliza_codsubcuenta(apunte["contrapartida"],
                                                       estricto=False)
        tipodocumento = self.tipo_documento(apunte)
        # Los ejercicios en pesetas traen el apunte en las dos monedas: el
        # importe contable es el euro y la peseta se guarda como divisa
        if apunte["moneda"] == "1":
            coddivisa = self.PESETAS
            tasaconv = self.tasa_divisa(self.PESETAS)
            debeme = apunte["debepta"]
            haberme = apunte["haberpta"]
        else:
            coddivisa = "EUR"
            tasaconv = 1
            debeme = 0
            haberme = 0

        serie, factura = self.serie_numero(apunte)
        es_iva = bool(apunte["factura"] or apunte["base"])
        return (
            idasiento, codsubcuenta, self._subcuentas.get(codsubcuenta),
            self.recorta(apunte["concepto"], 255),
            apunte["debe"], apunte["haber"], 0, 0, debeme, haberme,
            coddivisa, tasaconv,
            apunte["base"] if es_iva else 0,
            apunte["iva"] if es_iva else 0,
            apunte["recargo"] if es_iva else 0,
            self.impuesto_de_iva(apunte) if es_iva else None,
            self.recorta(serie, 2) if es_iva else None,
            factura if es_iva else None,
            self.recorta(apunte["cifnif"], 20) if es_iva else None,
            self.recorta(apunte["documento"], 30) if es_iva else None,
            tipodocumento,
            codcontrapartida, self._subcuentas.get(codcontrapartida),
        )

    def tasa_divisa(self, coddivisa):
        if not hasattr(self, "_tasas"):
            self._tasas = {}
        if coddivisa not in self._tasas:
            tasa = self.valor("SELECT tasaconv FROM divisas WHERE coddivisa = %s",
                              (coddivisa,))
            if tasa is None:
                raise Exception("La divisa %s no está dada de alta" % (coddivisa))
            self._tasas[coddivisa] = tasa
        return self._tasas[coddivisa]

    def impuesto_de_iva(self, apunte):
        iva = round(float(apunte["iva"]), 2)
        codimpuesto = self._impuestos.get(iva)
        if codimpuesto is None and iva:
            # Los tipos históricos (16, 18, 7...) no están en la tabla de
            # impuestos de eneboo: el porcentaje sí queda en la partida
            self._sin_impuesto[iva] += 1
        return codimpuesto

    # ------------------------------------------------------------------
    # 5. Saldos, numeración y asientos especiales
    # ------------------------------------------------------------------

    def actualiza_saldos(self):
        print("SALDOS DE SUBCUENTAS")
        self.execute(
            "UPDATE co_subcuentas s SET debe = t.debe, haber = t.haber,"
            " saldo = t.debe - t.haber FROM ("
            "  SELECT p.idsubcuenta,"
            "   ROUND(SUM(p.debe)::numeric, 2)::float8 AS debe,"
            "   ROUND(SUM(p.haber)::numeric, 2)::float8 AS haber"
            "  FROM co_partidas p JOIN co_asientos a ON a.idasiento ="
            "   p.idasiento WHERE a.codejercicio = %s GROUP BY p.idsubcuenta"
            " ) t WHERE s.idsubcuenta = t.idsubcuenta", (self.codejercicio,))
        self.commit()

    def actualiza_secuencias(self):
        # Sin esta fila eneboo volvería a numerar los asientos desde 1. Guarda
        # el siguiente número libre, como oficial_siguienteNumero de flcontppal
        siguiente = (max(self._asientos) if self._asientos else 0) + 1
        self.execute(
            "INSERT INTO co_secuencias (codejercicio, nombre, valorout)"
            " VALUES (%s, %s, %s)", (self.codejercicio, "nasiento", siguiente))
        self.commit()
        self.anota("siguiente nº de asiento", siguiente)

    def marca_asientos_especiales(self):
        self.execute(
            "SELECT idasiento, numero FROM co_asientos WHERE codejercicio = %s"
            " AND lower(concepto) LIKE %s ORDER BY numero LIMIT 1",
            (self.codejercicio, self.CONCEPTO_APERTURA))
        apertura = self.cursor().fetchone()
        if apertura:
            self.execute("UPDATE ejercicios SET idasientoapertura = %s"
                         " WHERE codejercicio = %s",
                         (apertura[0], self.codejercicio))
            self.commit()
        self.anota("nº del asiento de apertura",
                   apertura[1] if apertura else "no encontrado")

    # ------------------------------------------------------------------
    # 6. Enlace con los documentos ya migrados
    # ------------------------------------------------------------------

    def codigo_documento(self, serie, numero):
        return (self.ceros_izquierda(4, self.codejercicio)
                + self.ceros_izquierda(2, serie)
                + self.ceros_izquierda(6, numero))

    def enlaza_facturas(self):
        print("ENLACE CON LAS FACTURAS DE CLIENTE")
        enlazadas = 0
        sin_factura = []
        for numero, (serie, factura) in sorted(self._facturas.items()):
            idasiento = self._asientos[numero]
            codigo = self.codigo_documento(serie, factura)
            self.execute("UPDATE facturascli SET idasiento = %s"
                         " WHERE codigo = %s AND idasiento IS NULL",
                         (idasiento, codigo))
            if self.cursor().rowcount:
                enlazadas += 1
                # El documento del asiento pasa a ser el código de eneboo, y el
                # asiento deja de ser editable, como los que genera la aplicación
                self.execute("UPDATE co_asientos SET documento = %s,"
                             " editable = false WHERE idasiento = %s",
                             (codigo, idasiento))
                self.execute("UPDATE co_partidas SET documento = %s"
                             " WHERE idasiento = %s AND documento IS NOT NULL",
                             (codigo, idasiento))
            else:
                sin_factura.append((numero, codigo))
        self.commit()

        pendientes = self.valor(
            "SELECT count(*) FROM facturascli WHERE codejercicio = %s"
            " AND idasiento IS NULL", (self.codejercicio,), 0)
        self.anota("facturas enlazadas", enlazadas)
        self.anota("facturas del ejercicio sin asiento", pendientes)
        self.anota("asientos de venta sin factura en eneboo", len(sin_factura))
        for numero, codigo in sin_factura[:10]:
            self.avisa("Asiento %s: no hay factura %s en eneboo"
                       % (numero, codigo))
        print("   %s enlazadas, %s facturas sin asiento" % (enlazadas,
                                                            pendientes))

    def carga_cobros_pendientes(self):
        """Pagos de eneboo todavía sin asiento, indexados por factura y por
        cliente. Los que ya enlazó otro ejercicio no salen, así que no hay
        forma de robárselos."""
        self._usados = set()
        self._pagos_factura = collections.defaultdict(list)
        self._pagos_cliente = collections.defaultdict(list)
        self.execute(
            "SELECT p.idpagodevol, r.idfactura, r.codcliente, r.importeeuros,"
            " p.fecha FROM pagosdevolcli p"
            " JOIN reciboscli r ON r.idrecibo = p.idrecibo"
            " WHERE p.idasiento IS NULL")
        for idpagodevol, idfactura, codcliente, importe, fecha in self.cursor():
            pago = {"id": idpagodevol, "importe": float(importe or 0),
                    "fecha": fecha}
            self._pagos_factura[idfactura].append(pago)
            self._pagos_cliente[codcliente].append(pago)

        # Las facturas se buscan en todos los ejercicios: un cobro de enero
        # suele ser de una factura del año anterior
        self._facturas_eneboo = {}
        self.execute("SELECT codserie, numero, idfactura, codcliente"
                     " FROM facturascli")
        for codserie, numero, idfactura, codcliente in self.cursor():
            if not str(numero).isdigit():
                continue
            self._facturas_eneboo[(codserie, int(numero))] = (idfactura,
                                                              codcliente)

        # Titular de cada subcuenta, para no enlazar el cobro de un cliente
        # con la factura de otro
        self._clientes = {}
        self.execute("SELECT codsubcuenta, codcliente FROM co_subcuentascli"
                     " WHERE codejercicio = %s", (self.codejercicio,))
        for codsubcuenta, codcliente in self.cursor():
            self._clientes[codsubcuenta] = codcliente

    def busca_factura(self, serie, numero, codcliente):
        # codserie + numero es único en toda la tabla, así que no hace falta
        # mirar el ejercicio
        factura = self._facturas_eneboo.get((serie, numero))
        if not factura:
            return None
        # En algún concepto el nº de factura está mal tecleado y apunta a la
        # factura de otro cliente: se descarta
        if codcliente and factura[1] and factura[1] != codcliente:
            return None
        return factura[0]

    def elige_pagos(self, cobro, idfacturas, exacto):
        """Pagos de eneboo que corresponden al cobro, y con qué criterio. En
        la pasada exacta solo se acepta el importe justo, para que un cobro no
        se lleve por aproximación el pago que a otro le cuadra al céntimo."""
        pendientes = [pago for idfactura in idfacturas
                      for pago in self._pagos_factura.get(idfactura, [])
                      if pago["id"] not in self._usados]
        if not pendientes:
            return [], None if exacto else "la factura ya no tiene cobros pendientes"
        exactos = [pago for pago in pendientes
                   if abs(pago["importe"] - cobro["importe"]) < 0.01]
        if len(exactos) == 1:
            return exactos, "por importe exacto"
        if len(exactos) > 1:
            return ([self.mas_cercano(exactos, cobro["fecha"])],
                    "varios cobros iguales, elegido el más cercano en fecha")
        if exacto:
            return [], None
        # Cobros parciales: el importe no cuadra pero solo queda uno por cobrar
        if len(pendientes) == 1:
            return pendientes, "único cobro pendiente, con otro importe"
        if abs(sum(pago["importe"] for pago in pendientes)
               - cobro["importe"]) < 0.01:
            return pendientes, "grupo de cobros que suma el importe"
        return [], "ningún cobro pendiente cuadra con el importe"

    def mas_cercano(self, pagos, fecha):
        return min(pagos, key=lambda pago: abs((pago["fecha"] - fecha).days)
                   if pago["fecha"] and fecha else 99999)

    def enlaza_cobros(self):
        print("ENLACE CON LOS COBROS")
        self.carga_cobros_pendientes()
        motivos = collections.Counter()
        enlazados = 0
        sin_referencia = []
        con_factura = []
        for cobro in self._cobros:
            if not cobro["facturas"]:
                sin_referencia.append(cobro)
                continue
            codcliente = self._clientes.get(cobro["subcuenta"])
            idfacturas = []
            for serie, numero in cobro["facturas"]:
                idfactura = self.busca_factura(serie, numero, codcliente)
                if idfactura and idfactura not in idfacturas:
                    idfacturas.append(idfactura)
            if not idfacturas:
                motivos["factura no migrada o de otro cliente"] += 1
                continue
            con_factura.append((cobro, idfacturas))

        # Dos pasadas: primero los cobros que casan al céntimo y después los
        # parciales y agrupados, sobre lo que haya quedado libre
        for exacto in (True, False):
            siguiente = []
            for cobro, idfacturas in con_factura:
                elegidos, motivo = self.elige_pagos(cobro, idfacturas, exacto)
                if not elegidos and exacto:
                    siguiente.append((cobro, idfacturas))
                    continue
                motivos[motivo] += 1
                enlazados += self.asigna_cobros(cobro, elegidos)
            con_factura = siguiente

        enlazados += self.enlaza_cobros_por_cliente(sin_referencia, motivos)
        self.commit()

        self.anota("cobros enlazados", enlazados)
        self.anota("apuntes de cobro del ejercicio", len(self._cobros))
        for motivo, veces in motivos.most_common():
            self.avisa("%s apuntes de cobro: %s" % (veces, motivo))
        print("   %s cobros enlazados de %s apuntes"
              % (enlazados, len(self._cobros)))

    def enlaza_cobros_por_cliente(self, cobros, motivos):
        """Último recurso para los cobros que no citan factura (TPV,
        recaudaciones): mismo cliente, mismo importe y fechas próximas."""
        if not cobros:
            return 0
        if not self.enlace_por_cliente:
            motivos["sin nº de factura en el concepto"] += len(cobros)
            return 0
        enlazados = 0
        for cobro in cobros:
            codcliente = self._clientes.get(cobro["subcuenta"])
            if not codcliente:
                motivos["sin nº de factura y sin cliente"] += 1
                continue
            candidatos = [
                pago for pago in self._pagos_cliente.get(codcliente, [])
                if pago["id"] not in self._usados
                and abs(pago["importe"] - cobro["importe"]) < 0.01
                and pago["fecha"] and cobro["fecha"]
                and abs((pago["fecha"] - cobro["fecha"]).days)
                <= self.DIAS_ENLACE_CLIENTE]
            if len(candidatos) == 1:
                motivos["sin nº de factura, enlazado por cliente e importe"] += 1
                enlazados += self.asigna_cobros(cobro, candidatos)
            elif candidatos:
                motivos["sin nº de factura y varios cobros posibles"] += 1
            else:
                motivos["sin nº de factura en el concepto"] += 1
        return enlazados

    def asigna_cobros(self, cobro, pagos):
        for pago in pagos:
            self._usados.add(pago["id"])
            self.execute("UPDATE pagosdevolcli SET idasiento = %s"
                         " WHERE idpagodevol = %s",
                         (self._asientos[cobro["asiento"]], pago["id"]))
        return len(pagos)

    def enlaza_idsubcuenta(self):
        # idsubcuenta de clientes y proveedores apunta al ejercicio en curso de
        # la empresa, no al que se está migrando
        ejercicio = self.valor("SELECT codejercicio FROM empresa")
        if not ejercicio:
            return
        for tabla in ["clientes", "proveedores"]:
            self.execute(
                "UPDATE " + tabla + " t SET idsubcuenta = s.idsubcuenta"
                " FROM co_subcuentas s WHERE s.codejercicio = %s"
                " AND s.codsubcuenta = t.codsubcuenta"
                " AND t.idsubcuenta IS DISTINCT FROM s.idsubcuenta",
                (ejercicio,))
            self.anota("%s con idsubcuenta de %s" % (tabla, ejercicio),
                       self.cursor().rowcount)
        self.commit()

    # ------------------------------------------------------------------
    # 7. Comprobaciones y resumen
    # ------------------------------------------------------------------

    def comprueba(self):
        ej = (self.codejercicio,)
        self.execute(
            "SELECT ROUND(SUM(p.debe)::numeric, 2),"
            " ROUND(SUM(p.haber)::numeric, 2) FROM co_partidas p"
            " JOIN co_asientos a ON a.idasiento = p.idasiento"
            " WHERE a.codejercicio = %s", ej)
        debe, haber = self.cursor().fetchone()
        self.anota("suma del debe", debe)
        self.anota("suma del haber", haber)
        if debe != haber:
            self.avisa("El ejercicio no cuadra: debe %s, haber %s"
                       % (debe, haber))

        descuadrados = self.valor(
            "SELECT count(*) FROM ("
            "  SELECT p.idasiento FROM co_partidas p"
            "  JOIN co_asientos a ON a.idasiento = p.idasiento"
            "  WHERE a.codejercicio = %s GROUP BY p.idasiento"
            "  HAVING ABS(SUM(p.debe) - SUM(p.haber)) > 0.005) t", ej, 0)
        self.anota("asientos descuadrados", descuadrados)

        sin_subcuenta = self.valor(
            "SELECT count(*) FROM co_partidas p"
            " JOIN co_asientos a ON a.idasiento = p.idasiento"
            " WHERE a.codejercicio = %s AND p.idsubcuenta IS NULL", ej, 0)
        self.anota("partidas sin subcuenta", sin_subcuenta)

        if not self.sin_enlaces:
            # Se compara contra lo cargado al cliente, no contra el total del
            # asiento: contaplus mete en el mismo asiento apuntes que no son
            # de la factura (descuentos por pronto pago, portes...). Y en los
            # ejercicios en pesetas el redondeo de la conversión a euros deja
            # diferencias de un céntimo que no hay forma de evitar
            tolerancia = 0.02 if int(self.codejercicio) < 2002 else 0.01
            self.execute(
                "SELECT f.codigo, a.numero, f.totaleuros, t.importe"
                " FROM facturascli f"
                " JOIN co_asientos a ON a.idasiento = f.idasiento"
                " JOIN (SELECT p.idasiento,"
                "   ROUND(SUM(p.debe - p.haber)::numeric, 2) AS importe"
                "   FROM co_partidas p"
                "   JOIN co_asientos b ON b.idasiento = p.idasiento"
                "   WHERE b.codejercicio = %s AND p.codsubcuenta LIKE %s"
                "   GROUP BY p.idasiento) t ON t.idasiento = f.idasiento"
                " WHERE f.codejercicio = %s"
                # En abonos y rectificativas el total de la factura es
                # negativo y el asiento va con el signo cambiado
                " AND ABS(ABS(t.importe) - ABS(f.totaleuros)) > %s"
                " ORDER BY f.codigo",
                (self.codejercicio, self.CUENTA_CLIENTES + "%",
                 self.codejercicio, tolerancia))
            diferencias = self.cursor().fetchall()
            self.anota("facturas con importe distinto del asiento",
                       len(diferencias))
            for codigo, numero, totaleuros, importe in diferencias[:20]:
                self.avisa("Factura %s: %s € y el asiento %s carga %s € al"
                           " cliente" % (codigo, totaleuros, numero, importe))

    def resumen(self):
        if self.dry_run:
            self.connection().rollback()
        print()
        print("RESUMEN DEL EJERCICIO", self.codejercicio)
        for titulo, valor in self._resumen:
            print("  %-46s %s" % (titulo, valor))
        if self._avisos:
            print()
            print("AVISOS")
            for aviso in self._avisos[:40]:
                print("  " + aviso)
            if len(self._avisos) > 40:
                print("  ... y %s más" % (len(self._avisos) - 40))
        if self.dry_run:
            print()
            print("DRY-RUN: no se ha guardado nada")
        print("MIGRACION FINALIZADA")

    def migrate(self):
        self.abre_origen()
        self.resuelve_ejercicio()
        self.limpia_ejercicio()
        if not self.solo_enlaces:
            self.copia_plan_contable()
            self.migra_subcuentas()
            self.migra_subcuentas_cliprov()
        self.migra_asientos()
        if not self.solo_enlaces:
            self.actualiza_saldos()
            self.actualiza_secuencias()
            self.marca_asientos_especiales()
        if not self.sin_enlaces:
            self.enlaza_facturas()
            self.enlaza_cobros()
            self.enlaza_idsubcuenta()
        self.comprueba()
        self.resumen()


USO = ("Uso: migrate_conta.py ruta_carpeta_EmpNN usuario,pass,bbdd[,host,puerto]"
       " [--ejercicio AAAA] [--plan-desde AAAA] [--sin-enlaces]"
       " [--solo-enlaces] [--no-rehacer] [--sin-enlace-cliente] [--dry-run]"
       " [--verbose]")


def migrate():
    argumentos = sys.argv[1:]
    ejercicio = None
    plan_desde = "2026"
    sin_enlaces = False
    solo_enlaces = False
    no_rehacer = False
    enlace_por_cliente = True
    dry_run = False
    verbose = False

    for opcion, corta in [("--ejercicio", "-e"), ("--plan-desde", None)]:
        for nombre in [o for o in [opcion, corta] if o]:
            if nombre in argumentos:
                posicion = argumentos.index(nombre)
                if posicion + 1 >= len(argumentos):
                    print("Error: falta el valor de " + nombre)
                    print(USO)
                    return
                valor = argumentos[posicion + 1]
                del argumentos[posicion:posicion + 2]
                if opcion == "--ejercicio":
                    ejercicio = valor
                else:
                    plan_desde = valor
    for opcion in ["--sin-enlaces"]:
        if opcion in argumentos:
            sin_enlaces = True
            argumentos.remove(opcion)
    for opcion in ["--solo-enlaces"]:
        if opcion in argumentos:
            solo_enlaces = True
            argumentos.remove(opcion)
    for opcion in ["--no-rehacer"]:
        if opcion in argumentos:
            no_rehacer = True
            argumentos.remove(opcion)
    for opcion in ["--sin-enlace-cliente"]:
        if opcion in argumentos:
            enlace_por_cliente = False
            argumentos.remove(opcion)
    for opcion in ["--dry-run", "-n"]:
        if opcion in argumentos:
            dry_run = True
            argumentos.remove(opcion)
    for opcion in ["--verbose", "-v"]:
        if opcion in argumentos:
            verbose = True
            argumentos.remove(opcion)

    desconocidos = [a for a in argumentos if a.startswith("-")]
    if desconocidos:
        print("Error: opción desconocida " + desconocidos[0])
        print(USO)
        return
    if len(argumentos) < 2:
        print("Error: No se ha especificado la carpeta de migración o la"
              " configuración de conexión")
        print(USO)
        return

    folder = argumentos[0]
    config_conn = resolve_config_conn_postgresql(argumentos[1])
    if sin_enlaces and solo_enlaces:
        print("Error: --sin-enlaces y --solo-enlaces se contradicen")
        print(USO)
        return
    if sin_enlaces:
        print("No se van a enlazar los documentos ya migrados")
    if solo_enlaces:
        print("Solo se rehacen los enlaces: la contabilidad no se toca")
    if dry_run:
        print("DRY-RUN: se deshará todo al terminar")
    MigratorConta(folder, config_conn, ejercicio, plan_desde, sin_enlaces,
                  solo_enlaces, no_rehacer, enlace_por_cliente, dry_run,
                  verbose)


def resolve_config_conn_postgresql(config_conn):
    lista = config_conn.split(",")
    return {
        "user": lista[0],
        "password": lista[1],
        "database": lista[2],
        "host": lista[3] if len(lista) > 3 else "localhost",
        "port": int(lista[4]) if len(lista) > 4 else 5432
    }


if __name__ == "__main__":

    migrate()
